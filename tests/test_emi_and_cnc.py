"""Unit tests for Live Parameterized `ngspice.dll` EMI Suite (`solvers/eda_kicad.py`)
and OCCT/Mesh CNC Machinability Auditor (`solvers/analysis_situs_cnc.py`).
"""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pytest
import trimesh

from env_core.schema import DesignIR, Status
from solvers.analysis_situs_cnc import analyze_cnc_machinability, run_cnc_machinability_solver
from solvers.eda_kicad import _find_ngspice_dll, run_eda_kicad_spice, run_live_ngspice_emi_suite


@pytest.mark.skipif(_find_ngspice_dll() is None, reason="KiCad 10 ngspice.dll not installed")
def test_live_ngspice_emi_suite_pass_and_bad_filter_catch(tmp_path: Path) -> None:
    """Verify live in-process `ngspice.dll` runs CISPR-32 FFT, Middlebrook, TVS surge, and load steps cleanly."""
    # 1. Well-damped 5th-order double-pi filter MUST PASS all checks live
    good_cfg = {
        "enabled": True,
        "v_bus_nom_v": 44.4,
        "v_bus_min_v": 36.0,
        "v_bus_max_v": 50.4,
        "surge_peak_v": 68.0,
        "converter_abs_max_v": 75.0,
        "tvs_vbr_v": 64.4,
        "converter_power_w": 40.0,
        "c_x0_uf": 1.0,
        "l_cm_dm_uh": 22.0,
        "c_x1_uf": 4.7,
        "l_dm_uh": 22.0,
        "c_damp_uf": 100.0,
        "r_damp_ohm": 1.04,
    }
    res = run_live_ngspice_emi_suite(good_cfg, tmp_path / "good", board_name="Test_PDU")
    assert res["live_ngspice"] is True
    assert res["emi_ac"]["middlebrook_margin_db"] >= 15.0
    assert res["cispr32_fft"]["min_margin_below_class_b_avg_db"] >= 10.0
    assert res["surge_transient"]["headroom_below_75v_v"] >= 5.0
    assert res["load_step_and_leak"]["rail_5v_min_v"] >= 4.75
    assert Path(res["plot_path"]).exists()
    assert Path(res["report_path"]).exists()

    # Verify solver card integration through `run_eda_kicad_spice`
    d = DesignIR(
        project_id="test_emi",
        name="Test EMI",
        domain="general",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        electronics={"pcb_name": "Test_PDU", "ngspice": good_cfg},
    )
    cards = run_eda_kicad_spice(d, tmp_path / "card_out")
    assert len(cards) == 1
    assert cards[0].check_id == "elec.conducted_emi_spice"
    assert cards[0].status == Status.PASS
    assert "LIVE ngspice.dll" in cards[0].summary

    # 2. Badly undersized filter + weak 5V regulator impedance MUST FAIL!
    bad_cfg = dict(
        good_cfg,
        c_x0_uf=0.01,
        l_cm_dm_uh=0.1,
        c_x1_uf=0.01,
        l_dm_uh=0.1,
        c_damp_uf=1.0,
        r_damp_ohm=10.0,
        rail_5v={"v_nom_v": 5.0, "v_min_limit_v": 4.75, "r_out_ohm": 0.25, "c_bulk_uf": 10.0, "r_esr_ohm": 0.5, "i_base_a": 0.5, "i_step_a": 5.0},
    )
    d_bad = DesignIR(
        project_id="test_emi_bad",
        name="Test EMI Bad",
        domain="general",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        electronics={"pcb_name": "Bad_PDU", "ngspice": bad_cfg},
    )
    cards_bad = run_eda_kicad_spice(d_bad, tmp_path / "bad_out")
    assert cards_bad[0].status == Status.FAIL


def test_cnc_machinability_good_block_vs_internal_undercut_cavity(tmp_path: Path) -> None:
    """Verify CNC machinability passes simple 2-setup billet block and catches internal undercut cavity & thin wall."""
    # 1. Clean 40x30x15 mm billet block -> 2 setups (+Z/-Z), 0% undercut, thick walls -> PASS
    good_block = trimesh.creation.box(extents=[40.0, 30.0, 15.0])
    res_good = analyze_cnc_machinability(good_block, "Billet_Plate")
    assert res_good["status"] == "PASS"
    assert res_good["undercut_pct"] == 0.0
    assert res_good["n_setups"] <= 3

    # 2. Closed hollow box (outer 40x40x30 + inverted inner cavity 24x24x16) -> internal faces are 100% inaccessible undercut!
    outer = trimesh.creation.box(extents=[40.0, 40.0, 30.0])
    inner = trimesh.creation.box(extents=[24.0, 24.0, 16.0])
    inner.invert()
    hollow = trimesh.util.concatenate([outer, inner])
    res_uc = analyze_cnc_machinability(hollow, "Hollow_Undercut_Box")
    assert res_uc["status"] == "FAIL"
    assert res_uc["undercut_pct"] > 10.0
    assert any("Undercut" in i["entity"] for i in res_uc["issues"])

    # 3. End-to-end solver registration on STL files
    stl_ok = tmp_path / "Billet_Plate.stl"
    good_block.export(stl_ok)
    d = DesignIR(
        project_id="test_cnc",
        name="Test CNC",
        domain="multi_axis_printer",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        mechanical={"cnc": {"stl_files": [str(stl_ok)]}},
    )
    cards = run_cnc_machinability_solver(d, tmp_path / "cnc_out")
    assert len(cards) == 1
    assert cards[0].check_id == "printer.cnc_machinability"
    assert cards[0].status == Status.PASS
    assert (tmp_path / "cnc_out" / "cnc_machinability.png").exists()
