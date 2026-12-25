"""A fresh copy of a project opens with its model, checks and guide, with no hand-made review file."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import zipfile

import pytest

from env_core import cad_model
from env_core.live_viewer import register_project
from env_core.workbench_server import _parse_grade_cards, project_verdict, start_workbench_server

GUIDE_JS = Path(cad_model.__file__).parent / "assets" / "guide_markdown.js"


def _project(root: Path, sc: str = "cad/asm.sc") -> Path:
    (root / "cad").mkdir(parents=True)
    (root / "system.yaml").write_text(f"project:\n  name: demo\nmechanical:\n  full_assembly_sc: {sc}\n", encoding="utf-8")
    with zipfile.ZipFile(root / "cad" / "asm.sc", "w") as z:
        z.writestr("document.json", json.dumps({"appearances": {"bodies": {"A": {"color": [255, 0, 51, 255]}}}}))
    return root


def _get(port: int, path: str, method: str = "GET") -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body="{}" if method == "POST" else None, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def _cube(size: float = 10.0):
    import trimesh

    return trimesh.creation.box((size, size, size))


# --- CAD model -------------------------------------------------------------


def test_only_models_named_in_system_yaml_and_inside_the_project(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    (root / "cad" / "old_version.sc").write_bytes(b"x")
    assert [m["rel_path"] for m in cad_model.find_models(root)] == ["cad/asm.sc"]
    (tmp_path / "outside.sc").write_bytes(b"x")
    assert cad_model.find_models(_project(tmp_path / "q", "../outside.sc")) == []
    assert cad_model.find_models(tmp_path / "nothing_here") == []


def test_model_goes_stale_when_the_cad_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    model = cad_model.find_models(_project(tmp_path / "p"))[0]
    live = tmp_path / "live"
    monkeypatch.setattr(cad_model, "_export", lambda sc, cache: ({"A": _cube()}, ["B"]))
    assert cad_model.model_status(live, model)["state"] == "none"
    before = model["path"].read_bytes()
    assert cad_model.build_model(live, model)["state"] == "ready"
    st = cad_model.model_status(live, model)
    assert (st["state"], st["bodies"], st["missing_parts"]) == ("ready", 1, ["B"])
    # A part that could not be drawn must be named on screen
    assert "B" in json.loads(cad_model.scene_path(live, model["id"]).read_text(encoding="utf-8"))["caption"]
    assert model["path"].read_bytes() == before
    os.utime(model["path"], (1, 1))
    assert cad_model.model_status(live, model)["state"] == "stale"


def test_failed_drawing_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    model = cad_model.find_models(_project(tmp_path / "p"))[0]
    monkeypatch.setattr(cad_model, "_export", lambda sc, cache: ({}, ["A"]))
    cad_model.build_model(tmp_path / "live", model)
    st = cad_model.model_status(tmp_path / "live", model)
    assert st["state"] == "error" and "could not mesh" in st["error"]


def test_one_bad_part_does_not_lose_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from env_core import stl_cache

    names = [f"P{i}" for i in range(9)] + ["BAD_COARSE", "BAD"]

    def load(sc, group, cache, chord=None, quality=None):
        if "BAD" in group or ("BAD_COARSE" in group and chord != cad_model.RETRY_CHORD_MM):
            raise RuntimeError("mesh failed")
        return {n: n for n in group}

    monkeypatch.setattr(stl_cache, "discover_sc_bodies", lambda sc: names)
    monkeypatch.setattr(stl_cache, "load_cached_sc_meshes", load)
    meshes, missing = cad_model._export(tmp_path / "a.sc", tmp_path)
    assert list(meshes) == names[:-1] and missing == ["BAD"]


# --- Checks ----------------------------------------------------------------


def test_subsystem_results_use_the_newest_by_recorded_time_not_file_date(tmp_path: Path) -> None:
    d = tmp_path / "reports" / "env_dossier"
    d.mkdir(parents=True)
    card = lambda status, day: [{"check_id": "x", "status": status, "timestamp_utc": f"2026-12-{day}T00:00:00+00:00"}]  # noqa: E731
    (d / "subsystem_a_cards.json").write_text(json.dumps(card("FAIL", 20)), encoding="utf-8")
    (d / "subsystem_b_cards.json").write_text(json.dumps(card("PASS", 10)), encoding="utf-8")
    os.utime(d / "subsystem_a_cards.json", (1, 1))
    g = _parse_grade_cards(tmp_path)
    assert g["partial"] and g["counts"] == {"FAIL": 1}
    assert project_verdict(g, {}) == "NO_GO"


def test_passing_subsystems_alone_are_never_a_full_go(tmp_path: Path) -> None:
    d = tmp_path / "reports" / "env_dossier"
    d.mkdir(parents=True)
    (d / "subsystem_a_cards.json").write_text('[{"check_id":"x","status":"PASS"}]', encoding="utf-8")
    (d / "coverage_report.json").write_text('{"verdict":"GO","coverage_pct":100}', encoding="utf-8")
    assert project_verdict(_parse_grade_cards(tmp_path), {}) == "CONDITIONAL_GO"


# --- Server ----------------------------------------------------------------


def test_model_and_guide_pictures_over_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cad_model, "_export", lambda sc, cache: ({"A": _cube()}, []))
    root = _project(tmp_path / "p")
    (root / "docs" / "img").mkdir(parents=True)
    (root / "docs" / "img" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (root / "docs" / "page.svg").write_text("<svg/>", encoding="utf-8")
    (root / "secret.png").write_bytes(b"secret")
    pid = register_project(root, name="demo")["id"]
    with start_workbench_server(port=19400, auto_port=True, background=True, write_lock=False) as srv:
        base = f"/api/project/{pid}"
        ov = json.loads(_get(srv.port, base + "/overview")[1])
        mid = ov["models"][0]["id"]
        assert ov["models"][0]["state"] == "none"
        assert _get(srv.port, f"{base}/model/{mid}/scene")[0] == 404
        assert _get(srv.port, f"{base}/model/other/build", "POST")[0] == 404
        assert _get(srv.port, f"{base}/model/{mid}/build", "POST")[0] == 202
        for _ in range(100):
            st = json.loads(_get(srv.port, f"{base}/model/{mid}")[1])
            if st["state"] != "building":
                break
            time.sleep(0.05)
        assert st["state"] == "ready", st
        code, raw = _get(srv.port, f"{base}/model/{mid}/scene")
        assert code == 200 and json.loads(raw)["source_file"] == "cad/asm.sc"

        assert _get(srv.port, base + "/doc_image/img/a.png")[0] == 200
        assert _get(srv.port, base + "/doc_image/img/missing.png")[0] == 404
        assert _get(srv.port, base + "/doc_image/page.svg")[0] == 403
        for bad in ("../secret.png", "%2e%2e/secret.png", "..%2fsecret.png", "img/..%5c..%5c..%5csecret.png"):
            code, raw = _get(srv.port, f"{base}/doc_image/{bad}")
            assert code >= 400 and b"secret" != raw, bad
        assert _get(srv.port, "/assets/guide_markdown.js")[0] == 200


# --- Written guide ---------------------------------------------------------


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_guide_renders_and_cannot_run_code() -> None:
    md = "\n".join([
        "# Build <script>alert(1)</script>", "", "1. First **M3**", "   - nested", "2. Second", "",
        "| Part | Qty |", "|---|---|", "| `a|b` screw | 4 |", "", "![x\" onerror=\"alert(1)](img/a.png)",
        "[bad](javascript:alert(1)) [ok](https://example.com)", "", "> quote", "", "```", "<b>raw</b>", "```",
    ])
    js = "global.window={};require(process.argv[1]);process.stdout.write(window.__VERIMENT_GUIDE__.render(process.argv[2],s=>'/i/'+s))"
    html = subprocess.run(["node", "-e", js, str(GUIDE_JS), md], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    assert "<script" not in html and 'onerror="' not in html and "javascript:" not in html
    for want in ("<h1>", "<b>M3</b>", '<ol start="1"><li>', "<li>nested", '<img src="/i/img/a.png"', "<blockquote>",
                 '<a href="https://example.com"', "&lt;b&gt;raw&lt;/b&gt;", "<th>Qty</th>"):
        assert want in html, want
    assert html.count("<ol") == html.count("</ol>") and html.count("<li>") == html.count("</li>")
