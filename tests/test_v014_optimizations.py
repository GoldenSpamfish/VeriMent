"""Hermetic Regression Test Suite for Veriment v0.14 (Waves 3 & 4 Optimizations & Bugfixes).

Covers:
  1. Connector, Component & PCB Standards Libraries (`env_core.electronics_lib`, `env_core.connectors`)
  2. KiCad Offline Catalog, Parts3D & Multi-Layer Router (`cad_adapters.kicad.*`)
  3. Harness Power & PCB EM/SI/Extractor/Emissions Solvers (`solvers.*`)
  4. Core CLI, Manifest Validation, Security & Anti-Reward-Hacking (`env_core.*`)
  5. CAD Sheet-Metal Engine, Thermal Enclosure, Adversarial Critic & Emulation Regressions
"""

from __future__ import annotations

import http.client
import json
import math
from pathlib import Path
import struct
from typing import Any, Dict, List
import yaml

import pytest

from cad_adapters.kicad import catalog as kcat
from cad_adapters.kicad import parts3d
from cad_adapters.kicad.router import MultiLayerRouter, PadObstacle
from cad_adapters.kicad.sexpr import parse_sexpr
from cad_adapters.solidcraft.engine.sheetmetal_dfm import StepBRep
from emulation.base import Generic6DOFPlant
from emulation.dataflash_log import ArduPilotLogWriter, HEAD1, HEAD2, verify_bin_log
from emulation.px4_bridge import unpack_hil_actuator_controls
from env_core import bugs, connectors
from env_core import electronics_lib as elib
from env_core.cli import cmd_lib, cmd_validate
from env_core.coverage import evaluate_coverage, load_design_blueprint
from env_core.dossier import generate_dossier
from env_core.registry import REGISTRY, SolverRegistry
from env_core.reqs_studio import save_requirement_edits
from env_core.requirements_lock import evaluate_requirements_integrity, write_requirements_lock
from env_core.schema import (
    ArtifactRef,
    CoverageItem,
    CoverageReport,
    DesignIR,
    GradeCard,
    Status,
    Tier,
    validate_manifest,
)
from env_core.workbench_server import start_workbench_server
from solvers import emissions
from solvers.adversarial_critic_gate import run_adversarial_critic_gate
from solvers.harness_power import run_harness_power
from solvers.pcb_em_si import _find_reference_planes_for_layer
from solvers.pcb_extractor import extract_pcb_geometry
from solvers.thermal_enclosure import _infer_thermal_medium, run_thermal_enclosure

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _balanced_sexpr(text: str) -> bool:
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and not in_str


def _write_manifest(tmp_path: Path, data: Dict[str, Any], name: str = "system.yaml") -> Path:
    mp = tmp_path / name
    mp.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return mp


def _make_design(tmp_path: Path, data: Dict[str, Any]) -> DesignIR:
    mp = _write_manifest(tmp_path, data)
    return DesignIR.load(mp)


def _minimal_4layer_pcb_with_vias() -> str:
    return """(kicad_pcb (version 20240108) (generator "test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" power)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (thickness 0.2) (epsilon_r 4.2) (loss_tangent 0.02))
      (layer "In1.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 2" (type "core") (thickness 1.06) (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In2.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2) (epsilon_r 4.2) (loss_tangent 0.02))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "SIG")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts"))
  (via blind (at 10 10) (size 0.5) (drill 0.2) (layers "F.Cu" "In1.Cu") (net 2))
  (via buried (at 20 10) (size 0.5) (drill 0.2) (layers "In1.Cu" "In2.Cu") (net 2))
  (via (at 30 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
)
"""


def _minimal_2layer_pcb_with_bcu_gnd_pour() -> str:
    return """(kicad_pcb (version 20240108) (generator "test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "CLK")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts"))
  (segment (start 5 15) (end 35 15) (width 0.3) (layer "F.Cu") (net 2))
  (zone (net 1) (net_name "GND") (layer "B.Cu")
    (polygon (pts (xy 1 1) (xy 39 1) (xy 39 29) (xy 1 29)))
    (filled_polygon (layer "B.Cu") (pts (xy 1 1) (xy 39 1) (xy 39 29) (xy 1 29)))
  )
)
"""


def _minimal_step_content(product_name: str, *, inch_unit: bool = False) -> str:
    if inch_unit:
        unit_block = (
            "#10=CONVERSION_BASED_UNIT('INCH',#11);\n"
            "#11=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#12);\n"
            "#12=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
        )
    else:
        unit_block = "#10=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
    return (
        "ISO-10303-21;\n"
        "HEADER;\n"
        f"FILE_NAME('{product_name}.step','2026-12-28',(''),(''),'','','');\n"
        "ENDSEC;\n"
        "DATA;\n"
        f"#1=PRODUCT('{product_name}','{product_name}','',(#2));\n"
        f"#2=PRODUCT_CONTEXT('',#3,'mechanical');\n"
        f"{unit_block}"
        "#20=CARTESIAN_POINT('ORIGIN',(10.0,20.0,3.0));\n"
        "ENDSEC;\n"
        "END-ISO-10303-21;\n"
    )


# ===========================================================================
# 1. Connector, Component & PCB Standards Libraries
# ===========================================================================


def test_connectors_catalog_size_and_ratings_integrity() -> None:
    catalog = elib.load_connectors()
    assert len(catalog) >= 100
    for cid, entry in catalog.items():
        assert float(entry["rated_current_a"]) > 0.0, f"{cid} has non-positive rated_current_a"
        assert float(entry["rated_voltage_v"]) > 0.0, f"{cid} has non-positive rated_voltage_v"
        a_min = entry.get("awg_min")
        a_max = entry.get("awg_max")
        if a_min is not None and a_max is not None:
            assert int(a_min) <= int(a_max), f"{cid} has awg_min={a_min} > awg_max={a_max}"


def test_connectors_aliases_resolve_cleanly() -> None:
    aliases = [
        "xt60",
        "xt90-s",
        "jst-gh",
        "jst-sh",
        "micro-fit",
        "deutsch-dt",
        "usb-c",
        "wago-221",
        "wetlink-m10",
        "jst-gh-4",
    ]
    for alias in aliases:
        rec = elib.resolve_connector(alias)
        assert rec is not None, f"Failed to resolve connector alias {alias!r}"
        assert float(rec["rated_current_a"]) > 0.0
        assert float(rec["rated_voltage_v"]) > 0.0


def test_recommend_connectors_power_margins() -> None:
    recs = elib.recommend_connectors(current_a=30.0, voltage_v=48.0)
    assert len(recs) >= 3
    for r in recs:
        assert r["current_margin"] >= 1.0
        assert r["voltage_margin"] >= 1.0
        assert float(r["rated_current_a"]) >= 30.0
        assert float(r["rated_voltage_v"]) >= 48.0


