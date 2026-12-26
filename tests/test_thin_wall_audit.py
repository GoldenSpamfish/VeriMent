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

    # Incremental per-body cache + `--body` targeted filtering
    design.mechanical["target_bodies"] = ["Good_Part"]
    cards_good = run_thin_wall_audit(design, tmp_path / "out")
    assert len(cards_good) == 1
    assert cards_good[0].status == Status.PASS
    assert cards_good[0].raw["parts_audited"] == 1
    assert "1/1 bodies from incremental" in cards_good[0].confidence_note


def test_45deg_chamfer_on_thick_wall_does_not_false_fail() -> None:
    """A 45-deg self-supporting FDM chamfer meeting a flat face on a thick (>= 4 mm) solid MUST NOT false-fail knife-edge."""
    # Right triangular prism with 45-deg angles at base (base=20mm, height=20mm, length=30mm):
    # Apex has 45-deg interior wedge, wall thickness away from apex is thick (>= 2mm),
    # so only the 38-55 deg moderate zone exists without a thin wall (<1.5mm) -> PASS/WARN, NOT knife-edge FAIL!
    # Build a thick 20x20x30 block with one 45-deg chamfered edge (interior wedge 135 deg) AND a 45-deg triangular rib
    # Wait: a 45-deg right prism has two 45-deg wedges (45 deg >= 38 deg) whose adjacent walls taper to 0 at apex,
    # whereas a 20x20x30 block cut at 45 deg leaving a 5mm thick land has 45-deg meeting a flat split plane with min_wall >= 5mm!
    verts = np.array([
        [0.0, 0.0, 0.0],
        [20.0, 0.0, 0.0],
        [20.0, 20.0, 0.0],
        [10.0, 20.0, 0.0],
        [0.0, 10.0, 0.0],
        [0.0, 0.0, 30.0],
        [20.0, 0.0, 30.0],
        [20.0, 20.0, 30.0],
        [10.0, 20.0, 30.0],
        [0.0, 10.0, 30.0],
    ])
    # Also test a true 45-deg wedge tip where faces meet at 45 deg on a thick body:
    # Build a trapezoid whose bottom-left corner is 45 deg: (0,0)-(30,0)-(30,20)-(20,20) extruded 30mm in X
    p_verts = np.array([
        [0.0, 0.0, 0.0],
        [0.0, 30.0, 0.0],
        [0.0, 30.0, 20.0],
        [0.0, 20.0, 20.0],
        [30.0, 0.0, 0.0],
        [30.0, 30.0, 0.0],
        [30.0, 30.0, 20.0],
        [30.0, 20.0, 20.0],
    ])
    p_faces = np.array([
        [0, 2, 1], [0, 3, 2],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6],
        [3, 0, 4], [3, 4, 7],
    ])
    trap = trimesh.Trimesh(vertices=p_verts, faces=p_faces, process=True)
    trimesh.repair.fix_normals(trap)
    assert trap.is_watertight
    # Edge (0,0,0)-(30,0,0) has interior angle atan2(20,20) = 45 deg, and thick solid behind it!
    res = analyze_mesh(trap, "Thick_45deg_Chamfer", policy={"sharp_corner_warn_len_mm": 1000.0})
    assert res["status"] != "FAIL"
    assert res["knife_edge_total_len_mm"] == 0.0


def test_tier2_cached_report_reload_without_report_path_key(tmp_path: Path) -> None:
    """Verify openfoam_drag, calculix_fea, and firmware_emulation reload legacy cached JSONs missing `report_path` cleanly."""
    import json
    from solvers.openfoam_drag import run_openfoam_drag_solver
    from solvers.calculix_fea import run_calculix_fea_solver
    from emulation.sitl_solver import run_generic_emulation

    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    d = DesignIR.load(Path(__file__).resolve().parent.parent / "examples" / "reference_mechatronic_system.yaml")
    d.fluids.pop("cfd", None)
    d.mechanical.pop("calculix", None)
    d.software["emulation"] = {"target": "ardupilot"}

    # Write legacy cached reports intentionally OMITTING `report_path` (the exact bug!)
    (out_dir / "openfoam_drag_report.json").write_text(
        json.dumps({
            "speed_mps": 2.0, "drag_total_N": 35.0, "cd_stl": 0.35, "frontal_area_stl_m2": 0.045,
            "cda_m2": 0.01575, "quad_drag_surge_kg_m": 8.75, "pressure_drag_share_pct": 68.0,
            "viscous_drag_share_pct": 32.0, "converged": True, "drag_oscillation_pct": 1.2,
            "mesh": {"cells": 120000}, "mesh_level": "fast", "n_procs": 16, "reynolds_number": 1.2e6,
            "components": [], "plot_path": str(out_dir / "openfoam_cfd_drag.png"),
        }),
        encoding="utf-8",
    )
    (out_dir / "calculix_fea_report.json").write_text(
        json.dumps({
            "part_name": "Bracket", "element_type": "C3D10", "n_elements": 8000,
            "vm_p99_MPa": 4.2, "vm_max_MPa": 6.0, "z_peel_p99_MPa": 1.8, "u_max_mm": 0.22,
            "first_mode_hz": 180.0, "modes": [{"mode": 1, "freq_hz": 180.0}],
            "safety_factor_p99": 9.5, "safety_factor_z_peel": 11.1,
            "min_safety_factor": 2.0, "max_deflection_mm": 1.5, "min_first_mode_hz": 100.0,
            "material": {"name": "ASA", "orthotropic": True, "yield_MPa": 40.0, "interlayer_yield_MPa": 20.0},
            "plot_path": str(out_dir / "calculix_fea_modal.png"),
        }),
        encoding="utf-8",
    )
    (out_dir / "sitl_report.json").write_text(
        json.dumps({
            "passed": True, "firmware_version": "ArduCopter 4.5.0", "lockstep_frames": 4000,
            "summary": "Cached generic SITL report.",
        }),
        encoding="utf-8",
    )

    c_cfd = run_openfoam_drag_solver(d, out_dir)
    c_fea = run_calculix_fea_solver(d, out_dir)
    c_sitl = run_generic_emulation(d, out_dir)
    assert len(c_cfd) == 1 and c_cfd[0].check_id == "rov.cfd_rans_drag"
    assert len(c_fea) == 1 and c_fea[0].check_id == "mech.fea_heavy_modal" and c_fea[0].status == Status.PASS
    assert c_sitl.check_id == "sw.firmware_sitl" and c_sitl.status == Status.PASS



def test_flat_ceiling_is_judged_in_the_declared_print_direction() -> None:
    """A 60 x 60 table top on a leg fails standing up, passes upside down, and only warns when supports are declared."""
    top = trimesh.creation.box(extents=[60.0, 60.0, 5.0])
    top.apply_translation([0.0, 0.0, 42.5])
    leg = trimesh.creation.box(extents=[12.0, 12.0, 42.0])
    leg.apply_translation([0.0, 0.0, 20.0])
    table = trimesh.boolean.union([top, leg], engine="manifold")
    loose = {"sharp_corner_warn_len_mm": 1e6}
    assert analyze_mesh(table, "Table", policy=loose)["status"] == "FAIL"
    down = analyze_mesh(table, "Table", policy={**loose, "_print_up": [0, 0, -1]})
    assert down["status"] == "PASS" and down["flat_ceiling_area_mm2"] == 0.0
    side = analyze_mesh(table, "Table", policy={**loose, "_print_up": [0, 0, 1], "_print_supports": True})
    assert side["status"] == "WARN" and side["flat_ceiling_area_mm2"] > 3000
