"""Comprehensive tests for VeriMent v0.12.0 Stateless Multi-Project Workbench Backend.

Covers:
  1. Git-common-dir shared live directory across real Git worktrees + non-git fallback.
  2. Concurrent atomic per-track chat/canvas2d/handoff/steer writes & exact-once consume.
  3. Full stateless HTTP API lifecycle (health, lockfile reuse, projects, create, heartbeat,
     overview, scene streaming + ETag 304, canvas2d, raw_html, specs save & lock, build,
     steer, profile, inventory upload/decide, promotion queue append).
  4. Remote mode security (bearer token query -> HttpOnly cookie, Authorization header,
     401 rejection, strict allowlist, path-traversal & boundary-escape rejection).
  5. Lightweight 4-line mobile briefing generator (`env_core.briefing`).
  6. Strictly READ-ONLY smoke discovery against real local engineering projects
     (skips cleanly when absent in CI).
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import http.client
import io
import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Dict, Optional, Tuple

from PIL import Image
import numpy as np
import pytest
import trimesh

from env_core.briefing import BRIEFING_SCHEMA, build_static_briefing
from env_core.live_viewer import (
    SCENE_SCHEMA,
    _atomic_write_json,
    _pack_q16_soa_gz_b64,
    _pack_u16_shuf_gz_b64,
    build_cad_scene,
    cache_viewer_lod_meshes,
    consume_steer_notes,
    get_project_entry,
    list_registered_projects,
    publish_canvas2d,
    publish_chat_track,
    publish_project_scene3d,
    read_project_heartbeat,
    read_project_live_snapshot,
    register_project,
    resolve_project_live_dir,
    write_handoff,
    write_steer_note,
)
from env_core.user_profile import load_profile, render_agent_brief, save_home_config, save_profile
from env_core.workbench_server import (
    WORKBENCH_VERSION,
    ensure_workbench_running,
    read_workbench_lock,
    start_workbench_server,
)


# ---------------------------------------------------------------------------
# HTTP Test Helper (uses raw http.client to preserve exact traversal paths!)
# ---------------------------------------------------------------------------

def _http_req(
    port: int,
    method: str,
    path: str,
    *,
    body: Optional[Dict[str, Any]] = None,
    raw_body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        payload_bytes: Optional[bytes] = raw_body
        if body is not None:
            payload_bytes = json.dumps(body).encode("utf-8")
            if not any(k.lower() == "content-type" for k in req_headers):
                req_headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload_bytes, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_hdrs, data
    finally:
        conn.close()


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], Dict[str, Any]]:
    status, hdrs, raw = _http_req(port, method, path, body=body, headers=headers)
    return status, hdrs, json.loads(raw.decode("utf-8")) if raw else {}


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )


# ---------------------------------------------------------------------------
# 1. Git-Common-Dir Worktree Sharing & Non-Git Fallback
# ---------------------------------------------------------------------------

def test_resolve_project_live_dir_git_worktree_and_nongit(tmp_path: Path) -> None:
    """Main git repo and linked git worktree must share ONE `<common_git_dir>/veriment_live/` with zero git clutter."""
    # Non-git fallback
    nongit = tmp_path / "plain_project"
    nongit.mkdir()
    ng_live = resolve_project_live_dir(nongit)
    assert ng_live == (nongit / ".veriment" / "live").resolve()
    assert ng_live.is_dir()

    if not shutil.which("git"):
        pytest.skip("git executable not available")

    main_repo = tmp_path / "rover_main"
    main_repo.mkdir()
    _run_git(main_repo, "init", "-b", "main")
    _run_git(main_repo, "config", "user.email", "test@veriment.local")
    _run_git(main_repo, "config", "user.name", "VeriMent Test")
    (main_repo / "README.md").write_text("# Rover\n", encoding="utf-8")
    _run_git(main_repo, "add", "README.md")
    _run_git(main_repo, "commit", "-m", "initial")

    wt_dir = tmp_path / "rover_wt_cad"
    _run_git(main_repo, "worktree", "add", "-b", "cad-pass", str(wt_dir))

    live_main = resolve_project_live_dir(main_repo)
    live_wt = resolve_project_live_dir(wt_dir)

    assert live_main == live_wt
    assert live_main == (main_repo / ".git" / "veriment_live").resolve()

    # Publish from worktree -> immediately visible when reading from main repo!
    publish_chat_track(
        live_wt,
        "codex_cad_1",
        host="codex",
        discipline="mechanical",
        status="running",
        now="Refining gearbox clearance",
        next_step="Run retention audit",
    )
    snap_main = read_project_live_snapshot(live_main)
    assert len(snap_main["chats"]) == 1
    assert snap_main["chats"][0]["chat_id"] == "codex_cad_1"
    assert snap_main["active_chats"] == 1

    # Verify ZERO git status clutter in both main repo and worktree
    assert _run_git(main_repo, "status", "--porcelain").stdout.strip() == ""
    assert _run_git(wt_dir, "status", "--porcelain").stdout.strip() == ""


# ---------------------------------------------------------------------------
# 2. Concurrent Atomic Tracks & Exact-Once Steer Consumption
# ---------------------------------------------------------------------------

def test_atomic_concurrent_tracks_and_exact_once_steer(tmp_path: Path) -> None:
    """Parallel chat/steer writes never corrupt JSON and concurrent hooks consume every note strictly ONCE."""
    live_dir = tmp_path / "live"
    live_dir.mkdir()

    # Concurrent chat writers + steer writers
    def _write_chat(i: int) -> None:
        publish_chat_track(
            live_dir,
            f"chat_{i}",
            host="antigravity" if i % 2 == 0 else "claude",
            discipline="mechanical" if i % 2 == 0 else "electronics",
            status="running" if i < 8 else "done",
            now=f"Working on step {i}",
            next_step=f"Verify {i}",
        )

    def _write_steer(i: int) -> None:
        write_steer_note(
            live_dir,
            message=f"Adjust fillet #{i}",
            discipline="mechanical" if i % 2 == 0 else "electronics",
            target_chat="" if i % 3 == 0 else f"chat_{i % 6}",
            pick={"body": f"Bracket_{i}", "xyz_mm": [1.0 * i, 2.0, 3.0]},
            action="steer",
            project_id="demo",
        )

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(_write_chat, range(12)))
        list(ex.map(_write_steer, range(20)))

    # Publish 3D scene, 2D canvas, and handoff
    box = trimesh.creation.box(extents=[20.0, 15.0, 10.0])
    publish_project_scene3d(live_dir, "frame_v1", build_cad_scene({"Frame": box}, scene_id="frame_v1"), badge="PASS")

    img_p = tmp_path / "plot.png"
    Image.new("RGB", (160, 100), (30, 60, 90)).save(img_p)
    publish_canvas2d(
        live_dir,
        "thermal_plot",
        label="Thermal Soak",
        kind="plot",
        image_path=img_p,
        svg="<svg viewBox='0 0 10 10'><circle cx='5' cy='5' r='4'/></svg>",
        badge="54 C",
        meta={"solver": "thermal_enclosure"},
    )
    write_handoff(
        live_dir,
        host="antigravity",
        summary="Frame pass complete; thermal margin +11 C",
        next_steps=["Run CalculiX modal FEA", "Review wiring harness"],
        open_fails=1,
        active_scene_id="frame_v1",
    )

    # First read warms OS/AV handle cache; steady-state polling read must be ultra-fast (< 2 ms typical)
    snap = read_project_live_snapshot(live_dir)
    t0 = time.perf_counter()
    snap = read_project_live_snapshot(live_dir)
    snap_ms = (time.perf_counter() - t0) * 1000.0
    t1 = time.perf_counter()
    hb = read_project_heartbeat(live_dir)
    hb_ms = (time.perf_counter() - t1) * 1000.0
    assert snap_ms < 10.0  # typically ~0.3-1.0 ms
    assert hb_ms < 5.0  # typically ~0.1-0.5 ms
    assert hb["active_chats"] == 8
    assert hb["open_fails"] == 1
    assert hb["latest_scene_id"] == "frame_v1"
    assert len(snap["chats"]) == 12
    assert snap["active_chats"] == 8
    assert len(snap["scenes"]) == 1
    assert snap["scenes"][0]["scene_id"] == "frame_v1"
    assert len(snap["canvas2d"]) == 1
    assert snap["canvas2d"][0]["id"] == "thermal_plot"
    assert len(snap["pending_steer"]) == 20
    assert snap["handoff"]["open_fails"] == 1

    # Filtered consume: targeted to electronics / chat_1 leaves unrelated notes intact
    elec_notes = consume_steer_notes(live_dir, discipline="electronics", chat_id="chat_1")
    assert len(elec_notes) >= 1
    for n in elec_notes:
        assert n["discipline"] in ("", "electronics")
        assert n["target_chat"] in ("", "chat_1")

    remaining_before_race = len(read_project_live_snapshot(live_dir)["pending_steer"])
    assert remaining_before_race == 20 - len(elec_notes)

    # Race 8 concurrent wildcard consumers on the remaining notes -> strictly exact-once!
    def _consume_worker(_idx: int):
        return consume_steer_notes(live_dir)

    with ThreadPoolExecutor(max_workers=8) as ex:
        batches = list(ex.map(_consume_worker, range(8)))

    all_raced = [n for b in batches for n in b]
    raced_ids = [n["id"] for n in all_raced]
    assert len(raced_ids) == len(set(raced_ids))  # zero duplicate deliveries!
    assert len(raced_ids) == remaining_before_race
    assert len(read_project_live_snapshot(live_dir)["pending_steer"]) == 0
    assert len(list((live_dir / "steer" / "consumed").glob("*.json"))) == 20


# ---------------------------------------------------------------------------
# 3. Full Stateless Workbench HTTP API Lifecycle
# ---------------------------------------------------------------------------

def test_workbench_http_api_full_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise every Workbench REST endpoint + lockfile reuse + ETag 304 + specs save/lock + inventory + promotion."""
    vhome = tmp_path / "veriment_home"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))

    with start_workbench_server(port=18765, auto_port=True, background=True, write_lock=True) as srv:
        port = srv.port

        # 1. Health & lockfile + ensure_workbench_running reuse
        code, _, health = _http_json(port, "GET", "/api/health")
        assert code == 200
        assert health["ok"] is True
        assert health["version"] == WORKBENCH_VERSION
        assert health["token_required"] is False

        lock = read_workbench_lock()
        assert lock is not None
        assert lock["port"] == port
        assert lock["pid"] == srv.pid

        reused = ensure_workbench_running(port=port, in_thread=True)
        assert reused["running"] is True
        assert reused["reused"] is True
        assert reused["port"] == port

        # 2. Root SPA & strictly allowlisted assets (+ ETag 304)
        code, hdrs, html_bytes = _http_req(port, "GET", "/")
        assert code == 200
        assert b"<html" in html_bytes.lower()

        code, hdrs_js, js_bytes = _http_req(port, "GET", "/assets/three_viewer.min.js")
        assert code == 200
        assert len(js_bytes) > 50_000
        assert "etag" in hdrs_js

        code304, _, body304 = _http_req(
            port,
            "GET",
            "/assets/three_viewer.min.js",
            headers={"If-None-Match": hdrs_js["etag"]},
        )
        assert code304 == 304
        assert body304 == b""

        code_bad_asset, _, _ = _http_req(port, "GET", "/assets/workbench_server.py")
        assert code_bad_asset == 404

        # 3. Create project via POST /api/projects/create
        proj_dir = tmp_path / "my_bot"
        code, _, created = _http_json(
            port,
            "POST",
            "/api/projects/create",
            body={"name": "My Bot", "path": str(proj_dir), "domain": "general", "init_git": False},
        )
        assert code == 201
        assert created["created"] is True
        pid = created["project"]["id"]
        assert (proj_dir / "system.yaml").is_file()
        assert (proj_dir / "PROJECT_STATE.md").is_file()
        assert get_project_entry(pid) is not None

        # GET /api/projects lists it with heartbeat
        code, _, plist = _http_json(port, "GET", "/api/projects")
        assert code == 200
        assert any(p["id"] == pid for p in plist["projects"])

        # Seed rich project artifacts (wiring HTML, build HTML, assembly_sequence, critic ledger, PCB, coupon, live scene)
        live_dir = resolve_project_live_dir(proj_dir)
        box = trimesh.creation.box(extents=[30.0, 20.0, 12.0])
        publish_project_scene3d(live_dir, "bot_cad", build_cad_scene({"Chassis": box}, scene_id="bot_cad"))
        publish_chat_track(
            live_dir,
            "ag_mech",
            host="antigravity",
            discipline="mechanical",
            status="running",
            now="Checking boss walls",
        )
        (proj_dir / "docs").mkdir(exist_ok=True)
        (proj_dir / "docs" / "my_bot_wiring_allcad.html").write_text("<html><body>Wiring OK</body></html>", encoding="utf-8")
        (proj_dir / "docs" / "my_bot_build_guide.html").write_text("<html><body>Build Guide OK</body></html>", encoding="utf-8")
        (proj_dir / "eda").mkdir(exist_ok=True)
        (proj_dir / "eda" / "main_ctrl.kicad_pcb").write_text("(kicad_pcb)\n", encoding="utf-8")
        (proj_dir / "reports").mkdir(exist_ok=True)
        (proj_dir / "reports" / "adversarial_critic_ledger.json").write_text(
            json.dumps(
                {
                    "summary": {"verdict": "GO"},
                    "findings": [{"id": "C1", "severity": "MINOR", "status": "RESOLVED", "title": "Fixed chamfer"}],
                }
            ),
            encoding="utf-8",
        )
        (proj_dir / "calibration" / "records").mkdir(parents=True, exist_ok=True)
        (proj_dir / "calibration" / "records" / "asa_coupon.yaml").write_text(
            "record_id: asa_01\nmaterial_or_subsystem: Bambu ASA\nmeasurements:\n  - metric: Ez\n    predicted: 1450\n    measured: 1410\n",
            encoding="utf-8",
        )
        (proj_dir / "assembly_sequence.json").write_text(
            json.dumps({"steps": [{"step": 1, "title": "Mount base plate"}]}),
            encoding="utf-8",
        )
        publish_canvas2d(
            live_dir,
            "live_svg",
            label="Force Vector Diagram",
            kind="svg",
            svg="<svg><line x1='0' y1='0' x2='10' y2='10'/></svg>",
        )

        # 4. Heartbeat
        code, _, hb = _http_json(port, "GET", f"/api/project/{pid}/heartbeat")
        assert code == 200
        assert hb["project_id"] == pid
        assert hb["active_chats"] == 1
        assert hb["latest_scene_id"] == "bot_cad"
        assert isinstance(hb["seq"], int)

        # 5. Overview auto-discovery + live merge
        code, _, ov = _http_json(port, "GET", f"/api/project/{pid}/overview")
        assert code == 200
        assert ov["discovered"]["system_yaml"]["exists"] is True
        assert ov["discovered"]["project_state"]["exists"] is True
        assert len(ov["discovered"]["wiring_htmls"]) == 1
        assert len(ov["discovered"]["build_guides"]["html"]) == 1
        assert len(ov["discovered"]["kicad_pcbs"]) == 1
        assert ov["discovered"]["critic_ledger"]["exists"] is True
        assert ov["discovered"]["critic_ledger"]["open_critical"] == 0

        # 6. Scene streaming + ETag 304
        code, sc_hdrs, sc_data = _http_json(port, "GET", f"/api/project/{pid}/scene/bot_cad")
        assert code == 200
        assert sc_data["schema"] == SCENE_SCHEMA
        assert sc_data["bodies"][0]["name"] == "Chassis"
        etag = sc_hdrs["etag"]

        code304, _, empty_b = _http_req(
            port,
            "GET",
            f"/api/project/{pid}/scene/bot_cad",
            headers={"If-None-Match": etag},
        )
        assert code304 == 304
        assert empty_b == b""

        # 7. Canvas2D & raw_html serving
        wiring_cid = ov["discovered"]["wiring_htmls"][0]["id"]
        code, _, c2d_disc = _http_json(port, "GET", f"/api/project/{pid}/canvas2d/{wiring_cid}")
        assert code == 200
        assert c2d_disc["kind"] == "wiring"
        code, _, raw_w = _http_req(port, "GET", c2d_disc["raw_html_url"])
        assert code == 200
        assert b"Wiring OK" in raw_w

        code, _, c2d_live = _http_json(port, "GET", f"/api/project/{pid}/canvas2d/live_svg")
        assert code == 200
        assert "<svg>" in c2d_live["svg"]

        # 8. Build endpoint
        code, _, bld = _http_json(port, "GET", f"/api/project/{pid}/build")
        assert code == 200
        assert bld["primary_guide_url"] is not None
        assert bld["assembly_sequence"]["data"]["steps"][0]["title"] == "Mount base plate"

        # 9. Specs GET + POST save & lock
        code, _, sp = _http_json(port, "GET", f"/api/project/{pid}/specs")
        assert code == 200
        assert sp["has_system_yaml"] is True
        assert len(sp["bench_coupons"]) == 1

        code, _, saved = _http_json(
            port,
            "POST",
            f"/api/project/{pid}/specs/save",
            body={
                "scalar_updates": {"requirements.min_tolerance_yield_pct": 95.0},
                "also_lock": True,
            },
        )
        assert code == 200
        assert saved["saved"] is True
        assert saved["locked_path"] is not None
        assert (proj_dir / "requirements.lock.json").is_file()
        assert (proj_dir / ".reqs_backups").is_dir()

        # 10. Steer POST -> atomic steer file -> exact-once consume
        code, _, st_res = _http_json(
            port,
            "POST",
            f"/api/project/{pid}/steer",
            body={
                "message": "Increase rib thickness to 2.4 mm",
                "discipline": "mechanical",
                "pick": {"body": "Chassis", "xyz_mm": [10.0, 0.0, 5.0]},
            },
        )
        assert code == 200
        assert st_res["ok"] is True
        pulled = consume_steer_notes(live_dir, discipline="mechanical")
        assert len(pulled) == 1
        assert pulled[0]["message"] == "Increase rib thickness to 2.4 mm"
        assert consume_steer_notes(live_dir, discipline="mechanical") == []

        # 11. Profile GET & POST
        code, _, prof_st = _http_json(port, "GET", "/api/profile")
        assert code == 200
        assert "profile" in prof_st

        code, _, prof_saved = _http_json(
            port,
            "POST",
            "/api/profile",
            body={"identity": {"display_name": "Test Engineer"}},
        )
        assert code == 200
        assert prof_saved["state"]["profile"]["identity"]["display_name"] == "Test Engineer"

        # 12. Inventory (unconfigured -> initialize temp repo -> GET, upload, decide)
        code, _, inv0 = _http_json(port, "GET", "/api/inventory")
        assert code == 200
        assert inv0["configured"] is False

        from inventory_core.schema import InventoryItem, LocationNode
        from inventory_core.store import InventoryStore, init_inventory_repo

        inv_repo = tmp_path / "shop_inv"
        init_inventory_repo(inv_repo, name="Unit Test Shop", init_git=False)
        store = InventoryStore(inv_repo)
        store.locations["shelf_a"] = LocationNode(id="shelf_a", name="Shelf A", kind="shelf")
        store.items["item_m3"] = InventoryItem(
            id="item_m3",
            name="M3 Socket Cap Screws",
            category="fastener",
            location_id="shelf_a",
        )
        store.save()
        save_home_config(vhome / "workspace", inventory_dir=inv_repo)

        code, _, inv1 = _http_json(port, "GET", "/api/inventory")
        assert code == 200
        assert inv1["configured"] is True
        assert len(inv1["items"]) == 1

        buf = io.BytesIO()
        Image.new("RGB", (120, 90), (80, 120, 160)).save(buf, format="PNG")
        b64_png = base64.b64encode(buf.getvalue()).decode("ascii")
        code, _, up_res = _http_json(
            port,
            "POST",
            "/api/inventory/upload",
            body={"filename": "drawer_top.png", "data_base64": b64_png, "location_id": "shelf_a"},
        )
        assert code == 200
        assert up_res["ingest"]["ingested_count"] == 1

        code, _, dec_res = _http_json(
            port,
            "POST",
            "/api/inventory/decide",
            body={"item_id": "item_m3", "decision": "keep", "note": "Standard stock"},
        )
        assert code == 200
        assert dec_res["result"]["decision"] == "keep"

        # 13. Promotion queue append (project-scoped)
        code, _, pq1 = _http_json(
            port,
            "POST",
            "/api/promotion/add",
            body={
                "project_id": pid,
                "status": "DRAFT / UNTESTED",
                "component": "cad_bridge",
                "title": "Add flange fillet helper",
                "description": "Reusable boss fillet check across FDM parts.",
            },
        )
        assert code == 200
        assert pq1["added"] is True
        assert pq1["tag"] == "DRAFT / UNTESTED"

        code, _, pq2 = _http_json(
            port,
            "POST",
            "/api/promotion/add",
            body={
                "project_id": pid,
                "status": "READY / TESTED",
                "component": "solvers/thermal.py",
                "title": "Convection cap",
                "description": "Validated against bench coupon.",
                "source": "my_bot/sim/thermal.py",
                "test_evidence": "pytest tests/test_thermal.py (PASS)",
            },
        )
        assert code == 200
        assert pq2["open_count"] == 2
        pq_text = (proj_dir / "PROMOTION_QUEUE.md").read_text(encoding="utf-8")
        assert "[DRAFT / UNTESTED]" in pq_text
        assert "[READY / TESTED]" in pq_text

    # Lockfile cleaned up on graceful stop
    assert read_workbench_lock() is None