def test_recommend_connectors_sealed_filters_ip67_ip68() -> None:
    recs = elib.recommend_connectors(current_a=15.0, voltage_v=24.0, sealed=True)
    assert len(recs) >= 2
    for r in recs:
        ip = str(r.get("ip_rating") or "").upper()
        assert ip in {"IP67", "IP68", "IP69K"}, f"Non-waterproof connector returned: {r['id']} ({ip})"


def test_components_catalog_preserves_legacy_and_expanded_count() -> None:
    comps = elib.load_components()
    assert len(comps) >= 60
    legacy_keys = {
        "f5085_shrouded_120mm",
        "zeee_6s_10000mah_2x_12s",
        "raspberry_pi_5",
        "tbs_lucid_h7",
        "fathom_x_plc",
        "am32_4in1_esc_12s",
        "recom_rp50_4812",
        "pololu_d36v50f5",
    }
    missing = legacy_keys - set(comps.keys())
    assert not missing, f"Missing legacy component keys: {sorted(missing)}"


def test_ipc2221_clearance_scales_with_voltage() -> None:
    c48 = elib.ipc2221_clearance_mm(48.0)
    c240 = elib.ipc2221_clearance_mm(240.0)
    c600 = elib.ipc2221_clearance_mm(600.0)
    assert 0.0 < c48 < c240 < c600
    assert elib.ipc2221_clearance_mm(240.0, coating="uncoated") >= c240


def test_ipc2152_trace_width_monotonic_with_current() -> None:
    currents = [0.5, 1.0, 2.0, 5.0, 10.0, 20.0]
    widths = [elib.ipc2152_trace_width_mm(i, copper_oz=1.0, temp_rise_c=10.0) for i in currents]
    assert all(widths[k] < widths[k + 1] for k in range(len(widths) - 1))
    # Round-trip ampacity check
    amp_rt = elib.ipc2152_trace_ampacity_a(widths[3], copper_oz=1.0, temp_rise_c=10.0)
    assert amp_rt == pytest.approx(5.0, rel=0.02)


def test_load_fab_profile_jlcpcb_4layer_standard() -> None:
    profiles = elib.list_fab_profiles()
    assert "jlcpcb_4layer_standard" in profiles
    prof = elib.load_fab_profile("jlcpcb_4layer_standard")
    assert prof is not None
    assert prof["id"] == "jlcpcb_4layer_standard"
    assert float(prof.get("min_trace_mm") or prof.get("min_track_mm") or 0.0) > 0.0
    assert float(prof.get("min_clearance_mm") or prof.get("min_space_mm") or 0.0) > 0.0
    assert float(prof.get("min_via_drill_mm") or prof.get("min_drill_mm") or 0.0) > 0.0


def test_connectors_module_families_and_wire_od_tables() -> None:
    assert len(connectors.FAMILIES) >= 50
    assert len(connectors.WIRES) >= 10
    for style, tbl in connectors.WIRES.items():
        assert len(tbl) >= 4, f"Wire OD table {style} unexpectedly sparse"


def test_connectors_fixed_pin_defaults_exceed_one() -> None:
    for name in ("xt60", "usb-c", "rj45"):
        spec = connectors.kind(name, {})
        assert spec is not None, f"connectors.kind({name!r}) returned None"
        assert spec["count"] > 1, f"{name} defaulted to count={spec['count']}"
    assert connectors.kind("xt60", {})["count"] == 2
    assert connectors.kind("rj45", {})["count"] == 8


def test_connectors_two_row_molex_rejects_odd_pin_counts() -> None:
    assert connectors.kind("micro-fit-3", {}) is None
    assert connectors.kind("mini-fit-5", {}) is None
    assert connectors.kind("ultra-fit-7", {}) is None
    mf4 = connectors.kind("micro-fit-4", {})
    mn6 = connectors.kind("mini-fit-6", {})
    assert mf4 is not None and mf4["count"] == 4 and mf4["rows"] == 2
    assert mn6 is not None and mn6["count"] == 6 and mn6["rows"] == 2


def test_connectors_rail_classification_and_logic_exclusion() -> None:
    assert connectors.rail("3V3") == "+3.3 V"
    assert connectors.rail("+3.3V") == "+3.3 V"
    assert connectors.rail("VBAT") == "vbat"
    assert connectors.rail("AGND") == "0 V"
    assert connectors.rail("PGND") == "0 V"
    assert connectors.rail("GND_ISO") == "0 V (isolated)"
    for non_rail in ("SDA", "SCL", "ENABLE", "5V_EN", "24V_SENSE", "STEP", "DIR", "UART_TX"):
        assert connectors.rail(non_rail) == "", f"Misclassified logic line {non_rail!r} as rail"


# ===========================================================================
# 2. KiCad Offline Catalog, Parts3D & Multi-Layer Router
# ===========================================================================


def test_kicad_catalog_size_and_lookup() -> None:
    assert len(kcat.CATALOG) >= 45
    for q in ("usb-c", "jst-gh-4", "xt60", "qfn-24", "r-0603", "hole-m3"):
        assert kcat.lookup_part(q) is not None, f"Catalog missing {q!r}"


def test_kicad_catalog_footprint_sexprs_balanced_and_valid() -> None:
    for alias in ("usb-c", "jst-gh-4", "xt60", "qfn-24", "r-0603", "hole-m3"):
        sexpr = kcat.generate_footprint_sexpr(alias)
        assert sexpr is not None and sexpr.strip().startswith("(footprint"), f"Bad footprint for {alias}"
        assert _balanced_sexpr(sexpr), f"Unbalanced footprint S-expression for {alias}"
        tree = parse_sexpr(sexpr, coerce_numbers=True)
        assert isinstance(tree, list) and str(tree[0]) == "footprint"


def test_kicad_catalog_symbol_sexprs_balanced_and_valid() -> None:
    for alias in ("usb-c", "jst-gh-4", "xt60", "qfn-24", "r-0603", "hole-m3"):
        sexpr = kcat.generate_symbol_sexpr(alias)
        assert sexpr is not None and sexpr.strip().startswith("(symbol"), f"Bad symbol for {alias}"
        assert _balanced_sexpr(sexpr), f"Unbalanced symbol S-expression for {alias}"
        tree = parse_sexpr(sexpr, coerce_numbers=True)
        assert isinstance(tree, list) and str(tree[0]) == "symbol"


