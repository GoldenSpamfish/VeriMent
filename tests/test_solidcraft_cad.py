"""End-to-end SolidCraft CAD engine regression tests (ported from Antigravity-CAD).

Tests:
  1. All 11 `agcad-*` / SolidCraft engine CLI `--help` checks (always runs!).
  2. Live SolidCraft CAD build + Sketch Hygiene + B-Rep Interference + DFM Lint (`test_solidcraft_smoke`).
  3. Human <-> AI Collaborative CAD Engine (`test_solidcraft_collab_workflow`).
  4. Onshape-style Lightweight Infinite History + watcher + undo-restore (`test_solidcraft_infinite_history`).

Live SolidCraft B-Rep tests automatically skip cleanly when `solidcraft-cli` is not installed.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
import pytest

from antigravity_cad import (
    assembly_planner,
    collab,
    dfm_lint,
    fea_check,
    history as H,
    sc_client as SC,
    sketch_audit,
    verify_design,
)


def _solidcraft_available() -> bool:
    try:
        exe = SC.resolve_solidcraft_exe()
        return bool(exe) and Path(exe).exists()
    except Exception:
        return False


_SKIP_NO_SC = pytest.mark.skipif(not _solidcraft_available(), reason="solidcraft-cli not installed on this host")


def test_solidcraft_engine_cli_help():
    """Verify all core SolidCraft CAD engine CLI modules respond cleanly to `--help` with zero warnings."""
    modules = [
        "cad_adapters.solidcraft.engine.collab",
        "cad_adapters.solidcraft.engine.history",
        "cad_adapters.solidcraft.engine.sketch_audit",
        "cad_adapters.solidcraft.engine.dfm_lint",
        "cad_adapters.solidcraft.engine.fea_check",
        "cad_adapters.solidcraft.engine.assembly_planner",
        "cad_adapters.solidcraft.engine.verify_design",
        "cad_adapters.solidcraft.engine.retention_audit",
        "cad_adapters.solidcraft.engine.part_gallery",
        "cad_adapters.solidcraft.engine.cavity_audit",
        "cad_adapters.solidcraft.engine.sheetmetal_dfm",
    ]
    for mod in modules:
        proc = subprocess.run([sys.executable, "-m", mod, "--help"], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, f"{mod} --help failed (rc={proc.returncode}): {proc.stderr}"
        assert "RuntimeWarning" not in proc.stderr, f"Unexpected RuntimeWarning in {mod}: {proc.stderr}"


@_SKIP_NO_SC
def test_solidcraft_smoke_bracket_gears_and_dfm(tmp_path: Path):
    """Build native L-bracket + meshing 24T:36T herringbone gears and verify sketch hygiene, interference, and DFM."""
    sc_path = tmp_path / "smoke_test.sc"
    cmds = [
        SC.add_param("plate_len", "44 mm", comment="Bracket base length"),
        SC.add_param("plate_wid", "30 mm", comment="Bracket width"),
        SC.add_param("wall_thk", "10 mm", comment="Wall thickness"),
        SC.add_param("upright_h", "24 mm", comment="Upright leg height"),
        SC.new_component("Test_Bracket", grounded=True),
        SC.cmd("sketch.create", plane="XY", name="Base_Sk"),
        SC.cmd("sketch.rectangle.two_point", p0=[0.0, 0.0], p1=[44.0, 30.0]),
        SC.cmd("sketch.constraint.coincident", a="l1.start", b="origin"),
        SC.cmd("sketch.dimension", entities=["l1"], type="length", value="plate_len"),
        SC.cmd("sketch.dimension", entities=["l2"], type="length", value="plate_wid"),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", distance="wall_thk", operation="new", body_name="Test_Bracket", name="Base_Ext"),
        SC.cmd("sketch.create", plane={"face": [22.0, 15.0, 10.0]}, project_edges=False, name="Upright_Sk"),
        SC.cmd(
            "sketch.project",
            refs=[
                {"edge": [22.0, 0.0, 10.0], "body": "Test_Bracket"},
                {"edge": [0.0, 15.0, 10.0], "body": "Test_Bracket"},
                {"edge": [22.0, 30.0, 10.0], "body": "Test_Bracket"},
            ],
            construction=True,
            projection_link=True,
        ),
        SC.cmd("sketch.rectangle.two_point", p0=[0.0, 0.0], p1=[10.0, 30.0]),
        SC.cmd("sketch.constraint.collinear", a="l4", b="l1"),
        SC.cmd("sketch.constraint.collinear", a="l7", b="l2"),
        SC.cmd("sketch.constraint.collinear", a="l6", b="l3"),
        SC.cmd("sketch.dimension", entities=["l4"], type="length", value="wall_thk"),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", distance="upright_h", operation="join", targets=["Test_Bracket"], name="Upright_Ext"),
        SC.cmd("sketch.create", plane={"face": [27.0, 15.0, 10.0]}, project_edges=False, name="TapHole_Sk"),
        SC.cmd(
            "sketch.project",
            refs=[
                {"edge": [27.0, 0.0, 10.0], "body": "Test_Bracket"},
                {"edge": [44.0, 15.0, 10.0], "body": "Test_Bracket"},
            ],
            construction=True,
            projection_link=True,
        ),
        SC.cmd("sketch.circle.center", center=[28.0, 15.0], diameter=2.8),
        SC.cmd("sketch.dimension", entities=["c1"], type="diameter", value="2.8 mm"),
        SC.cmd("sketch.dimension", entities=["c1.center", "l2"], type="distance", value="16.0 mm"),
        SC.cmd("sketch.dimension", entities=["c1.center", "l1"], type="distance", value="15.0 mm"),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", distance="12 mm", direction="negative", operation="cut", targets=["Test_Bracket"], name="TapHole_Cut"),
        SC.fillet_edges([[10.0, 15.0, 10.0]], 2.5, body="Test_Bracket", tangent_chain=True, corner="rolling", name="Interior_Fillet"),
        SC.fillet_edges(
            [[44.0, 0.0, 5.0], [44.0, 30.0, 5.0], [0.0, 0.0, 17.0], [0.0, 30.0, 17.0]],
            3.0, body="Test_Bracket", tangent_chain=True, name="OuterCorner_Fillet",
        ),
        SC.chamfer_edges([[27.0, 0.0, 10.0]], 0.5, body="Test_Bracket", tangent_chain=True, name="TopEdge_Chamfer"),
        SC.chamfer_edges([[5.0, 0.0, 34.0]], 0.5, body="Test_Bracket", tangent_chain=True, name="UprightTop_Chamfer"),
        SC.chamfer_edges([[10.0, 15.0, 34.0]], 0.5, body="Test_Bracket", tangent_chain=True, name="UprightInnerTop_Chamfer"),
        SC.chamfer_edges([[22.0, 0.0, 0.0]], 0.5, body="Test_Bracket", tangent_chain=True, name="BedFace_Chamfer"),
        SC.new_component("Test_Gears", parent=0, grounded=True),
        *SC.build_herringbone_gear_cmds(
            "Pinion24", module_mm=1.0, teeth=24, face_width_mm=8.0, helix_angle_deg=25.0, hand=1,
            backlash_mm=0.20, center=(90.0, 15.0, 0.0), axis="+Z", rotation_deg=0.0, bore_dia_mm=6.0,
            mode="arcuate_3sec", use_offset_planes=True, body_name="Pinion_24T",
        ),
        *SC.build_herringbone_gear_cmds(
            "Gear36", module_mm=1.0, teeth=36, face_width_mm=8.0, helix_angle_deg=25.0, hand=-1,
            backlash_mm=0.20, center=(120.0, 15.0, 0.0), axis="+Z", rotation_deg=180.0 + 180.0 / 36.0, bore_dia_mm=8.0,
            mode="arcuate_3sec", use_offset_planes=True, body_name="Gear_36T",
        ),
    ]
    SC.run_script(cmds, save_file=sc_path, param_check="strict", timeout=180)
    assert sc_path.exists()

    sk_rep = sketch_audit.audit_sketch_hygiene(sc_path, run_eval=True)
    assert sk_rep["pass"], f"Sketch audit failed: {sk_rep['offenders'] + sk_rep['custom_plane_offenders']}"
    assert sk_rep["summary"]["bad_fixed_pts"] == 0
    assert sk_rep["summary"]["nonzero_dof_sketches"] == 0
    assert sk_rep["summary"]["custom_planes"] == 0

    interf_res = SC.run_script([SC.cmd("inspect.interference")], in_file=sc_path, results=True, param_check="strict")
    interf = interf_res[0] if isinstance(interf_res, list) else interf_res
    assert len(interf.get("interferences", interf.get("overlaps", []))) == 0

    dfm_json = tmp_path / "dfm.json"
    dfm_png = tmp_path / "dfm.png"
    assert dfm_lint.main([str(sc_path), "--bodies", "Test_Bracket", "--out-json", str(dfm_json), "--out-png", str(dfm_png)]) == 0
    assert json.loads(dfm_json.read_text(encoding="utf-8"))["overall_status"] == "PASS"
    assert dfm_png.exists()


@_SKIP_NO_SC
def test_solidcraft_collab_human_edit_protection_and_merge(tmp_path: Path):
    """Verify human GUI edit detection, overwrite blocking, diff ingestion, incremental merge, and backup restore."""
    sc_path = tmp_path / "collab_part.sc"
    init_cmds = [
        SC.add_param("plate_len", "44 mm"),
        SC.add_param("plate_wid", "30 mm"),
        SC.add_param("plate_thk", "10 mm"),
        SC.new_component("Collab_Part", grounded=True),
        SC.cmd("sketch.create", plane="XY", name="Base_Sk"),
        SC.cmd("sketch.rectangle.two_point", p0=[0.0, 0.0], p1=[44.0, 30.0]),
        SC.cmd("sketch.constraint.coincident", a="l1.start", b="origin"),
        SC.cmd("sketch.dimension", entities=["l1"], type="length", value="plate_len"),
        SC.cmd("sketch.dimension", entities=["l2"], type="length", value="plate_wid"),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", distance="plate_thk", operation="new", body_name="Collab_Bracket", name="Base_Ext"),
    ]
    SC.run_script(init_cmds, save_file=sc_path)
    assert collab.check_human_edits(sc_path)["status"] == "CLEAN"

    # Simulate direct human GUI save (plate_len -> 52 mm + raised tab)
    human_cmds = [
        SC.cmd("component.activate", component="Collab_Part"),
        SC.cmd("parameters.change", name="plate_len", expression="52 mm"),
        SC.cmd("sketch.create", plane={"face": [26.0, 15.0, 10.0]}, project_edges=False, name="Human_Tab_Sk"),
        SC.cmd(
            "sketch.project",
            refs=[
                {"edge": [26.0, 0.0, 10.0], "body": "Collab_Bracket"},
                {"edge": [52.0, 15.0, 10.0], "body": "Collab_Bracket"},
                {"edge": [26.0, 30.0, 10.0], "body": "Collab_Bracket"},
            ],
            construction=True,
            projection_link=True,
        ),
        SC.cmd("sketch.rectangle.two_point", p0=[36.0, 0.0], p1=[52.0, 30.0]),
        SC.cmd("sketch.constraint.collinear", a="l4", b="l1"),
        SC.cmd("sketch.constraint.collinear", a="l5", b="l2"),
        SC.cmd("sketch.constraint.collinear", a="l6", b="l3"),
        SC.cmd("sketch.dimension", entities=["l4"], type="length", value="16 mm"),
        SC.cmd("sketch.finish"),
        SC.cmd("solid.extrude", distance="12 mm", operation="join", targets=["Collab_Bracket"], name="Human_Tab_Ext"),
    ]
    SC.run_script(human_cmds, in_file=sc_path, save_file=sc_path, backup=False, track_baseline=False, param_check="strict")
    human_sha = collab.sha256_file(sc_path)
    assert collab.check_human_edits(sc_path)["status"] == "HUMAN_EDITS_DETECTED"

    with pytest.raises(collab.HumanEditConflictError):
        SC.run_script(init_cmds, save_file=sc_path)
    assert collab.sha256_file(sc_path) == human_sha

    diff = collab.diff_designs(sc_path, run_eval=True)
    assert diff["has_changes"] and "plate_len" in diff["parameters_changed"]
    assert any(f["name"] == "Human_Tab_Ext" for f in diff["features_added"])

    # Incremental build on top preserves human edits & creates pre_human_merge backup
    insp = collab.inspect_design(sc_path, body_filter="Collab_Bracket", include_faces=True)
    tab_top_pt = [f for f in insp["faces_by_body"]["Collab_Bracket"] if f.get("center") and abs(float(f["center"][2]) - 22.0) < 0.1][0]["center"]
    SC.run_script(
        [
            SC.cmd("component.activate", component="Collab_Part"),
            SC.cmd("sketch.create", plane={"face": tab_top_pt}, project_edges=False, name="Agent_TabHole_Sk"),
            SC.cmd(
                "sketch.project",
                refs=[
                    {"edge": [44.0, 0.0, 22.0], "body": "Collab_Bracket"},
                    {"edge": [52.0, 15.0, 22.0], "body": "Collab_Bracket"},
                ],
                construction=True,
                projection_link=True,
            ),
            SC.cmd("sketch.circle.center", center=[44.0, 15.0], diameter=3.2),
            SC.cmd("sketch.dimension", entities=["c1"], type="diameter", value="3.2 mm"),
            SC.cmd("sketch.dimension", entities=["c1.center", "l2"], type="distance", value="8.0 mm"),
            SC.cmd("sketch.dimension", entities=["c1.center", "l1"], type="distance", value="15.0 mm"),
            SC.cmd("sketch.finish"),
            SC.cmd("solid.extrude", distance="14 mm", direction="negative", operation="cut", targets=["Collab_Bracket"], name="Agent_TabHole_Cut"),
        ],
        in_file=sc_path,
        save_file=sc_path,
    )
    bks = [b for b in collab.list_backups(sc_path) if "pre_human_merge" in b.name]
    assert bks
    assert sketch_audit.audit_sketch_hygiene(sc_path, run_eval=True)["pass"]
    collab.restore_backup(sc_path, bks[0])
    assert collab.sha256_file(sc_path) == human_sha


@_SKIP_NO_SC
def test_solidcraft_infinite_history_and_undo_restore(tmp_path: Path):
    """Verify `.sc_history/` auto-commits, watcher capture, side-by-side checkout, and undoable restore."""
    def _vol(p: Path) -> float:
        ev = SC.eval_design(p, timeout=120)
        assert not ev.get("errors")
        return next(float(b["volume_mm3"]) for b in ev["bodies"] if b["name"] == "Widget_Body")

    sc_path = tmp_path / "widget.sc"
    SC.run_script(
        [
            SC.add_param("wid_len", "40 mm"),
            SC.new_component("Widget", grounded=True),
            SC.cmd("sketch.create", plane="XY", name="Base_Sk"),
            SC.cmd("sketch.rectangle.two_point", p0=[0.0, 0.0], p1=[40.0, 30.0]),
            SC.cmd("sketch.constraint.coincident", a="l1.start", b="origin"),
            SC.cmd("sketch.dimension", entities=["l1"], type="length", value="wid_len"),
            SC.cmd("sketch.dimension", entities=["l2"], type="length", value="30 mm"),
            SC.cmd("sketch.finish"),
            SC.cmd("solid.extrude", distance="10 mm", operation="new", body_name="Widget_Body", name="Base_Ext"),
        ],
        save_file=sc_path,
    )
    assert abs(_vol(sc_path) - 12000.0) < 1.0
    rev_v1 = H.get_history(sc_path)[0]["rev"]

    # Human edit caught by watcher
    SC.run_script([SC.cmd("parameters.change", name="wid_len", expression="50 mm")], in_file=sc_path, save_file=sc_path, backup=False, track_baseline=False)
    caught = H.watch_directory(tmp_path, once=True, verbose=False)
    assert len(caught) == 1 and "wid_len" in caught[0]["message"]
    assert H.watch_directory(tmp_path, once=True, verbose=False) == []
    assert abs(_vol(sc_path) - 15000.0) < 1.0

    # Uncommitted V3 + in-place checkout V1 + undo-restore back to V3
    SC.run_script(
        [
            SC.cmd("component.activate", component="Widget"),
            SC.cmd("sketch.create", plane={"face": [25.0, 15.0, 10.0]}, project_edges=False, name="Boss_Sk"),
            SC.cmd("sketch.rectangle.two_point", p0=[5.0, 5.0], p1=[15.0, 15.0]),
            SC.cmd("sketch.finish"),
            SC.cmd("solid.extrude", distance="10 mm", operation="join", targets=["Widget_Body"], name="Boss_Ext"),
        ],
        in_file=sc_path,
        save_file=sc_path,
        backup=False,
        track_baseline=False,
    )
    assert abs(_vol(sc_path) - 16000.0) < 1.0
    co_v1 = H.checkout_design(sc_path, rev_v1)
    assert co_v1["pre_restore_commit"] is not None
    assert abs(_vol(sc_path) - 12000.0) < 1.0
    H.checkout_design(sc_path, co_v1["pre_restore_commit"])
    assert abs(_vol(sc_path) - 16000.0) < 1.0
