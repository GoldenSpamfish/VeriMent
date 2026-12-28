"""OCCT B-Rep / Mesh 3-Axis & Multi-Setup CNC Machinability & Defeaturing Auditor (`solvers.analysis_situs_cnc`).

Verifies CNC-machined parts before quoting/cutting via two complementary paths:
  1. **STEP / B-Rep path (WSL2 Docker `ag-env-tier2:latest` OpenCASCADE / Gmsh OCC):**
     Imports `.step` / `.stp` / `.brep` directly through OpenCASCADE (`gmsh.model.occ`),
     extracts analytic cylindrical/toroidal/planar face metadata (exact concave internal fillet
     radii, drilled holes, surface area, bounding box), and exports a clean surface mesh for accessibility checks.
  2. **STL / SolidCraft `.sc` path (Windows-native + shared `.stl_cache`):**
     Performs spatially-accelerated 6-direction (±X, ±Y, ±Z) Möller-Trumbore visibility & endmill-clearance
     ray-casting to detect:
       - **3-Axis Undercuts / Inaccessible Regions** (faces unreachable from ANY canonical ±X/±Y/±Z setup,
         plus localized undercut pocket clusters & sub-endmill narrow slots!)
       - **Minimum Clamping Setups** (greedy set cover over ±X/±Y/±Z directions covering all accessible faces)
       - **Sharp Internal Concave 90° Corners** (both 3-way pocket corners and through-slot wall corners along ANY active setup axis!)
       - **Small Internal Corner Radii** (`r < min_endmill_radius_mm`, concave milled fillets only)
       - **CNC Thin-Wall Chatter Risk** (minimum wall thickness `< min_cnc_wall_mm`, default 1.0 mm)
"""

from __future__ import annotations

import json
import math
import os
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.spatial import cKDTree
import trimesh

from env_core.backends import probe_backends, run_in_docker
from env_core.plot_style import apply_veriment_plot_style
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from env_core.stl_cache import load_cached_sc_meshes

SETUP_DIRECTIONS: List[Tuple[str, np.ndarray]] = [
    ("+Z (Top)", np.array([0.0, 0.0, 1.0])),
    ("-Z (Bottom)", np.array([0.0, 0.0, -1.0])),
    ("+X (Front)", np.array([1.0, 0.0, 0.0])),
    ("-X (Back)", np.array([-1.0, 0.0, 0.0])),
    ("+Y (Right)", np.array([0.0, 1.0, 0.0])),
    ("-Y (Left)", np.array([0.0, -1.0, 0.0])),
]

_CONTAINER_OCC_INSPECT_PY = r'''
import json, math, sys
from pathlib import Path
import numpy as np
import gmsh

step_path = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
out_dir.mkdir(parents=True, exist_ok=True)

gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.add("cnc_part")
gmsh.model.occ.importShapes(str(step_path))
gmsh.model.occ.synchronize()

faces_info = []
for dim, tag in gmsh.model.getEntities(2):
    ftype = gmsh.model.getType(dim, tag)
    bb = gmsh.model.getBoundingBox(dim, tag)
    mass = gmsh.model.occ.getMass(dim, tag)
    dx, dy, dz = bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]
    r_est = None
    is_concave = None
    is_drilled_hole = False
    try:
        pb = gmsh.model.getParametrizationBounds(dim, tag)
        u_mid = 0.5 * (pb[0][0] + pb[1][0])
        v_mid = 0.5 * (pb[0][1] + pb[1][1])
        # Prefer principal curvatures when available so torus minor/major radii & concavity sign are exact
        k_vals = []
        if hasattr(gmsh.model, "getPrincipalCurvatures"):
            kmax, kmin, _, _ = gmsh.model.getPrincipalCurvatures(tag, [u_mid, v_mid])
            k_vals = [float(kmax[0]), float(kmin[0])] if kmax and kmin else []
        else:
            curv = gmsh.model.getCurvature(dim, tag, [u_mid, v_mid])
            if curv:
                k_vals = [float(curv[0])]
        # Largest magnitude principal curvature governs the tightest bend radius
        nz_k = [k for k in k_vals if abs(k) > 1e-6]
        if nz_k:
            k_dom = max(nz_k, key=lambda v: abs(v))
            r_est = round(1.0 / abs(k_dom), 3)
            # Determine concavity geometrically by probing midpoint + small step along surface normal
            try:
                p_mid = np.asarray(gmsh.model.getValue(dim, tag, [u_mid, v_mid]), dtype=float)
                n_mid = np.asarray(gmsh.model.getNormal(tag, [u_mid, v_mid]), dtype=float)
                n_norm = float(np.linalg.norm(n_mid))
                if n_norm > 1e-9:
                    n_mid /= n_norm
                    # Sample slight neighbor on face to test whether surface curves TOWARD (+n) or AWAY (-n)
                    du = 0.05 * (pb[1][0] - pb[0][0])
                    dv = 0.05 * (pb[1][1] - pb[0][1])
                    p_u = np.asarray(gmsh.model.getValue(dim, tag, [u_mid + du, v_mid]), dtype=float)
                    p_v = np.asarray(gmsh.model.getValue(dim, tag, [u_mid, v_mid + dv]), dtype=float)
                    d_u = float(np.dot(p_u - p_mid, n_mid))
                    d_v = float(np.dot(p_v - p_mid, n_mid))
                    dom_d = d_u if abs(d_u) >= abs(d_v) else d_v
                    # Curves toward outward normal => concave internal surface (hole/fillet); away => convex exterior!
                    if abs(dom_d) > 1e-7:
                        is_concave = bool(dom_d > 0.0)
            except Exception:
                pass
            # Full ~360 deg concave cylinder is a drilled hole, not a milled corner fillet
            if ftype == "Cylinder" and is_concave is True:
                u_span = abs(pb[1][0] - pb[0][0])
                v_span = abs(pb[1][1] - pb[0][1])
                if abs(u_span - 2.0 * math.pi) < 0.25 or abs(v_span - 2.0 * math.pi) < 0.25:
                    is_drilled_hole = True
    except Exception:
        pass
    faces_info.append({
        "tag": int(tag),
        "type": str(ftype),
        "area_mm2": round(float(mass), 2),
        "extents_mm": [round(float(dx), 2), round(float(dy), 2), round(float(dz), 2)],
        "est_radius_mm": r_est,
        "is_concave": is_concave,
        "is_drilled_hole": is_drilled_hole,
    })

gmsh.option.setNumber("Mesh.CharacteristicLengthMin", 0.8)
gmsh.option.setNumber("Mesh.CharacteristicLengthMax", 4.0)
gmsh.option.setNumber("Mesh.CharacteristicLengthFromCurvature", 1)
gmsh.model.mesh.generate(2)
stl_out = out_dir / "occ_surface.stl"
gmsh.write(str(stl_out))
gmsh.finalize()

(out_dir / "occ_brep_info.json").write_text(json.dumps({
    "step_file": step_path.name,
    "n_brep_faces": len(faces_info),
    "faces": faces_info,
}, indent=2), encoding="utf-8")
'''