def test_kicad_catalog_connector_family_bridge_and_cpl_rotations() -> None:
    for alias, exp_fam in (("usb-c", "usb-c"), ("jst-gh-4", "jst-gh"), ("xt60", "xt60")):
        part = kcat.lookup_part(alias)
        assert part is not None
        fam = kcat.connector_family_for_footprint(part.footprint_id)
        assert fam is not None and fam["family"] == exp_fam
    assert kcat.jlcpcb_rotation_offset("sot-23") == 180.0
    assert kcat.jlcpcb_rotation_offset("qfn-24") == 270.0
    assert kcat.jlcpcb_rotation_offset("usb-c") == 0.0


def test_parts3d_qfn_dfn_leadless_no_spider_legs() -> None:
    qfn_sexpr = kcat.generate_footprint_sexpr("qfn-24")
    assert qfn_sexpr is not None
    qfn_p = parts3d.Print(parse_sexpr(qfn_sexpr, coerce_numbers=True))
    qfn_solids = parts3d.draw(qfn_p)
    bx0, by0, bx1, by1 = qfn_p.body
    metal_boxes = [s for s in qfn_solids if s[0] == "box" and s[-1] == parts3d.METAL]
    assert len(metal_boxes) >= 24
    # Every QFN pad solid must stay flush (z1 <= 0.13 mm) and within 0.06 mm of body (zero spider legs!)
    for _, x0, y0, z0, x1, y1, z1, _ in metal_boxes:
        assert z1 <= 0.13, f"QFN pad rose to z={z1} (gull-wing spider leg regression!)"
        assert x0 >= bx0 - 0.06 and x1 <= bx1 + 0.06
        assert y0 >= by0 - 0.06 and y1 <= by1 + 0.06

    # Verify DFN footprint is also leadless, whereas SOIC-8 has elevated gull-wing leads
    dfn_sexpr = qfn_sexpr.replace("QFN-24", "DFN-24")
    dfn_p = parts3d.Print(parse_sexpr(dfn_sexpr, coerce_numbers=True))
    dfn_metal = [s for s in parts3d.draw(dfn_p) if s[0] == "box" and s[-1] == parts3d.METAL]
    assert dfn_metal and all(s[6] <= 0.13 for s in dfn_metal)

    soic_p = parts3d.Print(parse_sexpr(kcat.generate_footprint_sexpr("soic-8"), coerce_numbers=True))
    soic_metal = [s for s in parts3d.draw(soic_p) if s[0] == "box" and s[-1] == parts3d.METAL]
    assert any(s[6] > 0.5 for s in soic_metal), "Leaded SOIC-8 should retain gull-wing leads"


def test_parts3d_usbc_jst_xt60_distinct_realistic_geometry() -> None:
    p_usbc = parts3d.Print(parse_sexpr(kcat.generate_footprint_sexpr("usb-c"), coerce_numbers=True))
    p_jst = parts3d.Print(parse_sexpr(kcat.generate_footprint_sexpr("jst-gh-4"), coerce_numbers=True))
    p_xt60 = parts3d.Print(parse_sexpr(kcat.generate_footprint_sexpr("xt60"), coerce_numbers=True))

    s_usbc = parts3d.draw(p_usbc)
    s_jst = parts3d.draw(p_jst)
    s_xt60 = parts3d.draw(p_xt60)

    assert len(s_usbc) >= 8 and len(s_jst) >= 8 and len(s_xt60) >= 6
    usbc_colors = {s[-1] for s in s_usbc}
    jst_colors = {s[-1] for s in s_jst}
    xt60_colors = {s[-1] for s in s_xt60}

    assert parts3d.SILVER in usbc_colors and parts3d.DARK in usbc_colors and parts3d.GOLD in usbc_colors
    assert parts3d.NATURAL in jst_colors and parts3d.BRASS in jst_colors
    assert parts3d.YELLOW in xt60_colors and parts3d.GOLD in xt60_colors


def test_router_scaled_pad_exit_prevents_fine_pitch_shorts() -> None:
    router = MultiLayerRouter(20.0, 20.0, ("F.Cu", "B.Cu"), grid_mm=0.10)
    # Fine-pitch 0.50 mm pitch pads: net 1 at x=10.0, foreign net 2 at x=10.50 (only 0.50 mm away!)
    p1 = PadObstacle("U1", "1", "NET1", 1, 10.0, 10.0, 0.25, 0.70, 0.0, 0.0, False, False, ("F.Cu",))
    p2 = PadObstacle("U1", "2", "NET2", 2, 10.5, 10.0, 0.25, 0.70, 0.0, 0.0, False, False, ("F.Cu",))
    router.register_pad(p1)
    router.register_pad(p2)

    sx, sy = router._to_ij(10.0, 10.0)
    tx, ty = router._to_ij(10.0, 15.0)
    # Check that stepping directly onto/adjacent to foreign pad (10.5, 10.0) is forbidden for net 1
    fx, fy = router._to_ij(10.5, 10.0)
    mid_x, mid_y = router._to_ij(10.3, 10.0)
    s_box = router._endpoint_pad_box(10.0, 10.0, 1, 0.35)
    t_box = router._endpoint_pad_box(10.0, 15.0, 1, 0.35)
    rad_cells = 2
    assert not router._cell_free(router.occ_flat, fx, fy, 0, 1, rad_cells, 12.25, sx, sy, tx, ty, s_box=s_box, t_box=t_box)
    assert not router._cell_free(router.occ_flat, mid_x, mid_y, 0, 1, rad_cells, 12.25, sx, sy, tx, ty, s_box=s_box, t_box=t_box)
    # Routing net 1 away from fine-pitch row succeeds cleanly without crossing foreign pad x=10.5
    ok = router.route_two_points("NET1", 1, (10.0, 10.0, 0), (14.0, 14.0, 0), width_mm=0.18, clr_mm=0.15)
    assert ok
    for seg in router.tracks:
        assert not (abs(seg.y1 - 10.0) < 0.30 and min(seg.x1, seg.x2) <= 10.5 <= max(seg.x1, seg.x2))


def test_router_4layer_via_emission_and_inner_layer_clearance() -> None:
    router = MultiLayerRouter(30.0, 20.0, ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), grid_mm=0.25)
    # Place a solid foreign obstacle wall across F.Cu at x=15 so F.Cu->F.Cu MUST drop vias to another layer
    router.mark_rect([0], 14.5, 1.0, 15.5, 19.0, 99)
    # Also place an inner-layer foreign obstacle on In1.Cu at (10.0, 10.0) to confirm via_ok checks inner layers
    router.mark_rect([1], 9.2, 9.2, 10.8, 10.8, 77)
    assert not router.via_ok(10.0, 10.0, 0.55, 0.25, 1, 0.16, layer_indices=None)

    ok = router.route_two_points("SIG", 1, (6.0, 10.0, 0), (24.0, 10.0, 0), width_mm=0.20, clr_mm=0.16)
    assert ok
    assert len(router.vias) >= 2
    for v in router.vias:
        assert v.layers == ("F.Cu", "B.Cu")
        assert math.hypot(v.x - 10.0, v.y - 10.0) > 0.8


