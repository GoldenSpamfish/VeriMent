"""Regression tests for dfm_lint Check 3F: Buildplate-Touching Edge Craftsmanship.

Verifies deterministic B-Rep enforcement of VeriMent's FDM buildplate edge standard:
  1. Horizontal convex rolling fillet bordering the buildplate -> BUILDPLATE_FILLET (FAIL).
  2. Sharp ~90 deg buildplate-touching exterior perimeter -> MISSING_BED_CHAMFER (WARN),
     suppressible via --allow-sharp-bed for face-down optical fiducial plates.
  3. Crisp 0.5 mm 45 deg chamfer on buildplate perimeter -> 0 BUILDPLATE_FILLET,
     0 MISSING_BED_CHAMFER, clean PASS (even with R4 vertical rounded outer corners!).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cad_adapters.solidcraft.engine import dfm_lint, sc_client as SC


_HAS_SC = SC.resolve_solidcraft_exe() is not None
_SKIP_NO_SC = pytest.mark.skipif(not _HAS_SC, reason="solidcraft-cli not installed")


def _make_rounded_block(sc_path: Path, body_name: str, extra_cmds: list) -> None:
    cmds = [
        SC.cmd("file.new", name=body_name),
        SC.new_component(body_name, grounded=True),
        SC.cmd("sketch.create", plane="XY", name="Base_Sk"),
        *SC.rounded_polygon_cmds([[0.0, 0.0], [40.0, 0.0], [40.0, 30.0], [0.0, 30.0]], radii=4.0, constrain=True),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", sketch="Base_Sk", distance="12.0 mm", direction="positive", operation="new", body_name=body_name, name="Base_Ext"),
        SC.chamfer_edges([{"point": [20.0, 0.0, 12.0]}], 0.5, body=body_name, tangent_chain=True, name="Top_Chamfer"),
        *extra_cmds,
    ]
    SC.run_script(cmds, save_file=sc_path, force_overwrite=True)


@_SKIP_NO_SC
def test_dfm_lint_flags_buildplate_fillet_as_fail(tmp_path: Path):
    """Horizontal R1.5 mm fillet along Z=0 buildplate perimeter must trigger BUILDPLATE_FILLET (FAIL)."""
    sc_path = tmp_path / "bad_filleted_bed.sc"
    out_json = tmp_path / "dfm_bad.json"
    _make_rounded_block(
        sc_path,
        "Bad_Filleted_Bed",
        [SC.fillet_edges([{"point": [20.0, 0.0, 0.0]}], 1.5, body="Bad_Filleted_Bed", tangent_chain=True, name="Bad_Bed_Fillet")],
    )
    rc = dfm_lint.main([str(sc_path), "--bed-normal", "0,0,-1", "--out-json", str(out_json)])
    rep = json.loads(out_json.read_text(encoding="utf-8"))
    codes = [d["code"] for d in rep["parts"][0]["defects"]]
    assert rc == 1
    assert "BUILDPLATE_FILLET" in codes
    assert rep["parts"][0]["check3_fillets"]["buildplate_fillets_count"] >= 1


@_SKIP_NO_SC
def test_dfm_lint_warns_missing_bed_chamfer_and_allows_opt_out(tmp_path: Path):
    """Sharp 90 deg Z=0 bed edges must warn MISSING_BED_CHAMFER unless --allow-sharp-bed is passed."""
    sc_path = tmp_path / "sharp_bed.sc"
    out_warn = tmp_path / "dfm_warn.json"
    out_opt = tmp_path / "dfm_optout.json"
    _make_rounded_block(sc_path, "Sharp_Bed_Part", [])

    rc_warn = dfm_lint.main([str(sc_path), "--bed-normal", "0,0,-1", "--out-json", str(out_warn)])
    rep_warn = json.loads(out_warn.read_text(encoding="utf-8"))
    codes_warn = [d["code"] for d in rep_warn["parts"][0]["defects"]]
    assert rc_warn == 0  # WARN does not fail exit code
    assert "MISSING_BED_CHAMFER" in codes_warn
    assert "BUILDPLATE_FILLET" not in codes_warn

    rc_opt = dfm_lint.main([str(sc_path), "--bed-normal", "0,0,-1", "--allow-sharp-bed", "--out-json", str(out_opt)])
    rep_opt = json.loads(out_opt.read_text(encoding="utf-8"))
    codes_opt = [d["code"] for d in rep_opt["parts"][0]["defects"]]
    assert rc_opt == 0
    assert "MISSING_BED_CHAMFER" not in codes_opt


@_SKIP_NO_SC
def test_dfm_lint_passes_clean_45deg_bed_chamfer(tmp_path: Path):
    """Crisp 0.5 mm 45 deg bed chamfer around Z=0 perimeter (with R4 vertical corners) must PASS cleanly."""
    sc_path = tmp_path / "good_chamfered_bed.sc"
    out_json = tmp_path / "dfm_good.json"
    _make_rounded_block(
        sc_path,
        "Good_Chamfered_Bed",
        [SC.chamfer_edges([{"point": [20.0, 0.0, 0.0]}], 0.5, body="Good_Chamfered_Bed", tangent_chain=True, name="Bed_Chamfer")],
    )
    rc = dfm_lint.main([str(sc_path), "--bed-normal", "0,0,-1", "--out-json", str(out_json)])
    rep = json.loads(out_json.read_text(encoding="utf-8"))
    part = rep["parts"][0]
    codes = [d["code"] for d in part["defects"]]
    assert rc == 0
    assert "BUILDPLATE_FILLET" not in codes
    assert "MISSING_BED_CHAMFER" not in codes
    assert part["status"] == "PASS"
