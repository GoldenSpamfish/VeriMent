"""Unit tests for the universal 3D Ray-Cast Thin-Wall, Knife-Edge & Sharp-Corner Auditor (`solvers/thin_wall_audit.py`)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import trimesh

from env_core.schema import DesignIR, Status
from solvers.thin_wall_audit import analyze_mesh, run_thin_wall_audit


def test_thick_sphere_passes_cleanly() -> None:
    """A smooth solid sphere (R=20mm) has zero thin walls, zero knife-edges, and zero sharp corners."""
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=20.0)
    res = analyze_mesh(sphere, "Smooth_Sphere")
    assert res["status"] == "PASS"
    assert res["min_wall_mm"] is None
    assert res["knife_edge_total_len_mm"] == 0.0
    assert res["major_sharp_edge_len_mm"] == 0.0


def test_thin_wafer_fails_raycast_thickness() -> None:
    """A 0.60 mm thin sheet MUST fail the 3D ray-cast wall-thickness check with ~0.60 mm accuracy."""
    wafer = trimesh.creation.box(extents=[40.0, 40.0, 0.60])
    res = analyze_mesh(wafer, "Thin_Wafer")
    assert res["status"] == "FAIL"
    assert res["min_wall_mm"] is not None
    assert 0.55 <= res["min_wall_mm"] <= 0.65
    assert res["thin_samples"]["crit_count"] > 20


def test_normal_thick_box_has_no_false_thin_wall_and_warns_on_sharp_edges() -> None:
    """A solid 25mm cube must NOT false-trigger thin walls at its 90-deg corners, and should warn if sharp edges exceed limit."""
    cube = trimesh.creation.box(extents=[25.0, 25.0, 25.0])
    res = analyze_mesh(cube, "Sharp_Cube", policy={"sharp_corner_warn_len_mm": 100.0})
    assert res["min_wall_mm"] is None
    assert res["knife_edge_total_len_mm"] == 0.0
    assert res["major_sharp_edge_len_mm"] >= 250.0  # 12 edges * 25mm = 300mm
    assert res["status"] == "WARN"


def test_acute_knife_wedge_fails_dihedral_audit() -> None:
    """A razor-sharp 20-deg triangular prism blade MUST fail the acute knife-edge audit."""
    # Right triangular prism: length 40mm along X, base 10mm along Y, height 27.5mm along Z -> apex wedge ~ 20 deg!
    verts = np.array([
        [0.0, 0.0, 0.0],
        [0.0, 10.0, 0.0],
        [0.0, 5.0, 27.5],
        [40.0, 0.0, 0.0],
        [40.0, 10.0, 0.0],
        [40.0, 5.0, 27.5],
    ])
    faces = np.array([
        [0, 2, 1],
        [3, 4, 5],
        [0, 1, 4], [0, 4, 3],
        [1, 2, 5], [1, 5, 4],
        [2, 0, 3], [2, 3, 5],
    ])
    wedge = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    trimesh.repair.fix_normals(wedge)
    assert wedge.is_watertight
    res = analyze_mesh(wedge, "Knife_Blade")
    assert res["status"] == "FAIL"
    assert res["knife_edge_total_len_mm"] >= 39.0


def test_solver_runs_end_to_end_on_stl_files(tmp_path: Path) -> None:
    """End-to-end solver registration test on direct STL files via DesignIR."""
    good_stl = tmp_path / "Good_Part.stl"
    bad_stl = tmp_path / "Bad_Thin_Part.stl"
    trimesh.creation.icosphere(subdivisions=3, radius=18.0).export(good_stl)
    trimesh.creation.box(extents=[30.0, 30.0, 0.50]).export(bad_stl)

    design = DesignIR(
        project_id="test_thin_wall",
        name="Test_ThinWall",
        domain="general",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        mechanical={
            "stl_files": [str(good_stl), str(bad_stl)],
            "reports": {"thin_wall_audit": str(tmp_path / "thin_wall_report.json")},
        },
    )
    cards = run_thin_wall_audit(design, tmp_path / "out")
    assert len(cards) == 1
    c = cards[0]
    assert c.check_id == "mech.thin_wall_sharp_edges"
    assert c.status == Status.FAIL
    assert any(cu.entity == "Bad_Thin_Part" for cu in c.culprits)
    assert (tmp_path / "thin_wall_report.json").exists()
    assert (tmp_path / "out" / "thin_wall_sharp_edges.png").exists()