# ===========================================================================
# 3. Harness Power & PCB Solvers
# ===========================================================================


def test_harness_power_shorthand_nonzero_resistance_and_vdrop(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "hp_short", "name": "Harness Shorthand", "domain": "general"},
            "harness": {
                "copper_temp_c": 60.0,
                "branches": [
                    {
                        "name": "Main_24V",
                        "nominal_v": 24.0,
                        "min_load_v": 21.0,
                        "cruise_a": 10.0,
                        "peak_a": 18.0,
                        "awg": 14,
                        "length_one_way_m": 1.5,
                        "connector_mohm_total": 4.0,
                    }
                ],
            },
        },
    )
    cards = run_harness_power(design, tmp_path / "out")
    assert len(cards) == 1
    card = cards[0]
    assert card.status == Status.PASS
    br = card.raw["branches"][0]
    assert br["r_branch_mohm"] > 25.0  # 3.0 m * 8.286 mOhm/m * 1.157 + 4.0 mOhm ~= 32.8 mOhm
    assert br["dv_cruise_v"] > 0.25
    assert br["dv_peak_v"] > 0.45
    assert br["v_load_peak"] < 24.0


def test_harness_power_overcurrent_connector_fails_with_recommendation(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "hp_oc", "name": "Overcurrent Conn", "domain": "general"},
            "harness": {
                "branches": [
                    {
                        "name": "Thruster_Bus",
                        "nominal_v": 24.0,
                        "min_load_v": 20.0,
                        "cruise_a": 25.0,
                        "peak_a": 35.0,
                        "awg": 12,
                        "length_one_way_m": 0.5,
                        "connectors": ["jst-sh"],
                    }
                ],
            },
        },
    )
    cards = run_harness_power(design, tmp_path / "out")
    assert len(cards) == 1
    card = cards[0]
    assert card.status == Status.FAIL
    conn_culprits = [c for c in card.culprits if c.entity.startswith("Connector_Rating:")]
    assert conn_culprits, f"Expected Connector_Rating culprit, got {[c.entity for c in card.culprits]}"
    assert "Replace with a rated connector" in (conn_culprits[0].suggested_fix or "")


def test_harness_power_overvoltage_connector_fails(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "hp_ov", "name": "Overvoltage Conn", "domain": "general"},
            "harness": {
                "branches": [
                    {
                        "name": "HV_Sensor",
                        "nominal_v": 120.0,
                        "min_load_v": 110.0,
                        "cruise_a": 0.5,
                        "peak_a": 0.8,
                        "awg": 26,
                        "length_one_way_m": 0.4,
                        "connectors": ["jst-gh"],  # rated 50V
                    }
                ],
            },
        },
    )
    cards = run_harness_power(design, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    assert any("120.0 V > rated" in c.message for c in cards[0].culprits)


def test_harness_power_awg_mismatch_flagged(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "hp_awg", "name": "AWG Mismatch", "domain": "general"},
            "harness": {
                "branches": [
                    {
                        "name": "Fat_Wire_Small_Plug",
                        "nominal_v": 24.0,
                        "min_load_v": 22.0,
                        "cruise_a": 1.5,
                        "peak_a": 2.0,
                        "awg": 10,
                        "length_one_way_m": 0.3,
                        "connectors": ["jst-xh"],  # crimp range 22-30 AWG
                    }
                ],
            },
        },
    )
    cards = run_harness_power(design, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    assert any("outside crimp/termination range" in c.message for c in cards[0].culprits)


def test_harness_power_fuse_coordination_flags_unprotected_thin_wire(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "hp_fuse", "name": "Fuse Coord", "domain": "general"},
            "harness": {
                "branches": [
                    {
                        "name": "Thin_Tap",
                        "nominal_v": 24.0,
                        "min_load_v": 22.0,
                        "cruise_a": 0.8,
                        "peak_a": 1.2,
                        "awg": 24,
                        "length_one_way_m": 0.5,
                        "upstream_fuse_a": 40.0,
                    }
                ],
            },
        },
    )
    cards = run_harness_power(design, tmp_path / "out")
    assert cards[0].status == Status.FAIL
    assert any(c.entity.startswith("Fuse_Coordination:") and c.severity == Status.FAIL for c in cards[0].culprits)


def test_harness_power_invalid_conductor_fails_closed(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "hp_bad", "name": "Bad Wire", "domain": "general"},
            "harness": {
                "branches": [
                    {
                        "name": "Bogus_AWG",
                        "nominal_v": 24.0,
                        "min_load_v": 20.0,
                        "cruise_a": 2.0,
                        "peak_a": 3.0,
                        "awg": "999AWG",
                        "length_one_way_m": 1.0,
                    }
                ],
            },
        },
    )
    cards = run_harness_power(design, tmp_path / "out")
    assert cards[0].status == Status.FAIL


def test_pcb_extractor_blind_buried_via_preserves_layer_span(tmp_path: Path) -> None:
    pcb = tmp_path / "four_layer.kicad_pcb"
    pcb.write_text(_minimal_4layer_pcb_with_vias(), encoding="utf-8")
    geom = extract_pcb_geometry(pcb)
    assert len(geom.vias) == 3

    by_x = {round(v.x): v for v in geom.vias}
    v_blind = by_x[10]
    v_buried = by_x[20]
    v_thru = by_x[30]

    assert v_blind.via_type == "blind_buried" and not v_blind.is_through
    assert v_blind.layers == ("F.Cu", "In1.Cu")
    assert geom.via_spanned_layers(v_blind) == ("F.Cu", "In1.Cu")

    assert v_buried.via_type == "blind_buried" and not v_buried.is_through
    assert v_buried.layers == ("In1.Cu", "In2.Cu")
    assert geom.via_spanned_layers(v_buried) == ("In1.Cu", "In2.Cu")

    assert v_thru.via_type == "through" and v_thru.is_through
    assert geom.via_spanned_layers(v_thru) == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


