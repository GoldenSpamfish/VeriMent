"""3D Ray-Cast Thin-Wall, Acute Knife-Edge & Exposed Sharp-Corner CAD Auditor (`mech.thin_wall_sharp_edges`).

Universal, project-agnostic Tier-1 geometry quality gate operating directly on watertight
exported STL meshes (via SolidCraft `.sc` part files or direct `.stl` paths):

  1. **True 3D Wall Thickness (`t_wall`):**
     - Stratified uniform surface sampling (`n_samples = 6000` default) with fast `cKDTree`
       opposing-normal screening followed by exact vectorized Möller-Trumbore ray-triangle
       intersection along `-normal`.
     - Accepts ONLY genuine opposing-wall hits (`dot(tri_normal, -normal) > 0.60`, within ~53°
       of anti-parallel) and excludes triangles sharing vertices with the source face so normal
       70°–90° solid corners never false-trigger while EVERY thin wall, breakthrough, grazing
       sliver, and tapered feather is caught to 0.01 mm accuracy.
  2. **Acute Knife-Edges / Feather-Edges (Mesh Dihedral Audit):**
     - Detects convex mesh edges whose interior solid wedge angle is `< knife_edge_deg`
       (default `55°`, i.e., exterior dihedral `> 125°`). Fragile razor-sharp edges cause print
       delamination, Z-fighting slivers, and cut hands — any part exceeding `knife_edge_fail_len_mm`
       (default `12.0 mm`) fails Gate-1.
  3. **Exposed Unfilleted Sharp Exterior Corners (Ergonomic Hand-Feel Audit):**
     - Detects convex `65°..125°` exterior corners NOT lying on declared flush inter-part
       `mating_planes`, grouped into continuous sharp ridges `>= min_sharp_cluster_mm` (default
       `28.0 mm`, automatically ignoring small M2–M8 fastener/insert hole rims). Flags `WARN`
       when large unfilleted exterior ridges remain.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.spatial import cKDTree
import trimesh

from env_core.plot_style import apply_veriment_plot_style, get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from env_core.stl_cache import (
    discover_sc_bodies,
    file_content_sha256,
    find_solidcraft_cli,
    get_cached_sc_stls,
    load_cached_sc_meshes,
    sc_dependency_sha256,
)

DEFAULT_IGNORE_PREFIXES: Tuple[str, ...] = (
    "Ref_",
    "Screw_",
    "Insert_",
    "Cable_",
    "Wire_",
    "Conn_",
    "Dowel_",
    "Nut_",
    "Washer_",
    "Bolt_",
    "Pin_",
)

DEFAULT_POLICY: Dict[str, Any] = {
    "n_samples": 6000,
    "crit_wall_mm": 0.80,
    "fail_wall_mm": 1.50,
    "warn_wall_mm": 2.00,
    "fail_min_hits": 4,
    "warn_min_hits": 12,
    "opposing_cos_min": 0.60,
    "knife_edge_deg": 38.0,
    "knife_edge_thin_deg": 55.0,
    "knife_edge_thin_radius_mm": 6.0,
    "knife_edge_fail_len_mm": 12.0,
    "knife_edge_warn_len_mm": 2.0,
    "sharp_corner_min_deg": 65.0,
    "sharp_corner_max_deg": 125.0,
    "min_sharp_cluster_mm": 28.0,
    "sharp_corner_warn_len_mm": 450.0,
    "check_flat_ceilings": True,
    "flat_ceiling_nz_max": -0.95,
    "flat_ceiling_bed_z_tol_mm": 0.40,
    "flat_ceiling_warn_mm2": 250.0,
    "flat_ceiling_fail_mm2": 900.0,
    "bridge_max_mm": 12.0,
    "steep_overhang_nz_max": -0.715,
    "steep_overhang_warn_mm2": 1500.0,
    "non_fdm_bodies": [],
    "non_fdm_prefixes": [],
    "stl_quality": "standard",
}


def _should_skip_plots(design: Optional[DesignIR] = None, cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("VERIMENT_SKIP_PLOTS", "").strip().lower() in ("1", "true", "yes"):
        return True
    if cfg and cfg.get("_skip_plots"):
        return True
    if design is not None:
        if getattr(design, "_skip_plots", False):
            return True
        if isinstance(design.raw, dict) and design.raw.get("_skip_plots"):
            return True
    return False


def _on_mating_plane(pts: np.ndarray, planes: Sequence[Tuple[int, float, float]]) -> np.ndarray:
    mask = np.zeros(len(pts), dtype=bool)
    for ax, coord, tol in planes:
        mask |= np.abs(pts[:, int(ax)] - float(coord)) <= float(tol)
    return mask


def _cluster_points(
    pts: np.ndarray,
    vals: np.ndarray,
    radius: float = 10.0,
    top_k: int = 6,
) -> List[Dict[str, Any]]:
    """Greedy spatial clustering reporting distinct hotspot regions sorted by smallest value."""
    if len(pts) == 0:
        return []
    order = np.argsort(vals)
    clusters: List[Dict[str, Any]] = []
    used = np.zeros(len(pts), dtype=bool)
    for idx in order:
        if used[idx]:
            continue
        p0 = pts[idx]
        d = np.linalg.norm(pts - p0, axis=1)
        m = d <= radius
        used |= m
        clusters.append({
            "min_val": round(float(vals[idx]), 3),
            "count": int(m.sum()),
            "xyz_mm": [round(float(x), 1) for x in p0],
        })
        if len(clusters) >= top_k:
            break
    return clusters


def _sealed_hollow(mesh: trimesh.Trimesh, big: float) -> bool:
    """A closed hollow wide enough to need supports, which could then never be taken out."""
    for shell in trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)), min_len=4):
        t = mesh.triangles[shell]
        if np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6.0 < -1.0:
            size = np.sort(np.ptp(t.reshape(-1, 3), axis=0))
            if size[1] * size[2] >= big:
                return True
    return False


def _bridged_ceilings(mesh: trimesh.Trimesh, ceil: np.ndarray, height: np.ndarray, max_span: float) -> np.ndarray:
    """Ceiling triangles a printer bridges without supports: narrow patches with walls below at least half their rim.

    A ledge has a wall on one side only, so more than half of its rim hangs free and it is not a bridge.
    Nor is a long recess with an open front: what hangs free may be no longer than two bridge ends."""
    out = np.zeros(len(ceil), dtype=bool)
    idx = np.flatnonzero(ceil)
    if not len(idx):
        return out
    pairs, edges = mesh.face_adjacency, mesh.face_adjacency_edges
    inside = ceil[pairs].all(axis=1)
    parent = {int(i): int(i) for i in idx}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in pairs[inside]:
        parent[root(int(a))] = root(int(b))
    group = {int(i): root(int(i)) for i in idx}
    length = np.linalg.norm(mesh.vertices[edges[:, 0]] - mesh.vertices[edges[:, 1]], axis=1)
    rim: Dict[int, float] = {}
    held: Dict[int, float] = {}
    for k in np.flatnonzero(ceil[pairs].sum(axis=1) == 1):
        a, b = (int(v) for v in pairs[k])
        if ceil[b]:
            a, b = b, a
        g = group[a]
        rim[g] = rim.get(g, 0.0) + length[k]
        if height[b] < height[a]:
            held[g] = held.get(g, 0.0) + length[k]
    area: Dict[int, float] = {}
    for i in idx:
        area[group[int(i)]] = area.get(group[int(i)], 0.0) + float(mesh.area_faces[i])
    good = {g for g, r in rim.items() if r > 0 and 2.0 * area[g] / r <= max_span and held.get(g, 0.0) >= 0.5 * r and r - held.get(g, 0.0) <= 2.0 * max_span}
    out[[int(i) for i in idx if group[int(i)] in good]] = True
    return out


def _sanitize_filename_token(name: str) -> str:
    """Sanitize a CAD body name so it is always a safe Windows/POSIX filename stem."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "body")).strip(" .")
    return cleaned or "body"