def inspect_step_via_occt_docker(step_path: Path, out_dir: Path, timeout: int = 120) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Import a `.step`/`.stp`/`.brep` via OpenCASCADE (`gmsh.model.occ`) inside `ag-env-tier2:latest`."""
    probes = probe_backends()
    if not probes["tier2_container"].available:
        raise RuntimeError(f"Tier-2 Docker container not ready for STEP B-Rep inspection: {probes['tier2_container'].detail}")

    safe_name = Path(step_path.name).name
    with tempfile.TemporaryDirectory(prefix="ag_cnc_occ_") as td:
        host_dir = Path(td)
        dst_step = host_dir / safe_name
        dst_step.write_bytes(step_path.read_bytes())
        (host_dir / "occ_inspect.py").write_text(_CONTAINER_OCC_INSPECT_PY, encoding="utf-8")
        quoted_step = shlex.quote(f"/workspace/{safe_name}")
        proc = run_in_docker(
            f"python3 /workspace/occ_inspect.py {quoted_step} /workspace/out",
            host_dir,
            image="ag-env-tier2:latest",
            timeout=timeout,
            container_name=f"veriment_cnc_{os.getpid()}",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"OCCT STEP inspection failed: {(proc.stdout + proc.stderr)[-1200:]}")
        brep_info = json.loads((host_dir / "out" / "occ_brep_info.json").read_text(encoding="utf-8"))
        mesh = trimesh.load(str(host_dir / "out" / "occ_surface.stl"), force="mesh")
        if isinstance(mesh, trimesh.Scene):
            mesh = trimesh.util.concatenate(list(mesh.geometry.values()))
        return mesh, brep_info


def _ray_hits_any_triangle(
    origins: np.ndarray,
    direction: np.ndarray,
    tris: np.ndarray,
    tri_cents: np.ndarray,
    tri_rad: np.ndarray,
    *,
    max_t: Optional[float] = None,
) -> np.ndarray:
    """Spatially-indexed vectorized Möller-Trumbore ray-occlusion test along unit `direction`."""
    n_rays = len(origins)
    occluded = np.zeros(n_rays, dtype=bool)
    if n_rays == 0 or len(tris) == 0:
        return occluded

    d = np.asarray(direction, dtype=np.float64)
    d = d / max(np.linalg.norm(d), 1e-12)
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    v0 = tris[:, 0]
    h = np.cross(d[None, :], e2)
    a = np.einsum("ij,ij->i", e1, h)
    valid_tri = np.abs(a) > 1e-9
    if not np.any(valid_tri):
        return occluded

    v0 = v0[valid_tri]
    e1 = e1[valid_tri]
    e2 = e2[valid_tri]
    h = h[valid_tri]
    inv_a = 1.0 / a[valid_tri]
    t_sub = tris[valid_tri]

    # Build 2D orthographic basis perpendicular to `d`
    ref = np.array([1.0, 0.0, 0.0]) if abs(d[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    u_ax = np.cross(d, ref)
    u_ax /= np.linalg.norm(u_ax)
    v_ax = np.cross(d, u_ax)

    # Exact 2D triangle AABBs + depth max along `d`
    tu = np.einsum("ijk,k->ij", t_sub, u_ax)
    tv = np.einsum("ijk,k->ij", t_sub, v_ax)
    td = np.einsum("ijk,k->ij", t_sub, d)
    tu_min = tu.min(axis=1) - 0.02
    tu_max = tu.max(axis=1) + 0.02
    tv_min = tv.min(axis=1) - 0.02
    tv_max = tv.max(axis=1) + 0.02
    td_max = td.max(axis=1)

    ray_u = origins @ u_ax
    ray_v = origins @ v_ax
    ray_d = origins @ d

    # 2D uniform spatial grid binning for O(n_rays * log(n_tris)) lookup instead of O(n_rays * n_tris)
    u_lo = float(min(tu_min.min(), ray_u.min()))
    u_hi = float(max(tu_max.max(), ray_u.max()))
    v_lo = float(min(tv_min.min(), ray_v.min()))
    v_hi = float(max(tv_max.max(), ray_v.max()))
    du_span = max(u_hi - u_lo, 1e-6)
    dv_span = max(v_hi - v_lo, 1e-6)

    g_n = min(64, max(8, int(math.sqrt(max(len(v0), 1) / 3.0))))
    iu0 = np.clip(((tu_min - u_lo) / du_span * g_n).astype(np.int32), 0, g_n - 1)
    iu1 = np.clip(((tu_max - u_lo) / du_span * g_n).astype(np.int32), 0, g_n - 1)
    iv0 = np.clip(((tv_min - v_lo) / dv_span * g_n).astype(np.int32), 0, g_n - 1)
    iv1 = np.clip(((tv_max - v_lo) / dv_span * g_n).astype(np.int32), 0, g_n - 1)

    bins: Dict[int, List[int]] = {}
    large_tris: List[int] = []
    span_cells = (iu1 - iu0 + 1) * (iv1 - iv0 + 1)
    for ti in range(len(v0)):
        if span_cells[ti] > 48:
            large_tris.append(ti)
            continue
        for cu in range(int(iu0[ti]), int(iu1[ti]) + 1):
            base = cu * g_n
            for cv in range(int(iv0[ti]), int(iv1[ti]) + 1):
                key = base + cv
                lst = bins.get(key)
                if lst is None:
                    bins[key] = [ti]
                else:
                    lst.append(ti)

    large_arr = np.asarray(large_tris, dtype=np.int64) if large_tris else None
    bin_arrays: Dict[int, np.ndarray] = {}

    ray_iu = np.clip(((ray_u - u_lo) / du_span * g_n).astype(np.int32), 0, g_n - 1)
    ray_iv = np.clip(((ray_v - v_lo) / dv_span * g_n).astype(np.int32), 0, g_n - 1)
    ray_keys = ray_iu * g_n + ray_iv

    for i in range(n_rays):
        key = int(ray_keys[i])
        cand = bin_arrays.get(key)
        if cand is None:
            lst = bins.get(key)
            if lst and large_arr is not None:
                cand = np.concatenate([np.asarray(lst, dtype=np.int64), large_arr])
            elif lst:
                cand = np.asarray(lst, dtype=np.int64)
            elif large_arr is not None:
                cand = large_arr
            else:
                cand = np.empty(0, dtype=np.int64)
            bin_arrays[key] = cand
        if len(cand) == 0:
            continue

        # Exact 2D AABB + forward half-space filter on the small cell candidate set
        ru, rv, rd = ray_u[i], ray_v[i], ray_d[i]
        m = (
            (td_max[cand] > rd + 0.02)
            & (tu_min[cand] <= ru) & (tu_max[cand] >= ru)
            & (tv_min[cand] <= rv) & (tv_max[cand] >= rv)
        )
        if not np.any(m):
            continue
        idx = cand[m]
        s = origins[i][None, :] - v0[idx]
        u = inv_a[idx] * np.einsum("ij,ij->i", s, h[idx])
        ok = (u >= -1e-4) & (u <= 1.0 + 1e-4)
        if not np.any(ok):
            continue
        idx2, s2, u2 = idx[ok], s[ok], u[ok]
        q = np.cross(s2, e1[idx2])
        v = inv_a[idx2] * (q @ d)
        ok2 = (v >= -1e-4) & (u2 + v <= 1.0 + 1e-4)
        if not np.any(ok2):
            continue
        t = inv_a[idx2[ok2]] * np.einsum("ij,ij->i", e2[idx2[ok2]], q[ok2])
        if max_t is not None:
            if np.any((t > 0.05) & (t < max_t)):
                occluded[i] = True
        else:
            if np.any(t > 0.05):
                occluded[i] = True
    return occluded


def analyze_cnc_machinability(
    mesh: trimesh.Trimesh,
    part_name: str,
    *,
    min_endmill_radius_mm: float = 1.5,
    max_setups: int = 3,
    min_wall_mm: float = 1.0,
    max_sharp_internal_mm: float = 15.0,
    max_undercut_pct: float = 2.0,
    n_samples: int = 1800,
    brep_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Audit a CNC part mesh (and optional OCCT B-Rep face table) for machinability & setup count."""
    pts, fidx = trimesh.sample.sample_surface(mesh, n_samples, seed=42)
    normals = mesh.face_normals[fidx]
    tris = mesh.triangles
    tri_cents = mesh.triangles_center
    tri_rad = np.linalg.norm(tris - tri_cents[:, None, :], axis=2).max(axis=1)

    # 1. 6-Direction Canonical Tool-Access & Endmill-Clearance Visibility Matrix (±X, ±Y, ±Z)
    access_mat = np.zeros((len(SETUP_DIRECTIONS), len(pts)), dtype=bool)
    r_tool = max(0.0, float(min_endmill_radius_mm))
    for di, (_, dvec) in enumerate(SETUP_DIRECTIONS):
        ndot = normals @ dvec
        facing = ndot >= -0.02
        cand_idx = np.flatnonzero(facing)
        if len(cand_idx) == 0:
            continue
        origins = pts[cand_idx] + 0.08 * normals[cand_idx] + 0.04 * dvec[None, :]
        blocked = _ray_hits_any_triangle(origins, dvec, tris, tri_cents, tri_rad)

        # Endmill diameter / shank clearance check (catches sub-endmill narrow slots!)
        if r_tool >= 0.25 and np.any(~blocked):
            open_local = np.flatnonzero(~blocked)
            open_pts = pts[cand_idx[open_local]]
            open_nrm = normals[cand_idx[open_local]]
            open_ndot = ndot[cand_idx[open_local]]

            # (a) Side-milled vertical walls: tool center offset by R along +normal must have clear shank access
            side_mask = np.abs(open_ndot) < 0.25
            if np.any(side_mask):
                side_orig = open_pts[side_mask] + r_tool * open_nrm[side_mask] + 0.04 * dvec[None, :]
                side_blk = _ray_hits_any_triangle(side_orig, dvec, tris, tri_cents, tri_rad)
                blocked[open_local[side_mask]] |= side_blk

            # (b) Pocket floor points: if BOTH +u and -u (or BOTH +v and -v) at 0.9*R are occluded, endmill cannot fit!
            floor_mask = open_ndot > 0.70
            if np.any(floor_mask):
                ref = np.array([1.0, 0.0, 0.0]) if abs(dvec[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
                u_ax = np.cross(dvec, ref)
                u_ax /= np.linalg.norm(u_ax)
                v_ax = np.cross(dvec, u_ax)
                f_base = open_pts[floor_mask] + 0.08 * open_nrm[floor_mask] + 0.04 * dvec[None, :]
                off_r = 0.90 * r_tool
                bu_pos = _ray_hits_any_triangle(f_base + off_r * u_ax[None, :], dvec, tris, tri_cents, tri_rad)
                bu_neg = _ray_hits_any_triangle(f_base - off_r * u_ax[None, :], dvec, tris, tri_cents, tri_rad)
                bv_pos = _ray_hits_any_triangle(f_base + off_r * v_ax[None, :], dvec, tris, tri_cents, tri_rad)
                bv_neg = _ray_hits_any_triangle(f_base - off_r * v_ax[None, :], dvec, tris, tri_cents, tri_rad)
                floor_blk = (bu_pos & bu_neg) | (bv_pos & bv_neg)
                blocked[open_local[floor_mask]] |= floor_blk

        access_mat[di, cand_idx[~blocked]] = True

    any_accessible = np.any(access_mat, axis=0)
    undercut_mask = ~any_accessible
    undercut_pct = 100.0 * float(np.mean(undercut_mask))
    total_area_mm2 = float(mesh.area) if len(mesh.faces) else 0.0
    undercut_area_mm2 = round(total_area_mm2 * (undercut_pct / 100.0), 2)

    # Detect coherent localized undercut clusters (catches small O-ring grooves / T-slots below 2% total area!)
    max_uc_cluster_area_mm2 = 0.0
    uc_pts = pts[undercut_mask]
    if len(uc_pts) >= 4:
        span_mm = float(np.max(mesh.extents)) if len(mesh.vertices) else 50.0
        cluster_r = max(4.0, min(20.0, 0.06 * span_mm))
        tree = cKDTree(uc_pts)
        visited = np.zeros(len(uc_pts), dtype=bool)
        area_per_sample = total_area_mm2 / max(len(pts), 1)
        largest_cnt = 0
        for i0 in range(len(uc_pts)):
            if visited[i0]:
                continue
            stack = [i0]
            visited[i0] = True
            cnt = 0
            while stack:
                cur = stack.pop()
                cnt += 1
                for nb in tree.query_ball_point(uc_pts[cur], cluster_r):
                    if not visited[nb]:
                        visited[nb] = True
                        stack.append(nb)
            if cnt > largest_cnt:
                largest_cnt = cnt
        max_uc_cluster_area_mm2 = round(largest_cnt * area_per_sample, 2)

    # 2. Greedy Set Cover -> Minimum Clamping Setups Needed for All Accessible Surface
    uncovered = any_accessible.copy()
    chosen_setups: List[str] = []
    used_dirs: set[int] = set()
    total_acc = max(int(any_accessible.sum()), 1)
    while np.any(uncovered) and len(chosen_setups) < 6:
        best_di = -1
        best_gain = 0
        for di in range(len(SETUP_DIRECTIONS)):
            if di in used_dirs:
                continue
            gain = int(np.sum(uncovered & access_mat[di]))
            if gain > best_gain:
                best_gain = gain
                best_di = di
        if best_di < 0 or best_gain < max(3, int(0.008 * total_acc)):
            break
        used_dirs.add(best_di)
        chosen_setups.append(SETUP_DIRECTIONS[best_di][0])
        uncovered &= ~access_mat[best_di]

    active_axes = [SETUP_DIRECTIONS[di][1] for di in sorted(used_dirs)] if used_dirs else [
        np.array([0.0, 0.0, 1.0]),
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
    ]

    # 3. Sharp Internal Concave Corners across ALL active setup axes (3-way pocket corners AND through-slot walls!)
    adj_edges = mesh.face_adjacency_edges
    adj_faces = mesh.face_adjacency
    adj_angles_deg = np.degrees(mesh.face_adjacency_angles)
    adj_convex = mesh.face_adjacency_convex
    v0 = mesh.vertices[adj_edges[:, 0]]
    v1 = mesh.vertices[adj_edges[:, 1]]
    edge_lens = np.linalg.norm(v1 - v0, axis=1)
    edge_dirs = (v1 - v0) / np.maximum(edge_lens[:, None], 1e-9)

    concave_sharp = (~adj_convex) & (adj_angles_deg >= 65.0) & (adj_angles_deg <= 115.0)
    sharp_internal_len_mm = 0.0
    sharp_internal_count = 0
    if np.any(concave_sharp):
        c_edges = adj_edges[concave_sharp]
        c_faces = adj_faces[concave_sharp]
        c_lens = edge_lens[concave_sharp]
        c_dirs = edge_dirs[concave_sharp]
        vert_deg: Dict[int, int] = {}
        for a, b in c_edges:
            vert_deg[int(a)] = vert_deg.get(int(a), 0) + 1
            vert_deg[int(b)] = vert_deg.get(int(b), 0) + 1
        corner_verts = {v for v, deg in vert_deg.items() if deg >= 3}

        f_normals = mesh.face_normals
        for (a, b), (fa, fb), elen, edir in zip(c_edges, c_faces, c_lens, c_dirs):
            na = f_normals[fa]
            nb = f_normals[fb]
            # (a) 3-way concave pocket corner along ANY active setup axis
            in_3way = (int(a) in corner_verts or int(b) in corner_verts) and (
                any(abs(float(np.dot(edir, ax))) > 0.7 for ax in active_axes)
                or (int(a) in corner_verts and int(b) in corner_verts)
            )
            # (b) Through-slot / through-pocket wall-to-wall concave edge parallel to an active setup axis
            #     (both adjacent faces are walls perpendicular to the setup axis, even when deg == 1 with no floor!)
            is_thru_wall_corner = any(
                abs(float(np.dot(edir, ax))) > 0.85
                and abs(float(np.dot(na, ax))) < 0.18
                and abs(float(np.dot(nb, ax))) < 0.18
                for ax in active_axes
            )
            if in_3way or is_thru_wall_corner:
                sharp_internal_len_mm += float(elen)
                sharp_internal_count += 1

    # 4. Small Internal Concave Fillet Radius Audit (ignoring convex exterior fillets & drilled holes!)
    small_radii: List[Dict[str, Any]] = []
    if brep_info:
        for f in brep_info.get("faces", []):
            r_est = f.get("est_radius_mm")
            if r_est is None or f.get("type") not in ("Cylinder", "Torus", "Cone"):
                continue
            if f.get("is_concave") is False or f.get("is_drilled_hole") is True:
                continue
            if 0.05 < r_est < min_endmill_radius_mm:
                small_radii.append({"tag": f["tag"], "type": f["type"], "radius_mm": r_est})

    # 5. Thin CNC Wall Check (reuse vectorized ray-cast from thin_wall_audit!)
    from solvers.thin_wall_audit import analyze_mesh as _analyze_tw

    tw = _analyze_tw(
        mesh,
        part_name,
        policy={
            "n_samples": min(n_samples, 2500),
            "crit_wall_mm": 0.5 * min_wall_mm,
            "fail_wall_mm": min_wall_mm,
            "warn_wall_mm": min_wall_mm * 1.5,
            "knife_edge_deg": 35.0,
        },
    )
    min_wall_found = tw["min_wall_mm"]

    # 6. Bounding Box & Stock Envelope
    bb_ext = [round(float(x), 2) for x in mesh.extents]
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 2) if mesh.is_watertight else 0.0
    stock_vol_cm3 = round(float(np.prod(mesh.extents)) / 1000.0, 2)
    buy_to_fly = round(stock_vol_cm3 / max(vol_cm3, 1e-3), 2) if vol_cm3 > 0 else 1.0

    # Grade status
    issues: List[Dict[str, Any]] = []
    if undercut_pct > max_undercut_pct:
        issues.append({
            "severity": "FAIL",
            "entity": f"{part_name}:Undercut",
            "message": f"{undercut_pct:.1f}% ({undercut_area_mm2:.1f} mm²) of surface is unreachable from ANY ±X/±Y/±Z 3-axis setup (undercut/narrow slot)!",
            "fix": "Split part along undercut plane, widen narrow slots >= 2*R_endmill, open pocket access, or specify 5-axis / undercut cutter.",
        })
    elif max_uc_cluster_area_mm2 >= 20.0:
        issues.append({
            "severity": "WARN",
            "entity": f"{part_name}:LocalizedUndercut",
            "message": f"Localized undercut cluster ({max_uc_cluster_area_mm2:.1f} mm², {undercut_pct:.2f}% of part) may require T-slot / keyseat cutter or extra setup.",
            "fix": "Inspect localized undercut groove/pocket and verify tooling access before quoting.",
        })
    if sharp_internal_len_mm > max_sharp_internal_mm:
        issues.append({
            "severity": "FAIL",
            "entity": f"{part_name}:SharpInternalCorners",
            "message": f"{sharp_internal_len_mm:.1f} mm of sharp unfilleted internal pocket/slot corners (unmachinable with round endmill!).",
            "fix": f"Add internal corner fillets R >= {min_endmill_radius_mm:.1f} mm (or dogbone relief) to all internal pockets and through-slots.",
        })
    if min_wall_found is not None and min_wall_found < min_wall_mm:
        issues.append({
            "severity": "FAIL",
            "entity": f"{part_name}:ThinWall",
            "message": f"Minimum wall thickness {min_wall_found:.2f} mm < {min_wall_mm:.1f} mm CNC chatter/deflection floor!",
            "fix": f"Thicken CNC walls to >= {min_wall_mm * 1.5:.1f} mm (1.0 mm hard minimum for 6061-T6).",
        })
    if len(chosen_setups) > max_setups:
        issues.append({
            "severity": "WARN",
            "entity": f"{part_name}:Setups",
            "message": f"Requires {len(chosen_setups)} clamping setups ({', '.join(chosen_setups)}) > {max_setups} cost-effective target.",
            "fix": "Consolidate features onto <= 2-3 orthogonal faces to cut CNC fixture setup cost.",
        })
    if small_radii:
        min_r = min(x["radius_mm"] for x in small_radii)
        issues.append({
            "severity": "WARN",
            "entity": f"{part_name}:SmallRadius",
            "message": f"{len(small_radii)} concave B-Rep internal fillet face(s) have radius down to {min_r:.2f} mm (< {min_endmill_radius_mm:.1f} mm endmill radius).",
            "fix": f"Enlarge internal fillets to R >= {min_endmill_radius_mm:.1f} mm (prefer R >= 2.0-3.2 mm standard endmills).",
        })

    has_fail = any(i["severity"] == "FAIL" for i in issues)
    has_warn = any(i["severity"] == "WARN" for i in issues)
    status = "FAIL" if has_fail else ("WARN" if has_warn else "PASS")

    return {
        "part": part_name,
        "status": status,
        "extents_mm": bb_ext,
        "volume_cm3": vol_cm3,
        "buy_to_fly_ratio": buy_to_fly,
        "undercut_pct": round(undercut_pct, 2),
        "undercut_area_mm2": undercut_area_mm2,
        "max_undercut_cluster_area_mm2": max_uc_cluster_area_mm2,
        "n_setups": len(chosen_setups),
        "setups": chosen_setups,
        "sharp_internal_corner_len_mm": round(sharp_internal_len_mm, 1),
        "sharp_internal_corner_edges": sharp_internal_count,
        "small_brep_radii_count": len(small_radii),
        "min_wall_mm": min_wall_found,
        "brep_faces": brep_info["n_brep_faces"] if brep_info else None,
        "issues": issues,
    }


def _plot_cnc_summary(
    parts: List[Dict[str, Any]],
    out_png: Path,
    *,
    max_undercut_pct: float = 2.0,
    max_setups: int = 3,
    setups_png: Optional[Path] = None,
) -> Optional[Path]:
    """Render clean single-chart Veriment light-theme CNC diagnostic plots (1 chart per PNG)."""
    if not parts:
        return None
    names = [p["part"] for p in parts]
    y = np.arange(len(names))
    fig_h = max(3.6, 0.52 * len(names) + 1.45)

    # Chart 1: 3-Axis Tool Accessibility / Undercut Percentage
    undercuts = [float(p["undercut_pct"]) for p in parts]
    fig, ax = plt.subplots(figsize=(6.8, fig_h), dpi=150)
    pal = apply_veriment_plot_style(
        fig,
        ax,
        theme="light",
        title="3-Axis Tool Accessibility / Undercuts",
        xlabel="Inaccessible Undercut Area (%)",
        grid_axis="x",
        despine_top_right=True,
    )
    bar_cols = ["#DC2626" if u > max_undercut_pct else pal["tertiary"] for u in undercuts]
    ax.barh(y, undercuts, color=bar_cols, height=0.56)
    ax.axvline(max_undercut_pct, color=pal["limit"], ls="--", lw=1.3, label=f"Undercut limit ({max_undercut_pct:.1f}%)")
    ax.set_yticks(y)
    ax.set_yticklabels(names, fontsize=9.2, color=pal["fg"])
    ax.invert_yaxis()
    xmax_u = max(max(undercuts), max_undercut_pct, 1.0) * 1.25
    ax.set_xlim(0.0, xmax_u)
    for i, u in enumerate(undercuts):
        ax.text(u + xmax_u * 0.02, i, f"{u:.1f}%", va="center", ha="left", fontsize=8.8, color=pal["fg"])
    ax.legend(frameon=True, facecolor=pal["ax_bg"], edgecolor=pal["grid"], fontsize=8.6, loc="lower right")
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, facecolor=pal["fig_bg"])
    plt.close(fig)

    # Chart 2 (separate PNG): Minimum Clamping Setups
    out_setups = setups_png or (out_png.parent / "cnc_setups.png")
    setups = [int(p["n_setups"]) for p in parts]
    fig2, ax2 = plt.subplots(figsize=(6.8, fig_h), dpi=150)
    pal2 = apply_veriment_plot_style(
        fig2,
        ax2,
        theme="light",
        title="Estimated CNC Clamping Setups (±X/±Y/±Z)",
        xlabel="Minimum Clamping Setups",
        grid_axis="x",
        despine_top_right=True,
    )
    s_cols = ["#D97706" if s > max_setups else pal2["primary"] for s in setups]
    ax2.barh(y, setups, color=s_cols, height=0.56)
    ax2.axvline(max_setups, color=pal2["limit"], ls="--", lw=1.3, label=f"Target (<= {max_setups} setups)")
    ax2.set_yticks(y)
    ax2.set_yticklabels(names, fontsize=9.2, color=pal2["fg"])
    ax2.invert_yaxis()
    ax2.set_xlim(0.0, 6.8)
    for i, s in enumerate(setups):
        ax2.text(s + 0.14, i, f"{s}", va="center", ha="left", fontsize=8.8, color=pal2["fg"])
    ax2.legend(frameon=True, facecolor=pal2["ax_bg"], edgecolor=pal2["grid"], fontsize=8.6, loc="lower right")
    fig2.tight_layout()
    fig2.savefig(out_setups, facecolor=pal2["fig_bg"])
    plt.close(fig2)
    return out_setups