def test_pcb_em_si_two_layer_bcu_gnd_pour_recognized_as_ref_plane(tmp_path: Path) -> None:
    pcb = tmp_path / "two_layer.kicad_pcb"
    pcb.write_text(_minimal_2layer_pcb_with_bcu_gnd_pour(), encoding="utf-8")
    geom = extract_pcb_geometry(pcb)
    bcu_layer = next(ly for ly in geom.stackup.copper_layers if ly.name == "B.Cu")
    assert bcu_layer.role == "signal"

    p_up, p_dn = _find_reference_planes_for_layer(geom, "F.Cu", "GND")
    assert p_up is None
    assert p_dn is not None
    assert p_dn["layer"] == "B.Cu"
    assert p_dn["h_mm"] == pytest.approx(1.53, rel=0.05)


def test_emissions_all_direct_sources_no_crash(tmp_path: Path) -> None:
    proj = tmp_path / "em_proj"
    (proj / "eda").mkdir(parents=True)
    (proj / "views").mkdir(parents=True)
    pcb = proj / "eda" / "board.kicad_pcb"
    pcb.write_text(_minimal_2layer_pcb_with_bcu_gnd_pour(), encoding="utf-8")
    (proj / "system.yaml").write_text("project:\n  id: em_proj\n  name: EM Test\n  domain: general\n", encoding="utf-8")
    view_cfg = {
        "kind": "page",
        "title": "Radiated Emissions",
        "folder": "analysis",
        "emissions": {
            "board": "eda/board.kicad_pcb",
            "cables": 2,
            "cable_m": 1.0,
            "sources": [
                {
                    "id": "can_direct",
                    "name": "CAN cable CM",
                    "net": "CLK",
                    "volts": 0.25,
                    "mhz": 1.0,
                    "rise_ns": 20.0,
                    "direct": True,
                }
            ],
        },
    }
    (proj / "views" / "emi.yaml").write_text(yaml.safe_dump(view_cfg, sort_keys=False), encoding="utf-8")
    out_json = emissions.solve(proj, "emi")
    assert out_json.is_file()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["items"]["emissions"]["worst"]["fcc"]["id"] == "can_direct"
    assert math.isfinite(payload["items"]["emissions"]["worst"]["fcc"]["room"])


def test_emissions_zero_rise_ns_no_crash() -> None:
    h_val = emissions.harmonic(volts=3.3, hz=10e6, duty=0.5, rise_s=0.0, f=50e6)
    assert math.isfinite(h_val) and h_val > 0.0
    src = {
        "id": "fast_edge",
        "volts": 3.3,
        "mhz": 10.0,
        "duty": 0.5,
        "rise_ns": 0.0,
        "amps": 0.0,
        "direct": True,
        "load_f": 10e-12,
        "share": 0.01,
        "l_ret": 1e-9,
        "loop_m2": 1e-6,
    }
    lv = emissions.level(src, f=100e6, r=3.0, cable_m=1.5)
    assert math.isfinite(lv)
    w = emissions.worst([src], "fcc", cable_m=1.5, c_board=0.0)
    assert w["id"] == "fast_edge" and math.isfinite(w["level"])


# ===========================================================================
# 4. Core CLI, Validation, Security & Anti-Reward-Hacking
# ===========================================================================


