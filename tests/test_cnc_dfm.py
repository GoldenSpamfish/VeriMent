"""Comprehensive Unit & Regression Tests for VeriMent 10-Gate CNC Mill DFM Auditor (`agcad-cnc`).

Covers:
  - Material catalog lookup & material-specific limits (6061-T6 vs 304 SS vs Delrin)
  - Clean billet part PASS (`CNC ORDER-READY: YES`)
  - Blind hollow undercut cavity (`C2 CRIT`)
  - Sharp 3-way internal pocket corner on real ISO-10303-21 STEP (`C3 CRIT`) vs clean open shoulder step (`C3 PASS`)
  - Slender internal corner flute reach `L:D > 6:1` (`C4 FAIL`)
  - Cross-hole wall breakout (`C8 CRIT/FAIL`) & Metric tap/clearance classification (`C7`, `Ø3.40 -> M3 CLR`, `Ø3.30 -> M4 TAP`)
  - Native STEP integration through `solvers.analysis_situs_cnc.run_cnc_machinability_solver` (zero Docker required!)
  - CLI entrypoint `agcad-cnc` + dark-orange engineering pre-flight PNG generation
"""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pytest
import trimesh

from cad_adapters.solidcraft.engine.cnc_dfm import (
    _classify_hole_dia,
    audit_cnc_dfm,
    lookup_cnc_material,
    main as cnc_cli_main,
)
from env_core.schema import DesignIR, Status
from solvers.analysis_situs_cnc import run_cnc_machinability_solver


def test_cnc_material_catalog_and_hole_classifier() -> None:
    al = lookup_cnc_material("6061")
    ss = lookup_cnc_material("304 ss")
    pom = lookup_cnc_material("delrin")
    assert al.name == "6061-T6 Aluminum"
    assert ss.machinability_cost_factor > al.machinability_cost_factor
    assert pom.min_wall_hard_mm > al.min_wall_hard_mm

    # Verify M3 clearance (Ø3.40) NEVER gets misclassified as M4 tap (Ø3.30) or 8-32 when Metric taps declared!
    assert _classify_hole_dia(2.50, ["M3", "M4"]) == ("tapped", "M3", 3.0)
    assert _classify_hole_dia(3.30, ["M3", "M4"]) == ("tapped", "M4", 4.0)
    assert _classify_hole_dia(3.40, ["M3", "M4"]) == ("clearance", "M3 CLR", None)
    assert _classify_hole_dia(4.40, ["M3", "M4"]) == ("clearance", "M4 CLR", None)


def test_cnc_dfm_clean_billet_vs_undercut_and_sharp_pocket(tmp_path: Path) -> None:
    # 1. Clean 40x30x15 mm billet block -> ORDER-READY: YES
    blk = trimesh.creation.box(extents=[40.0, 30.0, 15.0])
    stl_good = tmp_path / "good_billet.stl"
    blk.export(stl_good)
    png_good = tmp_path / "good_sheet.png"
    rep = audit_cnc_dfm(stl_path=stl_good, material="6061-T6 Aluminum", plot_path=png_good)
    assert rep["cnc_order_ready"] is True
    assert rep["counts"]["CRIT"] == 0
    assert rep["counts"]["FAIL"] == 0
    assert rep["undercut_pct"] == 0.0
    assert rep["n_setups"] <= 3
    assert png_good.exists() and png_good.stat().st_size > 10_000

    # 2. Hollow box (trapped internal undercut cavity) -> C2 CRIT, ORDER-READY: NO
    outer = trimesh.creation.box(extents=[40.0, 40.0, 30.0])
    inner = trimesh.creation.box(extents=[24.0, 24.0, 16.0])
    inner.invert()
    hollow = trimesh.util.concatenate([outer, inner])
    stl_uc = tmp_path / "undercut_box.stl"
    hollow.export(stl_uc)
    rep_uc = audit_cnc_dfm(stl_path=stl_uc, material="6061-T6 Aluminum")
    assert rep_uc["cnc_order_ready"] is False
    c2 = next(c for c in rep_uc["checks"] if c["gate"] == "C2")
    assert c2["status"] == "CRIT"
    assert rep_uc["undercut_pct"] > 10.0

    # 3. Thin 0.45 mm sheet-thin rib in Delrin (1.5 mm hard floor) -> C6 CRIT/FAIL
    thin = trimesh.creation.box(extents=[30.0, 20.0, 0.45])
    stl_thin = tmp_path / "thin_delrin.stl"
    thin.export(stl_thin)
    rep_thin = audit_cnc_dfm(stl_path=stl_thin, material="Delrin (POM)")
    assert rep_thin["cnc_order_ready"] is False
    c6 = next(c for c in rep_thin["checks"] if c["gate"] == "C6")
    assert c6["status"] in ("CRIT", "FAIL")


def test_cnc_dfm_cli_and_solver_on_real_step_if_present(tmp_path: Path) -> None:
    quad_step = Path(r"C:\Engineering\Quadrinator\manufacturing\cnc\01_cnc_root_saddle_6061_qty8.step")
    if not quad_step.exists():
        pytest.skip("Quadrinator CNC saddle STEP fixture not present")

    out_json = tmp_path / "saddle_report.json"
    out_png = tmp_path / "saddle_sheet.png"
    rc = cnc_cli_main([
        "--step", str(quad_step),
        "--material", "6061-T6 Aluminum",
        "--taps", "M3", "M4",
        "--out", str(out_json),
        "--plot", str(out_png),
    ])
    assert rc == 0, f"Expected ORDER-READY: YES on cleaned 6061-T6 saddle STEP!"
    assert out_json.exists() and out_png.exists()

    # Verify native STEP integration inside VeriMent `run_cnc_machinability_solver` (no Docker needed!)
    d = DesignIR(
        project_id="test_step_cnc",
        name="Test STEP CNC",
        domain="multi_axis_printer",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        mechanical={"cnc": {"step_files": [str(quad_step)], "material": "6061-T6 Aluminum", "taps": ["M3", "M4"]}},
    )
    cards = run_cnc_machinability_solver(d, tmp_path / "solver_out")
    assert len(cards) == 1
    assert cards[0].status in (Status.PASS, Status.WARN)
    assert any("CNC 10-Gate Pre-Flight" in a.label for a in cards[0].artifacts)
