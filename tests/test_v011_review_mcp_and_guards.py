"""Regression tests for VeriMent v0.11.0 Review MCP App and Rev-7 engineering guardrails.

Covers:
  1. SAE AS568 O-ring table lookup & gland validator (`env_core.cots_standards`).
  2. Integrity audit AS568 gland check, builder-script mtime staleness, and BOM provenance (`solvers.integrity_audit`).
  3. Tightened FDM flat-ceiling & steep-overhang gates (`solvers.thin_wall_audit`, `cad_adapters.solidcraft.engine.dfm_lint`).
  4. Harness CAD route minimum length, regulator OCP margin, and sequential-homing stall check (`solvers.harness_power`).
  5. VeriMent Review MCP App server (`env_core.review_mcp_server`, `env_core.review_widget`) protocol,
     zero-CDN CSP compliance, < 30 KB structuredContent cap, draft/submission persistence,
     standalone HTML fallback, row-gradient auto-crop, and real stdio subprocess JSON-RPC round-trip.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import numpy as np
from PIL import Image, ImageDraw
import pytest
import trimesh

from env_core.cots_standards import find_nearest_as568, lookup_as568, parse_as568_dash, validate_as568_gland
from env_core.review_mcp_server import ReviewMCPServer, UI_MIME_TYPE, UI_RESOURCE_URI
from env_core.review_widget import build_review_app_html, compute_row_gradient_crop, prepare_review_payload
from env_core.schema import DesignIR, Status
from solvers.harness_power import run_harness_power
from solvers.integrity_audit import run_artifact_provenance_audit
from solvers.thin_wall_audit import analyze_mesh


def test_cots_standards_as568_lookup_and_gland_validation() -> None:
    """Verify exact AS568 dimensions across series and catch oversized ring dashes cleanly."""
    assert parse_as568_dash("Ref_ORing_AS568_156_Cap") == "156"
    assert parse_as568_dash("AS-568-031") == "031"

    r156 = lookup_as568("156")
    r157 = lookup_as568(157)
    r165 = lookup_as568("165")
    r031 = lookup_as568("031")
    assert r156 is not None and r156["id_mm"] == pytest.approx(107.62, abs=0.05) and r156["cs_mm"] == pytest.approx(2.62, abs=0.02)
    assert r157 is not None and r157["id_mm"] == pytest.approx(113.97, abs=0.05)
    assert r165 is not None and r165["id_mm"] == pytest.approx(164.77, abs=0.05)
    assert r031 is not None and r031["id_mm"] == pytest.approx(44.17, abs=0.05)

    nearest = find_nearest_as568(113.0, cs_mm=2.62)
    assert nearest is not None and nearest["dash"] == "156"

    # Using AS568-157 inside a 106.8..113.4 mm face gland leaves excess circumference -> FAIL citing AS568-156.
    bad = validate_as568_gland("157", 106.8, 113.4, 2.0)
    assert bad["status"] == "FAIL"
    assert any("156" in msg for msg in bad["issues"])

    # Exact AS568-156 inside the same 106.8..113.4 mm gland -> PASS.
    good = validate_as568_gland("156", 106.8, 113.4, 2.0)
    assert good["status"] == "PASS"


def test_integrity_audit_gland_builder_staleness_and_bom_provenance(tmp_path: Path) -> None:
    """Verify integrity_audit flags bad declared O-ring glands, stale builder scripts, and unverified BOM specs."""
    cad_dir = tmp_path / "cad"
    scr_dir = tmp_path / "scripts"
    cad_dir.mkdir()
    scr_dir.mkdir()

    sc_part = cad_dir / "part_01.sc"
    sc_part.write_text("box 10 10 10", encoding="utf-8")
    builder = scr_dir / "build_part_01.py"
    builder.write_text("print('rebuilding part_01')", encoding="utf-8")

    now = time.time()
    os.utime(sc_part, (now - 600, now - 600))
    os.utime(builder, (now, now))  # builder script newer than generated CAD

    design = DesignIR(
        project_id="audit_guards",
        name="Audit Guards Test",
        domain="general",
        version="1.0",
        project_root=tmp_path,
        manifest_path=tmp_path / "system.yaml",
        mechanical={
            "assembly_sc": "cad/part_01.sc",
            "builder_map": {"cad/part_01.sc": "scripts/build_part_01.py"},
            "o_ring_glands": [
                {
                    "name": "Top_Flange_Seal",
                    "dash": "157",
                    "groove_id_mm": 106.8,
                    "groove_od_mm": 113.4,
                    "groove_depth_mm": 2.0,
                }
            ],
        },
        bom_specs=[
            {
                "part": "Smart_Actuator_X",
                "qty": 2,
                "estimated": True,
                "notes": "Placeholder approx dimensions without datasheet check",
            }
        ],
    )

    cards = run_artifact_provenance_audit(design, tmp_path / "out_bad")
    assert cards[0].status == Status.FAIL
    ents = {c.entity for c in cards[0].culprits}
    assert any("CAD_ORing_Gland_Mismatch:Top_Flange_Seal" in e for e in ents)
    assert any("StaleCADFromBuilder" in e for e in ents)
    assert any("COTS_Unverified_Specs" in e for e in ents)

    # Fix all three: rebuild CAD newer than script, switch gland to AS568-156, add verified datasheet URL.
    os.utime(sc_part, (now + 60, now + 60))
    design.mechanical["o_ring_glands"][0]["dash"] = "156"
    design.bom_specs = [
        {
            "part": "Smart_Actuator_X",
            "qty": 2,
            "datasheet_url": "https://example.invalid/actuator-x-datasheet.pdf",
            "sku": "ACT-X-100",
        }
    ]
    cards_ok = run_artifact_provenance_audit(design, tmp_path / "out_ok")
    ents_ok = {c.entity for c in cards_ok[0].culprits}
    assert not any("CAD_ORing_Gland_Mismatch" in e for e in ents_ok)
    assert not any("StaleCADFromBuilder" in e for e in ents_ok)
    assert not any("COTS_Unverified_Specs" in e for e in ents_ok)


def test_thin_wall_audit_tightened_ceilings_and_steep_overhangs() -> None:
    """Verify tightened FDM limits: >= 900 mm2 ceiling fails, >= 250 mm2 warns, >= 1500 mm2 steep overhang warns."""
    # Inverted L / cantilevered T-shelf so only the small post touches Z=0 and roof sits at Z=30 mm.
    post = trimesh.creation.box(extents=[8.0, 8.0, 30.0])
    post.apply_translation([-20.0, 0.0, 15.0])

    # 1. Large unsupported ceiling: 40 x 30 mm overhang -> 1200 mm2 - (8x8=64) = 1136 mm2 (> 900 mm2 FAIL).
    roof_fail = trimesh.creation.box(extents=[44.0, 30.0, 6.0])
    roof_fail.apply_translation([-2.0, 0.0, 33.0])
    mesh_fail = trimesh.util.concatenate([post, roof_fail])
    res_fail = analyze_mesh(mesh_fail, "01_Cantilever_Fail")
    assert res_fail["status"] == Status.FAIL
    assert res_fail["flat_ceiling_area_mm2"] >= 900.0

    # 2. Medium unsupported ceiling: 20 x 20 mm roof (=400 mm2 - 64 = ~336 mm2, between 250 and 900 mm2 WARN).
    roof_warn = trimesh.creation.box(extents=[22.0, 20.0, 6.0])
    roof_warn.apply_translation([-13.0, 0.0, 33.0])
    mesh_warn = trimesh.util.concatenate([post, roof_warn])
    res_warn = analyze_mesh(mesh_warn, "02_Cantilever_Warn")
    assert res_warn["status"] == Status.WARN
    assert 250.0 <= res_warn["flat_ceiling_area_mm2"] < 900.0

    # 3. Steep overhang without horizontal flat ceiling: box rotated 35 deg around Y
    #    (downward face has nz = -cos(35 deg) = -0.819 < -0.715, excluded from flat ceiling nz < -0.95).
    base = trimesh.creation.box(extents=[12.0, 50.0, 8.0])
    base.apply_translation([0.0, 0.0, 4.0])
    wing = trimesh.creation.box(extents=[44.0, 46.0, 8.0])
    wing.apply_transform(trimesh.transformations.rotation_matrix(-np.deg2rad(35.0), [0, 1, 0]))
    wing.apply_translation([22.0, 0.0, 28.0])
    mesh_overhang = trimesh.util.concatenate([base, wing])
    res_over = analyze_mesh(mesh_overhang, "03_Steep_Overhang")
    assert res_over["steep_overhang_area_mm2"] >= 1500.0
    assert res_over["status"] in (Status.WARN, Status.FAIL)


def test_dfm_lint_fdm_flat_ceiling_and_overhang_thresholds() -> None:
    """Verify SolidCraft DFM linter flags >= 800 mm2 flat ceilings (FAIL) and >= 500 mm2 overhangs (WARN)."""
    from cad_adapters.solidcraft.engine.dfm_lint import WindingTester, check_fdm_printability

    # Elevated bridge ceiling: 2 thin edge columns touching Z=0, horizontal 34 x 34 mm slab bridging at Z=24 mm.
    col_a = trimesh.creation.box(extents=[6.0, 34.0, 24.0])
    col_a.apply_translation([-17.0, 0.0, 12.0])
    slab = trimesh.creation.box(extents=[40.0, 34.0, 6.0])
    slab.apply_translation([0.0, 0.0, 27.0])
    mesh_ceil = trimesh.util.concatenate([col_a, slab])
    res_ceil = check_fdm_printability(
        mesh_ceil,
        WindingTester(mesh_ceil.vertices, mesh_ceil.faces),
        bed_normal_arg="0,0,-1",
    )
    codes_ceil = {d["code"]: d for d in res_ceil["defects"]}
    assert "UNSUPPORTED_FLAT_CEILING" in codes_ceil
    assert codes_ceil["UNSUPPORTED_FLAT_CEILING"]["severity"] == "FAIL"

    # Tilted 35-deg overhang slab (> 500 mm2 downward face with nz ~ -0.82) above a small Z=0 base foot.
    foot = trimesh.creation.box(extents=[12.0, 24.0, 8.0])
    foot.apply_translation([0.0, 0.0, 4.0])
    ramp = trimesh.creation.box(extents=[32.0, 22.0, 6.0])
    ramp.apply_transform(trimesh.transformations.rotation_matrix(-np.deg2rad(35.0), [0, 1, 0]))
    ramp.apply_translation([18.0, 0.0, 22.0])
    mesh_ov = trimesh.util.concatenate([foot, ramp])
    res_ov = check_fdm_printability(
        mesh_ov,
        WindingTester(mesh_ov.vertices, mesh_ov.faces),
        bed_normal_arg="0,0,-1",
    )
    codes_ov = {d["code"]: d for d in res_ov["defects"]}
    assert "UNSUPPORTED_OVERHANG" in codes_ov
    assert codes_ov["UNSUPPORTED_OVERHANG"]["severity"] == "WARN"


def test_harness_power_cad_length_ocp_and_sequential_homing(tmp_path: Path) -> None:
    """Verify harness_power catches short harness routes, peak > OCP, and unthrottled stall unless sequential homing."""
    d_bad = DesignIR(
        project_id="h_v11_bad",
        name="Harness V11 Bad",
        domain="general",
        version="1.0",
        project_root=tmp_path,
        manifest_path=tmp_path / "sys_bad.yaml",
        harness={
            "branches": [
                {
                    "name": "Servo_Bus",
                    "nominal_v": 5.0,
                    "min_load_v": 4.5,
                    "cruise_a": 1.2,
                    "peak_a": 5.5,
                    "awg": 18,
                    "length_one_way_m": 0.40,
                    "cad_min_length_m": 0.65,
                    "regulator_ocp_a": 5.0,
                }
            ]
        },
    )
    c_bad = run_harness_power(d_bad, tmp_path / "out_bad")
    assert c_bad[0].status == Status.FAIL
    ents_bad = {c.entity for c in c_bad[0].culprits}
    assert any("Harness_Shorter_Than_CAD_Route" in e for e in ents_bad)
    assert any("Peak_Exceeds_Regulator_OCP" in e for e in ents_bad)

    # Zero OCP margin (peak == OCP) -> WARN
    d_zero_margin = DesignIR(
        project_id="h_v11_margin",
        name="Harness V11 Zero Margin",
        domain="general",
        version="1.0",
        project_root=tmp_path,
        manifest_path=tmp_path / "sys_margin.yaml",
        harness={
            "branches": [
                {
                    "name": "Servo_Bus",
                    "nominal_v": 5.0,
                    "min_load_v": 4.5,
                    "cruise_a": 1.0,
                    "peak_a": 5.0,
                    "awg": 18,
                    "length_one_way_m": 0.70,
                    "cad_min_length_m": 0.65,
                    "regulator_ocp_a": 5.0,
                }
            ]
        },
    )
    c_zero = run_harness_power(d_zero_margin, tmp_path / "out_zero")
    assert c_zero[0].status == Status.WARN
    assert any("Zero_Regulator_OCP_Margin" in c.entity for c in c_zero[0].culprits)

    # Simultaneous stall (3 * 2.2 = 6.6 A > 5.0 A OCP) -> WARN unless sequential_homing_enforced=True
    branch_stall = {
        "name": "Servo_Bus",
        "nominal_v": 5.0,
        "min_load_v": 4.5,
        "cruise_a": 0.9,
        "peak_a": 2.4,
        "actuator_count": 3,
        "unit_stall_a": 2.2,
        "regulator_ocp_a": 5.0,
        "awg": 18,
        "length_one_way_m": 0.70,
        "cad_min_length_m": 0.65,
        "sequential_homing_enforced": False,
    }
    d_stall = DesignIR(
        project_id="h_v11_stall",
        name="Harness V11 Stall",
        domain="general",
        version="1.0",
        project_root=tmp_path,
        manifest_path=tmp_path / "sys_stall.yaml",
        harness={"branches": [dict(branch_stall)]},
    )
    c_stall = run_harness_power(d_stall, tmp_path / "out_stall")
    assert c_stall[0].status == Status.WARN
    assert any("Unthrottled_Stall_Exceeds_OCP" in c.entity for c in c_stall[0].culprits)

    branch_stall["sequential_homing_enforced"] = True
    d_seq = DesignIR(
        project_id="h_v11_seq",
        name="Harness V11 Seq",
        domain="general",
        version="1.0",
        project_root=tmp_path,
        manifest_path=tmp_path / "sys_seq.yaml",
        harness={"branches": [branch_stall]},
    )
    c_seq = run_harness_power(d_seq, tmp_path / "out_seq")
    assert c_seq[0].status == Status.PASS


def _make_centered_cad_png(path: Path) -> None:
    """Create a 640x480 image with a clean uniform backdrop and a small centered orange block."""
    im = Image.new("RGB", (640, 480), (240, 240, 240))
    draw = ImageDraw.Draw(im)
    draw.rectangle([260, 180, 380, 280], fill=(217, 90, 17))
    im.save(path)


def test_review_mcp_server_protocol_csp_and_stdio_roundtrip(tmp_path: Path) -> None:
    """Verify ReviewMCPServer protocol, CSP, size caps, persistence, and live stdio JSON-RPC roundtrip."""
    img_path = tmp_path / "hero.png"
    _make_centered_cad_png(img_path)

    crop_box = compute_row_gradient_crop(img_path)
    # Centered rectangle spans x=[260..380], y=[180..280]; crop must trim outer dead margin significantly.
    assert crop_box[0] > 50 and crop_box[2] < 590
    assert crop_box[1] > 50 and crop_box[3] < 430

    decisions_out = tmp_path / "reports" / "decisions.json"
    html_out = tmp_path / "artifacts" / "review_fallback.html"
    spec = {
        "review_id": "unit_rev_1",
        "title": "Generic CAD Gate-1 Review",
        "subtitle": "Unit Test Iteration",
        "decisions_out_path": str(decisions_out),
        "kpis": [
            {"label": "Critical", "value": "1 OPEN", "tone": "warn"},
            {"label": "DFM", "value": "PASS", "tone": "ok"},
        ],
        "slides": [
            {"label": "Hero", "caption": "Auto-cropped block", "image_path": "hero.png", "auto_crop": True}
        ],
        "sections": [
            {
                "id": "findings",
                "title": "Key Findings",
                "layout": "cards_2col",
                "items": [{"badge": "CRITICAL", "tone": "danger", "title": "Seal Match", "body": "Fix AS568 dash."}],
            }
        ],
        "decisions": [
            {
                "id": "seal_choice",
                "title": "Select Seal Groove Update",
                "mode": "radio",
                "options": [
                    {"id": "as568_156", "label": "Use AS568-156", "recommended": True},
                    {"id": "custom_bore", "label": "Resize Flange"},
                ],
                "allow_other": True,
            }
        ],
    }
    spec_path = tmp_path / "review_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    # Test prepared payload has inline WebP data URI
    prepared = prepare_review_payload(spec, base_dir=tmp_path)
    assert prepared["slides"][0]["src"].startswith("data:image/webp;base64,")

    # Test standalone HTML CSP & size
    standalone_html = build_review_app_html(standalone_payload=prepared)
    assert len(standalone_html.encode("utf-8")) < 1_048_576
    assert "__EXT_APPS__" in standalone_html
    assert "window.__STANDALONE_PAYLOAD__" in standalone_html
    # Zero external CDN script or stylesheet tags
    assert not re.search(r"<script[^>]+src\s*=", standalone_html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href\s*=\s*[\"']https?://", standalone_html, re.IGNORECASE)

    # In-process ReviewMCPServer checks
    srv = ReviewMCPServer(data_dir=tmp_path / "mcp_data")
    init_res = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    assert init_res is not None and init_res["result"]["serverInfo"]["name"] == "veriment-review"

    tools_res = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools_by_name = {t["name"]: t for t in tools_res["result"]["tools"]}
    assert tools_by_name["open_review_summary"]["_meta"]["ui"]["visibility"] == ["model", "app"]
    assert "com.google.antigravity/ui" not in tools_by_name["open_review_summary"]["_meta"]
    assert tools_by_name["open_review_pane"]["_meta"]["ui"]["visibility"] == ["model", "app"]
    assert tools_by_name["open_review_pane"]["_meta"]["com.google.antigravity/ui"]["entrypoints"][0]["hideFloatingComposer"] is True
    for app_only in ("get_review_payload", "save_review_draft", "record_review_submission"):
        assert tools_by_name[app_only]["_meta"]["ui"]["visibility"] == ["app"]

    res_list = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}})
    assert res_list["result"]["resources"][0]["uri"] == UI_RESOURCE_URI
    assert res_list["result"]["resources"][0]["mimeType"] == UI_MIME_TYPE

    res_read = srv.handle_message({"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": UI_RESOURCE_URI}})
    app_html = res_read["result"]["contents"][0]["text"]
    assert len(app_html.encode("utf-8")) < 1_048_576
    assert not re.search(r"<script[^>]+src\s*=", app_html, re.IGNORECASE)

    open_res = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "open_review_summary", "arguments": {"spec_path": str(spec_path), "html_out": str(html_out)}},
        }
    )
    sc = open_res["result"]["structuredContent"]
    assert len(json.dumps(sc).encode("utf-8")) < 30_720
    assert sc["review_id"] == "unit_rev_1"
    assert html_out.is_file()

    # Draft + submission persistence & external file mirror
    srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "save_review_draft", "arguments": {"review_id": "unit_rev_1", "selections": {"seal_choice": "as568_156"}}},
        }
    )
    payload_res = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "get_review_payload", "arguments": {"review_id": "unit_rev_1"}},
        }
    )
    assert payload_res["result"]["structuredContent"]["saved_draft"]["selections"]["seal_choice"] == "as568_156"

    srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "record_review_submission",
                "arguments": {
                    "review_id": "unit_rev_1",
                    "selections": {"seal_choice": "as568_156"},
                    "formatted_message": "Approved AS568-156 seal groove.",
                },
            },
        }
    )
    assert decisions_out.is_file()
    saved_sub = json.loads(decisions_out.read_text(encoding="utf-8"))
    assert saved_sub["selections"]["seal_choice"] == "as568_156"

    # Real stdio JSON-RPC subprocess test
    requests = [
        {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "open_review_summary", "arguments": {"spec_path": str(spec_path)}},
        },
        {"jsonrpc": "2.0", "id": 13, "method": "resources/read", "params": {"uri": UI_RESOURCE_URI}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "env_core.review_mcp_server", "--data-dir", str(tmp_path / "stdio_data")],
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdio server failed: {proc.stderr}"
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert [r["id"] for r in lines] == [10, 11, 12, 13]
    assert lines[2]["result"]["structuredContent"]["review_id"] == "unit_rev_1"
    assert UI_MIME_TYPE == lines[3]["result"]["contents"][0]["mimeType"]