@pytest.mark.parametrize(
    "example_name",
    [
        "autonomous_drone.yaml",
        "general_starter.yaml",
        "reference_mechatronic_system.yaml",
    ],
)
def test_env_validate_examples_pass_zero_errors(example_name: str, capsys: pytest.CaptureFixture[str]) -> None:
    fp = EXAMPLES_DIR / example_name
    assert fp.is_file()
    res = validate_manifest(fp)
    assert res["valid"] is True, f"{example_name} failed validation: {res['errors']}"
    assert res["errors"] == []
    rc = cmd_validate([str(fp), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is True and out["errors"] == []


def test_env_validate_catches_typo_and_bad_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad_mp = _write_manifest(
        tmp_path,
        {
            "project": {"id": "bad_proj", "name": "Bad", "domain": "nonexistent_domain_xyz"},
            "mechancial_typo": {"foo": 1},
            "requirements": {
                "custom_requirements": [
                    {"id": "req1", "name": "Bad Op", "operator": "~=", "value": 10},
                ]
            },
        },
    )
    res = validate_manifest(bad_mp)
    assert res["valid"] is False
    codes = {e["code"] for e in res["errors"]}
    warn_codes = {w["code"] for w in res["warnings"]}
    assert "UNKNOWN_DOMAIN" in codes
    assert "INVALID_OPERATOR" in codes
    assert "UNKNOWN_TOP_KEY" in warn_codes
    assert cmd_validate([str(bad_mp)]) == 1
    capsys.readouterr()


def test_env_validate_catches_invalid_section_type_and_bad_connector_wiring(tmp_path: Path) -> None:
    bad_sec = _write_manifest(
        tmp_path,
        {
            "project": {"id": "bad_sec", "name": "Bad Sec", "domain": "general"},
            "harness": "should_be_a_dict",
        },
    )
    res = validate_manifest(bad_sec)
    assert res["valid"] is False
    assert any(e["code"] == "INVALID_SECTION_TYPE" for e in res["errors"])

    # Unknown connector type in harness devices is caught cleanly
    bad_list: List[str] = []
    connectors.devices({"ctrl": {"ports": {"P1": {"type": "flux-capacitor-9000", "pins": {"1": "GND"}}}}}, {}, bad_list)
    assert any("flux-capacitor-9000" in msg for msg in bad_list)


def test_env_lib_recommend_cli_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cmd_lib(["recommend", "--current", "30", "--voltage", "48", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["topic"] == "recommend"
    assert payload["count"] >= 1
    assert all(r["current_margin"] >= 1.0 and r["voltage_margin"] >= 1.0 for r in payload["recommendations"])

    rc_wp = cmd_lib(["recommend", "--current", "15", "--voltage", "24", "--waterproof", "--json"])
    assert rc_wp == 0
    payload_wp = json.loads(capsys.readouterr().out)
    assert payload_wp["count"] >= 1
    assert all(str(r.get("ip_rating", "")).upper() in {"IP67", "IP68", "IP69K"} for r in payload_wp["recommendations"])


def test_coverage_extra_plugin_fail_forces_no_go(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {"project": {"id": "cov_plug", "name": "Plugin Fail", "domain": "general"}},
    )
    cards = [
        GradeCard(
            check_id="sys.requirements_integrity",
            title="Requirements Integrity",
            discipline="general",
            tier=Tier.T0_ANALYTICAL,
            status=Status.PASS,
            summary="OK",
            solver="requirements_lock",
        ),
        GradeCard(
            check_id="plugin.custom_hv_interlock",
            title="Custom HV Interlock",
            discipline="power",
            tier=Tier.T1_LIVE_GEOM,
            status=Status.FAIL,
            summary="Interlock loop open",
            solver="project_plugin",
        ),
    ]
    rep = evaluate_coverage(design, cards, SolverRegistry())
    assert rep.verdict == "NO_GO"
    assert "plugin.custom_hv_interlock" in rep.verdict_reason


def test_coverage_duplicate_cards_worst_status_wins(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {"project": {"id": "cov_dup", "name": "Dup Card", "domain": "general"}},
    )
    c_fail = GradeCard("plugin.check_a", "Check A", "power", Tier.T0_ANALYTICAL, Status.FAIL, "Failed", "s1")
    c_pass = GradeCard("plugin.check_a", "Check A", "power", Tier.T0_ANALYTICAL, Status.PASS, "Passed", "s2")
    rep = evaluate_coverage(design, [c_fail, c_pass], SolverRegistry())
    assert rep.verdict == "NO_GO"


def test_coverage_pressure_hull_check_id_matches_registered_solver(tmp_path: Path) -> None:
    import solvers as solvers_pkg

    solvers_pkg.load_all_solvers()
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "ph_match", "name": "Hull Match", "domain": "general", "modules": ["pressure_hull"]},
            "fluids": {"pressure_hull": {"outer_diameter_mm": 110.0, "wall_thickness_mm": 6.0}},
        },
    )
    bp = load_design_blueprint(design)
    ids = {item["id"] for item in bp}
    assert "rov.pressure_hull_buckling" in ids
    assert REGISTRY.has_solver_for("rov.pressure_hull_buckling")


def test_registry_only_solvers_empty_list_executes_zero_solvers(tmp_path: Path) -> None:
    reg = SolverRegistry()
    executed: List[str] = []

    @reg.register("dummy_solver", ["test.dummy"], Tier.T0_ANALYTICAL)
    def _dummy(design: DesignIR, out_dir: Path) -> List[GradeCard]:
        executed.append("dummy_solver")
        return [GradeCard("test.dummy", "Dummy", "general", Tier.T0_ANALYTICAL, Status.PASS, "ok", "dummy_solver")]

    design = _make_design(tmp_path, {"project": {"id": "reg_empty", "name": "Empty", "domain": "general"}})
    cards = reg.run_all(design, tmp_path / "out", only_solvers=[], use_cache=False)
    assert cards == []
    assert executed == []


def test_requirements_lock_catches_non_hardcoded_numeric_loosening(tmp_path: Path) -> None:
    base_data = {
        "project": {"id": "lock_num", "name": "Lock Numeric", "domain": "general"},
        "requirements": {
            "min_payload_kg": 5.0,
            "max_mass_kg": 10.0,
            "wheelbase_mm": 450.0,
        },
    }
    design = _make_design(tmp_path, base_data)
    lp = write_requirements_lock(design)

    # Loosen min_payload_kg (lower), loosen max_mass_kg (higher), mutate exact wheelbase_mm
    loosened_data = {
        "project": {"id": "lock_num", "name": "Lock Numeric", "domain": "general"},
        "requirements": {
            "min_payload_kg": 3.5,
            "max_mass_kg": 13.0,
            "wheelbase_mm": 465.0,
        },
    }
    design_looser = _make_design(tmp_path, loosened_data)
    status, _metrics, culprits, _raw = evaluate_requirements_integrity(design_looser, lock_path=lp)
    assert status == Status.FAIL
    entities = {c.entity for c in culprits if c.severity == Status.FAIL}
    assert "requirements.min_payload_kg" in entities
    assert "requirements.max_mass_kg" in entities
    assert "requirements.wheelbase_mm" in entities


def test_requirements_lock_catches_custom_req_operator_weakening(tmp_path: Path) -> None:
    base_data = {
        "project": {"id": "lock_cust", "name": "Lock Custom", "domain": "general"},
        "requirements": {
            "custom_requirements": [
                {"id": "range_km", "name": "Radio Range", "operator": ">=", "value": 10.0, "unit": "km"},
            ]
        },
    }
    design = _make_design(tmp_path, base_data)
    lp = write_requirements_lock(design)

    # Flip operator from >= to <=
    mut_data = {
        "project": {"id": "lock_cust", "name": "Lock Custom", "domain": "general"},
        "requirements": {
            "custom_requirements": [
                {"id": "range_km", "name": "Radio Range", "operator": "<=", "value": 10.0, "unit": "km"},
            ]
        },
    }
    design_mut = _make_design(tmp_path, mut_data)
    status, _metrics, culprits, _raw = evaluate_requirements_integrity(design_mut, lock_path=lp)
    assert status == Status.FAIL
    assert any("operator changed" in c.message and c.severity == Status.FAIL for c in culprits)


def test_dossier_escapes_quotes_and_script_tags_no_onclick_injection(tmp_path: Path) -> None:
    img = tmp_path / "shot'evil.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")  # minimal header bytes for asset staging
    evil_label = "Hero'\"<script>alert(1)</script>"
    design = _make_design(
        tmp_path,
        {
            "project": {"id": "dos_xss", "name": "XSS <script>alert(2)</script>", "domain": "general"},
            "visuals": [{"label": evil_label, "path": img.name}],
        },
    )
    card = GradeCard(
        check_id="elec.harness_power_flow",
        title="Harness Power",
        discipline="power",
        tier=Tier.T1_LIVE_GEOM,
        status=Status.PASS,
        summary="OK",
        solver="harness_power",
        artifacts=[ArtifactRef(label=evil_label, path=str(img), kind="image")],
    )
    cov = CoverageReport(
        project_id="dos_xss",
        domain="general",
        verdict="GO",
        verdict_reason="All passed",
        gate1_pass_count=1,
        gate1_marginal_count=0,
        gate1_fail_count=0,
        gate1_unverified_count=0,
        gate1_total_required=1,
        coverage_pct=100.0,
        items=[
            CoverageItem(
                check_id="elec.harness_power_flow",
                title="Harness Power",
                discipline="power",
                tier=1,
                gate="gate1_cdr",
                required=True,
                status=Status.PASS,
                solver_available=True,
                rationale="Check harness",
                card=card,
            )
        ],
    )
    html_path = generate_dossier(design, [card], cov, tmp_path / "dossier_out", backends={})
    html_text = html_path.read_text(encoding="utf-8")
    assert 'onclick="openLightbox(' not in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "<script>alert(2)</script>" not in html_text
    assert "data-lb-src=" in html_text and "data-lb-label=" in html_text