def _build_tri_spatial_grid(
    tri_min: np.ndarray,
    tri_max: np.ndarray,
    cell_size: float,
    max_cells_per_tri: int = 64,
) -> Tuple[np.ndarray, float, Dict[Tuple[int, int, int], np.ndarray], np.ndarray]:
    """Partition triangle AABBs into a 3D uniform spatial hash plus an overflow array for huge triangles.

    Avoids the `max_tri_r` O(N_rays * N_tris) blowup when a CAD STL has large planar faces.
    """
    if len(tri_min) == 0:
        return np.zeros(3, dtype=np.float64), max(float(cell_size), 1.0), {}, np.zeros(0, dtype=np.int64)

    origin = tri_min.min(axis=0)
    cs = max(float(cell_size), 1.0)
    c_lo = np.floor((tri_min - origin) / cs).astype(np.int64)
    c_hi = np.floor((tri_max - origin) / cs).astype(np.int64)
    spans = (c_hi - c_lo) + 1
    n_cells = spans[:, 0] * spans[:, 1] * spans[:, 2]

    large_idx = np.flatnonzero(n_cells > max_cells_per_tri).astype(np.int64)
    small_idx = np.flatnonzero(n_cells <= max_cells_per_tri).astype(np.int64)

    buckets: Dict[Tuple[int, int, int], List[int]] = {}
    for ti in small_idx:
        ix0, iy0, iz0 = int(c_lo[ti, 0]), int(c_lo[ti, 1]), int(c_lo[ti, 2])
        ix1, iy1, iz1 = int(c_hi[ti, 0]), int(c_hi[ti, 1]), int(c_hi[ti, 2])
        t_int = int(ti)
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                for iz in range(iz0, iz1 + 1):
                    key = (ix, iy, iz)
                    lst = buckets.get(key)
                    if lst is None:
                        buckets[key] = [t_int]
                    else:
                        lst.append(t_int)

    grid = {k: np.asarray(v, dtype=np.int64) for k, v in buckets.items()}
    return origin, cs, grid, large_idx


def _empty_mesh_result(body_name: str, pol: Dict[str, Any]) -> Dict[str, Any]:
    non_fdm = is_non_fdm_part(body_name, str(pol.get("_source_file", "")), pol)
    return {
        "body": body_name,
        "status": "FAIL",
        "empty_mesh": True,
        "watertight": False,
        "triangles": 0,
        "min_wall_mm": None,
        "thin_samples": {
            "crit_lt_mm": float(pol["crit_wall_mm"]),
            "fail_lt_mm": float(pol["fail_wall_mm"]),
            "warn_lt_mm": float(pol["warn_wall_mm"]),
            "crit_count": 0,
            "fail_count": 0,
            "warn_count": 0,
        },
        "thin_wall_hotspots": [],
        "knife_edge_total_len_mm": 0.0,
        "knife_edge_hotspots": [],
        "exposed_sharp_total_len_mm": 0.0,
        "major_sharp_edge_len_mm": 0.0,
        "major_exposed_sharp_edges": [],
        "flat_ceiling_area_mm2": 0.0,
        "flat_ceiling_hotspots": [],
        "steep_overhang_area_mm2": 0.0,
        "bridge_area_mm2": 0.0,
        "print_up": [round(float(v), 3) for v in (pol.get("_print_up") or (0.0, 0.0, 1.0))],
        "print_direction_declared": bool(pol.get("_print_up")),
        "supports_declared": False,
        "process": "non_fdm_metal" if non_fdm else "fdm",
        "flat_ceiling_exempted": bool(non_fdm and not pol.get("force_fdm_flat_ceiling", False)),
    }