# ---------------------------------------------------------------------------
# 4. Remote Mode Bearer Token Auth & Path Traversal Rejection
# ---------------------------------------------------------------------------

def test_workbench_remote_token_auth_and_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Remote mode requires bearer token (query -> HttpOnly cookie / Authorization header) and blocks path traversal."""
    vhome = tmp_path / "vhome_sec"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))

    proj_dir = tmp_path / "sec_proj"
    proj_dir.mkdir()
    entry = register_project(proj_dir, project_id="sec_proj", name="Security Proj")
    outside_secret = tmp_path / "secret_outside.html"
    outside_secret.write_text("<html>SECRET_LEAK</html>", encoding="utf-8")

    # Plant an escaped canvas2d path pointing OUTSIDE project_root
    live_dir = resolve_project_live_dir(proj_dir)
    publish_canvas2d(live_dir, "escaped_doc", label="Escaped", kind="html", html_path=outside_secret)

    with start_workbench_server(
        port=18810,
        remote=True,
        host="127.0.0.1",
        auto_port=True,
        background=True,
        write_lock=True,
    ) as srv:
        port = srv.port
        tok = srv.token
        assert srv.token_required is True
        assert tok is not None and len(tok) >= 32

        # Health endpoint is accessible without token and never leaks token
        code, _, h = _http_json(port, "GET", "/api/health")
        assert code == 200
        assert h["token_required"] is True
        assert tok not in json.dumps(h)

        # Unauthenticated calls rejected with 401
        for route in ("/", "/api/projects", f"/api/project/{entry['id']}/overview"):
            c401, _, _ = _http_req(port, "GET", route)
            assert c401 == 401

        c401_bad, _, _ = _http_req(port, "GET", "/api/projects", headers={"Authorization": "Bearer wrong_token"})
        assert c401_bad == 401

        # Authorization: Bearer <token> works
        c200, _, plist = _http_json(port, "GET", "/api/projects", headers={"Authorization": f"Bearer {tok}"})
        assert c200 == 200
        assert len(plist["projects"]) == 1

        # Initial ?token=<tok> redirects 302 stripping token, sets HttpOnly SameSite=Strict cookie + no-referrer!
        c302_q, q_hdrs, _ = _http_req(port, "GET", f"/?token={tok}&project=sec_proj&tab=3d")
        assert c302_q == 302
        assert q_hdrs.get("location") == "/?project=sec_proj&tab=3d"
        assert q_hdrs.get("referrer-policy") == "no-referrer"
        set_cookie = q_hdrs.get("set-cookie", "")
        assert f"veriment_token={tok}" in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=strict" in set_cookie.lower()
        cookie_pair = set_cookie.split(";", 1)[0]

        c200_c, _, plist2 = _http_json(port, "GET", "/api/projects", headers={"Cookie": cookie_pair})
        assert c200_c == 200
        assert plist2["projects"][0]["id"] == "sec_proj"

        # Path traversal & allowlist rejections (even WITH valid token!)
        auth_h = {"Authorization": f"Bearer {tok}"}
        for bad_path in (
            "/api/project/../../etc/overview",
            "/api/project/..%2F..%2Fetc/overview",
            "/assets/..%2Fschema.py",
            "/api/project/sec_proj/scene/..%2F..%2Fprojects",
            "/api/project/sec_proj/raw_html/..%2Fsecret",
        ):
            c_bad, _, _ = _http_req(port, "GET", bad_path, headers=auth_h)
            assert c_bad in (400, 403), f"Expected 400/403 for {bad_path}, got {c_bad}"

        # Unregistered project ID -> 404
        c404, _, _ = _http_req(port, "GET", "/api/project/not_registered_id/overview", headers=auth_h)
        assert c404 == 404

        # Canvas2D raw_html pointing outside project_root -> 403 Forbidden!
        c_esc, _, esc_body = _http_req(port, "GET", "/api/project/sec_proj/raw_html/escaped_doc", headers=auth_h)
        assert c_esc == 403
        assert b"SECRET_LEAK" not in esc_body


# ---------------------------------------------------------------------------
# 5. Lightweight Static Mobile Briefing Generator
# ---------------------------------------------------------------------------

def test_static_mobile_briefing_generator(tmp_path: Path) -> None:
    """build_static_briefing compresses <=2 images (<=1000 px) and emits a strict 4-line host-neutral brief."""
    proj = tmp_path / "brief_proj"
    proj.mkdir()

    # Create 3 high-res test images with a foreground rectangle on light background
    imgs = []
    for i in range(3):
        p = proj / f"render_{i}.png"
        im = Image.new("RGB", (1600, 1000), (245, 245, 245))
        fg = Image.new("RGB", (1000, 500), (40 + i * 30, 90, 150))
        im.paste(fg, (300, 250))
        im.save(p)
        imgs.append(p)

    brief = build_static_briefing(
        proj,
        title="Rev-4 Rib Stiffening",
        delta_lines=["Modal f1 42 Hz -> 71 Hz", "Mass +14 g", "Zero flat ceilings"],
        options=[
            {"id": "lock", "label": "Lock Rev-4 & slice", "recommended": True},
            "Add 2 mm gusset on motor lug",
        ],
        image_paths=imgs,
        scene_id="frame_rev4",
        workbench_url="http://127.0.0.1:8765/",
    )

    assert brief["schema"] == BRIEFING_SCHEMA
    assert len(brief["images"]) == 2  # strictly capped to 1-2 crisp briefing images
    for im_info in brief["images"]:
        assert Path(im_info["path"]).is_file()
        assert im_info["width"] <= 1000

    lines = brief["markdown"].splitlines()
    assert len(lines) == 4
    assert "Rev-4 Rib Stiffening" in lines[0]
    assert "frame_rev4" in lines[0]
    assert "Modal f1" in lines[1]
    assert "**1)** Lock Rev-4 & slice" in lines[2]
    assert "http://127.0.0.1:8765/#scene=frame_rev4" in lines[3]
    assert Path(brief["manifest_path"]).is_file()


# ---------------------------------------------------------------------------
# 6. Strictly READ-ONLY Real-Project Smoke Discovery (Skips Cleanly in CI)
# ---------------------------------------------------------------------------

def test_readonly_real_projects_smoke_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read-only smoke discovery across real local projects (never modifies any real project file)."""
    real_projects = [
        ("quadrinator", Path(r"C:\Engineering\Quadrinator")),
        ("squid", Path(r"C:\Engineering\Squid")),
        ("microbuoy", Path(r"C:\Engineering\MicroBuoy")),
        ("autoscope", Path(r"C:\Engineering\AutoScope")),
    ]
    real_inv = Path(r"C:\Engineering\ShopInventory")

    existing = [(pid, p) for pid, p in real_projects if p.is_dir()]
    if not existing and not real_inv.is_dir():
        pytest.skip("No local C:\\Engineering real projects present (CI environment)")

    # Isolate VERIMENT_HOME strictly to tmp_path so real user state is untouched
    vhome = tmp_path / "vhome_smoke"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))

    # Record pre-existing .veriment existence to assert 100% read-only behavior
    had_dot_veriment = {pid: (p / ".veriment").exists() for pid, p in existing}

    for pid, p in existing:
        register_project(p, project_id=pid)

    if (real_inv / "inventory_manifest.yaml").is_file():
        save_home_config(vhome / "workspace", inventory_dir=real_inv)

    with start_workbench_server(port=18840, auto_port=True, background=True, write_lock=False) as srv:
        port = srv.port
        for pid, p in existing:
            code, _, hb = _http_json(port, "GET", f"/api/project/{pid}/heartbeat")
            assert code == 200 and hb["project_id"] == pid

            code, _, ov = _http_json(port, "GET", f"/api/project/{pid}/overview")
            assert code == 200
            disc = ov["discovered"]

            code, _, sp = _http_json(port, "GET", f"/api/project/{pid}/specs")
            assert code == 200

            code, _, bld = _http_json(port, "GET", f"/api/project/{pid}/build")
            assert code == 200

            if pid == "quadrinator":
                assert disc["system_yaml"]["exists"] is True
                assert disc["project_state"]["exists"] is True
                assert len(disc["wiring_htmls"]) >= 1
                assert len(disc["kicad_pcbs"]) >= 1
                # Verify discovered wiring HTML streams cleanly
                w_cid = disc["wiring_htmls"][0]["id"]
                c_raw, _, raw_bytes = _http_req(port, "GET", f"/api/project/{pid}/raw_html/{w_cid}")
                assert c_raw == 200 and len(raw_bytes) > 1000
            elif pid == "squid":
                assert disc["system_yaml"]["exists"] is True
                assert disc["requirements_lock"]["exists"] is True
                assert disc["grade_cards"]["exists"] is True
                assert len(disc["kicad_pcbs"]) >= 1
                assert len(bld["markdown_guides"]) >= 1
            elif pid == "microbuoy":
                assert disc["system_yaml"]["exists"] is True
                assert disc["requirements_lock"]["exists"] is True
                assert disc["critic_ledger"]["exists"] is True
                assert disc["grade_cards"]["exists"] is True
                assert len(disc["wiring_htmls"]) >= 1
            elif pid == "autoscope":
                assert sp["has_system_yaml"] is False
                assert disc["critic_ledger"]["exists"] is True
                assert len(disc["wiring_htmls"]) >= 1

        if (real_inv / "inventory_manifest.yaml").is_file():
            code, _, inv_st = _http_json(port, "GET", "/api/inventory")
            assert code == 200
            assert inv_st["configured"] is True
            assert len(inv_st["items"]) >= 1

    # Confirm ZERO `.veriment` dirs were created inside any real project
    for pid, p in existing:
        assert (p / ".veriment").exists() == had_dot_veriment[pid], f"Read-only violation in {p}"