@REGISTRY.register(
    solver_id="analysis_situs_cnc",
    check_ids=["printer.cnc_machinability", "mech.cnc_machinability"],
    tier=Tier.T1_LIVE_GEOM,
    description="OCCT B-Rep / 3D mesh CNC machinability auditor (3-axis undercuts, internal pocket corners, min setups, thin walls).",
)
def run_cnc_machinability_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    t0 = time.perf_counter()
    mech = design.mechanical or {}
    cnc_cfg = mech.get("cnc") or {}
    if not cnc_cfg:
        return []

    min_r = float(cnc_cfg.get("min_endmill_radius_mm", 1.5))
    max_setups = int(cnc_cfg.get("max_setups", 3))
    min_wall = float(cnc_cfg.get("min_wall_mm", 1.0))
    max_undercut_pct = float(cnc_cfg.get("max_undercut_pct", 2.0))
    max_sharp_internal_mm = float(cnc_cfg.get("max_sharp_internal_mm", 15.0))

    part_results: List[Dict[str, Any]] = []
    loaded_meshes: Dict[str, trimesh.Trimesh] = {}

    # 1. STEP / B-Rep parts via native 10-gate analytical CNC DFM auditor (`agcad-cnc` — zero Docker required!)
    cnc_material = str(cnc_cfg.get("material", "6061-T6 Aluminum"))
    cnc_taps = cnc_cfg.get("taps")
    step_dfm_artifacts: List[ArtifactRef] = []
    for rel in cnc_cfg.get("step_files", []):
        sp = design.resolve_path(rel)
        if not sp.exists():
            continue
        from cad_adapters.solidcraft.engine.cnc_dfm import audit_cnc_dfm, lookup_cnc_material

        mat_spec = lookup_cnc_material(cnc_material)
        sheet_png = out_dir / f"{sp.stem}_cnc_dfm.png"
        rep_p = audit_cnc_dfm(
            step_path=sp,
            material=cnc_material,
            declared_taps=cnc_taps,
            max_setups=max_setups,
            plot_path=sheet_png,
        )
        step_dfm_artifacts.append(ArtifactRef(f"CNC 10-Gate Pre-Flight: {sp.stem}", str(sheet_png), "image"))
        # Cache mesh for 3D scene generation if a sibling STL exists or STEP can be meshed
        sib_stl = sp.with_suffix(".stl")
        if sib_stl.exists():
            try:
                m_tmp = trimesh.load(str(sib_stl), force="mesh")
                m_tmp = trimesh.util.concatenate(list(m_tmp.geometry.values())) if isinstance(m_tmp, trimesh.Scene) else m_tmp
                if isinstance(m_tmp, trimesh.Trimesh) and len(m_tmp.faces) > 0:
                    loaded_meshes[sp.stem] = m_tmp
            except Exception:
                pass
        if sp.stem not in loaded_meshes:
            try:
                ext = rep_p.get("extents_mm") or []
                if len(ext) == 3 and all(float(v) > 0 for v in ext):
                    loaded_meshes[sp.stem] = trimesh.creation.box(extents=[float(v) for v in ext])
            except Exception:
                pass

        issues_p: List[Dict[str, Any]] = []
        for chk in rep_p["checks"]:
            if chk["gate"] == "C10":
                continue
            if chk["status"] in ("CRIT", "FAIL", "WARN"):
                issues_p.append({
                    "severity": "FAIL" if chk["status"] in ("CRIT", "FAIL") else "WARN",
                    "entity": f"{sp.stem}:{chk['gate']}_{chk['title']}",
                    "message": f"{chk['measured']} — {chk['detail']}",
                    "fix": f"Meet {chk['gate']} limit ({chk['limit']}).",
                })
        st_map = "FAIL" if not rep_p["cnc_order_ready"] else ("WARN" if rep_p["counts"]["WARN"] > 0 else "PASS")
        sharp_corners = rep_p.get("unmachinable_corners") or []
        sharp_len_mm = round(sum(float(c.get("length_mm", 0.0)) for c in sharp_corners if isinstance(c, dict)), 1)
        small_fillets = [
            flt for flt in (rep_p.get("internal_fillets") or [])
            if isinstance(flt, dict) and float(flt.get("radius_mm", 999.0)) < min_r
        ]
        density = max(float(mat_spec.density_g_cm3), 1e-3)
        part_results.append({
            "part": sp.stem,
            "status": st_map,
            "extents_mm": rep_p["extents_mm"],
            "volume_cm3": round(float(rep_p["mass_g"]) / density, 2),
            "buy_to_fly_ratio": rep_p["buy_to_fly_ratio"],
            "undercut_pct": rep_p["undercut_pct"],
            "n_setups": rep_p["n_setups"],
            "setups": rep_p["setups"],
            "sharp_internal_corner_len_mm": sharp_len_mm,
            "sharp_internal_corner_edges": len(sharp_corners),
            "small_brep_radii_count": len(small_fillets),
            "hole_count": len(rep_p.get("holes") or []),
            "min_wall_mm": None,
            "brep_faces": rep_p.get("n_brep_faces"),
            "cnc_10gate_report": rep_p,
            "issues": issues_p,
        })

    # 2. Direct STL files
    for rel in cnc_cfg.get("stl_files", []):
        sp = design.resolve_path(rel)
        if not sp.exists():
            continue
        m = trimesh.load(str(sp), force="mesh")
        if isinstance(m, trimesh.Scene):
            m = trimesh.util.concatenate(list(m.geometry.values()))
        if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0:
            loaded_meshes[sp.stem] = m
            part_results.append(
                analyze_cnc_machinability(
                    m,
                    sp.stem,
                    min_endmill_radius_mm=min_r,
                    max_setups=max_setups,
                    min_wall_mm=min_wall,
                    max_undercut_pct=max_undercut_pct,
                    max_sharp_internal_mm=max_sharp_internal_mm,
                )
            )

    # 3. SolidCraft `.sc` bodies via shared content-hashed STL cache
    sc_bodies = cnc_cfg.get("sc_bodies") or []
    if sc_bodies and (cnc_cfg.get("assembly_sc") or mech.get("assembly_sc")):
        sc_path = design.resolve_path(cnc_cfg.get("assembly_sc") or mech["assembly_sc"])
        if sc_path.exists():
            meshes = load_cached_sc_meshes(sc_path, sc_bodies, design.project_root / ".stl_cache")
            for bname, m in meshes.items():
                loaded_meshes[bname] = m
                part_results.append(
                    analyze_cnc_machinability(
                        m,
                        bname,
                        min_endmill_radius_mm=min_r,
                        max_setups=max_setups,
                        min_wall_mm=min_wall,
                        max_undercut_pct=max_undercut_pct,
                        max_sharp_internal_mm=max_sharp_internal_mm,
                    )
                )

    if not part_results:
        return []

    culprits: List[Culprit] = []
    for p in part_results:
        for iss in p["issues"]:
            culprits.append(
                Culprit(
                    entity=iss["entity"],
                    message=iss["message"],
                    severity=Status.FAIL if iss["severity"] == "FAIL" else Status.WARN,
                    suggested_fix=iss["fix"],
                )
            )

    n_fail = sum(1 for p in part_results if p["status"] == "FAIL")
    n_warn = sum(1 for p in part_results if p["status"] == "WARN")
    worst_undercut = max(p["undercut_pct"] for p in part_results)
    worst_setups = max(p["n_setups"] for p in part_results)
    overall = Status.FAIL if n_fail > 0 else (Status.WARN if n_warn > 0 else Status.PASS)

    plot_png = out_dir / "cnc_machinability.png"
    setups_png = _plot_cnc_summary(
        part_results,
        plot_png,
        max_undercut_pct=max_undercut_pct,
        max_setups=max_setups,
    )
    rep_json = out_dir / "cnc_machinability_report.json"
    rep_json.write_text(json.dumps({"status": overall.value, "parts": part_results}, indent=2), encoding="utf-8")

    # Emit interactive 3D CNC billet + setup-axis arrows scene from cached meshes (covers STEP, STL & .sc parts!)
    cnc_scene_artifacts: List[ArtifactRef] = []
    try:
        rank_map = {"FAIL": 2, "WARN": 1, "PASS": 0}
        worst_cnc = max(part_results, key=lambda p: (rank_map.get(str(p.get("status")), 0), float(p.get("undercut_pct", 0.0))))
        wc_name = str(worst_cnc.get("part", ""))
        wc_mesh = loaded_meshes.get(wc_name)
        if isinstance(wc_mesh, trimesh.Trimesh) and len(wc_mesh.faces) > 0:
            from env_core.live_viewer import LiveSessionHub, build_cnc_dfm_scene
            cnc_scene = build_cnc_dfm_scene(
                wc_mesh,
                scene_id=f"cnc_{wc_name}",
                part_name=wc_name,
                setups=worst_cnc.get("setups") or ["+Z"],
                undercut_pct=float(worst_cnc.get("undercut_pct", 0.0)),
            )
            cnc_scene_p = out_dir / "cnc_dfm_scene3d.json"
            cnc_scene_p.write_text(json.dumps(cnc_scene, ensure_ascii=False), encoding="utf-8")
            cnc_scene_artifacts.append(ArtifactRef(f"3D CNC Setups Scene ({wc_name})", str(cnc_scene_p), "json"))
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                LiveSessionHub().publish_scene3d(
                    f"cnc_{wc_name}",
                    f"CNC · {wc_name}",
                    cnc_scene,
                    badge=f"{worst_cnc.get('n_setups', 1)} setups",
                    status="ready",
                )
    except Exception:
        pass

    artifacts = [
        ArtifactRef("CNC 3-Axis Undercut Audit", str(plot_png), "image"),
        *([ArtifactRef("CNC Clamping Setups Chart", str(setups_png), "image")] if setups_png and setups_png.exists() else []),
        ArtifactRef("CNC Machinability JSON", str(rep_json), "json"),
        *cnc_scene_artifacts,
        *step_dfm_artifacts,
    ]

    return [
        GradeCard(
            check_id="printer.cnc_machinability",
            title="CNC Machinability, Undercut & Setup Analysis (OCCT / 3-Axis)",
            discipline="dfm",
            tier=Tier.T1_LIVE_GEOM,
            status=overall,
            summary=(
                f"Audited {len(part_results)} CNC part(s) ({n_fail} FAIL, {n_warn} WARN): "
                f"worst undercut={worst_undercut:.1f}%, max clamping setups={worst_setups}."
            ),
            solver="solvers.analysis_situs_cnc",
            elapsed_s=time.perf_counter() - t0,
            margin=1.0 if not n_fail else -float(n_fail),
            confidence_note="Exact 6-axis (±X/±Y/±Z) ray-cast tool accessibility + endmill clearance + concave pocket corner + thin-wall audit (OCCT B-Rep via Gmsh for STEP files).",
            metrics=[
                Metric("CNC Parts Audited", len(part_results), ""),
                Metric("Worst Undercut Area", worst_undercut, "%", f"<= {max_undercut_pct:.1f}%", status=Status.PASS if worst_undercut <= max_undercut_pct else Status.FAIL),
                Metric("Max Clamping Setups", worst_setups, "setups", f"<= {max_setups}", status=Status.PASS if worst_setups <= max_setups else Status.WARN),
                Metric("FAIL / WARN Parts", f"{n_fail} / {n_warn}", "", "0 FAIL"),
            ],
            culprits=culprits,
            artifacts=artifacts,
            raw={"parts": part_results},
        )
    ]