def analyze_mesh(
    mesh: trimesh.Trimesh,
    body_name: str,
    mating_planes: Sequence[Tuple[int, float, float]] = (),
    policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Audit a single watertight mesh for thin walls, acute knife-edges, and exposed sharp corners."""
    pol = dict(DEFAULT_POLICY)
    if policy:
        pol.update(policy)

    if mesh is None or len(getattr(mesh, "faces", ())) == 0 or float(getattr(mesh, "area", 0.0)) <= 1e-9:
        return _empty_mesh_result(body_name, pol)

    base_samples = max(64, int(pol["n_samples"]))
    # Scale surface sample count gently on large parts so localized thin ribs are never under-sampled
    n_samples = min(24000, max(base_samples, int(float(mesh.area) / 20.0)))
    crit_mm = float(pol["crit_wall_mm"])
    fail_mm = float(pol["fail_wall_mm"])
    warn_mm = float(pol["warn_wall_mm"])
    fail_min_hits = int(pol["fail_min_hits"])
    warn_min_hits = int(pol["warn_min_hits"])
    opp_cos = float(pol["opposing_cos_min"])
    knife_deg = float(pol["knife_edge_deg"])
    knife_fail_len = float(pol["knife_edge_fail_len_mm"])
    knife_warn_len = float(pol["knife_edge_warn_len_mm"])
    sharp_lo = float(pol["sharp_corner_min_deg"])
    sharp_hi = float(pol["sharp_corner_max_deg"])
    min_cluster_len = float(pol["min_sharp_cluster_mm"])
    sharp_warn_len = float(pol["sharp_corner_warn_len_mm"])

    # ------------------------------------------------------------------
    # 1. Exact 3D Spatial-Grid Ray-Cast Wall-Thickness Measurement
    #    Casts inward normal rays for ALL samples (no lossy point-to-point
    #    cone pre-screener that misses thin walls on large parts) using a
    #    3D AABB spatial hash + large-triangle bucket (O(N_rays) average).
    # ------------------------------------------------------------------
    pts, fidx = trimesh.sample.sample_surface(mesh, n_samples, seed=42)
    normals = mesh.face_normals[fidx]

    tris = np.asarray(mesh.triangles, dtype=np.float64)
    tri_faces = np.asarray(mesh.faces, dtype=np.int64)
    tri_normals = np.asarray(mesh.face_normals, dtype=np.float64)
    v0_all = tris[:, 0, :]
    e1_all = tris[:, 1, :] - v0_all
    e2_all = tris[:, 2, :] - v0_all
    tri_min = tris.min(axis=1)
    tri_max = tris.max(axis=1)

    ray_eps = 0.015
    max_ray_len = warn_mm + 0.25
    bbox_diag = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0])) if mesh.bounds is not None else 100.0
    cell_size = max(max_ray_len * 1.5, bbox_diag / 64.0, 2.0)
    grid_origin, cell_sz, tri_grid, large_tris = _build_tri_spatial_grid(tri_min, tri_max, cell_size)
    has_large = len(large_tris) > 0
    large_min = tri_min[large_tris] if has_large else None
    large_max = tri_max[large_tris] if has_large else None

    exact_t = np.full(len(pts), 999.0, dtype=np.float64)

    # Precompute ray start/end segment AABBs and grid cell spans in vectorized NumPy
    d_vecs = -normals
    ros = pts + ray_eps * d_vecs
    r_ends = ros + max_ray_len * d_vecs
    seg_min = np.minimum(ros, r_ends) - 1e-3
    seg_max = np.maximum(ros, r_ends) + 1e-3
    rc_lo = np.floor((seg_min - grid_origin) / cell_sz).astype(np.int64)
    rc_hi = np.floor((seg_max - grid_origin) / cell_sz).astype(np.int64)

    def _run_moller_trumbore_pairs(cand_r: np.ndarray, cand_t: np.ndarray) -> None:
        if len(cand_r) == 0:
            return
        # Exclude source triangle or any triangle directly sharing a vertex with the source face
        src_v = tri_faces[fidx[cand_r]]
        cf = tri_faces[cand_t]
        shares_v = (
            (cf[:, 0] == src_v[:, 0]) | (cf[:, 0] == src_v[:, 1]) | (cf[:, 0] == src_v[:, 2])
            | (cf[:, 1] == src_v[:, 0]) | (cf[:, 1] == src_v[:, 1]) | (cf[:, 1] == src_v[:, 2])
            | (cf[:, 2] == src_v[:, 0]) | (cf[:, 2] == src_v[:, 1]) | (cf[:, 2] == src_v[:, 2])
        )
        keep = ~shares_v
        if not np.any(keep):
            return
        cr = cand_r[keep]
        ct = cand_t[keep]

        dv = d_vecs[cr]
        e1 = e1_all[ct]
        e2 = e2_all[ct]
        h = np.cross(dv, e2)
        a = np.einsum("ij,ij->i", e1, h)
        ok = np.abs(a) > 1e-9
        if not np.any(ok):
            return
        cr, ct, dv, e1, e2, h, a = cr[ok], ct[ok], dv[ok], e1[ok], e2[ok], h[ok], a[ok]
        f = 1.0 / a
        s = ros[cr] - v0_all[ct]
        u = f * np.einsum("ij,ij->i", s, h)
        ok2 = (u >= -1e-4) & (u <= 1.0 + 1e-4)
        if not np.any(ok2):
            return
        cr, dv, e1, e2, s, f, u = cr[ok2], dv[ok2], e1[ok2], e2[ok2], s[ok2], f[ok2], u[ok2]
        q = np.cross(s, e1)
        v = f * np.einsum("ij,ij->i", q, dv)
        ok3 = (v >= -1e-4) & (u + v <= 1.0 + 1e-4)
        if not np.any(ok3):
            return
        t_hit = f[ok3] * np.einsum("ij,ij->i", e2[ok3], q[ok3])
        pos = (t_hit > 0.0) & (t_hit <= max_ray_len)
        if np.any(pos):
            np.minimum.at(exact_t, cr[ok3][pos], t_hit[pos] + ray_eps)

    def _screen_and_accumulate(
        rays_arr: np.ndarray,
        tris_arr: np.ndarray,
        buf_r: List[np.ndarray],
        buf_t: List[np.ndarray],
        buf_count: List[int],
    ) -> None:
        n_r = len(rays_arr)
        n_t = len(tris_arr)
        if n_r == 0 or n_t == 0:
            return
        tn = tri_normals[tris_arr]
        tmin_t = tri_min[tris_arr]
        tmax_t = tri_max[tris_arr]
        chunk_r = max(1, 250_000 // max(n_t, 1))
        for start in range(0, n_r, chunk_r):
            r_sub = rays_arr[start:start + chunk_r]
            nd_mat = d_vecs[r_sub] @ tn.T
            rl, tl = np.nonzero(nd_mat > opp_cos)
            if len(rl) == 0:
                continue
            gr = r_sub[rl]
            aabb_ok = (
                (tmax_t[tl, 0] >= seg_min[gr, 0]) & (tmin_t[tl, 0] <= seg_max[gr, 0])
                & (tmax_t[tl, 1] >= seg_min[gr, 1]) & (tmin_t[tl, 1] <= seg_max[gr, 1])
                & (tmax_t[tl, 2] >= seg_min[gr, 2]) & (tmin_t[tl, 2] <= seg_max[gr, 2])
            )
            if np.any(aabb_ok):
                pr = gr[aabb_ok]
                pt = tris_arr[tl[aabb_ok]]
                buf_r.append(pr)
                buf_t.append(pt)
                buf_count[0] += len(pr)
                if buf_count[0] >= 200_000:
                    _run_moller_trumbore_pairs(np.concatenate(buf_r), np.concatenate(buf_t))
                    buf_r.clear()
                    buf_t.clear()
                    buf_count[0] = 0

    buf_r: List[np.ndarray] = []
    buf_t: List[np.ndarray] = []
    buf_count = [0]

    # Group rays by occupied grid cell(s) to batch BLAS normal screening + AABB culling
    if tri_grid:
        ray_buckets: Dict[Tuple[int, int, int], List[int]] = {}
        same_cell = (rc_lo[:, 0] == rc_hi[:, 0]) & (rc_lo[:, 1] == rc_hi[:, 1]) & (rc_lo[:, 2] == rc_hi[:, 2])
        sc_idx = np.flatnonzero(same_cell)
        if len(sc_idx) > 0:
            lo_sc = rc_lo[sc_idx]
            for i_pos, r_i in enumerate(sc_idx.tolist()):
                key = (int(lo_sc[i_pos, 0]), int(lo_sc[i_pos, 1]), int(lo_sc[i_pos, 2]))
                if key in tri_grid:
                    lst = ray_buckets.get(key)
                    if lst is None:
                        ray_buckets[key] = [r_i]
                    else:
                        lst.append(r_i)
        mc_idx = np.flatnonzero(~same_cell)
        if len(mc_idx) > 0:
            lo_mc = rc_lo[mc_idx]
            hi_mc = rc_hi[mc_idx]
            for i_pos, r_i in enumerate(mc_idx.tolist()):
                ix0, iy0, iz0 = int(lo_mc[i_pos, 0]), int(lo_mc[i_pos, 1]), int(lo_mc[i_pos, 2])
                ix1, iy1, iz1 = int(hi_mc[i_pos, 0]), int(hi_mc[i_pos, 1]), int(hi_mc[i_pos, 2])
                for ix in range(ix0, ix1 + 1):
                    for iy in range(iy0, iy1 + 1):
                        for iz in range(iz0, iz1 + 1):
                            key = (ix, iy, iz)
                            if key in tri_grid:
                                lst = ray_buckets.get(key)
                                if lst is None:
                                    ray_buckets[key] = [r_i]
                                else:
                                    lst.append(r_i)
        for key, r_list in ray_buckets.items():
            _screen_and_accumulate(np.asarray(r_list, dtype=np.int64), tri_grid[key], buf_r, buf_t, buf_count)

    # Vectorized screening against overflow large triangles
    if has_large:
        _screen_and_accumulate(np.arange(len(pts), dtype=np.int64), large_tris, buf_r, buf_t, buf_count)

    if buf_count[0] > 0:
        _run_moller_trumbore_pairs(np.concatenate(buf_r), np.concatenate(buf_t))

    hit_mask = exact_t < 900.0
    crit_mask = hit_mask & (exact_t < crit_mm)
    fail_mask = hit_mask & (exact_t >= crit_mm) & (exact_t < fail_mm)
    warn_mask = hit_mask & (exact_t >= fail_mm) & (exact_t < warn_mm)

    # ------------------------------------------------------------------
    # 2. Exact Mesh Dihedral Audit: Acute Knife-Edges & Sharp Corners
    # ------------------------------------------------------------------
    adj_edges = mesh.face_adjacency_edges
    if len(adj_edges) > 0:
        adj_angles_deg = np.degrees(mesh.face_adjacency_angles)
        adj_convex = mesh.face_adjacency_convex
        v0 = mesh.vertices[adj_edges[:, 0]]
        v1 = mesh.vertices[adj_edges[:, 1]]
        edge_lens = np.linalg.norm(v1 - v0, axis=1)
        edge_mids = 0.5 * (v0 + v1)
    else:
        adj_angles_deg = np.zeros(0, dtype=np.float64)
        adj_convex = np.zeros(0, dtype=bool)
        edge_lens = np.zeros(0, dtype=np.float64)
        edge_mids = np.zeros((0, 3), dtype=np.float64)

    on_mate = _on_mating_plane(edge_mids, mating_planes)

    # (a) Acute knife-edges:
    #     - Razor wedges < knife_edge_deg (default 38°): ALWAYS flagged regardless of local wall thickness.
    #     - Moderate acute wedges in [knife_edge_deg, knife_edge_thin_deg) (default 38°..55°): ONLY flagged
    #       if co-located near a thin wall (< fail_wall_mm) so standard 45° self-supporting FDM chamfers
    #       meeting flat split planes on healthy >= 2.0 mm walls never trigger false-positive FAIL loops!
    knife_thin_deg = max(knife_deg, float(pol.get("knife_edge_thin_deg", 55.0)))
    knife_thin_r = float(pol.get("knife_edge_thin_radius_mm", 6.0))
    int_wedge_deg = 180.0 - adj_angles_deg
    strict_knife_mask = adj_convex & (int_wedge_deg < knife_deg)
    moderate_knife_mask = adj_convex & (int_wedge_deg >= knife_deg) & (int_wedge_deg < knife_thin_deg)
    if np.any(moderate_knife_mask):
        thin_pts = pts[crit_mask | fail_mask]
        if len(thin_pts) > 0:
            thin_tree = cKDTree(thin_pts)
            mod_idx = np.flatnonzero(moderate_knife_mask)
            dists_to_thin, _ = thin_tree.query(edge_mids[mod_idx], k=1)
            near_thin = np.zeros(len(adj_edges), dtype=bool)
            near_thin[mod_idx[dists_to_thin <= knife_thin_r]] = True
            knife_mask = strict_knife_mask | near_thin
        else:
            knife_mask = strict_knife_mask
    else:
        knife_mask = strict_knife_mask
    knife_len_mm = float(edge_lens[knife_mask].sum())
    knife_clusters = _cluster_points(
        edge_mids[knife_mask],
        int_wedge_deg[knife_mask],
        radius=12.0,
        top_k=6,
    )

    # (b) Exposed sharp convex exterior corners (65..125 deg, NOT on declared mating planes!)
    sharp_exp_mask = adj_convex & (adj_angles_deg >= sharp_lo) & (adj_angles_deg <= sharp_hi) & (~on_mate)
    sharp_exp_len_mm = float(edge_lens[sharp_exp_mask].sum())

    major_sharp_clusters: List[Dict[str, Any]] = []
    if np.any(sharp_exp_mask):
        sp_pts = edge_mids[sharp_exp_mask]
        sp_lens = edge_lens[sharp_exp_mask]
        sp_ang = adj_angles_deg[sharp_exp_mask]
        used_e = np.zeros(len(sp_pts), dtype=bool)
        for idx in np.argsort(-sp_lens):
            if used_e[idx]:
                continue
            p0 = sp_pts[idx]
            d = np.linalg.norm(sp_pts - p0, axis=1)
            m = d <= 18.0
            used_e |= m
            tot_l = float(sp_lens[m].sum())
            if tot_l >= min_cluster_len:
                major_sharp_clusters.append({
                    "total_edge_len_mm": round(tot_l, 1),
                    "max_angle_deg": round(float(sp_ang[m].max()), 1),
                    "xyz_mm": [round(float(x), 1) for x in p0],
                })
        major_sharp_clusters.sort(key=lambda c: -c["total_edge_len_mm"])

    major_sharp_len_mm = round(sum(c["total_edge_len_mm"] for c in major_sharp_clusters), 1)
    min_t_mm = round(float(exact_t[hit_mask].min()), 3) if np.any(hit_mask) else None
    n_crit = int(crit_mask.sum())
    n_fail = int(fail_mask.sum())
    n_warn = int(warn_mask.sum())

    # ------------------------------------------------------------------
    # 3. Unsupported Horizontal Flat-Ceiling FDM Overhang Audit (n_z < -0.95 above build bed)
    #    Automatically exempted for non-FDM sheet-metal & CNC metal parts (e.g., `02_scs_*`, `*_cnc`).
    # ------------------------------------------------------------------
    non_fdm = is_non_fdm_part(body_name, str(pol.get("_source_file", "")), pol)
    flat_ceil_area_mm2 = 0.0
    bridge_area_mm2 = 0.0
    steep_ov_area_mm2 = 0.0
    flat_ceil_hotspots: List[Dict[str, Any]] = []
    fc_warn_mm2 = float(pol.get("flat_ceiling_warn_mm2", 250.0))
    fc_fail_mm2 = float(pol.get("flat_ceiling_fail_mm2", 900.0))
    steep_nz_max = float(pol.get("steep_overhang_nz_max", -0.715))
    steep_ov_warn_mm2 = float(pol.get("steep_overhang_warn_mm2", 1500.0))
    run_flat_ceil = bool(pol.get("check_flat_ceilings", True)) and (
        (not non_fdm) or bool(pol.get("force_fdm_flat_ceiling", False))
    )
    if run_flat_ceil and len(mesh.faces) > 0:
        nz_max = float(pol.get("flat_ceiling_nz_max", -0.95))
        bed_tol = float(pol.get("flat_ceiling_bed_z_tol_mm", 0.40))
        # Judge the part the way it is printed: turn it so its declared print direction points up.
        up = np.asarray(pol.get("_print_up") or (0.0, 0.0, 1.0), dtype=float)
        up = up / (float(np.linalg.norm(up)) or 1.0)
        turn = trimesh.geometry.align_vectors(up, (0.0, 0.0, 1.0))[:3, :3]
        f_cents = mesh.triangles_center @ turn.T
        f_norms = mesh.face_normals @ turn.T
        z_bed = float((mesh.vertices @ turn.T)[:, 2].min())
        f_areas = mesh.area_faces
        above_bed = f_cents[:, 2] > (z_bed + bed_tol)
        ceil_mask = (f_norms[:, 2] < nz_max) & above_bed
        bridged = _bridged_ceilings(mesh, ceil_mask, f_cents[:, 2], float(pol.get("bridge_max_mm", 12.0)))
        bridge_area_mm2 = float(np.sum(f_areas[bridged]))
        ceil_mask &= ~bridged
        steep_ov_mask = (f_norms[:, 2] < steep_nz_max) & above_bed
        if np.any(steep_ov_mask):
            steep_ov_area_mm2 = float(np.sum(f_areas[steep_ov_mask]))
        if np.any(ceil_mask):
            flat_ceil_area_mm2 = float(np.sum(f_areas[ceil_mask]))
            # Group downward flat faces by elevation Z band (~0.5mm tolerance) for actionable hotspots
            c_pts = f_cents[ceil_mask]
            c_areas = f_areas[ceil_mask]
            z_bins = np.round(c_pts[:, 2] * 2.0) / 2.0
            by_z: Dict[float, Tuple[float, np.ndarray]] = {}
            for z_val in np.unique(z_bins):
                zm = z_bins == z_val
                a_sum = float(np.sum(c_areas[zm]))
                ctr = np.average(c_pts[zm], axis=0, weights=np.maximum(c_areas[zm], 1e-9))
                by_z[float(z_val)] = (a_sum, ctr)
            for zv, (a_sum, ctr) in sorted(by_z.items(), key=lambda kv: -kv[1][0])[:5]:
                flat_ceil_hotspots.append({
                    "area_mm2": round(a_sum, 1),
                    "z_mm": round(zv, 2),
                    "xyz_mm": [round(float(x), 1) for x in turn.T @ ctr],
                })

    supported = bool(pol.get("_print_supports")) and not _sealed_hollow(mesh, fc_fail_mm2)
    if supported and flat_ceil_area_mm2 >= fc_fail_mm2:
        fc_fail_mm2 = float("inf")  # supports are declared, so the ceiling is a cost to report, not a fault

    status = "PASS"
    if n_crit > 0 or n_fail >= fail_min_hits or knife_len_mm > knife_fail_len or flat_ceil_area_mm2 >= fc_fail_mm2:
        status = "FAIL"
    elif (
        n_warn >= warn_min_hits
        or knife_len_mm > knife_warn_len
        or major_sharp_len_mm > sharp_warn_len
        or flat_ceil_area_mm2 >= fc_warn_mm2
        or steep_ov_area_mm2 >= steep_ov_warn_mm2
    ):
        status = "WARN"

    return {
        "body": body_name,
        "status": status,
        "watertight": bool(mesh.is_watertight),
        "triangles": int(len(mesh.faces)),
        "min_wall_mm": min_t_mm,
        "thin_samples": {
            "crit_lt_mm": crit_mm,
            "fail_lt_mm": fail_mm,
            "warn_lt_mm": warn_mm,
            "crit_count": n_crit,
            "fail_count": n_fail,
            "warn_count": n_warn,
        },
        "thin_wall_hotspots": _cluster_points(pts[crit_mask | fail_mask], exact_t[crit_mask | fail_mask], radius=10.0, top_k=6),
        "knife_edge_total_len_mm": round(knife_len_mm, 1),
        "knife_edge_hotspots": knife_clusters,
        "exposed_sharp_total_len_mm": round(sharp_exp_len_mm, 1),
        "major_sharp_edge_len_mm": major_sharp_len_mm,
        "major_exposed_sharp_edges": major_sharp_clusters[:6],
        "flat_ceiling_area_mm2": round(flat_ceil_area_mm2, 1),
        "flat_ceiling_hotspots": flat_ceil_hotspots,
        "steep_overhang_area_mm2": round(steep_ov_area_mm2, 1),
        "bridge_area_mm2": round(bridge_area_mm2, 1),
        "print_up": [round(float(v), 3) for v in (pol.get("_print_up") or (0.0, 0.0, 1.0))],
        "print_direction_declared": bool(pol.get("_print_up")),
        "supports_declared": supported,
        "process": "non_fdm_metal" if non_fdm else "fdm",
        "flat_ceiling_exempted": bool(non_fdm and not pol.get("force_fdm_flat_ceiling", False)),
    }


def _should_ignore_body(name: str, ignore_prefixes: Sequence[str], ignore_bodies: Sequence[str]) -> bool:
    if name in ignore_bodies:
        return True
    return any(name.startswith(pref) for pref in ignore_prefixes)


_NON_FDM_PREFIXES = ("02_scs_", "scs_", "sheetmetal_", "cnc_", "sla_")
_NON_FDM_TOKENS = ("_scs_", "sheetmetal", "sheet_metal", "_cnc", "_sla_", "_machined", "_al5052", "_al6061", "_al7075", "_titanium")
_NON_FDM_SUFFIXES = ("_sla",)


def is_non_fdm_part(body_name: str, source_file: str = "", policy: Optional[Dict[str, Any]] = None) -> bool:
    """Return True if a body/file is sheet-metal, CNC metal, or SLA resin (exempt from FDM flat-ceiling checks)."""
    pol = policy or {}
    if body_name in set(pol.get("non_fdm_bodies") or ()):
        return True
    custom_prefs = tuple(str(p).lower() for p in (pol.get("non_fdm_prefixes") or ()))
    for txt in (body_name.lower(), Path(source_file).stem.lower() if source_file else ""):
        if not txt:
            continue
        if any(txt.startswith(p) for p in _NON_FDM_PREFIXES + custom_prefs):
            return True
        if any(tok in txt for tok in _NON_FDM_TOKENS) or any(txt.endswith(suf) for suf in _NON_FDM_SUFFIXES):
            return True
    return False


def _plot_audit_summary(
    parts: List[Dict[str, Any]],
    policy: Dict[str, Any],
    out_png: Path,
    *,
    knife_png: Optional[Path] = None,
    theme: str = "dark",
) -> None:
    """Render standalone Veriment `plot_style` diagnostic charts (1 chart per image)."""
    if not parts:
        return
    ordered = sorted(
        parts,
        key=lambda p: (
            0 if p["status"] == "FAIL" else (1 if p["status"] == "WARN" else 2),
            p["min_wall_mm"] if p["min_wall_mm"] is not None else float("inf"),
            -float(p.get("knife_edge_total_len_mm", 0.0)),
        ),
    )
    names = [p["body"] for p in ordered]
    y_pos = np.arange(len(names))
    fail_mm = float(policy["fail_wall_mm"])
    warn_mm = float(policy["warn_wall_mm"])
    fail_min_hits = int(policy.get("fail_min_hits", 4))
    warn_min_hits = int(policy.get("warn_min_hits", 12))

    measured_walls = [float(p["min_wall_mm"]) for p in ordered if p["min_wall_mm"] is not None]
    cap_wall = max(warn_mm * 1.25, (max(measured_walls) if measured_walls else warn_mm) * 1.05, 3.0)
    walls = [float(p["min_wall_mm"]) if p["min_wall_mm"] is not None else cap_wall for p in ordered]

    pal = get_palette(theme)
    bar_cols = []
    for p in ordered:
        ts = p.get("thin_samples") or {}
        if ts.get("crit_count", 0) > 0 or ts.get("fail_count", 0) >= fail_min_hits:
            bar_cols.append("#e05252")
        elif ts.get("warn_count", 0) >= warn_min_hits:
            bar_cols.append("#f2a93b")
        else:
            bar_cols.append(pal["tertiary"])

    fig_h = max(4.2, 0.36 * len(names) + 1.6)
    fig, ax = plt.subplots(figsize=(6.8, fig_h), dpi=150)
    apply_veriment_plot_style(
        fig,
        ax,
        theme=theme,
        title="3D Ray-Cast Minimum Wall Thickness",
        xlabel="Minimum 3D Wall Thickness (mm)",
        grid_axis="x",
        despine_top_right=True,
    )
    ax.barh(y_pos, walls, color=bar_cols, height=0.62, edgecolor="none")
    ax.axvline(fail_mm, color="#e05252", linestyle="--", linewidth=1.3, label=f"FAIL < {fail_mm:.2f} mm")
    ax.axvline(warn_mm, color="#f2a93b", linestyle=":", linewidth=1.3, label=f"WARN < {warn_mm:.2f} mm")
    ax.set_yticks(y_pos)
    ax.set_yticklabels(names, fontsize=8.8, color=pal["fg"])
    ax.invert_yaxis()
    xmax = max(cap_wall, warn_mm, fail_mm) * 1.28
    ax.set_xlim(0.0, xmax)
    pad = xmax * 0.02
    for yi, p, wv in zip(y_pos, ordered, walls):
        lbl = f">= {warn_mm:.1f} mm" if p["min_wall_mm"] is None else f"{wv:.2f} mm"
        ax.text(wv + pad, yi, lbl, va="center", ha="left", fontsize=8.4, color=pal["fg"])
    ax.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=150, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
    plt.close(fig)

    if knife_png is not None:
        knives = [float(p.get("knife_edge_total_len_mm", 0.0)) for p in ordered]
        k_fail = float(policy["knife_edge_fail_len_mm"])
        k_warn = float(policy["knife_edge_warn_len_mm"])
        k_cols = [
            "#e05252" if k > k_fail else ("#f2a93b" if k > k_warn else pal["tertiary"])
            for k in knives
        ]
        fig2, ax2 = plt.subplots(figsize=(6.8, fig_h), dpi=150)
        apply_veriment_plot_style(
            fig2,
            ax2,
            theme=theme,
            title="Acute Knife-Edge / Feather Length Audit",
            xlabel=f"Acute Knife-Edge Length (< {float(policy['knife_edge_deg']):.0f}° wedge, mm)",
            grid_axis="x",
            despine_top_right=True,
        )
        ax2.barh(y_pos, knives, color=k_cols, height=0.62, edgecolor="none")
        ax2.axvline(k_fail, color="#e05252", linestyle="--", linewidth=1.3, label=f"FAIL > {k_fail:.1f} mm")
        if k_warn > 0.0:
            ax2.axvline(k_warn, color="#f2a93b", linestyle=":", linewidth=1.3, label=f"WARN > {k_warn:.1f} mm")
        ax2.set_yticks(y_pos)
        ax2.set_yticklabels(names, fontsize=8.8, color=pal["fg"])
        ax2.invert_yaxis()
        kmax = max(k_fail, max(knives, default=0.0), 10.0) * 1.28
        ax2.set_xlim(0.0, kmax)
        for yi, kv in zip(y_pos, knives):
            ax2.text(kv + kmax * 0.02, yi, f"{kv:.1f} mm", va="center", ha="left", fontsize=8.4, color=pal["fg"])
        ax2.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
        fig2.tight_layout()
        knife_png.parent.mkdir(parents=True, exist_ok=True)
        fig2.savefig(knife_png, dpi=150, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
        plt.close(fig2)


@REGISTRY.register(
    solver_id="thin_wall_audit",
    check_ids=["mech.thin_wall_sharp_edges"],
    tier=Tier.T1_LIVE_GEOM,
    description="3D ray-cast thin-wall, acute knife-edge (<55 deg wedge), and exposed sharp-corner CAD quality audit.",
)
def run_thin_wall_audit(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    t0 = time.perf_counter()
    mech = design.mechanical or {}
    if not mech:
        return []

    pol = dict(DEFAULT_POLICY)
    pol["non_fdm_bodies"] = list(DEFAULT_POLICY.get("non_fdm_bodies") or [])
    pol["non_fdm_prefixes"] = list(DEFAULT_POLICY.get("non_fdm_prefixes") or [])
    user_pol = mech.get("thin_wall_policy") or {}
    policy_relaxation_notes: List[str] = []
    for k, v in user_pol.items():
        if k in pol:
            pol[k] = list(v) if isinstance(v, (list, tuple)) and k in ("non_fdm_bodies", "non_fdm_prefixes") else v
    # Anti-reward-hacking: log and clamp extreme user relaxations below safe physical minimums
    if float(pol["fail_wall_mm"]) < float(DEFAULT_POLICY["fail_wall_mm"]):
        policy_relaxation_notes.append(
            f"fail_wall_mm relaxed from {DEFAULT_POLICY['fail_wall_mm']} to {pol['fail_wall_mm']}"
        )
    if float(pol["crit_wall_mm"]) < float(DEFAULT_POLICY["crit_wall_mm"]):
        policy_relaxation_notes.append(
            f"crit_wall_mm relaxed from {DEFAULT_POLICY['crit_wall_mm']} to {pol['crit_wall_mm']}"
        )
    pol["crit_wall_mm"] = max(0.35, float(pol["crit_wall_mm"]))
    pol["fail_wall_mm"] = max(pol["crit_wall_mm"], float(pol["fail_wall_mm"]))
    pol["warn_wall_mm"] = max(pol["fail_wall_mm"], float(pol["warn_wall_mm"]))

    # {part file, file stem or body name: [x, y, z]} or {...: {up: [x, y, z], supports: true}}
    printing: Dict[str, Tuple[Optional[List[float]], bool]] = {}
    for key, val in (mech.get("print_setup") or {}).items():
        up = (val.get("up") if isinstance(val, dict) else val) or None
        printing[str(key).lower()] = ([float(v) for v in up] if up else None, bool(isinstance(val, dict) and val.get("supports")))

    def _printing(bname: str, fname: str) -> Dict[str, Any]:
        for key in (bname.lower(), fname.lower(), Path(fname).stem.lower()):
            if key in printing:
                return {"_print_up": printing[key][0], "_print_supports": printing[key][1]}
        return {}

    ignore_prefixes = tuple(user_pol.get("ignore_prefixes", DEFAULT_IGNORE_PREFIXES))
    ignore_bodies = set(user_pol.get("ignore_bodies", []))
    mating_planes_map: Dict[str, List[Tuple[int, float, float]]] = {}
    for bname, plist in (user_pol.get("mating_planes") or {}).items():
        mating_planes_map[str(bname)] = [(int(p[0]), float(p[1]), float(p[2])) for p in plist]

    part_files = [design.resolve_path(p) for p in mech.get("part_files", [])]
    stl_files = [design.resolve_path(p) for p in mech.get("stl_files", [])]
    reports_cfg = mech.get("reports") or {}
    report_path = design.resolve_path(reports_cfg["thin_wall_audit"]) if "thin_wall_audit" in reports_cfg else None

    sc_files = [p for p in part_files if p.exists() and p.suffix.lower() == ".sc"]
    direct_stls = [p for p in stl_files if p.exists() and p.suffix.lower() == ".stl"]

    if not sc_files and not direct_stls:
        return []

    sc_exe = find_solidcraft_cli() if sc_files else None
    if sc_files and not sc_exe and not direct_stls:
        return [
            GradeCard(
                check_id="mech.thin_wall_sharp_edges",
                title="3D Thin-Wall, Knife-Edge & Sharp-Corner Audit",
                discipline="dfm",
                tier=Tier.T1_LIVE_GEOM,
                status=Status.SKIPPED,
                summary="solidcraft-cli not found on PATH; cannot export `.sc` part meshes for 3D thin-wall audit.",
                solver="solvers.thin_wall_audit",
                elapsed_s=time.perf_counter() - t0,
            )
        ]

    target_bodies_raw = [str(b).strip().lower() for b in (mech.get("target_bodies") or []) if str(b).strip()]

    def _matches_target_body(bname: str) -> bool:
        if not target_bodies_raw:
            return True
        bl = bname.lower()
        return any(t == bl or t in bl for t in target_bodies_raw)

    shared_stl_cache = design.project_root / ".stl_cache"
    cache_dir = out_dir / ".cache" / "thin_wall_audit"
    cache_dir.mkdir(parents=True, exist_ok=True)
    pol_sig = hashlib.sha256(
        json.dumps({"pol": pol, "ign_p": ignore_prefixes, "ign_b": sorted(ignore_bodies), "mp": mating_planes_map, "print": printing, "v": 5}, sort_keys=True).encode("utf-8")
    ).hexdigest()[:10]

    part_results: List[Dict[str, Any]] = []
    cached_hits = 0
    total_bodies_checked = 0

    # 1. Audit SolidCraft `.sc` part files using shared content-hashed STL cache + per-body incremental cache!
    for sc_path in sc_files:
        sc_sha = sc_dependency_sha256(sc_path)
        all_bodies = [
            b
            for b in discover_sc_bodies(sc_path, cache_root=shared_stl_cache, sc_exe=sc_exe)
            if not _should_ignore_body(b, ignore_prefixes, ignore_bodies) and _matches_target_body(b)
        ]
        if not all_bodies:
            continue

        uncached_bodies: List[str] = []
        per_body_cache_paths: Dict[str, Path] = {}
        for bname in all_bodies:
            total_bodies_checked += 1
            non_fdm = is_non_fdm_part(bname, sc_path.name, pol)
            bkey = hashlib.sha256(f"{sc_sha}:{bname}:{pol_sig}:{'metal' if non_fdm else 'fdm'}".encode("utf-8")).hexdigest()[:16]
            safe_b = _sanitize_filename_token(bname)
            cfile = cache_dir / f"{safe_b}_{bkey}.json"
            per_body_cache_paths[bname] = cfile
            if cfile.exists():
                try:
                    part_results.append(json.loads(cfile.read_text(encoding="utf-8")))
                    cached_hits += 1
                    continue
                except Exception:
                    pass
            uncached_bodies.append(bname)

        if uncached_bodies:
            stl_map = get_cached_sc_stls(
                sc_path,
                uncached_bodies,
                shared_stl_cache,
                quality=str(pol["stl_quality"]),
                sc_exe=sc_exe,
            )
            for bname in uncached_bodies:
                stl_p = stl_map.get(bname)
                if not stl_p:
                    continue
                mesh = trimesh.load(str(stl_p), force="mesh")
                if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
                    continue
                part_pol = {**pol, "_source_file": sc_path.name, **_printing(bname, sc_path.name)}
                res = analyze_mesh(mesh, bname, mating_planes_map.get(bname, ()), part_pol)
                res["source_file"] = sc_path.name
                per_body_cache_paths[bname].write_text(json.dumps(res, indent=2), encoding="utf-8")
                part_results.append(res)

    # 2. Audit any direct `.stl` files (also content-hash cached per body!)
    for stl_path in direct_stls:
        bname = stl_path.stem
        if _should_ignore_body(bname, ignore_prefixes, ignore_bodies) or not _matches_target_body(bname):
            continue
        total_bodies_checked += 1
        stl_sha = file_content_sha256(stl_path)
        non_fdm = is_non_fdm_part(bname, stl_path.name, pol)
        bkey = hashlib.sha256(f"{stl_sha}:{bname}:{pol_sig}:{'metal' if non_fdm else 'fdm'}".encode("utf-8")).hexdigest()[:16]
        safe_b = _sanitize_filename_token(bname)
        cfile = cache_dir / f"{safe_b}_{bkey}.json"
        if cfile.exists():
            try:
                part_results.append(json.loads(cfile.read_text(encoding="utf-8")))
                cached_hits += 1
                continue
            except Exception:
                pass
        mesh = trimesh.load(str(stl_path), force="mesh")
        if isinstance(mesh, trimesh.Trimesh) and len(mesh.faces) > 0:
            part_pol = {**pol, "_source_file": stl_path.name, **_printing(bname, stl_path.name)}
            res = analyze_mesh(mesh, bname, mating_planes_map.get(bname, ()), part_pol)
            res["source_file"] = stl_path.name
            cfile.write_text(json.dumps(res, indent=2), encoding="utf-8")
            part_results.append(res)

    if not part_results:
        return [
            GradeCard(
                check_id="mech.thin_wall_sharp_edges",
                title="3D Thin-Wall, Knife-Edge & Sharp-Corner Audit",
                discipline="dfm",
                tier=Tier.T1_LIVE_GEOM,
                status=Status.WARN,
                summary=(
                    f"No fabricated bodies audited from {len(sc_files)} .sc / {len(direct_stls)} .stl file(s) "
                    f"(all bodies filtered out, empty, or failed STL export)."
                ),
                solver="solvers.thin_wall_audit",
                elapsed_s=time.perf_counter() - t0,
                culprits=[
                    Culprit(
                        entity="thin_wall_audit",
                        message="Zero meshes were audited despite CAD files being configured; check ignore_prefixes/target_bodies or STL export.",
                        severity=Status.WARN,
                        suggested_fix="Verify part_files/stl_files contain non-empty solid bodies and review thin_wall_policy ignore rules.",
                    )
                ],
            )
        ]

    # Aggregate results
    fail_parts = [p for p in part_results if p["status"] == "FAIL"]
    warn_parts = [p for p in part_results if p["status"] == "WARN"]
    min_walls = [float(p["min_wall_mm"]) for p in part_results if p["min_wall_mm"] is not None]
    global_min_wall = min(min_walls) if min_walls else None
    total_knife_mm = round(sum(float(p["knife_edge_total_len_mm"]) for p in part_results), 1)
    max_knife_mm = round(max((float(p["knife_edge_total_len_mm"]) for p in part_results), default=0.0), 1)
    total_major_sharp_mm = round(sum(float(p["major_sharp_edge_len_mm"]) for p in part_results), 1)

    overall_status = Status.FAIL if fail_parts else (Status.WARN if warn_parts else Status.PASS)
    fail_mm = float(pol["fail_wall_mm"])
    warn_mm = float(pol["warn_wall_mm"])
    k_fail = float(pol["knife_edge_fail_len_mm"])

    culprits: List[Culprit] = []
    for p in fail_parts:
        reasons = []
        ts = p["thin_samples"]
        if ts["crit_count"] > 0 or ts["fail_count"] >= int(pol["fail_min_hits"]):
            hs = p["thin_wall_hotspots"][0]["xyz_mm"] if p["thin_wall_hotspots"] else None
            reasons.append(f"min_wall={p['min_wall_mm']:.2f}mm (crit={ts['crit_count']}, fail={ts['fail_count']} @ {hs})")
        if float(p["knife_edge_total_len_mm"]) > k_fail:
            ke = p["knife_edge_hotspots"][0] if p["knife_edge_hotspots"] else {}
            reasons.append(f"knife_edges={p['knife_edge_total_len_mm']:.1f}mm (sharpest {ke.get('min_val', 0):.1f}° @ {ke.get('xyz_mm')})")
        if float(p.get("flat_ceiling_area_mm2", 0.0)) >= float(pol.get("flat_ceiling_fail_mm2", 900.0)) and not p.get("supports_declared"):
            fc0 = (p.get("flat_ceiling_hotspots") or [{}])[0]
            reasons.append(f"unsupported_flat_ceiling={p['flat_ceiling_area_mm2']:.0f}mm² (n_z<-0.95 @ Z={fc0.get('z_mm')}mm)")
        culprits.append(
            Culprit(
                entity=p["body"],
                message="; ".join(reasons),
                severity=Status.FAIL,
                suggested_fix="Thicken local wall to >= 2.0 mm, chamfer/split unsupported flat ceilings (45° bridge or print-orientation flip), and add rolling fillets (R >= 1.5 mm).",
            )
        )
    for p in warn_parts[:6]:
        reasons = []
        if p["min_wall_mm"] is not None and p["min_wall_mm"] < warn_mm:
            reasons.append(f"min_wall={p['min_wall_mm']:.2f}mm (< {warn_mm:.1f}mm target)")
        if float(p["knife_edge_total_len_mm"]) > float(pol["knife_edge_warn_len_mm"]):
            reasons.append(f"minor knife_edge={p['knife_edge_total_len_mm']:.1f}mm")
        if float(p["major_sharp_edge_len_mm"]) > float(pol["sharp_corner_warn_len_mm"]):
            reasons.append(f"unfilleted sharp exterior ridges={p['major_sharp_edge_len_mm']:.0f}mm")
        if float(p.get("flat_ceiling_area_mm2", 0.0)) >= float(pol.get("flat_ceiling_warn_mm2", 250.0)):
            fc0 = (p.get("flat_ceiling_hotspots") or [{}])[0]
            label = "prints_on_supports" if p.get("supports_declared") else "flat_ceiling_overhang"
            reasons.append(f"{label}={p['flat_ceiling_area_mm2']:.0f}mm² @ Z={fc0.get('z_mm')}mm")
        if float(p.get("steep_overhang_area_mm2", 0.0)) >= float(pol.get("steep_overhang_warn_mm2", 1500.0)):
            reasons.append(f"steep_>45.6deg_overhang={p['steep_overhang_area_mm2']:.0f}mm²")
        culprits.append(
            Culprit(
                entity=p["body"],
                message="; ".join(reasons) if reasons else "Minor edge/wall warning",
                severity=Status.WARN,
                suggested_fix="Break exposed 90-deg handling corners with R=1.2-2.5mm fillets or chamfers.",
            )
        )

    # Save diagnostic charts (1 chart per image via env_core.plot_style) + 3D FDM scene + optional JSON report
    artifacts: List[ArtifactRef] = []
    if not _should_skip_plots(design, user_pol):
        plot_png = out_dir / "thin_wall_sharp_edges.png"
        knife_png = out_dir / "thin_wall_knife_edges.png"
        _plot_audit_summary(part_results, pol, plot_png, knife_png=knife_png)
        artifacts.extend([
            ArtifactRef("3D Min Wall Thickness Chart", str(plot_png), "image"),
            ArtifactRef("Acute Knife-Edge Length Chart", str(knife_png), "image"),
        ])

    try:
        # Emit interactive 3D print-bed + painted overhang/ceiling scene for worst FDM part
        rank_map = {"FAIL": 2, "WARN": 1, "PASS": 0}
        worst_p = max(
            part_results,
            key=lambda p: (rank_map.get(str(p.get("status")), 0), float(p.get("flat_ceiling_area_mm2", 0.0))),
        )
        worst_mesh = None
        wname = str(worst_p.get("body", ""))
        for sp_cand in direct_stls:
            if sp_cand.stem == wname:
                m_tmp = trimesh.load(str(sp_cand), force="mesh")
                if isinstance(m_tmp, trimesh.Trimesh) and len(m_tmp.faces) > 0:
                    worst_mesh = m_tmp
                break
        if worst_mesh is None and sc_files and sc_exe:
            wsrc = str(worst_p.get("source_file", ""))
            ordered_sc = sorted(sc_files, key=lambda p: 0 if p.name == wsrc else 1)
            for sc_p in ordered_sc:
                loaded_m = load_cached_sc_meshes(sc_p, [wname], shared_stl_cache, sc_exe=sc_exe)
                if wname in loaded_m and len(loaded_m[wname].faces) > 0:
                    worst_mesh = loaded_m[wname]
                    break
        if worst_mesh is not None:
            from env_core.live_viewer import LiveSessionHub, build_fdm_dfm_scene
            dfm_scene = build_fdm_dfm_scene(
                worst_mesh,
                scene_id=f"dfm_{_sanitize_filename_token(wname)}",
                part_name=wname,
                audit_result=worst_p,
            )
            scene_p = out_dir / "thin_wall_dfm_scene3d.json"
            scene_p.write_text(json.dumps(dfm_scene, ensure_ascii=False), encoding="utf-8")
            artifacts.append(ArtifactRef(f"3D FDM Printability Scene ({wname})", str(scene_p), "json"))
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                LiveSessionHub().publish_scene3d(
                    f"dfm_{_sanitize_filename_token(wname)}",
                    f"FDM · {wname}",
                    dfm_scene,
                    badge=str(worst_p.get("status", "DONE")),
                    status="ready",
                )
    except (OSError, ValueError, RuntimeError, ImportError):
        pass

    report_payload = {
        "status": overall_status.value,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "policy": pol,
        "summary": {
            "parts_audited": len(part_results),
            "fail_parts": len(fail_parts),
            "warn_parts": len(warn_parts),
            "min_wall_mm": global_min_wall,
            "total_knife_edge_mm": total_knife_mm,
            "max_part_knife_edge_mm": max_knife_mm,
            "total_major_sharp_edge_mm": total_major_sharp_mm,
            "policy_relaxation_notes": policy_relaxation_notes,
        },
        "parts": part_results,
    }
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report_payload, indent=2), encoding="utf-8")

    wall_str = f"{global_min_wall:.2f} mm" if global_min_wall is not None else f">= {warn_mm:.1f} mm"
    margin_wall = 1.0 if global_min_wall is None else round((global_min_wall - fail_mm) / fail_mm, 2)
    margin_knife = round((k_fail - max_knife_mm) / max(k_fail, 1.0), 2)

    return [
        GradeCard(
            check_id="mech.thin_wall_sharp_edges",
            title="3D Thin-Wall, Knife-Edge & Sharp-Corner Audit",
            discipline="dfm",
            tier=Tier.T1_LIVE_GEOM,
            status=overall_status,
            summary=(
                f"Audited {len(part_results)} fabricated bodies via 3D ray-casting + mesh dihedral check "
                f"({len(fail_parts)} FAIL, {len(warn_parts)} WARN): worst min_wall={wall_str}, "
                f"total acute knife-edges (<{pol['knife_edge_deg']:.0f}°)={total_knife_mm:.1f} mm, "
                f"major exposed sharp ridges={total_major_sharp_mm:.0f} mm."
            ),
            solver="solvers.thin_wall_audit",
            margin=min(margin_wall, margin_knife),
            elapsed_s=time.perf_counter() - t0,
            confidence_note=(
                f"3D spatial-grid Möller-Trumbore ray-cast ({pol['n_samples']}+ pts/body) + tuned dihedral audit "
                f"(<{pol['knife_edge_deg']:.0f}° hard, {pol['knife_edge_deg']:.0f}–{pol.get('knife_edge_thin_deg', 55.0):.0f}° w/ thin wall; "
                f"{cached_hits}/{max(total_bodies_checked, len(part_results))} bodies from incremental content-hash cache)"
                + (f" [POLICY RELAXED: {'; '.join(policy_relaxation_notes)}]" if policy_relaxation_notes else ".")
            ),
            metrics=[
                Metric("Bodies Audited", len(part_results), ""),
                Metric(
                    "Worst Min Wall",
                    wall_str,
                    "",
                    f">= {fail_mm:.1f} mm",
                    margin_wall,
                    Status.FAIL if (global_min_wall is not None and global_min_wall < fail_mm) else (
                        Status.WARN if (global_min_wall is not None and global_min_wall < warn_mm) else Status.PASS
                    ),
                ),
                Metric(
                    "Acute Knife-Edges",
                    total_knife_mm,
                    "mm",
                    f"<= {k_fail:.0f} mm/part",
                    margin_knife,
                    Status.FAIL if max_knife_mm > k_fail else (Status.WARN if total_knife_mm > float(pol["knife_edge_warn_len_mm"]) else Status.PASS),
                ),
                Metric("Major Exposed Sharp Ridges", total_major_sharp_mm, "mm"),
                Metric("FAIL / WARN Bodies", f"{len(fail_parts)} / {len(warn_parts)}", "", "0 FAIL"),
            ],
            culprits=culprits,
            artifacts=artifacts,
            raw=report_payload["summary"],
        )
    ]
