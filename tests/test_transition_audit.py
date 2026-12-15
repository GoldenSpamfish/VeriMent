"""Focused unit tests for the blind 4-class Geometry-Transition & Seam-Continuity Auditor."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence, Tuple

import numpy as np
import trimesh

from env_core.cli import cmd_transitions
from env_core.schema import DesignIR, Status
from solvers.seam_protrusion_audit import (
    audit_mesh_seams,
    audit_mesh_transitions,
    render_macro_seam_contact_sheet,
    run_seam_protrusion_audit,
)


def _extrude_xz_polygon(
    poly_xz: Sequence[Tuple[float, float]],
    depth_y: float = 24.0,
) -> trimesh.Trimesh:
    """Build a watertight triangulated prism from a CCW 2D polygon in the XZ plane extruded along +Y.

    Pure numpy + trimesh (zero shapely/earcut dependency) using fan/ear-clipping triangulation
    for simple polygons.
    """
    pts2 = np.asarray(poly_xz, dtype=np.float64)
    n = len(pts2)
    assert n >= 3

    # Simple ear-clipping triangulation for arbitrary non-convex simple 2D CCW polygons
    def _cross2(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
        return float((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))

    def _pt_in_tri(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> bool:
        c1 = _cross2(a, b, p)
        c2 = _cross2(b, c, p)
        c3 = _cross2(c, a, p)
        return (c1 >= -1e-12) and (c2 >= -1e-12) and (c3 >= -1e-12)

    rem = list(range(n))
    cap_tris = []
    guard = 0
    while len(rem) > 3 and guard < n * n:
        guard += 1
        clipped = False
        m = len(rem)
        for k in range(m):
            i_prev = rem[(k - 1) % m]
            i_curr = rem[k]
            i_next = rem[(k + 1) % m]
            a, b, c = pts2[i_prev], pts2[i_curr], pts2[i_next]
            if _cross2(a, b, c) <= 1e-12:
                continue
            has_inside = False
            for j in rem:
                if j in (i_prev, i_curr, i_next):
                    continue
                if _pt_in_tri(pts2[j], a, b, c):
                    has_inside = True
                    break
            if not has_inside:
                cap_tris.append((i_prev, i_curr, i_next))
                rem.pop(k)
                clipped = True
                break
        if not clipped:
            break
    if len(rem) == 3:
        cap_tris.append((rem[0], rem[1], rem[2]))

    # Vertices: front face y=0 (indices 0..n-1), back face y=depth_y (indices n..2n-1)
    v_front = np.column_stack([pts2[:, 0], np.zeros(n), pts2[:, 1]])
    v_back = np.column_stack([pts2[:, 0], np.full(n, depth_y), pts2[:, 1]])
    verts = np.vstack([v_front, v_back])

    faces = []
    # Front cap (normal -Y for CCW polygon in XZ -> (x,0,z): e_x x e_z = -e_y!)
    for a, b, c in cap_tris:
        faces.append([a, b, c])
    # Back cap (normal +Y -> reversed winding)
    for a, b, c in cap_tris:
        faces.append([n + a, n + c, n + b])
    # Side walls (outward normals)
    for i in range(n):
        j = (i + 1) % n
        faces.append([i, n + i, n + j])
        faces.append([i, n + j, j])

    mesh = trimesh.Trimesh(vertices=verts, faces=np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_normals(mesh)
    assert mesh.is_watertight, "Synthetic test prism must be watertight"
    return mesh


def test_clean_convex_solid_has_zero_transition_defects():
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=18.0)
    res = audit_mesh_transitions(sphere)
    assert res["edges_scanned"] > 0
    assert res["counts"]["misaligned_step_crescents"] == 0
    assert res["counts"]["acute_grazing_pinches"] == 0
    assert res["counts"]["choppy_sliver_patches"] == 0
    assert res["counts"]["sharp_unfilleted_roots"] == 0

    seam_res = audit_mesh_seams(sphere, {"name": "CleanSphere", "strict_transitions": True})
    assert seam_res["passed"] is True
    assert seam_res["fail_count"] == 0
    assert seam_res["warn_count"] == 0


def test_step_crescent_sliver_patch_and_sharp_root_detection_and_datum_exemption():
    # Watertight stepped L-prism with a 1.0 mm narrow offset step shelf along Y=0..24 mm:
    #   Outer base (0,0)->(20,0)->(20,10) -> step shelf (19,10) -> upper wall (19,22)->(0,22)
    #   - Concave root at (19, 10) is -90 deg, length 24 mm -> SHARP_UNFILLETED_ROOT
    #   - Convex cliff at (20, 10) is +90 deg, parallel 1.0 mm away -> MISALIGNED_STEP_CRESCENT
    #   - Planar step shelf [19..20] x [0..24] has area=24 mm^2, avg_w=0.96 mm, compact=0.121 -> CHOPPY_SLIVER_PATCH
    stepped = _extrude_xz_polygon(
        [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (19.0, 10.0), (19.0, 22.0), (0.0, 22.0)],
        depth_y=24.0,
    )
    res = audit_mesh_transitions(stepped)
    assert res["counts"]["misaligned_step_crescents"] >= 1
    assert res["counts"]["choppy_sliver_patches"] >= 1
    assert res["counts"]["sharp_unfilleted_roots"] >= 1
    assert res["counts"]["acute_grazing_pinches"] == 0

    sliver = res["choppy_sliver_patches"][0]
    assert 0.7 <= sliver["avg_width_mm"] <= 1.2
    assert sliver["compactness"] < 0.14
    assert sliver["span_mm"] >= 10.0

    # Declared datum-lip exemption removes the Z=10 root from active sharp roots,
    # while transparently preserving it in `exempted_sharp_roots` (anti-reward-hacking).
    res_ex = audit_mesh_transitions(
        stepped,
        exempt_root_zones=[{"name": "DatumRailLip", "kind": "plane", "axis": "Z", "coord_mm": 10.0, "tol_mm": 0.5}],
    )
    assert res_ex["counts"]["sharp_unfilleted_roots"] == 0
    assert res_ex["counts"]["exempted_sharp_roots"] == 1
    assert res_ex["exempted_sharp_roots"][0]["exempt_zone"] == "DatumRailLip"

    # Wide 10 mm intentional terrace (no narrow 0.12..2.2 mm step shelf or thin sliver) clears step+sliver defects
    wide_terrace = _extrude_xz_polygon(
        [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0), (10.0, 22.0), (0.0, 22.0)],
        depth_y=24.0,
    )
    res_wide = audit_mesh_transitions(wide_terrace)
    assert res_wide["counts"]["misaligned_step_crescents"] == 0
    assert res_wide["counts"]["choppy_sliver_patches"] == 0
    assert res_wide["counts"]["sharp_unfilleted_roots"] >= 1  # still flags the unfilleted 90-deg root


def test_acute_grazing_pinch_detection():
    # Watertight prism with a deep oblique acute V-groove (valley angle ~ 45 deg -> concave dihedral ~ -135 deg < -105 deg)
    pinched = _extrude_xz_polygon(
        [
            (0.0, 0.0),
            (30.0, 0.0),
            (30.0, 20.0),
            (20.0, 20.0),
            (15.0, 8.0),   # bottom of acute V-groove (left wall slopes gently, right wall dives steeply -> < 60 deg valley)
            (11.0, 20.0),
            (0.0, 20.0),
        ],
        depth_y=16.0,
    )
    res = audit_mesh_transitions(pinched)
    assert res["counts"]["acute_grazing_pinches"] >= 1
    worst = res["acute_grazing_pinches"][0]
    assert worst["min_conc_deg"] < -105.0
    assert worst["len_mm"] >= 10.0


def test_seam_solver_integration_macro_sheet_and_cli(tmp_path: Path):
    stepped = _extrude_xz_polygon(
        [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (19.0, 10.0), (19.0, 22.0), (0.0, 22.0)],
        depth_y=24.0,
    )
    bad_stl = tmp_path / "stepped_part.stl"
    stepped.export(str(bad_stl))

    clean_sphere = trimesh.creation.icosphere(subdivisions=2, radius=14.0)
    clean_stl = tmp_path / "clean_sphere.stl"
    clean_sphere.export(str(clean_stl))

    # 1. Default advisory mode in run_seam_protrusion_audit -> WARN + 6-tile macro sheet
    design_warn = DesignIR(
        project_id="transition_test",
        name="Transition Audit Test",
        domain="general",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        mechanical={
            "seam_audit": [
                {"name": "SteppedBracket", "mesh": str(bad_stl)},
            ]
        },
        raw={},
    )
    cards_warn = run_seam_protrusion_audit(design_warn, tmp_path / "out_warn")
    assert len(cards_warn) == 1
    assert cards_warn[0].status == Status.WARN
    assert cards_warn[0].raw["total_defects"] == 0
    assert cards_warn[0].raw["total_warnings"] >= 3
    sheet_png = tmp_path / "out_warn" / "seam_macro_sheet_SteppedBracket.png"
    assert sheet_png.exists() and sheet_png.stat().st_size > 5000

    # 2. Strict/capped mode -> hard Gate-1 FAIL
    design_strict = DesignIR(
        project_id="transition_strict",
        name="Transition Strict Test",
        domain="general",
        version="0.1",
        manifest_path=tmp_path / "system.yaml",
        project_root=tmp_path,
        mechanical={
            "seam_audit": [
                {
                    "name": "SteppedBracket",
                    "mesh": str(bad_stl),
                    "max_sliver_patches": 0,
                }
            ]
        },
        raw={},
    )
    cards_fail = run_seam_protrusion_audit(design_strict, tmp_path / "out_fail")
    assert cards_fail[0].status == Status.FAIL
    assert cards_fail[0].raw["total_defects"] >= 1

    # 3. Standalone `env-transitions` CLI (`cmd_transitions`) smoke test
    cli_json = tmp_path / "cli_out" / "transitions.json"
    cli_sheet = tmp_path / "cli_out" / "macro.png"
    rc_bad = cmd_transitions([str(bad_stl), "--json", str(cli_json), "--sheet", str(cli_sheet), "--strict"])
    assert rc_bad == 1
    assert cli_json.exists()
    assert cli_sheet.exists() and cli_sheet.stat().st_size > 5000
    payload = json.loads(cli_json.read_text(encoding="utf-8"))
    assert payload["counts"]["choppy_sliver_patches"] >= 1

    rc_clean = cmd_transitions([str(clean_stl), "--strict"])
    assert rc_clean == 0
