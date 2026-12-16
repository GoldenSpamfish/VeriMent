"""Unit & integration tests for promoted VeriMent CAD QA, two-speed check-in gate,
sheet-metal flat-ceiling exemption, and 3D camera FOV raycast audit (`env-visual-qa`,
`env-cad-gate`, `env-camera-fov`).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pytest
import trimesh

from solvers import camera_fov_audit as CFO
from solvers import thin_wall_audit as TWA
from solvers import unsupervised_cad_gate as UCG
from solvers import visual_geometry_qa as VQA


def test_thin_wall_sheetmetal_flat_ceiling_exemption():
    """Bent sheet-metal (`02_scs_*`) parts with horizontal overhangs must NOT fail FDM flat ceilings."""
    # T-shaped inverted block with a large >2000 mm² downward flat ceiling above Z=0
    stem = trimesh.creation.box(extents=[10.0, 10.0, 30.0])
    stem.apply_translation([0.0, 0.0, 15.0])
    cap = trimesh.creation.box(extents=[60.0, 60.0, 4.0])
    cap.apply_translation([0.0, 0.0, 32.0])
    mesh = trimesh.util.concatenate([stem, cap])

    assert TWA.is_non_fdm_part("02_scs_ztruss_beam", "02_scs_ztruss_beam.stl") is True
    assert TWA.is_non_fdm_part("01_frame_base_q1", "01_frame_base_q1.stl") is False

    res_metal = TWA.analyze_mesh(mesh, "02_scs_ztruss_beam", (), {"check_flat_ceilings": True, "flat_ceiling_fail_mm2": 2000.0})
    assert res_metal["process"] == "non_fdm_metal"
    assert res_metal["flat_ceiling_exempted"] is True
    assert res_metal["flat_ceiling_area_mm2"] == 0.0

    res_fdm = TWA.analyze_mesh(mesh, "01_bracket_fdm", (), {"check_flat_ceilings": True, "flat_ceiling_fail_mm2": 2000.0})
    assert res_fdm["process"] == "fdm"
    assert res_fdm["flat_ceiling_exempted"] is False
    assert res_fdm["flat_ceiling_area_mm2"] >= 2000.0
    assert res_fdm["status"] == "FAIL"


def test_camera_fov_audit_clear_vs_occluded():
    """3D Möller–Trumbore raycast catches occluders blocking camera line-of-sight."""
    target_pts = CFO.build_planar_target_grid((-50.0, 50.0), (-50.0, 50.0), z_plane=0.0, grid_n=9)
    empty_mesh = trimesh.Trimesh(vertices=np.zeros((0, 3)), faces=np.zeros((0, 3), dtype=int))

    # 1. Unobstructed wide-angle view looking across Z=0 target
    res_clear = CFO.audit_camera_fov(
        empty_mesh,
        origin_mm=[150.0, 0.0, 40.0],
        forward=[-150.0, 0.0, -40.0],
        hfov_deg=110.0,
        vfov_deg=80.0,
        target_points_mm=target_pts,
        target_z_plane_mm=0.0,
    )
    assert res_clear["verdict"] == "PASS"
    assert res_clear["coverage"]["in_fov_pct"] == 100.0
    assert res_clear["coverage"]["unobstructed_pct"] == 100.0

    # 2. Place a giant opaque wall halfway between lens and target -> must FAIL!
    wall = trimesh.creation.box(extents=[6.0, 140.0, 80.0])
    wall.apply_translation([80.0, 0.0, 20.0])
    res_blocked = CFO.audit_camera_fov(
        wall,
        origin_mm=[150.0, 0.0, 40.0],
        forward=[-150.0, 0.0, -40.0],
        hfov_deg=110.0,
        vfov_deg=80.0,
        target_points_mm=target_pts,
        target_z_plane_mm=0.0,
    )
    assert res_blocked["verdict"] == "FAIL"
    assert res_blocked["coverage"]["unobstructed_pct"] < 15.0
    assert res_blocked["coverage"]["samples_occluded_in_fov"] > 60


def test_unsupervised_gate_regressions_escalation_and_two_speed_steering(tmp_path: Path):
    """Verify 4/4 regression detectors, bounded retry escalation, freeze steering, and 0s/60s check-ins."""
    prev_rec = {
        "last_report": {
            "pathology_score": 20,
            "metrics": {"min_wall_mm": 1.80},
            "findings": [],
        }
    }
    # 1. Min-wall regression
    r1 = UCG._detect_regressions(prev_rec, {"pathology_score": 22, "metrics": {"min_wall_mm": 1.40}, "findings": []})
    assert any("min_wall REGRESSED" in s for s in r1)

    # 2. New CRITICAL introduced
    r2 = UCG._detect_regressions(
        prev_rec,
        {"pathology_score": 30, "metrics": {"min_wall_mm": 1.80}, "findings": [{"severity": "CRITICAL", "code": "HOLE_BREACHED"}]},
    )
    assert any("NEW CRITICAL" in s for s in r2)

    # 3. New BUILDPLATE_FILLET_OVERHANG introduced
    r3 = UCG._detect_regressions(
        prev_rec,
        {"pathology_score": 25, "metrics": {"min_wall_mm": 1.80}, "findings": [{"severity": "FAIL", "code": "BUILDPLATE_FILLET_OVERHANG"}]},
    )
    assert any("BUILDPLATE_FILLET_OVERHANG" in s for s in r3)

    # 4. Score spike >= +25
    r4 = UCG._detect_regressions(prev_rec, {"pathology_score": 55, "metrics": {"min_wall_mm": 1.80}, "findings": []})
    assert any("pathology_score spiked" in s for s in r4)

    # 5. Bounded retry escalation + FROZEN_BY_HUMAN precedence
    rec_retry = {"part": "p1", "sc_sha256": "abc", "attempt_count": 3, "last_report": {"gate_decision": "RETRY_REQUIRED"}}
    assert UCG._compute_part_status(rec_retry, max_retries=3) == "ESCALATE_TO_HUMAN"
    assert UCG._compute_part_status(rec_retry, max_retries=3, frozen_set={"p1"}) == "FROZEN_BY_HUMAN"

    # 6. End-to-end CLI: decisions --add -> checkpoint (60s wait) -> decisions --apply-defaults -> checkpoint (0s wait)
    state_path = tmp_path / "qa_state.json"
    state_path.write_text(
        json.dumps({
            "schema_version": 2,
            "parts": {
                "demo_part": {
                    "part": "demo_part",
                    "sc_sha256": "deadbeef",
                    "attempt_count": 1,
                    "score_history": [10],
                    "gate_status": "APPROVED",
                    "last_report": {"pathology_score": 10, "metrics": {"min_wall_mm": 2.0}},
                    "vision_review": {"sc_sha256": "deadbeef", "verdict": "APPROVE"},
                }
            },
        }),
        encoding="utf-8",
    )
    rc_add = UCG.main([
        "decisions", "--out-dir", str(tmp_path), "--add",
        "--id", "DEC-01", "--part", "demo_part",
        "--question", "Keep lightened triangle?", "--options", "keep,revert", "--auto-default", "keep",
    ])
    assert rc_add == 0
    assert UCG.main(["checkpoint", "--out-dir", str(tmp_path), "--artifact-dir", str(tmp_path), "--round", "1"]) == 0
    cp1 = (tmp_path / "live_checkpoint.md").read_text(encoding="utf-8")
    assert "within **`60s`**" in cp1
    assert "DEC-01" in cp1

    assert UCG.main(["decisions", "--out-dir", str(tmp_path), "--apply-defaults"]) == 0
    assert UCG.main(["checkpoint", "--out-dir", str(tmp_path), "--artifact-dir", str(tmp_path), "--round", "2"]) == 0
    cp2 = (tmp_path / "live_checkpoint.md").read_text(encoding="utf-8")
    assert "continuing immediately (`0s` wait)" in cp2

    assert UCG.main(["steer", "--out-dir", str(tmp_path), "--freeze", "demo_part", "--note", "Use 0.5mm bed chamfers"]) == 0
    st = json.loads((tmp_path / "steering_overrides.json").read_text(encoding="utf-8"))
    assert "demo_part" in st["freeze_parts"]
    assert "Use 0.5mm bed chamfers" in st["taste_notes"]


def test_visual_qa_process_classifier_and_workflow_ast():
    """Verify cross-project process classifier and run_workflow script syntax."""
    assert VQA.classify_part_process(Path("02_scs_ztruss_beam.sc")) == "sheetmetal"
    assert VQA.classify_part_process(Path("03_cnc_bulkhead.sc")) == "cnc"
    assert VQA.classify_part_process(Path("01_toolhead_monolith.sc")) == "fdm"

    wf_path = Path(__file__).resolve().parent.parent / "workflows" / "unsupervised_cad_loop.py"
    src = wf_path.read_text(encoding="utf-8")
    ast.parse("async def _workflow():\n" + "\n".join("    " + line for line in src.splitlines()))
