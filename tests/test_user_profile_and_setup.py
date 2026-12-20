"""Tests for Veriment Personal Workspace, Progressive Profile, Feature Tour Studio & Pure-Python QR."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.request

import cv2
import numpy as np
import yaml

from env_core.backends import probe_backends
from env_core.local_server import bind_local_server
from env_core.project_git import bootstrap_new_project
from env_core.qr_svg import encode_qr_matrix, render_qr_svg
from env_core.schema import DesignIR
from env_core.setup_studio import create_setup_handler
from env_core.user_profile import (
    build_tool_support_actions,
    init_personal_workspace,
    install_personal_stack,
    load_profile,
    render_agent_brief,
    set_profile_field,
)
from inventory_core.schema import DesignPolicy, InventoryItem, LocationNode
from inventory_core.store import InventoryStore, init_inventory_repo
from solvers.software_stack_audit import load_compatibility_db


def test_personal_workspace_isolation_provenance_and_stacks(tmp_path: Path, monkeypatch) -> None:
    vh = tmp_path / ".veriment"
    monkeypatch.setenv("VERIMENT_HOME", str(vh))

    ws_dir = tmp_path / "my_personal_ws"
    res = init_personal_workspace(ws_dir, init_git=True, link_as_active=True)
    assert Path(res["profile_path"]).exists()
    assert (ws_dir / "software_stacks").is_dir()

    # User explicitly sets units -> agent_inferred MUST NOT clobber it unless force=True
    r1 = set_profile_field("conventions.units", "imperial", source="user_set")
    assert r1["updated"] is True
    r2 = set_profile_field("conventions.units", "metric", source="agent_inferred")
    assert r2["updated"] is False
    assert r2["reason"] == "locked_by_user_set"
    assert load_profile()["conventions"]["units"] == "imperial"

    # Unset field CAN be filled lazily by agent_inferred
    r3 = set_profile_field("vendors.preferred", ["mcmaster", "digikey"], source="agent_inferred")
    assert r3["updated"] is True
    assert load_profile()["vendors"]["preferred"] == ["mcmaster", "digikey"]

    # Default backends include Bambu Studio and hide ArduPilot SITL until personal stack added
    b_default = probe_backends()
    assert "bambu_studio" in b_default
    assert "ardupilot_sitl" not in b_default

    # Installing personal stack writes into personal workspace & loads cleanly in compatibility DB
    st_res = install_personal_stack("ardupilot")
    assert Path(st_res["installed_path"]).exists()
    b_with_ap = probe_backends()
    assert "ardupilot_sitl" in b_with_ap

    # Drop a custom personal controller YAML in personal software_stacks/ -> merges automatically
    custom_stack = ws_dir / "software_stacks" / "custom_bench.yaml"
    custom_stack.write_text(
        yaml.safe_dump({"controllers": {"custom_lab_board": {"name": "Custom Lab Controller"}}}),
        encoding="utf-8",
    )
    merged_db = load_compatibility_db()
    assert "custom_lab_board" in merged_db["controllers"]


def test_tool_support_actions_agent_brief_and_project_seeding(tmp_path: Path, monkeypatch) -> None:
    vh = tmp_path / ".veriment"
    monkeypatch.setenv("VERIMENT_HOME", str(vh))
    init_personal_workspace(tmp_path / "ws", init_git=False)
    set_profile_field("software.cad_primary", "solidcraft", source="user_set")
    set_profile_field("conventions.units", "metric", source="user_set")
    set_profile_field("identity.backgrounds", ["scientist", "maker"], source="user_set")

    # Link a standalone inventory repo with a Level 1 fastener
    inv_dir = tmp_path / "shop_inv"
    init_inventory_repo(inv_dir, init_git=False)
    store = InventoryStore(inv_dir)
    store.locations["drawer_1"] = LocationNode(id="drawer_1", name="Drawer 1", kind="drawer")
    store.items["m3_10"] = InventoryItem(
        id="m3_10",
        name="M3x10 SHCS Black Oxide",
        category="fastener",
        location_id="drawer_1",
        design_policy=DesignPolicy.DESIGN_DEFAULT.value,
        system_of_units="metric",
    )
    store.save()
    set_profile_field("inventory", {"enabled": True, "path": str(inv_dir), "adapter": "native_git"}, source="user_set")

    brief = render_agent_brief(load_profile(), include_inventory=True)
    assert "M3x10 SHCS Black Oxide" in brief
    assert "Prototype-Only" in brief

    actions = build_tool_support_actions("onshape")
    assert "github.com/GoldenSpamfish/VeriMent/issues/new" in actions["github_issue_url"]
    assert "cad_adapters/CONTRIBUTING.md" in actions["agent_pr_prompt"]

    # env-init seeds gentle comment hints without breaking DesignIR
    proj_dir = tmp_path / "demo_proj"
    boot = bootstrap_new_project(proj_dir, name="Demo Rig", init_git=False)
    txt = Path(boot["manifest_path"]).read_text(encoding="utf-8")
    assert "Preferred units: metric" in txt
    design = DesignIR.load(boot["manifest_path"])
    assert design.project_id == "demo_rig"


def test_pure_python_qr_code_decodes_cleanly() -> None:
    detector = cv2.QRCodeDetector()
    for url in (
        "http://127.0.0.1:8780/mobile",
        "http://192.168.1.42:8780/mobile",
        "http://192.168.50.108:8780/mobile?followup=elev_stepper_01",
    ):
        svg = render_qr_svg(url)
        assert "<svg" in svg and "<rect" in svg
        mat = np.where(np.array(encode_qr_matrix(url)), 0, 255).astype(np.uint8)
        img = np.pad(np.repeat(np.repeat(mat, 8, axis=0), 8, axis=1), 32, constant_values=255)
        decoded, _, _ = detector.detectAndDecode(img)
        assert decoded == url


def test_setup_studio_http_api(tmp_path: Path, monkeypatch) -> None:
    vh = tmp_path / ".veriment"
    monkeypatch.setenv("VERIMENT_HOME", str(vh))
    init_personal_workspace(tmp_path / "ws", init_git=False)

    httpd, port, _ = bind_local_server("127.0.0.1", 0, create_setup_handler(), auto_port=False)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        for ep in (
            "/",
            "/theme.css",
            "/docs_assets/example_quadrinator_hero.png",
            "/docs_assets/showcase_quadrinator_hero.png",
            "/docs_assets/showcase_quadrinator_internal.png",
            "/docs_assets/showcase_autoscope_hero.png",
            "/docs_assets/showcase_autoscope_stage.png",
            "/docs_assets/showcase_squid_hero.png",
            "/docs_assets/showcase_squid_cfd.png",
            "/api/state",
        ):
            with urllib.request.urlopen(base + ep) as resp:
                assert resp.status == 200
                body = resp.read()
                assert len(body) > 100
                if ep.endswith(".png"):
                    assert body[:8] == b"\x89PNG\r\n\x1a\n"

        req = urllib.request.Request(
            base + "/api/add_stack",
            data=json.dumps({"stack_id": "klipper"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            assert "klipper" in payload["state"]["installed_personal_stacks"]

        st = json.loads(urllib.request.urlopen(base + "/api/state").read().decode("utf-8"))
        assert "version" in st
        ex_by_id = {e["id"]: e for e in st["tour_examples"]}
        for eid in ("quadrinator", "autoscope", "squid"):
            ex = ex_by_id[eid]
            assert ex.get("hero_image", "").startswith("/docs_assets/showcase_")
            assert ex.get("alt_image", "").startswith("/docs_assets/showcase_")
            assert ex.get("kicker")
            assert len(ex.get("specs") or []) >= 2

        prof = st["profile"]
        prof["identity"]["display_name"] = "Test Engineer"
        prof["conventions"]["fastener_preferences"] = {
            "preferred_standards": ["M3 normal-profile SHCS (DIN 912, 2.5 mm hex)", "M4 low-profile SHCS (2.5 mm hex)"],
            "single_driver_bit_mm": 2.5,
            "preferred_finishes": ["stainless_304"],
            "avoid_finishes": ["black_oxide"],
            "notes": "Single 2.5 mm bit across M3/M4",
        }
        save_req = urllib.request.Request(
            base + "/api/save",
            data=json.dumps({"profile": prof}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(save_req) as resp:
            saved = json.loads(resp.read().decode("utf-8"))
            assert saved["state"]["profile"]["identity"]["display_name"] == "Test Engineer"
            assert saved["state"]["profile"]["onboarding_completed"] is True
            saved_fp = saved["state"]["profile"]["conventions"]["fastener_preferences"]
            assert saved_fp["single_driver_bit_mm"] == 2.5
            assert "black_oxide" in saved_fp["avoid_finishes"]
    finally:
        httpd.shutdown()
        httpd.server_close()