def test_reqs_studio_multiline_notes_and_windows_backslashes_roundtrip(tmp_path: Path) -> None:
    mp = _write_manifest(
        tmp_path,
        {
            "project": {"id": "rs_rt", "name": "Reqs Roundtrip", "domain": "general"},
            "requirements": {"min_tolerance_yield_pct": 95.0},
        },
    )
    multiline_note = "Line 1: verify seal\nLine 2: check 'single' and \"double\" quotes"
    win_path_note = r"See C:\Users\Engineer\New CAD\bracket_v1.sc for datum"

    save_requirement_edits(
        mp,
        scalar_updates={"requirements.min_tolerance_yield_pct": 96.0},
        custom_requirements=[
            {
                "id": "seal_spec",
                "name": "Seal Spec",
                "operator": ">=",
                "value": 5.0,
                "unit": "bar",
                "notes": multiline_note,
            },
            {
                "id": "cad_ref",
                "name": "CAD Datum",
                "target": win_path_note,
                "notes": win_path_note,
            },
        ],
    )
    reloaded = yaml.safe_load(mp.read_text(encoding="utf-8"))
    creqs = {r["id"]: r for r in reloaded["requirements"]["custom_requirements"]}
    assert creqs["seal_spec"]["notes"] == multiline_note
    assert creqs["cad_ref"]["target"] == win_path_note
    assert creqs["cad_ref"]["notes"] == win_path_note
    # DesignIR also loads cleanly
    d_reloaded = DesignIR.load(mp)
    assert d_reloaded.requirements["min_tolerance_yield_pct"] == 96.0


def test_bugs_clean_strips_windows_paths_with_spaces_ips_and_tokens() -> None:
    raw = (
        r"Failed opening C:\Users\Alice Smith\My Hardware Projects\SecretROV\cad\hull_v2.sc "
        "from http://192.168.1.42:8765/api/project/secret?token=abc123SECRET "
        "via 100.88.12.34 and 10.0.4.9:8080 "
        "Auth: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "key=ghp_1234567890abcdef123456 cookie veriment_wb_token=tok_xyz987"
    )
    cleaned = bugs.clean(raw, names=["SecretROV"])
    assert "Alice Smith" not in cleaned
    assert "My Hardware Projects" not in cleaned
    assert "SecretROV" not in cleaned
    assert "192.168.1.42" not in cleaned
    assert "100.88.12.34" not in cleaned
    assert "10.0.4.9" not in cleaned
    assert "abc123SECRET" not in cleaned
    assert "eyJhbGciOi" not in cleaned
    assert "ghp_1234567890abcdef" not in cleaned
    assert "tok_xyz987" not in cleaned
    assert "hull_v2.sc" in cleaned


def test_workbench_remote_mode_rejects_inventory_path_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "vhome"))
    inv_dir = tmp_path / "new_inv"
    inv_dir.mkdir()
    tok = "unit-test-remote-token-9876"
    handle = start_workbench_server(port=0, remote=True, token=tok, write_lock=False, background=True)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=5)
        body = json.dumps({"inventory": {"path": str(inv_dir)}}).encode("utf-8")
        conn.request(
            "POST",
            "/api/profile",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {tok}",
                "Host": f"127.0.0.1:{handle.port}",
            },
        )
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 403
        assert "local-only" in str(data.get("error", "")).lower()
    finally:
        handle.stop()


def test_workbench_api_library_returns_populated_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERIMENT_HOME", str(tmp_path / "vhome"))
    handle = start_workbench_server(port=0, remote=False, write_lock=False, background=True)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=5)
        conn.request("GET", "/api/library", headers={"Host": f"127.0.0.1:{handle.port}"})
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert len(data.get("connectors") or []) >= 20
        assert len(data.get("components") or []) >= 20
        assert data.get("pcb_standards")

        conn.request("GET", "/api/library?kind=connectors&q=xt60", headers={"Host": f"127.0.0.1:{handle.port}"})
        resp2 = conn.getresponse()
        data2 = json.loads(resp2.read().decode("utf-8"))
        assert resp2.status == 200
        assert any("xt60" in str(c.get("id", "")).lower() for c in (data2.get("connectors") or []))
    finally:
        handle.stop()


# ===========================================================================
# 5. CAD Engine & Emulation Regressions
# ===========================================================================


@pytest.mark.parametrize("part_name", ["PINCH_BRACKET", "WINCH_PLATE"])
def test_sheetmetal_dfm_mm_step_with_inch_substring_not_scaled_25_4x(tmp_path: Path, part_name: str) -> None:
    step_path = tmp_path / f"{part_name.lower()}.step"
    step_path.write_text(_minimal_step_content(part_name, inch_unit=False), encoding="utf-8")
    brep = StepBRep(step_path)
    assert brep.unit_scale_mm == pytest.approx(1.0)
    pt = brep.point(20)
    assert pt.tolist() == pytest.approx([10.0, 20.0, 3.0])


def test_sheetmetal_dfm_actual_inch_step_is_scaled_25_4x(tmp_path: Path) -> None:
    step_path = tmp_path / "imperial_bracket.step"
    step_path.write_text(_minimal_step_content("IMPERIAL_BRACKET", inch_unit=True), encoding="utf-8")
    brep = StepBRep(step_path)
    assert brep.unit_scale_mm == pytest.approx(25.4)
    pt = brep.point(20)
    assert pt.tolist() == pytest.approx([254.0, 508.0, 76.2])


def test_px4_bridge_unpack_zero_truncated_hil_actuator_controls() -> None:
    controls_in = [0.5, 0.25, 0.0, 0.0] + [0.0] * 12
    full_payload = struct.pack("<QQ16fB", 12345678, 0, *controls_in, 0)
    assert len(full_payload) == 81
    # MAVLink v2 trims all trailing zero bytes
    truncated = full_payload.rstrip(b"\x00")
    assert len(truncated) < 30

    decoded = unpack_hil_actuator_controls(truncated)
    assert decoded is not None
    assert decoded["time_usec"] == 12345678
    assert decoded["flags"] == 0
    assert decoded["mode"] == 0
    assert decoded["controls"][0] == pytest.approx(0.5)
    assert decoded["controls"][1] == pytest.approx(0.25)
    assert all(c == 0.0 for c in decoded["controls"][2:])
    assert unpack_hil_actuator_controls(b"") is None
    assert unpack_hil_actuator_controls(b"\x01" * 82) is None


def test_generic_6dof_plant_disarmed_1500us_zero_thrust() -> None:
    plant = Generic6DOFPlant(mass_kg=2.0, max_thrust_n=40.0, ground_z_ned_m=0.0)
    for _ in range(25):
        obs = plant.step({"pwm": [1500, 1500, 1500, 1500], "armed": False}, dt=0.02)
    assert obs["position"][2] == pytest.approx(0.0, abs=1e-6)
    assert obs["velocity"] == pytest.approx([0.0, 0.0, 0.0], abs=1e-6)
    assert obs["imu"]["accel_body"][2] == pytest.approx(-9.80665, rel=1e-4)

    # Armed at high throttle lifts off (NED Z goes negative)
    for _ in range(25):
        obs_armed = plant.step({"pwm": [1800, 1800, 1800, 1800], "armed": True}, dt=0.02)
    assert obs_armed["position"][2] < -0.1