# ---------------------------------------------------------------------------
# 7. Adversarial Critic Security & Data-Integrity Regression Tests
# ---------------------------------------------------------------------------

def test_crit01_dns_rebinding_csrf_and_remote_create_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CRIT-01: Block DNS rebinding Host headers, non-JSON / cross-origin POST CSRF, and remote project creation."""
    vhome = tmp_path / "vhome_crit01"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))

    proj = tmp_path / "csrf_proj"
    proj.mkdir()
    register_project(proj, project_id="csrf_proj", name="CSRF Proj")

    with start_workbench_server(port=18860, auto_port=True, background=True, write_lock=False) as srv:
        port = srv.port

        # DNS rebinding Host rejection on GET and POST -> 403
        for bad_host in (f"evil.attacker.example:{port}", "rebind.test", "127.0.0.1.evil.com"):
            c_get, _, _ = _http_req(port, "GET", "/api/projects", headers={"Host": bad_host})
            assert c_get == 403
            c_post, _, _ = _http_req(
                port,
                "POST",
                "/api/project/csrf_proj/steer",
                body={"message": "hijack"},
                headers={"Host": bad_host},
            )
            assert c_post == 403

        # Valid loopback Host variants accepted
        for ok_host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
            c_ok, hdrs_ok, _ = _http_req(port, "GET", "/api/health", headers={"Host": ok_host})
            assert c_ok == 200
            assert hdrs_ok.get("referrer-policy") == "no-referrer"

        # Missing or non-JSON Content-Type on POST -> 415 Unsupported Media Type (defeats no-cors CSRF!)
        c_no_ct, _, _ = _http_req(
            port,
            "POST",
            "/api/project/csrf_proj/steer",
            raw_body=b'{"message": "no ct"}',
        )
        assert c_no_ct == 415

        for bad_ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=abc"):
            c_bad_ct, _, _ = _http_req(
                port,
                "POST",
                "/api/project/csrf_proj/steer",
                raw_body=b'{"message": "csrf"}',
                headers={"Content-Type": bad_ct},
            )
            assert c_bad_ct == 415

        # Cross-origin Origin / opaque Origin / cross-site Sec-Fetch-Site -> 403 Forbidden
        c_xorig, _, _ = _http_req(
            port,
            "POST",
            "/api/project/csrf_proj/steer",
            body={"message": "cross origin"},
            headers={"Origin": "http://evil.attacker.example"},
        )
        assert c_xorig == 403

        c_null_orig, _, _ = _http_req(
            port,
            "POST",
            "/api/project/csrf_proj/steer",
            body={"message": "sandbox iframe"},
            headers={"Origin": "null"},
        )
        assert c_null_orig == 403

        c_sfs, _, _ = _http_req(
            port,
            "POST",
            "/api/project/csrf_proj/steer",
            body={"message": "cross site"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert c_sfs == 403

        # Same-origin browser POST + charset parameter works cleanly
        c_same, _, _ = _http_req(
            port,
            "POST",
            "/api/project/csrf_proj/steer",
            body={"message": "legit same-origin"},
            headers={
                "Host": f"127.0.0.1:{port}",
                "Origin": f"http://127.0.0.1:{port}",
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        assert c_same == 200

    # Remote server strictly blocks POST /api/projects/create and /api/projects/register with 403
    with start_workbench_server(
        port=18870,
        remote=True,
        host="127.0.0.1",
        auto_port=True,
        background=True,
        write_lock=False,
    ) as rem_srv:
        auth_h = {"Authorization": f"Bearer {rem_srv.token}"}
        c_cr, _, body_cr = _http_json(
            rem_srv.port,
            "POST",
            "/api/projects/create",
            body={"name": "Evil", "path": str(tmp_path / "should_not_exist")},
            headers=auth_h,
        )
        assert c_cr == 403
        assert "local-only" in body_cr.get("error", "").lower()
        assert not (tmp_path / "should_not_exist").exists()

        c_reg, _, body_reg = _http_json(
            rem_srv.port,
            "POST",
            "/api/projects/register",
            body={"path": str(proj)},
            headers=auth_h,
        )
        assert c_reg == 403
        assert "local-only" in body_reg.get("error", "").lower()


def test_crit02_raw_html_csp_sandbox_and_inventory_file_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CRIT-02: Isolate raw_html with CSP sandbox and block .git/config & non-raster files in /api/inventory/file/."""
    vhome = tmp_path / "vhome_crit02"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))

    proj = tmp_path / "xss_proj"
    (proj / "docs").mkdir(parents=True)
    (proj / "docs" / "board_wiring.html").write_text("<html><body><script>1</script></body></html>", encoding="utf-8")
    register_project(proj, project_id="xss_proj", name="XSS Proj")

    from inventory_core.store import init_inventory_repo

    inv_repo = tmp_path / "inv_sec"
    init_inventory_repo(inv_repo, name="Sec Inv", init_git=False)
    (inv_repo / ".git").mkdir(exist_ok=True)
    (inv_repo / ".git" / "config").write_text("[remote]\nurl = https://secret@token/repo.git\n", encoding="utf-8")
    (inv_repo / ".env").write_text("SECRET=123\n", encoding="utf-8")
    (inv_repo / "photos" / "web" / "evil.svg").write_text("<svg onload='alert(1)'/>", encoding="utf-8")
    (inv_repo / "photos" / "web" / "evil.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    Image.new("RGB", (64, 48), (50, 100, 150)).save(inv_repo / "photos" / "web" / "bin_ok.jpg", format="JPEG")
    save_home_config(vhome / "workspace", inventory_dir=inv_repo)

    with start_workbench_server(port=18880, auto_port=True, background=True, write_lock=False) as srv:
        port = srv.port
        _, _, ov = _http_json(port, "GET", "/api/project/xss_proj/overview")
        w_cid = ov["discovered"]["wiring_htmls"][0]["id"]

        c_html, h_html, _ = _http_req(port, "GET", f"/api/project/xss_proj/raw_html/{w_cid}")
        assert c_html == 200
        assert h_html.get("content-security-policy") == "sandbox allow-scripts allow-downloads"
        assert h_html.get("x-content-type-options") == "nosniff"
        assert h_html.get("referrer-policy") == "no-referrer"

        # Blocked inventory paths: dot-prefixed (.git/config, .env) & non-raster extensions (.svg, .html, .yaml)
        for blocked in (
            "/api/inventory/file/.git/config",
            "/api/inventory/file/.env",
            "/api/inventory/file/photos/web/evil.svg",
            "/api/inventory/file/photos/web/evil.html",
            "/api/inventory/file/items.yaml",
        ):
            c_blk, _, raw_blk = _http_req(port, "GET", blocked)
            assert c_blk == 403, f"Expected 403 for {blocked}, got {c_blk}"
            assert b"secret@token" not in raw_blk
            assert b"alert(1)" not in raw_blk

        # Allowed raster image serves 200 with nosniff + default-src 'none'
        c_img, h_img, img_bytes = _http_req(port, "GET", "/api/inventory/file/photos/web/bin_ok.jpg")
        assert c_img == 200
        assert len(img_bytes) > 100
        assert h_img.get("x-content-type-options") == "nosniff"
        assert h_img.get("content-security-policy") == "default-src 'none'"
        assert h_img.get("referrer-policy") == "no-referrer"


def test_crit04_and_maj07_remote_auth_hardening_and_loopback_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CRIT-04 & MAJ-07: Whitespace token & 0.0.0.0 bind enforce auth; HTML 401 prompt; remote never reuses loopback."""
    vhome = tmp_path / "vhome_crit04"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))
    monkeypatch.delenv("VERIMENT_WORKBENCH_TOKEN", raising=False)

    # 1. --remote with whitespace-only token STILL auto-generates strong token & enforces 401
    with start_workbench_server(
        port=18890,
        remote=True,
        host="127.0.0.1",
        token="   ",
        auto_port=True,
        background=True,
        write_lock=False,
    ) as srv_ws:
        assert srv_ws.token_required is True
        assert srv_ws.token is not None and len(srv_ws.token) >= 32
        c401_api, _, _ = _http_req(srv_ws.port, "GET", "/api/projects")
        assert c401_api == 401
        # Browser HTML request to `/` without token gets minimal dark 401 token prompt page
        c401_html, h401_html, body_html = _http_req(
            srv_ws.port,
            "GET",
            "/?project=demo",
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        assert c401_html == 401
        assert "text/html" in h401_html.get("content-type", "")
        assert b"<form" in body_html and b'name="token"' in body_html
        assert h401_html.get("referrer-policy") == "no-referrer"

    # 2. --host 0.0.0.0 WITHOUT --remote STILL auto-generates & enforces token
    with start_workbench_server(
        port=18900,
        remote=False,
        host="0.0.0.0",
        token=None,
        auto_port=True,
        background=True,
        write_lock=False,
    ) as srv_any:
        assert srv_any.token_required is True
        assert srv_any.token is not None and len(srv_any.token) >= 32
        c401, _, _ = _http_req(srv_any.port, "GET", "/api/projects")
        assert c401 == 401
        c200, _, _ = _http_req(
            srv_any.port,
            "GET",
            "/api/projects",
            headers={"Authorization": f"Bearer {srv_any.token}"},
        )
        assert c200 == 200

    # 3. MAJ-07: Running loopback server must NOT be reused when ensure_workbench_running(remote=True) is called!
    with start_workbench_server(
        port=18910,
        remote=False,
        host="127.0.0.1",
        auto_port=True,
        background=True,
        write_lock=True,
    ) as local_srv:
        rem_info = ensure_workbench_running(port=local_srv.port, remote=True, in_thread=True)
        rem_handle = rem_info.pop("handle", None)
        try:
            assert rem_info["reused"] is False
            assert rem_info["port"] != local_srv.port
            assert rem_info["bind_host"] == "0.0.0.0"
            assert rem_info["token_required"] is True
            assert "?token=" in rem_info["url"]

            # Calling ensure_workbench_running(remote=True) again DOES reuse the now-running remote server!
            rem_reused = ensure_workbench_running(port=local_srv.port, remote=True, in_thread=True)
            assert rem_reused["reused"] is True
            assert rem_reused["port"] == rem_info["port"]
        finally:
            if rem_handle is not None:
                rem_handle.stop()


def test_maj03_profile_schema_mapping_preserves_rich_equipment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MAJ-03: POST /api/profile maps equipment/notes/owned_tools/proficiencies to canonical schema without dropping rich dicts."""
    vhome = tmp_path / "vhome_maj03"
    monkeypatch.setenv("VERIMENT_HOME", str(vhome))

    # Seed existing profile with a rich equipment dict and a second machine to be removed
    prof0 = load_profile()
    prof0["manufacturing"]["in_house_equipment"] = [
        {
            "id": "bambu_h2d",
            "kind": "fdm_printer",
            "name": "Bambu Lab H2D",
            "envelope_mm": "350x320x325",
            "materials": ["ASA", "PETG"],
        },
        {
            "id": "old_mill",
            "kind": "cnc_mill",
            "name": "Old Mill",
            "envelope_mm": "200x200x100",
        },
    ]
    save_profile(prof0, ensure_workspace=True)

    with start_workbench_server(port=18920, auto_port=True, background=True, write_lock=False) as srv:
        code, _, res = _http_json(
            srv.port,
            "POST",
            "/api/profile",
            body={
                "profile": {
                    "equipment": "Bambu Lab H2D, Carvera Air",
                    "notes": "Single 2.5 mm hex bit preferred",
                    "owned_tools": ["electric_screwdriver", "hex_l_key_short"],
                    "proficiencies": {"cad": "expert", "pcb": "comfortable"},
                }
            },
        )
        assert code == 200

        saved = load_profile()
        in_house = saved["manufacturing"]["in_house_equipment"]
        assert len(in_house) == 2
        by_name = {m["name"]: m for m in in_house}
        assert "Bambu Lab H2D" in by_name
        assert by_name["Bambu Lab H2D"]["envelope_mm"] == "350x320x325"
        assert by_name["Bambu Lab H2D"]["materials"] == ["ASA", "PETG"]
        assert "Carvera Air" in by_name
        assert "Old Mill" not in by_name

        assert saved["collaboration"]["notes"] == "Single 2.5 mm hex bit preferred"
        assert saved["workshop"]["owned_tools"] == ["electric_screwdriver", "hex_l_key_short"]
        assert saved["owned_tools"] == ["electric_screwdriver", "hex_l_key_short"]
        assert saved["skills"]["domains"] == {"cad": "expert", "pcb": "comfortable"}
        assert saved["proficiencies"] == {"cad": "expert", "pcb": "comfortable"}

        brief = render_agent_brief(saved, include_inventory=False, include_setup_guide=False)
        assert "Bambu Lab H2D" in brief
        assert "Carvera Air" in brief
        assert "Single 2.5 mm hex bit preferred" in brief


def test_maj08_q16_nan_u16_overflow_atomic_json_and_cache_keys(tmp_path: Path) -> None:
    """MAJ-08: Sanitize non-finite Q16 vertices, reject u16 overflow & JSON NaN, and hash faces/flags in caches."""
    # 1. Q16 NaN / Inf sanitization -> strictly finite pos_min/pos_span
    bad_verts = np.array(
        [[0.0, 0.0, 0.0], [10.0, np.nan, 5.0], [np.inf, -np.inf, 2.0]],
        dtype=np.float32,
    )
    q_b64, p_min, p_span = _pack_q16_soa_gz_b64(bad_verts)
    assert isinstance(q_b64, str) and len(q_b64) > 0
    assert all(np.isfinite(x) for x in p_min)
    assert all(np.isfinite(x) for x in p_span)

    # 2. _atomic_write_json rejects NaN/Inf via allow_nan=False
    with pytest.raises(ValueError):
        _atomic_write_json(tmp_path / "bad_nan.json", {"x": float("nan")})
    assert not (tmp_path / "bad_nan.json").exists()

    with pytest.raises(ValueError):
        _atomic_write_json(tmp_path / "bad_inf.json", {"x": float("inf")})
    assert not (tmp_path / "bad_inf.json").exists()

    # 3. _pack_u16_shuf_gz_b64 raises ValueError on >65535 or negative index
    with pytest.raises(ValueError):
        _pack_u16_shuf_gz_b64(np.array([0, 1, 65536], dtype=np.uint32))
    with pytest.raises(ValueError):
        _pack_u16_shuf_gz_b64(np.array([-1, 0, 2], dtype=np.int32))

    # 4. body_pack_cache invalidates when faces, show_edges, fast_indexed, or crease_angle_deg change
    verts = np.array([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]], dtype=np.float32)
    m_a = trimesh.Trimesh(vertices=verts, faces=np.array([[0, 1, 2], [0, 2, 3]]), process=False)
    m_b = trimesh.Trimesh(vertices=verts, faces=np.array([[0, 1, 3], [1, 2, 3]]), process=False)  # same verts, different faces!

    pack_cache: Dict[str, Any] = {}
    sc1 = build_cad_scene({"Quad": m_a}, show_edges=True, fast_indexed=False, body_pack_cache=pack_cache)
    k1 = pack_cache["Quad"][0]
    sc2 = build_cad_scene({"Quad": m_b}, show_edges=True, fast_indexed=False, body_pack_cache=pack_cache)
    k2 = pack_cache["Quad"][0]
    assert k2 != k1
    assert sc1["bodies"][0]["positions_b64"] != sc2["bodies"][0]["positions_b64"]

    sc3 = build_cad_scene({"Quad": m_b}, show_edges=False, fast_indexed=False, body_pack_cache=pack_cache)
    assert pack_cache["Quad"][0] != k2
    assert sc3["bodies"][0]["show_edges"] is False

    sc4 = build_cad_scene({"Quad": m_b}, show_edges=False, fast_indexed=True, body_pack_cache=pack_cache)
    assert "indices_b64" in sc4["bodies"][0]

    # 5. cache_viewer_lod_meshes invalidates when faces change on identical vertices
    lod_cache = tmp_path / "lod_cache.npz"
    _, st_a = cache_viewer_lod_meshes({"Quad": m_a}, lod_cache)
    assert st_a["rebuilt_bodies"] == 1
    _, st_hit = cache_viewer_lod_meshes({"Quad": m_a}, lod_cache)
    assert st_hit["cached_bodies"] == 1 and st_hit["rebuilt_bodies"] == 0
    _, st_b = cache_viewer_lod_meshes({"Quad": m_b}, lod_cache)
    assert st_b["rebuilt_bodies"] == 1 and st_b["cached_bodies"] == 0