def test_dataflash_log_baro_bat_roundtrip_preserves_101325_pa(tmp_path: Path) -> None:
    bin_path = tmp_path / "flight.bin"
    log_path = tmp_path / "flight.log"
    with ArduPilotLogWriter(bin_path, log_path) as lw:
        lw.write("BARO", 1_000_000, 0, 12.5, 101325.0, 24.5, 0.1, 1000, 0.0, 23.0, 1)
        lw.write("BAT", 1_000_000, 0, 24.2, 24.0, 12.5, 450.0, 10.8, 35.0, 0.015, 85, 1)

    report = verify_bin_log(bin_path, strict=True)
    assert report["valid"] is True
    assert report["message_counts"]["BARO"] == 1
    assert report["message_counts"]["BAT"] == 1

    # Independently locate the binary BARO packet (type 3) and unpack float Press
    raw = bin_path.read_bytes()
    pos = 0
    baro_press = None
    baro_fmt = "<QBffhfIffB"
    baro_len = 3 + struct.calcsize(baro_fmt)
    while pos < len(raw):
        assert raw[pos] == HEAD1 and raw[pos + 1] == HEAD2
        mtype = raw[pos + 2]
        if mtype == 128:
            pos += 89
        elif mtype == 3:
            fields = struct.unpack_from(baro_fmt, raw, pos + 3)
            baro_press = fields[3]
            pos += baro_len
        elif mtype == 5:
            pos += 3 + struct.calcsize("<QBfffffhfhB")
        else:
            break
    assert baro_press == pytest.approx(101325.0, abs=0.5)
    assert "101325.0000" in log_path.read_text(encoding="utf-8")


def test_thermal_enclosure_air_cooled_generic_uses_air_convection(tmp_path: Path) -> None:
    tcfg = {
        "enclosure_outer_area_m2": 0.12,
        "wall_thickness_m": 0.003,
        "wall_k_w_mk": 0.25,
        "ambient_c": 25.0,
        "max_internal_air_c": 60.0,
        "max_hotspot_ic_c": 80.0,
        "soak_duration_s": 1800.0,
        "heat_loads": [{"name": "Compute", "power_w": 20.0}],
    }
    is_liq, lbl, h_wall, h_cap = _infer_thermal_medium(tcfg, domain="general")
    assert is_liq is False
    assert h_wall < 25.0 and h_cap < 25.0
    assert "air" in lbl.lower()

    design = _make_design(
        tmp_path,
        {"project": {"id": "th_air", "name": "Air Box", "domain": "general"}, "thermal": tcfg},
    )
    cards = run_thermal_enclosure(design, tmp_path / "out")
    assert len(cards) == 1
    # 20 W in a 0.12 m^2 air-cooled box should heat significantly above 25 C (> 35 C), unlike 400 W/m^2K seawater
    assert cards[0].raw["is_liquid"] is False
    assert cards[0].raw["submerged"]["h_ext_wall_eff_w_m2k"] < 25.0
    assert cards[0].raw["submerged"]["final_air_c"] > 35.0


def test_thermal_enclosure_rov_domain_defaults_to_liquid() -> None:
    is_liq, _lbl, h_wall, _h_cap = _infer_thermal_medium({}, domain="rov")
    assert is_liq is True
    assert h_wall >= 200.0


def test_adversarial_critic_gate_rejects_empty_vacuous_ledger(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {"project": {"id": "ac_empty", "name": "Empty Ledger", "domain": "general"}},
    )
    rep_dir = tmp_path / "reports"
    rep_dir.mkdir()
    (rep_dir / "adversarial_critic_ledger.json").write_text(
        json.dumps({"reviewer_mode": "independent_read_only_subagent", "findings": []}),
        encoding="utf-8",
    )
    cards = run_adversarial_critic_gate(design, tmp_path / "out")
    assert len(cards) == 1
    assert cards[0].status == Status.FAIL
    assert any(c.entity == "Critic_Vacuous_Ledger" for c in cards[0].culprits)


def test_adversarial_critic_gate_rejects_unbacked_critical_waiver(tmp_path: Path) -> None:
    design = _make_design(
        tmp_path,
        {"project": {"id": "ac_waive", "name": "Unbacked Waiver", "domain": "general"}},
    )
    rep_dir = tmp_path / "reports"
    rep_dir.mkdir()
    ledger = rep_dir / "adversarial_critic_ledger.json"

    # Case 1: Unbacked WAIVED_BY_HUMAN on CRITICAL (missing waived_by / waiver_reason / timestamp)
    ledger.write_text(
        json.dumps(
            {
                "reviewer_mode": "independent_read_only_subagent",
                "reviewed_files": ["system.yaml"],
                "findings": [
                    {
                        "id": "CRIT-01",
                        "severity": "CRITICAL",
                        "file": "system.yaml",
                        "location": "harness.branches[0]",
                        "summary": "Unprotected thin wire tap",
                        "evidence": "24 AWG downstream of 60A fuse",
                        "status": "WAIVED_BY_HUMAN",
                        "waived_by": "agent",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cards_fail = run_adversarial_critic_gate(design, tmp_path / "out")
    assert len(cards_fail) == 1
    assert cards_fail[0].status == Status.FAIL
    assert any("Critic_Unverified_Closure:CRIT-01" == c.entity for c in cards_fail[0].culprits)

    # Case 2: Properly human-backed waiver with named approver, reason, and timestamp passes
    ledger.write_text(
        json.dumps(
            {
                "reviewer_mode": "independent_read_only_subagent",
                "reviewed_files": ["system.yaml"],
                "findings": [
                    {
                        "id": "CRIT-01",
                        "severity": "CRITICAL",
                        "file": "system.yaml",
                        "location": "harness.branches[0]",
                        "summary": "Unprotected thin wire tap",
                        "evidence": "24 AWG downstream of 60A fuse",
                        "status": "WAIVED_BY_HUMAN",
                        "waived_by": "Jane Engineer",
                        "waiver_reason": "Bench-only current-limited PSU at 2A",
                        "waived_at": "2026-12-28T12:00:00Z",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cards_ok = run_adversarial_critic_gate(design, tmp_path / "out")
    assert len(cards_ok) == 1
    assert cards_ok[0].status == Status.PASS
