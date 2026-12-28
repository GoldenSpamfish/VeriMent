"""Retention Audit Anti-Gamification Gate — B-Rep Capture Proof & Explicit Clamp Force-Source Verifier.

Closes the `declared_joints` loophole where an unretained slip-fit ring, rigid unsplit cylinder,
or blind cap could pass 6-DOF retention merely by adding a JSON entry to `retention_config.json`.

Implements two physical verification layers (100% project-agnostic, grounded in 3D meshes / B-Rep):

1. Explicit Clamp Force-Source & Compliance Proof (`clamshell_tube_clamp`, `split_collar_clamp`,
   `hose_clamp`, `flange_clamped`, `factory_flange_standoff_clamp`):
   - Mandatory force-source declaration: `clamp_fasteners: [...]` OR `clamp_band: "<Clamp_*>"`.
   - Sub-check (i): Every cited `clamp_fasteners` body exists and physically spans the clamp split/mates
     (or appears in verified `BOLTED` edges), OR `clamp_band` wraps >= 300 deg around the collar.
   - Sub-check (ii): Clamping body (or bolted clamshell pair) wraps >= 180 deg concentrically around
     the target tube/shaft within <= 1.0 mm radial gap (+ optional declared `liner_mm` elastomer strip).
   - Sub-check (iii) Compliance / Preload-Gap Proof: An unbroken rigid 360 deg cylinder CANNOT clamp!
     Requires either a 2-piece split plane with a real compression gap (>= 0.20 mm) across the seam,
     OR a 1-piece collar with a full radial relief slit kerf cutting completely through the bore wall.
   - Sub-check (iv) Axial Slip-Friction Proof: Computes `F_slip = mu * sum(F_bolt)` (or band normal
     force) vs design axial load and enforces `SF >= 2.0`.

2. Mechanism-Specific B-Rep Escape & Overlap Proof for All Other `declared_joints`:
   - (a) `factory_thread` / `prop_shaft_pin_and_nut` / `factory_seal`: verifies coaxial cylindrical
     overlap >= 1.0 * D_minor OR tight surface contact gap <= 1.0 mm.
   - (b) `bayonet_lock` / `snap_fit` / `prop_nut_clamped` (and other capture/unknown mechanisms):
     runs a 6-direction (+X/-X/+Y/-Y/+Z/-Z) unobstructed translation ray-cast escape check — FAILS
     (`UNBACKED_DECLARED_JOINT`) if the child translates freely to infinity along its assembly axis
     with zero physical collision against its parent or a fastener/stop!
   - (c) `adhesive` / `vhb_nonmagnetic_mount`: verifies opposing planar contact overlap >= 50 mm^2
     at <= 1.0 mm gap AND enforces an adhesive-only mass cap <= 50 g.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
from scipy.spatial import cKDTree
import trimesh

from env_core.schema import Culprit, DesignIR, Status
from env_core.stl_cache import discover_sc_bodies, load_cached_sc_meshes


# Mechanism classification sets
CLAMP_TUBE_MECHANISMS: Set[str] = {
    "clamshell_tube_clamp",
    "split_collar_clamp",
    "hose_clamp",
}
CLAMP_FLANGE_MECHANISMS: Set[str] = {
    "flange_clamped",
    "factory_flange_standoff_clamp",
}
CLAMP_ALL_MECHANISMS: Set[str] = CLAMP_TUBE_MECHANISMS | CLAMP_FLANGE_MECHANISMS

THREAD_OR_SEAL_MECHANISMS: Set[str] = {
    "factory_thread",
    "prop_shaft_pin_and_nut",
    "factory_seal",
}

ESCAPE_PROOF_MECHANISMS: Set[str] = {
    "bayonet_lock",
    "snap_fit",
    "prop_nut_clamped",
    "captive_chute_and_bolted_stop",
    "dowel_and_flange_compression",
}

ADHESIVE_MECHANISMS: Set[str] = {
    "adhesive",
    "vhb_nonmagnetic_mount",
}

CAPTIVE_PIN_MECHANISMS: Set[str] = {
    "captive_shear_pin_and_nut",
    "captive_drive_pin",
}

# Conservative bolt clamp-preload defaults (N per fastener) for polymer/brass-insert vs metal joints
_DEFAULT_BOLT_PRELOAD_POLYMER_N: Dict[str, float] = {
    "M2": 110.0,
    "M2.5": 180.0,
    "M3": 320.0,
    "M4": 620.0,
    "M5": 1000.0,
    "M6": 1450.0,
    "M8": 2600.0,
}
_DEFAULT_BOLT_PRELOAD_METAL_N: Dict[str, float] = {
    "M2": 320.0,
    "M2.5": 520.0,
    "M3": 900.0,
    "M4": 1700.0,
    "M5": 2800.0,
    "M6": 4000.0,
    "M8": 7200.0,
}
_METRIC_DIA_MM: Dict[str, float] = {
    "M2": 2.0,
    "M2.5": 2.5,
    "M3": 3.0,
    "M4": 4.0,
    "M5": 5.0,
    "M6": 6.0,
    "M8": 8.0,
    "M10": 10.0,
    "M12": 12.0,
}

_CARDINAL_DIRS: Dict[str, np.ndarray] = {
    "+X": np.array([1.0, 0.0, 0.0], dtype=np.float64),
    "-X": np.array([-1.0, 0.0, 0.0], dtype=np.float64),
    "+Y": np.array([0.0, 1.0, 0.0], dtype=np.float64),
    "-Y": np.array([0.0, -1.0, 0.0], dtype=np.float64),
    "+Z": np.array([0.0, 0.0, 1.0], dtype=np.float64),
    "-Z": np.array([0.0, 0.0, -1.0], dtype=np.float64),
}


# ==============================================================================
# 1. Deterministic Mesh Geometry Primitives
# ==============================================================================

def _orthonormal_basis(u: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    u = np.asarray(u, dtype=np.float64)
    u = u / max(float(np.linalg.norm(u)), 1e-12)
    ref = np.array([1.0, 0.0, 0.0]) if abs(u[0]) < 0.85 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(u, ref)
    e1 /= max(float(np.linalg.norm(e1)), 1e-12)
    e2 = np.cross(u, e1)
    return u, e1, e2


def _sample_mesh_surface_det(mesh: trimesh.Trimesh, n_points: int = 1200) -> Tuple[np.ndarray, np.ndarray]:
    """Deterministic area-weighted surface point + face normal sampling (zero RNG variance).

    Always distributes `n_points` uniformly by triangle area even on low-poly flat CAD faces
    (e.g. a 12-triangle flat plate still receives dense interior points across its faces).
    """
    tri_centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    tri_normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    vnorms = np.asarray(mesh.vertex_normals, dtype=np.float64)

    tot_area = float(np.sum(areas))
    if len(tri_centers) == 0 or tot_area <= 1e-12:
        return verts, vnorms

    cdf = np.cumsum(areas) / tot_area
    u_grid = (np.arange(n_points, dtype=np.float64) + 0.5) / n_points
    fidx = np.searchsorted(cdf, u_grid)
    fidx = np.clip(fidx, 0, len(tri_centers) - 1)
    # Deterministic quasi-random Halton/plastic sequence for uniform interior barycentric coverage
    g1 = np.mod(np.arange(n_points) * 0.6180339887498949 + 0.13, 1.0)
    g2 = np.mod(np.arange(n_points) * 0.3247179572447460 + 0.29, 1.0)
    sr1 = np.sqrt(g1)
    w0 = 1.0 - sr1
    w1 = sr1 * (1.0 - g2)
    w2 = sr1 * g2
    tris = np.asarray(mesh.triangles[fidx], dtype=np.float64)
    pts = w0[:, None] * tris[:, 0] + w1[:, None] * tris[:, 1] + w2[:, None] * tris[:, 2]
    nrms = tri_normals[fidx]
    return pts, nrms


def _raycast_first_hit(
    mesh: trimesh.Trimesh,
    origins: np.ndarray,
    dirs: np.ndarray,
    *,
    t_min: float = 1e-4,
    chunk_tris: int = 1024,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Zero-dependency vectorized Möller-Trumbore ray-triangle first-hit intersector.

    Returns `(hit_mask [R], hit_dist [R], hit_tri_idx [R])`. Works without `rtree`/`pyembree`.
    """
    origins = np.asarray(origins, dtype=np.float64)
    dirs = np.asarray(dirs, dtype=np.float64)
    n_rays = len(origins)
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    n_tris = len(tris)

    best_t = np.full(n_rays, np.inf, dtype=np.float64)
    best_tri = np.full(n_rays, -1, dtype=np.int64)
    if n_rays == 0 or n_tris == 0:
        return np.zeros(n_rays, dtype=bool), best_t, best_tri

    v0_all = tris[:, 0, :]
    e1_all = tris[:, 1, :] - v0_all
    e2_all = tris[:, 2, :] - v0_all

    # Process rays in small batches against triangle chunks to keep peak memory tiny and L2-cache hot
    ray_batch = 64
    for r0 in range(0, n_rays, ray_batch):
        r1 = min(n_rays, r0 + ray_batch)
        ro = origins[r0:r1]    # (B, 3)
        rd = dirs[r0:r1]       # (B, 3)
        bt = best_t[r0:r1]
        bi = best_tri[r0:r1]

        for t0 in range(0, n_tris, chunk_tris):
            t1 = min(n_tris, t0 + chunk_tris)
            v0 = v0_all[t0:t1]  # (C, 3)
            e1 = e1_all[t0:t1]  # (C, 3)
            e2 = e2_all[t0:t1]  # (C, 3)

            # pvec = rd x e2 -> shape (B, C, 3)
            pvec = np.cross(rd[:, None, :], e2[None, :, :])
            det = np.einsum("ijk,jk->ij", pvec, e1)  # (B, C)
            valid = np.abs(det) > 1e-9
            if not np.any(valid):
                continue
            inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)

            tvec = ro[:, None, :] - v0[None, :, :]  # (B, C, 3)
            u = np.einsum("ijk,ijk->ij", tvec, pvec) * inv_det
            valid &= (u >= -1e-6) & (u <= 1.0 + 1e-6)
            if not np.any(valid):
                continue

            qvec = np.cross(tvec, e1[None, :, :])
            v = np.einsum("ik,ijk->ij", rd, qvec) * inv_det
            valid &= (v >= -1e-6) & ((u + v) <= 1.0 + 1e-6)
            if not np.any(valid):
                continue

            t_hit = np.einsum("jk,ijk->ij", e2, qvec) * inv_det
            valid &= (t_hit > t_min) & (t_hit < bt[:, None])
            if not np.any(valid):
                continue

            t_masked = np.where(valid, t_hit, np.inf)
            min_idx = np.argmin(t_masked, axis=1)
            min_val = t_masked[np.arange(r1 - r0), min_idx]
            better = min_val < bt
            bt[better] = min_val[better]
            bi[better] = t0 + min_idx[better]

        best_t[r0:r1] = bt
        best_tri[r0:r1] = bi

    return best_tri >= 0, best_t, best_tri


def _is_empty_mesh(mesh: Optional[trimesh.Trimesh]) -> bool:
    return (
        mesh is None
        or not isinstance(mesh, trimesh.Trimesh)
        or len(getattr(mesh, "faces", ())) == 0
        or len(getattr(mesh, "vertices", ())) == 0
        or mesh.bounds is None
    )


def _point_inside_mesh(mesh: trimesh.Trimesh, pt: np.ndarray) -> bool:
    """Zero-dependency odd-even ray parity test for point-in-solid check (2D-culled for 100k+ tri meshes)."""
    if _is_empty_mesh(mesh):
        return False
    pt = np.asarray(pt, dtype=np.float64)
    lo, hi = mesh.bounds[0], mesh.bounds[1]
    if np.any(pt < lo - 1e-3) or np.any(pt > hi + 1e-3):
        return False
    # Nearly-cardinal +X oblique ray avoids hitting shared edges while enabling tight (Y, Z) AABB culling
    d = np.array([1.0, 1.73e-4, 1.31e-4], dtype=np.float64)
    d /= np.linalg.norm(d)
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    if len(tris) == 0:
        return False
    max_dx = max(0.0, float(hi[0] - pt[0])) + 1.0
    pad_yz = max_dx * 3.0e-4 + 0.05
    t_lo = np.min(tris, axis=1)
    t_hi = np.max(tris, axis=1)
    cand = (
        (t_hi[:, 0] >= pt[0] - 1e-4)
        & (t_hi[:, 1] >= pt[1] - pad_yz)
        & (t_lo[:, 1] <= pt[1] + pad_yz)
        & (t_hi[:, 2] >= pt[2] - pad_yz)
        & (t_lo[:, 2] <= pt[2] + pad_yz)
    )
    tris = tris[cand]
    if len(tris) == 0:
        return False

    v0 = tris[:, 0, :]
    e1 = tris[:, 1, :] - v0
    e2 = tris[:, 2, :] - v0
    pvec = np.cross(d[None, :], e2)
    det = np.einsum("ij,ij->i", e1, pvec)
    valid = np.abs(det) > 1e-9
    inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)
    tvec = pt[None, :] - v0
    u = np.einsum("ij,ij->i", tvec, pvec) * inv_det
    valid &= (u >= 0.0) & (u <= 1.0)
    qvec = np.cross(tvec, e1)
    v = np.einsum("j,ij->i", d, qvec) * inv_det
    valid &= (v >= 0.0) & ((u + v) <= 1.0)
    t_hit = np.einsum("ij,ij->i", e2, qvec) * inv_det
    valid &= t_hit > 1e-6
    return (int(np.sum(valid)) % 2) == 1


def estimate_cylinder_axis_and_radius(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Estimate principal cylinder axis, origin, outer radius, and axial span for both long tubes & short rings."""
    if _is_empty_mesh(mesh):
        return {
            "origin": np.zeros(3, dtype=np.float64),
            "axis": np.array([1.0, 0.0, 0.0], dtype=np.float64),
            "r_outer_mm": 0.0,
            "t_min_mm": 0.0,
            "t_max_mm": 0.0,
            "length_mm": 0.0,
        }
    pts, nrms = _sample_mesh_surface_det(mesh, n_points=1400)
    center = 0.5 * (mesh.bounds[0] + mesh.bounds[1])
    centered = pts - center
    cov = np.cov(centered.T) if len(centered) >= 4 else np.eye(3)
    eigvals, eigvecs = np.linalg.eigh(cov)
    cand_axes = [eigvecs[:, i] for i in range(3)]
    # Always include cardinal X/Y/Z as tie-breaker candidates for clean CAD primitives
    cand_axes.extend([np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])])

    best_score = -1.0
    best: Dict[str, Any] = {}
    for ax in cand_axes:
        u, e1, e2 = _orthonormal_basis(ax)
        # Canonical sign
        for c in u:
            if abs(c) > 1e-6:
                if c < 0:
                    u = -u
                break
        # Barrel points have face normals nearly perpendicular to cylinder axis
        ndotu = np.abs(nrms @ u)
        barrel_mask = ndotu < 0.25
        if int(np.sum(barrel_mask)) < 20:
            barrel_mask = ndotu < 0.45
        if int(np.sum(barrel_mask)) < 10:
            continue
        bpts = pts[barrel_mask]
        # 2D cross-section coordinates in (e1, e2)
        p1 = (bpts - center) @ e1
        p2 = (bpts - center) @ e2
        c1 = 0.5 * (float(np.min(p1)) + float(np.max(p1)))
        c2 = 0.5 * (float(np.min(p2)) + float(np.max(p2)))
        origin = center + c1 * e1 + c2 * e2
        r = np.hypot(p1 - c1, p2 - c2)
        r_outer = float(np.percentile(r, 92))
        if r_outer < 0.5:
            continue
        # Outer cylindrical wall points near r_outer
        outer_mask = r >= 0.85 * r_outer
        if int(np.sum(outer_mask)) < 10:
            continue
        r_out_pts = r[outer_mask]
        iqr = float(np.percentile(r_out_pts, 75) - np.percentile(r_out_pts, 25))
        barrel_frac = float(np.mean(barrel_mask))
        # High barrel fraction + tight outer radius cluster wins for both long tubes & short collars
        score = barrel_frac / (0.02 + iqr / max(r_outer, 1.0))
        if score > best_score:
            t_all = (pts - origin) @ u
            best_score = score
            best = {
                "origin": origin,
                "axis": u,
                "r_outer_mm": r_outer,
                "t_min_mm": float(np.min(t_all)),
                "t_max_mm": float(np.max(t_all)),
                "length_mm": float(np.max(t_all) - np.min(t_all)),
            }

    if not best:
        ext = mesh.extents
        ax_i = int(np.argmax(ext))
        u = np.zeros(3)
        u[ax_i] = 1.0
        r_est = 0.5 * float(np.median(ext))
        t_all = (pts - center) @ u
        best = {
            "origin": center,
            "axis": u,
            "r_outer_mm": r_est,
            "t_min_mm": float(np.min(t_all)),
            "t_max_mm": float(np.max(t_all)),
            "length_mm": float(np.max(t_all) - np.min(t_all)),
        }
    return best


def _measure_angular_wrap_and_radial_gap(
    clamp_meshes: Sequence[trimesh.Trimesh],
    cyl: Dict[str, Any],
    *,
    liner_mm: float = 0.0,
    n_bins: int = 72,
) -> Dict[str, float]:
    """Measure concentric angular wrap (deg) and inner radial clearance (mm) around target cylinder."""
    origin = cyl["origin"]
    u, e1, e2 = _orthonormal_basis(cyl["axis"])
    r_tube = float(cyl["r_outer_mm"])
    t_lo = float(cyl["t_min_mm"]) - 4.0
    t_hi = float(cyl["t_max_mm"]) + 4.0

    all_pts = []
    for m in clamp_meshes:
        if _is_empty_mesh(m):
            continue
        pts, _ = _sample_mesh_surface_det(m, n_points=2000)
        all_pts.append(pts)
        all_pts.append(np.asarray(m.vertices, dtype=np.float64))
    if not all_pts:
        return {"wrap_deg": 0.0, "radial_gap_mm": 999.0, "axial_overlap_mm": 0.0}
    pts = np.vstack(all_pts)

    rel = pts - origin
    t = rel @ u
    in_ax = (t >= t_lo) & (t <= t_hi)
    if int(np.sum(in_ax)) < 12:
        return {"wrap_deg": 0.0, "radial_gap_mm": 999.0, "axial_overlap_mm": 0.0}

    rel_ax = rel[in_ax]
    t_in = t[in_ax]
    ax_ov = max(0.0, min(float(np.max(t_in)), float(cyl["t_max_mm"])) - max(float(np.min(t_in)), float(cyl["t_min_mm"])))
    p1 = rel_ax @ e1
    p2 = rel_ax @ e2
    r = np.hypot(p1, p2)

    # Inner bore band: within [r_tube - 2.0, r_tube + liner_mm + 4.5]
    band_hi = r_tube + liner_mm + 4.5
    band_lo = max(0.1, r_tube - 2.0)
    in_band = (r >= band_lo) & (r <= band_hi)
    if int(np.sum(in_band)) < 8:
        # Fallback: report actual minimum radial gap to tube
        min_gap = max(0.0, float(np.percentile(r, 5)) - r_tube)
        return {"wrap_deg": 0.0, "radial_gap_mm": round(min_gap, 3), "axial_overlap_mm": round(ax_ov, 2)}

    # Tight wrap band: points truly near the bore (within liner_mm + 2.5 mm of tube OD)
    ang = np.mod(np.arctan2(p2[in_band], p1[in_band]), 2.0 * math.pi)
    bins = np.floor(ang / (2.0 * math.pi) * n_bins).astype(int)
    bins = np.clip(bins, 0, n_bins - 1)
    occ = np.zeros(n_bins, dtype=bool)
    occ[bins] = True
    wrap_deg = float(np.sum(occ)) * (360.0 / n_bins)

    # Per-bin minimum radius -> robust estimate of inner bore radius across the wrapped arc
    bin_min_r = []
    r_b = r[in_band]
    for b_idx in np.where(occ)[0]:
        bin_min_r.append(float(np.min(r_b[bins == b_idx])))
    r_bore_est = float(np.median(bin_min_r)) if bin_min_r else float(np.percentile(r_b, 10))
    radial_gap = max(0.0, r_bore_est - r_tube)
    return {
        "wrap_deg": round(wrap_deg, 1),
        "radial_gap_mm": round(radial_gap, 3),
        "axial_overlap_mm": round(ax_ov, 2),
    }


def _check_single_piece_radial_slit(
    collar_mesh: trimesh.Trimesh,
    cyl: Dict[str, Any],
    *,
    n_rays: int = 180,
) -> Dict[str, Any]:
    """Ray-cast 180 radial rays outward across 3 axial slices to prove a full through-wall relief slit kerf.

    An unbroken rigid 360-deg cylinder hits 180/180 rays (0 open slit rays -> FAIL!).
    A real 1-piece split collar with a full radial kerf has >= 1 angular direction passing
    completely through at ALL 3 axial slices across the clamped band.
    """
    if _is_empty_mesh(collar_mesh):
        return {"has_relief_slit": False, "open_slit_rays": 0, "slit_angle_deg": 0.0}
    origin = cyl["origin"]
    u, e1, e2 = _orthonormal_basis(cyl["axis"])
    v_rel = np.asarray(collar_mesh.vertices, dtype=np.float64) - origin
    t_v = v_rel @ u
    t_lo = max(float(np.min(t_v)), float(cyl["t_min_mm"]))
    t_hi = min(float(np.max(t_v)), float(cyl["t_max_mm"]))
    if t_hi - t_lo < 1.0:
        t_lo, t_hi = float(np.min(t_v)), float(np.max(t_v))
    span = max(t_hi - t_lo, 1.0)
    slices = [t_lo + 0.25 * span, t_lo + 0.50 * span, t_lo + 0.75 * span]

    angles = np.linspace(0.0, 2.0 * math.pi, n_rays, endpoint=False)
    dirs_2d = np.cos(angles)[:, None] * e1[None, :] + np.sin(angles)[:, None] * e2[None, :]

    # Start rays right on the cylinder axis so even zero-gap bore walls are hit cleanly
    all_tris = np.asarray(collar_mesh.triangles, dtype=np.float64)
    tri_t = np.einsum("ijk,k->ij", all_tris - origin[None, None, :], u)
    tri_tmin = np.min(tri_t, axis=1)
    tri_tmax = np.max(tri_t, axis=1)
    hit_all_slices = np.zeros(n_rays, dtype=bool)
    for ts in slices:
        sl_mask = (tri_tmin <= ts + 0.15) & (tri_tmax >= ts - 0.15)
        if not np.any(sl_mask):
            continue
        sub_mesh = trimesh.Trimesh(
            vertices=all_tris[sl_mask].reshape(-1, 3),
            faces=np.arange(int(np.sum(sl_mask)) * 3).reshape(-1, 3),
            process=False,
        )
        origins = np.repeat((origin + ts * u)[None, :], n_rays, axis=0)
        hit_mask, _, _ = _raycast_first_hit(sub_mesh, origins, dirs_2d, t_min=0.1)
        hit_all_slices |= hit_mask

    open_rays = int(np.sum(~hit_all_slices))
    slit_angle_deg = round(open_rays * (360.0 / n_rays), 1)
    return {
        "has_relief_slit": open_rays >= 1,
        "open_slit_rays": open_rays,
        "slit_angle_deg": slit_angle_deg,
    }


def _check_twopiece_split_gap(
    mesh_b: trimesh.Trimesh,
    mesh_mate: trimesh.Trimesh,
    cyl: Dict[str, Any],
    fastener_meshes: Sequence[trimesh.Trimesh] = (),
) -> Dict[str, Any]:
    """Verify two distinct clamshell halves have a real compression preload gap (>= 0.20 mm) across their split seam."""
    if _is_empty_mesh(mesh_b) or _is_empty_mesh(mesh_mate):
        return {"has_split_gap": False, "measured_gap_mm": 0.0, "detail": "Empty clamshell mesh"}
    u = cyl["axis"] / max(float(np.linalg.norm(cyl["axis"])), 1e-12)
    c_b = np.asarray(mesh_b.centroid, dtype=np.float64)
    c_m = np.asarray(mesh_mate.centroid, dtype=np.float64)
    diff = c_m - c_b
    diff_perp = diff - np.dot(diff, u) * u
    n_norm = float(np.linalg.norm(diff_perp))
    if n_norm < 1e-4:
        return {"has_split_gap": False, "measured_gap_mm": 0.0, "detail": "Identical or concentric centroids (no split plane)"}
    n_split = diff_perp / n_norm

    # Midplane between the two halves perpendicular to n_split
    mid_pt = 0.5 * (c_b + c_m)

    # Select facing split-seam triangles on mesh_b (normals pointing toward mesh_mate, near midplane)
    tc_b = np.asarray(mesh_b.triangles_center, dtype=np.float64)
    fn_b = np.asarray(mesh_b.face_normals, dtype=np.float64)
    dist_plane = np.abs((tc_b - mid_pt) @ n_split)
    facing_b = (fn_b @ n_split) > 0.70
    seam_mask = facing_b & (dist_plane <= 8.0)
    if int(np.sum(seam_mask)) < 4:
        # Relax plane distance slightly if halves are asymmetric in thickness
        seam_mask = facing_b & (dist_plane <= 20.0)
    if int(np.sum(seam_mask)) < 2:
        # Fallback: sample opposing surfaces of mesh_b
        pts_b, _ = _sample_mesh_surface_det(mesh_b, n_points=1000)
        cand_pts = pts_b
    else:
        cand_pts = tc_b[seam_mask]

    # If clamp fastener meshes exist, prioritize seam triangles within +/- 25mm axially of fastener centroids
    if fastener_meshes:
        f_ts = [float(np.dot(np.asarray(fm.centroid) - cyl["origin"], u)) for fm in fastener_meshes]
        f_lo, f_hi = min(f_ts) - 25.0, max(f_ts) + 25.0
        pt_ts = (cand_pts - cyl["origin"]) @ u
        near_f = (pt_ts >= f_lo) & (pt_ts <= f_hi)
        if int(np.sum(near_f)) >= 4:
            cand_pts = cand_pts[near_f]

    # Compute distance from seam points on b to mesh_mate's facing seam surface
    tc_m = np.asarray(mesh_mate.triangles_center, dtype=np.float64)
    fn_m = np.asarray(mesh_mate.face_normals, dtype=np.float64)
    pts_m, nrms_m = _sample_mesh_surface_det(mesh_mate, n_points=2500)
    opp_m = (nrms_m @ (-n_split)) > 0.65
    mate_pts = pts_m[opp_m] if int(np.sum(opp_m)) >= 10 else np.vstack([pts_m, tc_m])

    # Project along n_split AND check 3D proximity so laterally offset faces don't fake a gap
    tree = cKDTree(mate_pts)
    dists, idx = tree.query(cand_pts, k=1)
    # Keep seam points that actually face mesh_mate directly (within 8mm 3D proximity)
    close_mask = dists <= 8.0
    if int(np.sum(close_mask)) < 2:
        return {"has_split_gap": False, "measured_gap_mm": round(float(np.min(dists)), 3), "detail": "No opposing split-seam faces within 8 mm"}

    # Exact normal gap along split axis between paired opposing seam points
    matched_b = cand_pts[close_mask]
    matched_m = mate_pts[idx[close_mask]]
    normal_gaps = (matched_m - matched_b) @ n_split
    # Filter out large step jumps (> 5 mm) and measure p25/median seam gap
    seam_gaps = normal_gaps[normal_gaps <= 5.5]
    if len(seam_gaps) == 0:
        return {"has_split_gap": False, "measured_gap_mm": round(float(np.min(dists)), 3), "detail": "Opposing seam faces separated > 5.5 mm"}

    gap_p25 = float(np.percentile(seam_gaps, 25))
    gap_med = float(np.median(seam_gaps))
    # Require real compression preload gap >= 0.18 mm (allows 0.02 mm STL chord tolerance on 0.20 mm nominal)
    ok = (0.18 <= gap_med <= 5.0) and (gap_p25 >= 0.12)
    return {
        "has_split_gap": ok,
        "measured_gap_mm": round(gap_med, 3),
        "gap_p25_mm": round(gap_p25, 3),
        "detail": f"2-piece split seam median gap={gap_med:.2f} mm (p25={gap_p25:.2f} mm)",
    }


def _min_points_to_triangles_dist_mm(
    pts: np.ndarray,
    tris: np.ndarray,
    *,
    chunk_tris: int = 256,
) -> float:
    """Exact vectorized minimum Euclidean distance from point cloud `pts (M, 3)` to `tris (K, 3, 3)`."""
    if len(pts) == 0 or len(tris) == 0:
        return float("inf")
    pts = np.asarray(pts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.float64)
    pts_lo = np.min(pts, axis=0)
    pts_hi = np.max(pts, axis=0)
    best_sq = float("inf")

    for t0 in range(0, len(tris), chunk_tris):
        tc = tris[t0 : t0 + chunk_tris]
        # Fast chunk/per-triangle AABB lower-bound cull against current best_sq
        if math.isfinite(best_sq):
            tc_lo = np.min(tc, axis=1)
            tc_hi = np.max(tc, axis=1)
            gap_v = np.maximum(0.0, np.maximum(tc_lo - pts_hi[None, :], pts_lo[None, :] - tc_hi))
            lb_sq = np.einsum("ij,ij->i", gap_v, gap_v)
            keep_t = lb_sq < best_sq
            if not np.any(keep_t):
                continue
            tc = tc[keep_t]
        a = tc[:, 0, :]            # (C, 3)
        b = tc[:, 1, :]
        c = tc[:, 2, :]
        ab = b - a                 # (C, 3)
        ac = c - a                 # (C, 3)
        bc = c - b                 # (C, 3)

        ap = pts[:, None, :] - a[None, :, :]   # (M, C, 3)
        d1 = np.einsum("jk,ijk->ij", ab, ap)
        d2 = np.einsum("jk,ijk->ij", ac, ap)

        bp = pts[:, None, :] - b[None, :, :]
        d3 = np.einsum("jk,ijk->ij", ab, bp)
        d4 = np.einsum("jk,ijk->ij", ac, bp)

        cp = pts[:, None, :] - c[None, :, :]
        d5 = np.einsum("jk,ijk->ij", ab, cp)
        d6 = np.einsum("jk,ijk->ij", ac, cp)

        vc = d1 * d4 - d3 * d2
        vb = d5 * d2 - d1 * d6
        va = d3 * d6 - d5 * d4

        # Start with interior barycentric projection, then override Voronoi vertex/edge regions
        denom_in = va + vb + vc
        inv_in = np.where(np.abs(denom_in) > 1e-12, 1.0 / np.where(np.abs(denom_in) > 1e-12, denom_in, 1.0), 0.0)
        v_in = vb * inv_in
        w_in = vc * inv_in
        closest = a[None, :, :] + v_in[:, :, None] * ab[None, :, :] + w_in[:, :, None] * ac[None, :, :]

        # Edge BC
        m_bc = (va <= 0.0) & ((d4 - d3) >= 0.0) & ((d5 - d6) >= 0.0)
        if np.any(m_bc):
            den = (d4 - d3) + (d5 - d6)
            w = np.where(den > 1e-12, (d4 - d3) / np.where(den > 1e-12, den, 1.0), 0.0)
            p_bc = b[None, :, :] + w[:, :, None] * bc[None, :, :]
            closest = np.where(m_bc[:, :, None], p_bc, closest)

        # Edge AC
        m_ac = (vb <= 0.0) & (d2 >= 0.0) & (d6 <= 0.0)
        if np.any(m_ac):
            den = d2 - d6
            w = np.where(den > 1e-12, d2 / np.where(den > 1e-12, den, 1.0), 0.0)
            p_ac = a[None, :, :] + w[:, :, None] * ac[None, :, :]
            closest = np.where(m_ac[:, :, None], p_ac, closest)

        # Edge AB
        m_ab = (vc <= 0.0) & (d1 >= 0.0) & (d3 <= 0.0)
        if np.any(m_ab):
            den = d1 - d3
            v = np.where(den > 1e-12, d1 / np.where(den > 1e-12, den, 1.0), 0.0)
            p_ab = a[None, :, :] + v[:, :, None] * ab[None, :, :]
            closest = np.where(m_ab[:, :, None], p_ab, closest)

        # Vertex C, B, A
        m_c = (d6 >= 0.0) & (d5 <= d6)
        if np.any(m_c):
            closest = np.where(m_c[:, :, None], c[None, :, :], closest)
        m_b = (d3 >= 0.0) & (d4 <= d3)
        if np.any(m_b):
            closest = np.where(m_b[:, :, None], b[None, :, :], closest)
        m_a = (d1 <= 0.0) & (d2 <= 0.0)
        if np.any(m_a):
            closest = np.where(m_a[:, :, None], a[None, :, :], closest)

        diff = pts[:, None, :] - closest
        sq = np.einsum("ijk,ijk->ij", diff, diff)
        cur_min = float(np.min(sq))
        if cur_min < best_sq:
            best_sq = cur_min
            if best_sq <= 1e-10:
                return 0.0

    return math.sqrt(best_sq)


def _min_mesh_distance_mm(mesh_a: trimesh.Trimesh, mesh_b: trimesh.Trimesh) -> float:
    """Fast deterministic surface-to-surface minimum distance (mm) with exact local point-to-triangle fallback.

    Handles both real CAD clearance bores (exact point-to-triangle distance with zero flat-face
    discretization error) and solid-penetrating overlaps (returns 0.0 mm via odd-even point-in-solid).
    """
    if _is_empty_mesh(mesh_a) or _is_empty_mesh(mesh_b):
        return float("inf")
    b_a, b_b = mesh_a.bounds, mesh_b.bounds
    aabb_gap = np.maximum(0.0, np.maximum(b_a[0] - b_b[1], b_b[0] - b_a[1]))
    aabb_dist = float(np.linalg.norm(aabb_gap))
    if aabb_dist > 25.0:
        return round(aabb_dist, 3)

    # Order smaller mesh first so local AABB culling slashes candidate triangles on large shells
    small, big = (mesh_a, mesh_b) if float(mesh_a.area) <= float(mesh_b.area) else (mesh_b, mesh_a)
    s_lo, s_hi = small.bounds[0], small.bounds[1]

    # When AABBs overlap, check whether any surface points of `small` lie strictly inside `big`
    if aabb_dist <= 1e-6:
        probe_s, _ = _sample_mesh_surface_det(small, n_points=32)
        for pt in probe_s:
            if _point_inside_mesh(big, pt):
                return 0.0

    # Exact point-to-triangle check within local overlapping neighborhood (<= 4 mm margin)
    if aabb_dist <= 4.0:
        margin = 4.0
        big_tris = np.asarray(big.triangles, dtype=np.float64)
        if len(big_tris) > 0:
            t_lo = np.min(big_tris, axis=1)
            t_hi = np.max(big_tris, axis=1)
            ov = np.all((t_hi >= s_lo - margin) & (t_lo <= s_hi + margin), axis=1)
            local_tris = big_tris[ov]
            if len(local_tris) > 0:
                pts_s, _ = _sample_mesh_surface_det(small, n_points=240)
                verts_s = np.asarray(small.vertices, dtype=np.float64)
                if len(verts_s) > 160:
                    verts_s = verts_s[:: max(1, len(verts_s) // 160)]
                pts_small = np.vstack([pts_s, verts_s])
                best_d = _min_points_to_triangles_dist_mm(pts_small, local_tris)

                # Symmetric check for vertices of `big` inside `small`'s expanded AABB
                verts_b = np.asarray(big.vertices, dtype=np.float64)
                vb_ov = np.all((verts_b >= s_lo - margin) & (verts_b <= s_hi + margin), axis=1)
                local_vb = verts_b[vb_ov]
                if len(local_vb) > 0 and best_d > 1e-4:
                    if len(local_vb) > 200:
                        local_vb = local_vb[:: max(1, len(local_vb) // 200)]
                    small_tris = np.asarray(small.triangles, dtype=np.float64)
                    if len(small_tris) <= 2000:
                        d_sym = _min_points_to_triangles_dist_mm(local_vb, small_tris)
                        best_d = min(best_d, d_sym)
                return round(float(best_d), 3)

    pts_a, _ = _sample_mesh_surface_det(mesh_a, n_points=1200)
    pts_b, _ = _sample_mesh_surface_det(mesh_b, n_points=1200)
    pts_a = np.vstack([pts_a, np.asarray(mesh_a.vertices, dtype=np.float64)])
    pts_b = np.vstack([pts_b, np.asarray(mesh_b.vertices, dtype=np.float64)])
    d, _ = cKDTree(pts_a).query(pts_b, k=1)
    return round(float(np.min(d)), 3)


def _check_fastener_spans_clamp(
    f_mesh: trimesh.Trimesh,
    body_b: trimesh.Trimesh,
    body_mate_or_a: Optional[trimesh.Trimesh],
    *,
    is_single_piece_collar: bool = False,
    cyl: Optional[Dict[str, Any]] = None,
    cached_body_b_tree: Optional[cKDTree] = None,
) -> Tuple[bool, str]:
    """Prove a clamp fastener mesh physically engages both sides of the clamp joint."""
    if _is_empty_mesh(f_mesh) or _is_empty_mesh(body_b):
        return False, "empty fastener or clamp body mesh"
    d_b = _min_mesh_distance_mm(f_mesh, body_b)
    if d_b > 1.5:
        return False, f"fastener is {d_b:.2f} mm away from clamp body (> 1.5 mm)"

    if body_mate_or_a is not None and not is_single_piece_collar:
        if _is_empty_mesh(body_mate_or_a):
            return False, "empty mating body mesh"
        d_m = _min_mesh_distance_mm(f_mesh, body_mate_or_a)
        if d_m > 1.5:
            return False, f"fastener does not reach mating body (gap={d_m:.2f} mm > 1.5 mm)"
        return True, f"spans both clamp halves (gaps {d_b:.2f}/{d_m:.2f} mm)"

    # Single-piece split collar: fastener must span across both sides of the collar's clamping ears
    ext = f_mesh.extents
    max_len = float(np.max(ext))
    if max_len < 3.0:
        return False, f"fastener too short ({max_len:.1f} mm) to span split collar ears"
    pts_f = np.asarray(f_mesh.vertices, dtype=np.float64)
    if len(pts_f) < 4:
        return False, "fastener mesh has insufficient vertices"
    c_f = np.asarray(f_mesh.centroid, dtype=np.float64)
    cov_f = np.cov((pts_f - c_f).T)
    if cov_f.shape != (3, 3):
        return False, "degenerate fastener geometry"
    _, eigvecs = np.linalg.eigh(cov_f)
    f_ax = eigvecs[:, 2]
    t_f = (pts_f - c_f) @ f_ax
    lo_pts = pts_f[t_f <= float(np.percentile(t_f, 25))]
    hi_pts = pts_f[t_f >= float(np.percentile(t_f, 75))]
    if cached_body_b_tree is not None:
        tree_b = cached_body_b_tree
    else:
        pts_b, _ = _sample_mesh_surface_det(body_b, n_points=2000)
        tree_b = cKDTree(np.vstack([pts_b, np.asarray(body_b.vertices, dtype=np.float64)]))
    d_lo = float(np.min(tree_b.query(lo_pts, k=1)[0]))
    d_hi = float(np.min(tree_b.query(hi_pts, k=1)[0]))
    lo_ok = (d_lo <= 1.5) or _point_inside_mesh(body_b, np.mean(lo_pts, axis=0))
    hi_ok = (d_hi <= 1.5) or _point_inside_mesh(body_b, np.mean(hi_pts, axis=0))
    if lo_ok and hi_ok:
        return True, f"spans split collar ears (end gaps {d_lo:.2f}/{d_hi:.2f} mm)"
    return False, f"fastener ends do not engage both split collar ears (gaps {d_lo:.2f}/{d_hi:.2f} mm)"


def _compute_bolt_preload_n(
    fastener_names: Sequence[str],
    dj: Dict[str, Any],
) -> Tuple[float, str]:
    """Compute total normal clamp force (N) from explicit preload/torque or conservative metric bolt defaults.

    Enforces physical substrate preload caps on BOTH `bolt_preload_n` and `bolt_torque_Nm` so an M2 polymer
    insert cannot claim 50,000 N preload to game the axial slip safety factor.
    """
    n_bolts = len(fastener_names)
    if n_bolts == 0:
        return 0.0, "0 fasteners"

    substrate = str(dj.get("bolt_substrate", "polymer_insert")).lower()
    is_metal = substrate in ("metal", "aluminum", "steel", "titanium", "stainless")
    table = _DEFAULT_BOLT_PRELOAD_METAL_N if is_metal else _DEFAULT_BOLT_PRELOAD_POLYMER_N
    cap_mult = 1.5 if is_metal else 1.4
    k_nut = max(0.10, float(dj.get("nut_factor_k", 0.20)))

    total_n = 0.0
    sizes: List[str] = []
    capped = False
    for fn in fastener_names:
        m = re.search(r"M(\d+(?:\.\d+)?)", fn, re.IGNORECASE)
        sz_key = f"M{m.group(1)}" if m else "M3"
        d_mm = float(dj.get("bolt_dia_mm", _METRIC_DIA_MM.get(sz_key, 3.0)))
        max_bolt_n = table.get(sz_key, 1700.0 if is_metal else 600.0) * cap_mult
        if dj.get("bolt_preload_n") is not None:
            f_calc = max(0.0, float(dj["bolt_preload_n"]))
            if f_calc > max_bolt_n:
                f_calc = max_bolt_n
                capped = True
            total_n += f_calc
        elif dj.get("bolt_torque_Nm") is not None:
            t_nm = max(0.0, float(dj["bolt_torque_Nm"]))
            f_calc = t_nm / max(k_nut * (d_mm / 1000.0), 1e-6)
            if f_calc > max_bolt_n:
                f_calc = max_bolt_n
                capped = True
            total_n += f_calc
        else:
            total_n += table.get(sz_key, 320.0)
        sizes.append(sz_key)

    sz_lbl = sizes[0] if len(set(sizes)) == 1 else "/".join(sorted(set(sizes)))
    cap_tag = " [capped to substrate limit]" if capped else ""
    return total_n, f"{n_bolts}x {sz_lbl} ({'metal' if is_metal else 'polymer/insert'}) = {total_n:.0f} N{cap_tag}"


def _cardinal_2d_ray_hit_count(
    probe_pts: np.ndarray,
    blocker_meshes: Sequence[trimesh.Trimesh],
    b_lo: np.ndarray,
    b_hi: np.ndarray,
    ax: int,
    sgn: float,
    *,
    t_min: float = 0.04,
    t_max: Optional[float] = None,
    grid_n: int = 16,
) -> int:
    """Exact 2D-projected cardinal ray-triangle hit counter accelerated by a 2D uniform grid.

    Mathematically identical to 3D Möller-Trumbore along `±ax` with `|n_ax| > 0.15` grazing filter
    and physical travel cap `t_max` so distant enclosure walls (e.g., 250 mm away) cannot falsely
    claim capture of a loose unretained part.
    """
    u1, u2 = [i for i in (0, 1, 2) if i != ax]
    lo1, hi1 = float(b_lo[u1]), float(b_hi[u1])
    lo2, hi2 = float(b_lo[u2]), float(b_hi[u2])
    span1 = max(hi1 - lo1, 1e-3)
    span2 = max(hi2 - lo2, 1e-3)

    # Collect ONLY non-grazing triangles from blockers intersecting this direction's bounded 2D corridor
    tri_chunks: List[np.ndarray] = []
    for bm in blocker_meshes:
        if _is_empty_mesh(bm):
            continue
        m_lo, m_hi = bm.bounds[0], bm.bounds[1]
        if m_hi[u1] < lo1 - 0.1 or m_lo[u1] > hi1 + 0.1:
            continue
        if m_hi[u2] < lo2 - 0.1 or m_lo[u2] > hi2 + 0.1:
            continue
        if sgn > 0.0 and m_hi[ax] < float(b_lo[ax]) + t_min:
            continue
        if sgn < 0.0 and m_lo[ax] > float(b_hi[ax]) - t_min:
            continue
        if t_max is not None:
            if sgn > 0.0 and m_lo[ax] > float(b_hi[ax]) + t_max:
                continue
            if sgn < 0.0 and m_hi[ax] < float(b_lo[ax]) - t_max:
                continue

        fn = np.asarray(bm.face_normals, dtype=np.float64)
        tris = np.asarray(bm.triangles, dtype=np.float64)
        if len(tris) == 0:
            continue
        # Pre-filter grazing parallel faces (|n_ax| <= 0.15) BEFORE AABB check
        keep = np.abs(fn[:, ax]) > 0.15
        if not np.any(keep):
            continue
        tris = tris[keep]
        t_lo = np.min(tris, axis=1)
        t_hi = np.max(tris, axis=1)
        in_cor = (
            (t_hi[:, u1] >= lo1 - 0.05)
            & (t_lo[:, u1] <= hi1 + 0.05)
            & (t_hi[:, u2] >= lo2 - 0.05)
            & (t_lo[:, u2] <= hi2 + 0.05)
        )
        if sgn > 0.0:
            in_cor &= t_hi[:, ax] >= float(b_lo[ax]) + t_min
            if t_max is not None:
                in_cor &= t_lo[:, ax] <= float(b_hi[ax]) + t_max
        else:
            in_cor &= t_lo[:, ax] <= float(b_hi[ax]) - t_min
            if t_max is not None:
                in_cor &= t_hi[:, ax] >= float(b_lo[ax]) - t_max
        if np.any(in_cor):
            tri_chunks.append(tris[in_cor])

    if not tri_chunks:
        return 0
    cand_tris = np.vstack(tri_chunks)

    # 2D triangle vertices & precomputed edge denominators in (u1, u2)
    v0_1, v0_2, v0_a = cand_tris[:, 0, u1], cand_tris[:, 0, u2], cand_tris[:, 0, ax]
    v1_1, v1_2, v1_a = cand_tris[:, 1, u1], cand_tris[:, 1, u2], cand_tris[:, 1, ax]
    v2_1, v2_2, v2_a = cand_tris[:, 2, u1], cand_tris[:, 2, u2], cand_tris[:, 2, ax]
    e1_1, e1_2 = v1_1 - v0_1, v1_2 - v0_2
    e2_1, e2_2 = v2_1 - v0_1, v2_2 - v0_2
    denom = e1_1 * e2_2 - e1_2 * e2_1
    nz = np.abs(denom) > 1e-10
    if not np.any(nz):
        return 0

    v0_1, v0_2, v0_a = v0_1[nz], v0_2[nz], v0_a[nz]
    v1_a, v2_a = v1_a[nz], v2_a[nz]
    e1_1, e1_2, e2_1, e2_2 = e1_1[nz], e1_2[nz], e2_1[nz], e2_2[nz]
    inv_den = 1.0 / denom[nz]
    t_lo1 = np.minimum(np.minimum(v0_1, v0_1 + e1_1), v0_1 + e2_1)
    t_hi1 = np.maximum(np.maximum(v0_1, v0_1 + e1_1), v0_1 + e2_1)
    t_lo2 = np.minimum(np.minimum(v0_2, v0_2 + e1_2), v0_2 + e2_2)
    t_hi2 = np.maximum(np.maximum(v0_2, v0_2 + e1_2), v0_2 + e2_2)

    # Bin probe points into 2D (grid_n x grid_n) cells over body_b's transverse projection
    p1 = probe_pts[:, u1]
    p2 = probe_pts[:, u2]
    pa = probe_pts[:, ax]
    c1 = np.clip(np.floor((p1 - lo1) / span1 * grid_n).astype(int), 0, grid_n - 1)
    c2 = np.clip(np.floor((p2 - lo2) / span2 * grid_n).astype(int), 0, grid_n - 1)
    cell_ids = c1 * grid_n + c2

    # Compute each triangle's grid-cell range
    tc1_lo = np.clip(np.floor((t_lo1 - lo1) / span1 * grid_n).astype(int), 0, grid_n - 1)
    tc1_hi = np.clip(np.floor((t_hi1 - lo1) / span1 * grid_n).astype(int), 0, grid_n - 1)
    tc2_lo = np.clip(np.floor((t_lo2 - lo2) / span2 * grid_n).astype(int), 0, grid_n - 1)
    tc2_hi = np.clip(np.floor((t_hi2 - lo2) / span2 * grid_n).astype(int), 0, grid_n - 1)

    solid_hits = 0
    for cid in np.unique(cell_ids):
        i1 = int(cid // grid_n)
        i2 = int(cid % grid_n)
        t_idx = np.where((tc1_lo <= i1) & (tc1_hi >= i1) & (tc2_lo <= i2) & (tc2_hi >= i2))[0]
        if len(t_idx) == 0:
            continue
        p_idx = np.where(cell_ids == cid)[0]
        # Exact 2D barycentric hit test for probes in cell vs triangles in cell (chunked for tiny RAM)
        pp1 = p1[p_idx][:, None]
        pp2 = p2[p_idx][:, None]
        ppa = pa[p_idx][:, None]
        hit_p = np.zeros(len(p_idx), dtype=bool)
        for k0 in range(0, len(t_idx), 512):
            sl = t_idx[k0 : k0 + 512]
            d1 = pp1 - v0_1[sl][None, :]
            d2 = pp2 - v0_2[sl][None, :]
            idn = inv_den[sl][None, :]
            bu = (d1 * e2_2[sl][None, :] - d2 * e2_1[sl][None, :]) * idn
            bv = (e1_1[sl][None, :] * d2 - e1_2[sl][None, :] * d1) * idn
            in_tri = (bu >= -1e-6) & (bv >= -1e-6) & ((bu + bv) <= 1.0 + 1e-6)
            if not np.any(in_tri):
                continue
            bw = 1.0 - bu - bv
            a_hit = bw * v0_a[sl][None, :] + bu * v1_a[sl][None, :] + bv * v2_a[sl][None, :]
            travel = (a_hit - ppa) * sgn
            ahead = travel > t_min
            if t_max is not None:
                ahead &= travel <= t_max
            hit_p |= np.any(in_tri & ahead, axis=1)
        solid_hits += int(np.sum(hit_p))
        if solid_hits >= 16:
            # Sufficient solid capture hits proven in this direction — fast early exit!
            return solid_hits
    return solid_hits


def _check_6dir_translation_escape(
    body_b: trimesh.Trimesh,
    blocker_meshes: Sequence[trimesh.Trimesh],
    parent_a: trimesh.Trimesh,
    *,
    assembly_axis: Optional[str] = None,
    require_both_axis_dirs: bool = True,
) -> Dict[str, Any]:
    """6-direction (+X/-X/+Y/-Y/+Z/-Z) unobstructed translation escape ray-cast proof.

    Samples dense surface points on `body_b` and casts rays to infinity in each of the 6 cardinal
    directions against `blocker_meshes` (parent + fasteners + neighboring structural stops).
    If `body_b` can translate freely along its assembly/pull-off axis with zero physical collision,
    it is an unbacked slip-fit / blind cap -> FAIL (`UNBACKED_DECLARED_JOINT`).
    """
    if _is_empty_mesh(body_b) or _is_empty_mesh(parent_a) or not blocker_meshes:
        return {
            "passed": False,
            "escapable_dirs": list(_CARDINAL_DIRS.keys()),
            "blocked_dirs": [],
            "checked_axis": assembly_axis or "auto",
            "detail": "No valid parent/body/blocker geometry available",
        }

    b_lo, b_hi = body_b.bounds[0], body_b.bounds[1]
    b_ext = np.maximum(b_hi - b_lo, 1.0)
    pts_b, _ = _sample_mesh_surface_det(body_b, n_points=320)
    # Include triangle centers (subsampled if huge) so small lugs/flanges are always probed
    tc_b = np.asarray(body_b.triangles_center, dtype=np.float64)
    if len(tc_b) > 256:
        step = max(1, len(tc_b) // 256)
        tc_b = tc_b[::step]
    probe_pts = np.vstack([pts_b, tc_b])

    blocked_dirs: List[str] = []
    escapable_dirs: List[str] = []
    hit_counts: Dict[str, int] = {}

    dir_specs = (
        ("+X", 0, +1.0),
        ("-X", 0, -1.0),
        ("+Y", 1, +1.0),
        ("-Y", 1, -1.0),
        ("+Z", 2, +1.0),
        ("-Z", 2, -1.0),
    )
    for d_name, ax, sgn in dir_specs:
        # Bound ray travel to physical capture distance so distant enclosure walls (e.g. 250 mm away)
        # cannot falsely capture a loose unretained part, and require >= 3 non-grazing hits.
        t_cap = max(8.0, 0.5 * float(b_ext[ax]))
        solid_hits = _cardinal_2d_ray_hit_count(probe_pts, blocker_meshes, b_lo, b_hi, ax, sgn, t_max=t_cap)
        hit_counts[d_name] = solid_hits
        if solid_hits >= 3:
            blocked_dirs.append(d_name)
        else:
            escapable_dirs.append(d_name)

    # Determine assembly / pull-off axis to test
    if assembly_axis:
        ax_clean = assembly_axis.strip().upper()
        if ax_clean in _CARDINAL_DIRS:
            checked_dirs = [ax_clean] if not require_both_axis_dirs else [ax_clean, ("-" if ax_clean[0] == "+" else "+") + ax_clean[1]]
            checked_axis = ax_clean
        elif ax_clean in ("X", "Y", "Z"):
            checked_dirs = [f"+{ax_clean}", f"-{ax_clean}"]
            checked_axis = ax_clean
        else:
            checked_dirs = ["+X", "-X"]
            checked_axis = "X"
    else:
        diff = np.asarray(body_b.centroid, dtype=np.float64) - np.asarray(parent_a.centroid, dtype=np.float64)
        ax_idx = int(np.argmax(np.abs(diff)))
        ax_letter = ("X", "Y", "Z")[ax_idx]
        if require_both_axis_dirs:
            checked_dirs = [f"+{ax_letter}", f"-{ax_letter}"]
        else:
            sgn = "+" if diff[ax_idx] >= 0 else "-"
            checked_dirs = [f"{sgn}{ax_letter}"]
        checked_axis = ax_letter

    free_on_axis = [d for d in checked_dirs if d in escapable_dirs]
    # Also fail if ANY axis is completely unobstructed in BOTH directions (unconstrained slide-through!)
    unconstrained_axes = [ax for ax in ("X", "Y", "Z") if (f"+{ax}" in escapable_dirs and f"-{ax}" in escapable_dirs)]

    passed = (len(free_on_axis) == 0) and (len(unconstrained_axes) == 0)
    if passed:
        detail = f"Captured on {checked_axis}-axis ({len(blocked_dirs)}/6 dirs blocked; hits={ {d: hit_counts[d] for d in checked_dirs} })"
    else:
        reasons = []
        if free_on_axis:
            reasons.append(f"free translation escape along {free_on_axis}")
        if unconstrained_axes:
            reasons.append(f"unconstrained slide-through on {unconstrained_axes}")
        detail = "; ".join(reasons) + f" (escapable={escapable_dirs})"

    return {
        "passed": passed,
        "escapable_dirs": escapable_dirs,
        "blocked_dirs": blocked_dirs,
        "checked_axis": checked_axis,
        "hit_counts": hit_counts,
        "detail": detail,
    }


def _check_adhesive_contact_and_mass(
    mesh_a: trimesh.Trimesh,
    mesh_b: trimesh.Trimesh,
    dj: Dict[str, Any],
    *,
    min_area_mm2: float = 50.0,
    max_gap_mm: float = 1.0,
    max_mass_g: float = 50.0,
) -> Dict[str, Any]:
    """Verify adhesive/VHB joint has >= 50 mm^2 opposing planar overlap within <= 1.0 mm gap and mass <= 50 g."""
    if _is_empty_mesh(mesh_a) or _is_empty_mesh(mesh_b):
        return {
            "passed": False,
            "area_ok": False,
            "mass_ok": False,
            "contact_area_mm2": 0.0,
            "mass_g": 0.0,
            "detail": "empty mesh in adhesive contact check",
        }
    n_a = 3600
    n_b = 2400
    pts_a, nrms_a = _sample_mesh_surface_det(mesh_a, n_points=n_a)
    pts_b, nrms_b = _sample_mesh_surface_det(mesh_b, n_points=n_b)
    tree_a = cKDTree(pts_a)

    # Estimate typical sample spacing on mesh_a so large flat CAD faces still evaluate exact plane normal gap
    spacing_a = math.sqrt(max(float(mesh_a.area), 1.0) / n_a)
    lat_tol = max(max_gap_mm + 0.5, 2.2 * spacing_a)

    dists, idx = tree_a.query(pts_b, k=1)
    dots = np.sum(nrms_b * nrms_a[idx], axis=1)
    plane_gap = np.abs(np.sum((pts_b - pts_a[idx]) * nrms_a[idx], axis=1))
    contact_mask = (dists <= lat_tol) & (plane_gap <= max_gap_mm) & (dots < -0.65)
    contact_area_mm2 = float(mesh_b.area) * (float(np.sum(contact_mask)) / max(len(pts_b), 1))

    # Mass check: explicit mass_g in config OR volume * density (default 1.2 g/cm^3, clamped >= 0.5 g/cm^3 physical floor)
    if dj.get("mass_g") is not None:
        mass_g = float(dj["mass_g"])
        if not math.isfinite(mass_g) or mass_g < 0.0:
            mass_g = float("inf")
    else:
        raw_density = float(dj.get("density_g_cm3", 1.2))
        if not math.isfinite(raw_density):
            raw_density = 1.2
        density_g_cm3 = max(0.5, raw_density)
        vol_mm3 = abs(float(mesh_b.volume)) if mesh_b.is_volume else abs(float(np.prod(mesh_b.extents)) * 0.5)
        mass_g = vol_mm3 * (density_g_cm3 / 1000.0)

    area_ok = contact_area_mm2 >= min_area_mm2
    mass_ok = mass_g <= max_mass_g
    return {
        "passed": area_ok and mass_ok,
        "area_ok": area_ok,
        "mass_ok": mass_ok,
        "contact_area_mm2": round(contact_area_mm2, 1),
        "mass_g": round(mass_g, 1),
        "detail": f"overlap={contact_area_mm2:.1f} mm² (req >={min_area_mm2:.0f}), mass={mass_g:.1f} g (req <={max_mass_g:.0f} g)",
    }


def _check_thread_or_seal_overlap(
    mesh_a: trimesh.Trimesh,
    mesh_b: trimesh.Trimesh,
    *,
    mechanism: str = "factory_thread",
) -> Dict[str, Any]:
    """Verify factory_thread / prop_shaft_pin_and_nut / factory_seal has BOTH physical contact (gap <= 1.0 mm)
    AND coaxial radial alignment with positive axial engagement (`>= 0.5x D` for seals, `>= 1.0x D` for threads).
    """
    if _is_empty_mesh(mesh_a) or _is_empty_mesh(mesh_b):
        return {
            "passed": False,
            "gap_mm": float("inf"),
            "axial_overlap_mm": 0.0,
            "overlap_diameters": 0.0,
            "radial_offset_mm": float("inf"),
            "detail": "empty mesh in thread/seal overlap check",
        }
    gap_mm = _min_mesh_distance_mm(mesh_a, mesh_b)
    cyl_b = estimate_cylinder_axis_and_radius(mesh_b)
    u, e1, e2 = _orthonormal_basis(cyl_b["axis"])
    origin = cyl_b["origin"]
    r_b = max(float(cyl_b["r_outer_mm"]), 0.5)
    d_minor = max(2.0 * r_b, 1.0)

    verts_a = np.asarray(mesh_a.vertices, dtype=np.float64)
    verts_b = np.asarray(mesh_b.vertices, dtype=np.float64)
    rel_a = verts_a - origin
    t_a = rel_a @ u
    t_b = (verts_b - origin) @ u
    ov_lo = max(float(np.min(t_a)), float(np.min(t_b)))
    ov_hi = min(float(np.max(t_a)), float(np.max(t_b)))
    ax_ov = max(0.0, ov_hi - ov_lo)
    ov_ratio = ax_ov / d_minor

    # Radial coaxial check: if mesh_a is a similar-sized cylinder (r_a <= 1.6 * r_b), check axis-to-axis offset;
    # if mesh_a is a larger bulkhead/plate, check that mesh_a's geometry surrounds/contacts mesh_b's axis in the overlap zone.
    cyl_a = estimate_cylinder_axis_and_radius(mesh_a)
    r_a = max(float(cyl_a["r_outer_mm"]), 0.5)
    ax_diff = cyl_a["origin"] - origin
    ax_diff_perp = ax_diff - float(np.dot(ax_diff, u)) * u
    axis_offset_mm = float(np.linalg.norm(ax_diff_perp))
    rad_tol = max(1.5, 0.25 * d_minor)

    if r_a <= 1.6 * r_b:
        radial_offset_mm = axis_offset_mm
        coaxial_ok = radial_offset_mm <= rad_tol
    else:
        # Bulkhead/endcap: sample mesh_a inside the axial overlap band and verify proximity to mesh_b's bore perimeter
        pts_a, _ = _sample_mesh_surface_det(mesh_a, n_points=1200)
        rel_pa = pts_a - origin
        t_pa = rel_pa @ u
        in_ov = (t_pa >= ov_lo - 1.5) & (t_pa <= ov_hi + 1.5)
        if np.any(in_ov):
            r_pa = np.hypot(rel_pa[in_ov] @ e1, rel_pa[in_ov] @ e2)
            radial_offset_mm = max(0.0, float(np.min(np.abs(r_pa - r_b))))
            # If mesh_b sits strictly inside mesh_a (e.g., penetrator centered in solid endcap), radial offset is 0
            if _point_inside_mesh(mesh_a, origin + 0.5 * (ov_lo + ov_hi) * u):
                radial_offset_mm = 0.0
            coaxial_ok = radial_offset_mm <= rad_tol
        else:
            radial_offset_mm = float("inf")
            coaxial_ok = False

    min_ov_ratio = 0.5 if mechanism == "factory_seal" else 1.0
    passed = (gap_mm <= 1.0) and coaxial_ok and (ov_ratio >= min_ov_ratio)
    return {
        "passed": passed,
        "gap_mm": round(gap_mm, 3),
        "axial_overlap_mm": round(ax_ov, 2),
        "overlap_diameters": round(ov_ratio, 2),
        "radial_offset_mm": round(radial_offset_mm, 2) if math.isfinite(radial_offset_mm) else 999.0,
        "detail": (
            f"gap={gap_mm:.2f} mm (<=1.0 mm) | coaxial overlap={ax_ov:.1f} mm "
            f"({ov_ratio:.2f}×Ø >= {min_ov_ratio:.1f}×Ø, radial_off={radial_offset_mm:.2f} mm)"
        ),
    }


# ==============================================================================
# 2. Full Declared-Joint Anti-Gamification Auditor
# ==============================================================================

def _extract_verified_bolted_fasteners(rdata: Optional[Dict[str, Any]]) -> Set[str]:
    """Parse fastener body names verified as BOLTED from an existing `retention_audit.json` report."""
    verified: Set[str] = set()
    if not isinstance(rdata, dict):
        return verified
    for lp in rdata.get("load_paths", []) or []:
        if str(lp.get("kind", "")).upper() == "BOLTED":
            detail = str(lp.get("detail", ""))
            for tok in re.findall(r"[A-Za-z0-9_]+(?:Screw|Bolt|Pin|Standoff|Dowel)[A-Za-z0-9_]*", detail, re.IGNORECASE):
                verified.add(tok)
            for tok in re.findall(r"(?:Screw|Bolt|Pin|Dowel)_[A-Za-z0-9_]+", detail):
                verified.add(tok)
    for edge in rdata.get("bolted_edges", []) or []:
        if isinstance(edge, dict):
            for fn in edge.get("fasteners", []) or []:
                verified.add(str(fn))
    return verified


def _extract_verified_bolted_pairs(rdata: Optional[Dict[str, Any]]) -> Dict[str, Set[Tuple[str, str]]]:
    """Map each verified fastener name to the exact sorted body pairs `(body1, body2)` it bolts together."""
    by_fn: Dict[str, Set[Tuple[str, str]]] = {}
    if not isinstance(rdata, dict):
        return by_fn
    for edge in rdata.get("bolted_edges", []) or []:
        if not isinstance(edge, dict):
            continue
        ba = str(edge.get("a") or edge.get("body_a") or "").strip()
        bb = str(edge.get("b") or edge.get("body_b") or "").strip()
        if not (ba and bb):
            continue
        pair = (min(ba, bb), max(ba, bb))
        for fn in edge.get("fasteners", []) or []:
            by_fn.setdefault(str(fn), set()).add(pair)
    return by_fn


def verify_declared_joints_against_meshes(
    declared_joints: Sequence[Dict[str, Any]],
    meshes: Optional[Dict[str, trimesh.Trimesh]] = None,
    *,
    verified_bolted_fasteners: Optional[Set[str]] = None,
    verified_bolted_pairs: Optional[Dict[str, Set[Tuple[str, str]]]] = None,
    default_axial_load_n: float = 50.0,
    locked_joint_keys: Optional[Set[str]] = None,
    mesh_load_error: Optional[str] = None,
) -> Dict[str, Any]:
    """Run all anti-gamification force-source, compliance, slip-SF, and B-Rep escape checks on `declared_joints`.

    Fails closed whenever meshes are missing or failed to load: schema-only runs NEVER mark clamps,
    pins, threads, or adhesives as `PASS`/`VERIFIED` (they emit `WARN` / `UNVERIFIED_GEOM` and `"pass": False`
    unless zero joints exist; if CAD mesh export failed with `mesh_load_error`, they emit `FAIL`).
    """
    bolted_set = set(verified_bolted_fasteners or ())
    bolted_pairs = dict(verified_bolted_pairs or {})
    has_meshes = bool(meshes)
    mesh_map: Dict[str, trimesh.Trimesh] = dict(meshes or {})

    # Cache per-body surface sampling + cKDTree so repeated fastener checks never rebuild trees
    _tree_cache: Dict[str, cKDTree] = {}

    def _get_body_tree(bname: str, m: trimesh.Trimesh) -> Optional[cKDTree]:
        if _is_empty_mesh(m):
            return None
        if bname not in _tree_cache:
            pts_b, _ = _sample_mesh_surface_det(m, n_points=2000)
            _tree_cache[bname] = cKDTree(np.vstack([pts_b, np.asarray(m.vertices, dtype=np.float64)]))
        return _tree_cache[bname]

    def _fastener_verified_for_pair(fn: str, b1: str, b2: Optional[str]) -> bool:
        if bolted_pairs:
            if not b2:
                return False
            pair = (min(b1, b2), max(b1, b2))
            return pair in bolted_pairs.get(fn, set())
        # Legacy flat `bolted_set` only trusted when no mesh is available to verify span directly
        return (not has_meshes) and (fn in bolted_set)

    results: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    n_pass = 0
    n_fail = 0
    n_warn = 0

    for dj in declared_joints:
        if not isinstance(dj, dict):
            continue
        a_name = str(dj.get("a", "")).strip()
        b_name = str(dj.get("b", "")).strip()
        mech = str(dj.get("mechanism", "unknown")).strip().lower()
        note = str(dj.get("note", ""))
        pair_key = f"{a_name}|{b_name}|{mech}"
        is_locked = (pair_key in locked_joint_keys) if locked_joint_keys is not None else False

        row: Dict[str, Any] = {
            "a": a_name,
            "b": b_name,
            "mechanism": mech,
            "force_source": "",
            "proof_summary": "",
            "status": "PASS",
            "code": "VERIFIED",
            "locked": is_locked,
            "note": note,
        }

        def _fail(code: str, msg: str, fix: str) -> None:
            nonlocal n_fail
            row["status"] = "FAIL"
            row["code"] = code
            row["proof_summary"] = msg
            n_fail += 1
            culprits.append(Culprit(entity=f"{b_name} ({mech})", message=msg, severity=Status.FAIL, suggested_fix=fix))

        def _warn(code: str, msg: str, fix: str = "") -> None:
            nonlocal n_warn
            if row["status"] != "FAIL":
                row["status"] = "WARN"
                row["code"] = code
                row["proof_summary"] = msg
                n_warn += 1
            culprits.append(Culprit(entity=f"{b_name} ({mech})", message=msg, severity=Status.WARN, suggested_fix=fix))

        def _unverified_no_meshes(detail_prefix: str) -> None:
            if mesh_load_error:
                _fail(
                    "CAD_MESH_LOAD_FAILED",
                    f"{detail_prefix} — CAD mesh export failed ({mesh_load_error}); refusing to pass unverified B-Rep proof!",
                    "Fix SolidCraft CLI / assembly_sc export errors and re-run retention audit.",
                )
            else:
                _warn(
                    "UNVERIFIED_GEOM",
                    f"{detail_prefix} [UNVERIFIED_GEOM: CAD meshes not loaded; B-Rep proof required before PASS]",
                    "Load assembly CAD meshes (`--live-cad` / valid `assembly_sc`) so 3D B-Rep proof runs.",
                )

        # ------------------------------------------------------------------
        # LAYER 1: Clamps (`clamshell_tube_clamp`, `split_collar_clamp`, `hose_clamp`, `flange_clamped`, ...)
        # ------------------------------------------------------------------
        if mech in CLAMP_ALL_MECHANISMS or ("clamp" in mech and mech != "prop_nut_clamped"):
            clamp_fasteners = [str(x) for x in (dj.get("clamp_fasteners") or []) if str(x).strip()]
            clamp_band = str(dj.get("clamp_band") or "").strip()
            clamp_mate = str(dj.get("clamp_mate") or "").strip()
            liner_mm = float(dj.get("liner_mm", 0.0) or 0.0)
            is_tube_clamp = mech in CLAMP_TUBE_MECHANISMS or ("tube" in mech or "collar" in mech or "hose" in mech)

            # Mandatory force-source declaration!
            if not clamp_fasteners and not clamp_band:
                row["force_source"] = "NONE DECLARED"
                _fail(
                    "MISSING_CLAMP_FORCE_SOURCE",
                    f"Declared clamp `{a_name} <-> {b_name}` (`{mech}`) has NO `clamp_fasteners` and NO `clamp_band` — clamping force cannot be asserted by string alone!",
                    "Add `clamp_fasteners: [\"Screw_...\"]` (actual modeled CAD bolts spanning the clamp split/ears) or `clamp_band: \"Clamp_...\"` to retention_config.json.",
                )
                results.append(row)
                continue

            if clamp_fasteners:
                row["force_source"] = f"Fasteners ({len(clamp_fasteners)}): {', '.join(clamp_fasteners[:3])}{'...' if len(clamp_fasteners) > 3 else ''}"
            else:
                row["force_source"] = f"Clamp Band: {clamp_band}"

            # Sub-check (iv) Axial Slip-Friction Check (with physical anti-gamification bounds!)
            raw_mu = float(dj.get("mu", 0.45 if liner_mm > 0.0 else 0.15))
            if not math.isfinite(raw_mu):
                raw_mu = 0.01
            mu_cap = 0.80 if liner_mm > 0.0 else 0.35
            mu = max(0.01, min(raw_mu, mu_cap))
            raw_axial = float(dj.get("axial_load_n", default_axial_load_n))
            if not math.isfinite(raw_axial) or raw_axial < 0.0:
                axial_load_n = float("inf")
            else:
                axial_load_n = raw_axial if dj.get("allow_low_axial_load") else max(10.0, raw_axial)
            if clamp_fasteners:
                f_normal_n, f_src_desc = _compute_bolt_preload_n(clamp_fasteners, dj)
            else:
                raw_band_t = float(dj.get("clamp_band_tension_n", 350.0))
                band_t = 0.0 if not math.isfinite(raw_band_t) else max(0.0, min(raw_band_t, 2500.0))
                f_normal_n = 2.0 * math.pi * band_t
                f_src_desc = f"band tension {band_t:.0f} N -> {f_normal_n:.0f} N radial"

            f_slip_n = mu * f_normal_n
            if mech == "factory_flange_standoff_clamp" and clamp_fasteners:
                # Axial through-bolted flange standoffs carry axial pull-off in direct bolt tension (Σ F_bolt)
                # and transverse shear via friction (μ · Σ F_bolt vs shear_load_n, default 25 N internal bracket)
                raw_shear = float(dj.get("shear_load_n", min(axial_load_n, 25.0)))
                shear_load_n = float("inf") if (not math.isfinite(raw_shear) or raw_shear < 0.0) else max(10.0, raw_shear)
                slip_sf = min(f_normal_n / max(axial_load_n, 1e-3), f_slip_n / max(shear_load_n, 1e-3))
            else:
                slip_sf = f_slip_n / max(axial_load_n, 1e-3)
            if not math.isfinite(slip_sf) or slip_sf < 2.0:
                _fail(
                    "INSUFFICIENT_CLAMP_SLIP_SF",
                    f"Clamp `{b_name}` axial slip SF = {slip_sf:.2f}x < 2.0x (F_slip={f_slip_n:.1f} N from μ={mu:.2f} · {f_src_desc} vs axial load {axial_load_n:.1f} N)!",
                    "Add more/larger clamp fasteners, increase tightening preload, or add an EPDM elastomer grip liner (`liner_mm`, μ≈0.45).",
                )
                results.append(row)
                continue

            # Explicit split_gap_mm sanity (for 2-piece clamshells even in schema mode)
            if clamp_mate and dj.get("split_gap_mm") is not None and float(dj["split_gap_mm"]) < 0.20:
                _fail(
                    "RIGID_UNSPLIT_CLAMP",
                    f"Clamshell `{b_name}` declares `split_gap_mm={dj['split_gap_mm']} mm` (< 0.20 mm minimum compression preload gap)!",
                    "Add >= 0.20 mm compression gap (0.5–0.8 mm typical for FDM) across the clamshell split plane.",
                )
                results.append(row)
                continue

            if not has_meshes:
                _unverified_no_meshes(f"Force source OK; slip SF={slip_sf:.1f}x (μ={mu:.2f}, F_slip={f_slip_n:.0f}N)")
                results.append(row)
                continue

            # Full B-Rep Mesh Sub-checks (i), (ii), (iii)
            mesh_a = mesh_map.get(a_name)
            mesh_b = mesh_map.get(b_name)
            mesh_mate = mesh_map.get(clamp_mate) if clamp_mate else None
            if mesh_a is None or mesh_b is None:
                missing_b = [x for x, m in ((a_name, mesh_a), (b_name, mesh_b)) if m is None]
                _fail(
                    "MISSING_JOINT_BODY",
                    f"Declared clamp `{a_name} <-> {b_name}` references missing CAD body: {missing_b}!",
                    "Fix body names in retention_config.json to match actual CAD assembly bodies.",
                )
                results.append(row)
                continue

            # Sub-check (i): Cited clamp_fasteners exist and span the clamp split / ears (or clamp_band wraps >= 300 deg)
            cyl_a = estimate_cylinder_axis_and_radius(mesh_a)
            f_meshes: List[trimesh.Trimesh] = []
            sub1_fail = False
            if clamp_fasteners:
                span_target_name = clamp_mate if clamp_mate else (None if is_tube_clamp else a_name)
                cached_b_tree = _get_body_tree(b_name, mesh_b) if (is_tube_clamp and mesh_mate is None) else None
                for fn in clamp_fasteners:
                    fm = mesh_map.get(fn)
                    if fm is None:
                        _fail(
                            "MISSING_CLAMP_FASTENER",
                            f"Clamp `{b_name}` cites `clamp_fasteners` body `{fn}` which does NOT exist in CAD assembly!",
                            f"Model `{fn}` in CAD or fix `clamp_fasteners` in retention_config.json.",
                        )
                        sub1_fail = True
                        break
                    f_meshes.append(fm)
                    if not _fastener_verified_for_pair(fn, b_name, span_target_name):
                        span_target = mesh_mate if mesh_mate is not None else (None if is_tube_clamp else mesh_a)
                        sp_ok, sp_msg = _check_fastener_spans_clamp(
                            fm,
                            mesh_b,
                            span_target,
                            is_single_piece_collar=(is_tube_clamp and mesh_mate is None),
                            cyl=cyl_a,
                            cached_body_b_tree=cached_b_tree,
                        )
                        if not sp_ok:
                            _fail(
                                "UNENGAGED_CLAMP_FASTENER",
                                f"Clamp fastener `{fn}` on `{b_name}` failed physical span proof: {sp_msg}!",
                                f"Ensure `{fn}` physically spans across the clamp split ears or mating flange.",
                            )
                            sub1_fail = True
                            break
                if sub1_fail:
                    results.append(row)
                    continue
            else:
                band_mesh = mesh_map.get(clamp_band)
                if band_mesh is None:
                    _fail(
                        "MISSING_CLAMP_BAND",
                        f"Hose clamp `{b_name}` cites `clamp_band: {clamp_band}` which does NOT exist in CAD assembly!",
                        f"Model the physical worm-drive/T-bolt band `{clamp_band}` in CAD.",
                    )
                    results.append(row)
                    continue
                b_wrap = _measure_angular_wrap_and_radial_gap([band_mesh], cyl_a, liner_mm=liner_mm + 20.0)
                if b_wrap["wrap_deg"] < 300.0:
                    _fail(
                        "INCOMPLETE_CLAMP_BAND",
                        f"Hose clamp band `{clamp_band}` only wraps {b_wrap['wrap_deg']:.0f}° around `{a_name}` (requires >= 300°)!",
                        f"Model `{clamp_band}` wrapping >= 300° circumferentially around the clamp land.",
                    )
                    results.append(row)
                    continue

            # Sub-checks (ii) & (iii): Tube / Split-Collar / Hose Clamp Wrap, Radial Gap & Compliance
            if is_tube_clamp:
                clamp_pair = [mesh_b, mesh_mate] if mesh_mate is not None else [mesh_b]
                wg = _measure_angular_wrap_and_radial_gap(clamp_pair, cyl_a, liner_mm=liner_mm)
                max_rad_gap = 1.0 + liner_mm
                if wg["wrap_deg"] < 180.0:
                    _fail(
                        "INSUFFICIENT_CLAMP_WRAP",
                        f"Clamp `{b_name}` wraps only {wg['wrap_deg']:.0f}° around `{a_name}` (requires >= 180° concentric wrap)!",
                        "Increase clamshell/collar circumferential wrap to >= 180° around target cylinder.",
                    )
                    results.append(row)
                    continue
                if wg["radial_gap_mm"] > max_rad_gap:
                    _fail(
                        "EXCESSIVE_CLAMP_RADIAL_GAP",
                        f"Clamp `{b_name}` inner bore radial gap to `{a_name}` is {wg['radial_gap_mm']:.2f} mm (> {max_rad_gap:.2f} mm = 1.0 mm + {liner_mm:.2f} mm liner)!",
                        "Tighten clamp bore ID to match target tube OD within <= 1.0 mm (or declare physical elastomer `liner_mm`).",
                    )
                    results.append(row)
                    continue

                # Sub-check (iii): Compliance / Preload-Gap Proof!
                if clamp_mate:
                    if clamp_mate == b_name or mesh_mate is None:
                        _fail(
                            "RIGID_UNSPLIT_CLAMP",
                            f"2-piece clamshell `{b_name}` missing distinct `clamp_mate` body (`{clamp_mate}`)!",
                            "Provide two distinct clamshell half bodies separated by a >= 0.20 mm preload gap.",
                        )
                        results.append(row)
                        continue
                    sg = _check_twopiece_split_gap(mesh_b, mesh_mate, cyl_a, f_meshes)
                    if not sg["has_split_gap"]:
                        _fail(
                            "RIGID_UNSPLIT_CLAMP",
                            f"2-piece clamshell `{b_name}` + `{clamp_mate}` lacks compression preload gap >= 0.20 mm ({sg['detail']})!",
                            "Add >= 0.20 mm split-plane compression gap between clamshell halves normal to the clamp bolts.",
                        )
                        results.append(row)
                        continue
                    comp_txt = f"split gap {sg['measured_gap_mm']:.2f} mm"
                else:
                    slit = _check_single_piece_radial_slit(mesh_b, cyl_a)
                    if not slit["has_relief_slit"]:
                        _fail(
                            "RIGID_UNSPLIT_CLAMP",
                            f"1-piece clamp `{b_name}` is an unbroken rigid 360° cylinder (0/180 radial slit rays open) — CANNOT clamp!",
                            "Cut a full radial relief slit kerf completely through the bore wall (or split into a 2-piece clamshell with >= 0.20 mm preload gap).",
                        )
                        results.append(row)
                        continue
                    comp_txt = f"relief slit {slit['slit_angle_deg']:.0f}°"

                n_pass += 1
                row["proof_summary"] = (
                    f"Wrap {wg['wrap_deg']:.0f}°, gap {wg['radial_gap_mm']:.2f} mm (liner {liner_mm:.1f} mm), "
                    f"{comp_txt}, slip SF={slip_sf:.1f}x"
                )
            else:
                # Flange / standoff clamp: ALWAYS verify seating gap (requiring physically modeled standoff bodies if standoff_length_mm > 0) + bolt span + slip SF
                gap_ab = _min_mesh_distance_mm(mesh_a, mesh_b)
                raw_standoff = float(dj.get("standoff_length_mm", 0.0) or 0.0)
                if not math.isfinite(raw_standoff) or raw_standoff < 0.0:
                    _fail(
                        "UNBACKED_DECLARED_JOINT",
                        f"Flange clamp `{b_name}` declares invalid `standoff_length_mm={dj.get('standoff_length_mm')}`!",
                        "Set `standoff_length_mm` to a finite non-negative length matching modeled standoff bodies.",
                    )
                    results.append(row)
                    continue
                standoff_mm = raw_standoff
                if standoff_mm > 0.0:
                    standoff_names: List[str] = []
                    if dj.get("standoff_body"):
                        standoff_names.append(str(dj["standoff_body"]).strip())
                    for sk in ("standoff_bodies", "standoffs", "stop_bodies"):
                        for sn in (dj.get(sk) or []):
                            if str(sn).strip():
                                standoff_names.append(str(sn).strip())
                    standoff_names = list(dict.fromkeys(standoff_names))
                    if not standoff_names:
                        _fail(
                            "MISSING_STANDOFF_BODY",
                            f"Flange clamp `{b_name}` declares `standoff_length_mm={standoff_mm:.1f} mm` without citing physically modeled `standoff_bodies`!",
                            "Model physical standoff/spacer bodies bridging both flanges and cite them in `standoff_bodies: [...]`.",
                        )
                        results.append(row)
                        continue
                    standoff_ok = True
                    for sn in standoff_names:
                        sm = mesh_map.get(sn)
                        if sm is None or _is_empty_mesh(sm):
                            _fail(
                                "MISSING_STANDOFF_BODY",
                                f"Flange clamp `{b_name}` cites standoff body `{sn}` which does NOT exist in CAD assembly!",
                                f"Model `{sn}` in CAD or fix `standoff_bodies` in retention_config.json.",
                            )
                            standoff_ok = False
                            break
                        d_sa = _min_mesh_distance_mm(sm, mesh_a)
                        d_sb = _min_mesh_distance_mm(sm, mesh_b)
                        if d_sa > 2.5 or d_sb > 2.5:
                            _fail(
                                "UNENGAGED_STANDOFF_BODY",
                                f"Standoff `{sn}` for `{b_name}` does not bridge `{a_name}` (gap {d_sa:.2f} mm) and `{b_name}` (gap {d_sb:.2f} mm) within <= 2.5 mm!",
                                f"Seat `{sn}` flush against both `{a_name}` and `{b_name}`.",
                            )
                            standoff_ok = False
                            break
                    if not standoff_ok:
                        results.append(row)
                        continue
                max_flange_gap = standoff_mm + 2.5
                if gap_ab > max_flange_gap:
                    _fail(
                        "UNBACKED_DECLARED_JOINT",
                        f"Flange clamp `{b_name}` sits {gap_ab:.2f} mm away from `{a_name}` (> {max_flange_gap:.2f} mm allowed)!",
                        "Seat flange flush against parent (<= 2.5 mm) or model physical standoffs and declare `standoff_bodies` + `standoff_length_mm`.",
                    )
                    results.append(row)
                    continue
                n_pass += 1
                row["proof_summary"] = f"{len(clamp_fasteners)} bolt(s) verified spanning flange (gap {gap_ab:.2f} mm), slip SF={slip_sf:.1f}x"

            results.append(row)
            continue

        # ------------------------------------------------------------------
        # LAYER 2d: Captive Pre-Installed Shear / Drive Pin (`captive_shear_pin_and_nut`, `captive_drive_pin`)
        #           -> Dual-Body Bore Engagement + Unobstructed Axial Hub Slide-Off Assembly Proof!
        # ------------------------------------------------------------------
        if mech in CAPTIVE_PIN_MECHANISMS:
            pin_names: List[str] = []
            if dj.get("pin_body"):
                pin_names.append(str(dj["pin_body"]).strip())
            for k in ("pin_bodies", "drive_pins", "locating_pins", "clamp_fasteners"):
                for fn in (dj.get(k) or []):
                    if str(fn).strip():
                        pin_names.append(str(fn).strip())
            pin_names = list(dict.fromkeys(pin_names))
            nut_name = str(dj.get("nut_body") or dj.get("retainer_body") or "").strip()

            if not pin_names:
                row["force_source"] = "NONE DECLARED"
                _fail(
                    "MISSING_CAPTIVE_PIN",
                    f"Declared `{mech}` joint `{a_name} <-> {b_name}` has NO `pin_body` / `pin_bodies` / `drive_pins` declared!",
                    "Cite the physical cross-drive pin body name in `pin_body` (or `drive_pins: [...]`) in retention_config.json.",
                )
                results.append(row)
                continue

            row["force_source"] = f"Captive Drive Pin ({', '.join(pin_names[:2])})" + (f" + {nut_name}" if nut_name else "")
            if not has_meshes:
                _unverified_no_meshes(f"Captive drive pin declared ({', '.join(pin_names)})")
                results.append(row)
                continue

            mesh_a = mesh_map.get(a_name)
            mesh_b = mesh_map.get(b_name)
            if mesh_a is None or mesh_b is None:
                missing_b = [x for x, m in ((a_name, mesh_a), (b_name, mesh_b)) if m is None]
                _fail("MISSING_JOINT_BODY", f"Captive pin joint `{a_name} <-> {b_name}` references missing CAD body: {missing_b}!", "Verify CAD body names.")
                results.append(row)
                continue

            from cad_adapters.solidcraft.engine.retention_audit import check_captive_pin_mesh_assembly

            pin_failed = False
            clear_summary: List[str] = []
            for pn in pin_names:
                pm = mesh_map.get(pn)
                if pm is None:
                    _fail("MISSING_CAPTIVE_PIN", f"Captive pin joint `{a_name} <-> {b_name}` cites pin `{pn}` which does NOT exist in CAD!", f"Model `{pn}` in CAD or fix body name.")
                    pin_failed = True
                    break
                cp_res = check_captive_pin_mesh_assembly(
                    pm,
                    mesh_a,
                    mesh_b,
                    assembly_axis=dj.get("assembly_axis"),
                )
                if not (cp_res["engaged_shaft"] and cp_res["engaged_hub"]):
                    _fail(
                        "CAPTIVE_PIN_UNENGAGED",
                        f"Captive drive pin `{pn}` does NOT physically engage both `{a_name}` (gap={cp_res['shaft_gap_mm']:.2f} mm) and `{b_name}` (gap={cp_res['hub_gap_mm']:.2f} mm)!",
                        f"Seat `{pn}` into coaxial shaft bore and hub drive cradle within <= 1.0 mm.",
                    )
                    pin_failed = True
                    break
                if not cp_res["axial_clear_dirs"]:
                    _fail(
                        "CAPTIVE_PIN_NO_AXIAL_ASSEMBLY",
                        f"Captive drive pin `{pn}` inside `{b_name}` has ZERO unobstructed axial slide-off clearance (blocked={cp_res['axial_blocked_dirs']}) — hub cannot slide onto pre-installed pin!",
                        f"Open an axial cradle entry slot on one side of `{b_name}` along the shaft axis so the hub slides over `{pn}` before axial nut retention.",
                    )
                    pin_failed = True
                    break
                clear_summary.append(
                    f"{pn} engages {a_name} ({cp_res['shaft_gap_mm']:.2f}mm) & {b_name} ({cp_res['hub_gap_mm']:.2f}mm), slide-off={','.join(cp_res['axial_clear_dirs'])}"
                )

            if not pin_failed and nut_name:
                nm = mesh_map.get(nut_name)
                if nm is None:
                    _fail("MISSING_CAPTIVE_RETAINER", f"Captive pin joint `{b_name}` cites axial retainer `{nut_name}` which does NOT exist in CAD!", f"Model `{nut_name}` or fix `nut_body`.")
                    pin_failed = True
                else:
                    d_nut = _min_mesh_distance_mm(nm, mesh_b)
                    if d_nut > 2.5:
                        _fail("UNENGAGED_CAPTIVE_RETAINER", f"Axial retainer `{nut_name}` is {d_nut:.2f} mm away from `{b_name}` (> 2.5 mm)!", f"Seat `{nut_name}` against hub axial shoulder.")
                        pin_failed = True
                    else:
                        clear_summary.append(f"retainer `{nut_name}` seated ({d_nut:.2f}mm)")

            if not pin_failed:
                n_pass += 1
                row["proof_summary"] = "; ".join(clear_summary)
            results.append(row)
            continue

        # ------------------------------------------------------------------
        # LAYER 2a: Factory Thread / Prop Shaft Key+Nut / Factory Seal
        # ------------------------------------------------------------------
        if mech in THREAD_OR_SEAL_MECHANISMS:
            row["force_source"] = f"Coaxial Thread / Seal (`{mech}`)"
            if not has_meshes:
                _unverified_no_meshes(f"Declared `{mech}` joint `{a_name} <-> {b_name}`")
                results.append(row)
                continue
            mesh_a = mesh_map.get(a_name)
            mesh_b = mesh_map.get(b_name)
            if mesh_a is None or mesh_b is None:
                _fail("MISSING_JOINT_BODY", f"Declared joint `{a_name} <-> {b_name}` references missing CAD body!", "Verify CAD body names.")
                results.append(row)
                continue
            ov = _check_thread_or_seal_overlap(mesh_a, mesh_b, mechanism=mech)
            if not ov["passed"]:
                _fail(
                    "UNBACKED_DECLARED_JOINT",
                    f"Declared `{mech}` joint `{a_name} <-> {b_name}` failed coaxial overlap/gap proof: {ov['detail']}!",
                    "Seat threaded body coaxially into parent (overlap >= 1.0×Ø or contact gap <= 1.0 mm).",
                )
            else:
                n_pass += 1
                row["proof_summary"] = ov["detail"]
            results.append(row)
            continue

        # ------------------------------------------------------------------
        # LAYER 2d: Lift-off part held down by magnets. `magnets: [one, other]` names the pair that does the holding.
        # ------------------------------------------------------------------
        if mech == "magnet_lift_off":
            row["force_source"] = "Magnet pair and the part's own weight"
            if not has_meshes:
                _unverified_no_meshes(f"Declared magnet_lift_off joint `{a_name} <-> {b_name}`")
                results.append(row)
                continue
            pair = [mesh_map.get(str(m)) for m in (dj.get("magnets") or [])]
            if len(pair) != 2 or any(_is_empty_mesh(p) for p in pair):
                _fail("MISSING_JOINT_BODY", f"`{a_name} <-> {b_name}` needs `magnets: [one, other]` with both non-empty in the assembly.", "Name the two magnets that hold this part.")
                results.append(row)
                continue
            lo, hi = np.array([p.bounds[0] for p in pair]), np.array([p.bounds[1] for p in pair])
            apart = lo.max(axis=0) - hi.min(axis=0)  # above zero on the axis they face along
            k = int(np.argmax(apart))
            cover = float(np.prod([max(0.0, -apart[i]) / max(1e-6, (hi - lo)[:, i].min()) for i in range(3) if i != k]))
            gap = float(max(apart[k], 0.0))
            sides = [mesh_map.get(a_name), mesh_map.get(b_name)]
            near = lambda m, s: (not _is_empty_mesh(m)) and (not _is_empty_mesh(s)) and bool((m.bounds[0] <= s.bounds[1] + 1.0).all() and (m.bounds[1] >= s.bounds[0] - 1.0).all())  # noqa: E731
            touch = sides[0] is not None and sides[1] is not None and near(sides[0], sides[1])
            if not touch or not any(near(p, sides[0]) and near(q, sides[1]) for p, q in (pair, pair[::-1])):
                _fail("UNBACKED_DECLARED_JOINT", f"`{a_name}` and `{b_name}` do not meet, or the magnets are not in them.", "Put one magnet in each part, where the parts meet.")
            elif gap > 1.0 or cover < 0.8:
                _fail("UNBACKED_DECLARED_JOINT", f"The magnets for `{b_name}` are {gap:.2f} mm apart and overlap {100 * cover:.0f}%.", "Face them within 1 mm and in line.")
            else:
                n_pass += 1
                row["proof_summary"] = f"Magnets {gap:.2f} mm apart, {100 * cover:.0f}% in line. Holds against lifting only by magnet pull and weight."
            results.append(row)
            continue

        # ------------------------------------------------------------------
        # LAYER 2c: Adhesive / VHB Non-Magnetic Mount
        # ------------------------------------------------------------------
        if mech in ADHESIVE_MECHANISMS or "adhesive" in mech or "vhb" in mech or "bond" in mech:
            row["force_source"] = f"Planar Adhesive / VHB (`{mech}`)"
            if not has_meshes:
                mass_decl = dj.get("mass_g")
                if mass_decl is not None and float(mass_decl) > 50.0:
                    _fail(
                        "ADHESIVE_MASS_CAP_EXCEEDED",
                        f"Adhesive-only joint `{b_name}` mass {float(mass_decl):.1f} g exceeds 50 g limit!",
                        "Add mechanical fasteners or positive retention pocket for parts > 50 g.",
                    )
                else:
                    _unverified_no_meshes(f"Declared adhesive joint `{a_name} <-> {b_name}`")
                results.append(row)
                continue
            mesh_a = mesh_map.get(a_name)
            mesh_b = mesh_map.get(b_name)
            if mesh_a is None or mesh_b is None:
                _fail("MISSING_JOINT_BODY", f"Adhesive joint `{a_name} <-> {b_name}` references missing CAD body!", "Verify CAD body names.")
                results.append(row)
                continue
            ad = _check_adhesive_contact_and_mass(mesh_a, mesh_b, dj)
            if not ad["mass_ok"]:
                _fail(
                    "ADHESIVE_MASS_CAP_EXCEEDED",
                    f"Adhesive-only joint `{b_name}` mass {ad['mass_g']:.1f} g > 50 g safety cap ({ad['detail']})!",
                    "Add bolted/captured mechanical retention for components > 50 g.",
                )
            elif not ad["area_ok"]:
                _fail(
                    "UNBACKED_DECLARED_JOINT",
                    f"Adhesive joint `{a_name} <-> {b_name}` planar contact area {ad['contact_area_mm2']:.1f} mm² < 50 mm² at <= 1.0 mm gap!",
                    "Ensure mating bond faces sit within <= 1.0 mm with >= 50 mm² opposing contact area.",
                )
            else:
                n_pass += 1
                row["proof_summary"] = ad["detail"]
            results.append(row)
            continue

        # ------------------------------------------------------------------
        # LAYER 2b: Bayonet Lock / Snap-Fit / Prop-Nut-Clamped / Captive Chute / Unknown Mechanism
        #           -> Mandatory 6-Direction Unobstructed Translation Escape Proof!
        # ------------------------------------------------------------------
        row["force_source"] = f"B-Rep 6-Dir Escape Proof (`{mech}`)"
        if not has_meshes:
            _unverified_no_meshes(f"Non-bolted joint `{a_name} <-> {b_name}` (`{mech}`) requires 3D B-Rep 6-direction escape proof")
            results.append(row)
            continue

        mesh_a = mesh_map.get(a_name)
        mesh_b = mesh_map.get(b_name)
        if mesh_a is None or mesh_b is None:
            _fail("MISSING_JOINT_BODY", f"Declared joint `{a_name} <-> {b_name}` references missing CAD body!", "Verify CAD body names.")
            results.append(row)
            continue

        # Blockers = ALL other bodies in the assembly EXCEPT child b itself (parent + fasteners + nuts + stops!)
        blockers = [m for nm, m in mesh_map.items() if nm != b_name]
        req_both = mech in ("bayonet_lock", "snap_fit", "prop_nut_clamped") or mech not in ESCAPE_PROOF_MECHANISMS
        esc = _check_6dir_translation_escape(
            mesh_b,
            blockers,
            mesh_a,
            assembly_axis=dj.get("assembly_axis"),
            require_both_axis_dirs=req_both,
        )
        if not esc["passed"]:
            _fail(
                "UNBACKED_DECLARED_JOINT",
                f"UNBACKED DECLARED JOINT `{a_name} <-> {b_name}` (`{mech}`): child translates freely to infinity with zero physical collision ({esc['detail']})!",
                f"Model physical capture geometry (bayonet shoulder, snap barb, prop nut/screw stop, or clamp bolts) blocking escape along {esc['escapable_dirs']}.",
            )
        else:
            n_pass += 1
            row["proof_summary"] = esc["detail"]
        results.append(row)

    return {
        "total_declared_joints": len(results),
        "passed": n_pass,
        "failed": n_fail,
        "warned": n_warn,
        "meshes_verified": has_meshes,
        "mesh_load_error": mesh_load_error,
        "pass": (n_fail == 0) and (has_meshes or len(results) == 0),
        "joints": results,
        "culprits": culprits,
    }


def audit_project_declared_joints(
    design: DesignIR,
    out_dir: Path,
    *,
    rdata: Optional[Dict[str, Any]] = None,
    load_meshes: bool = True,
) -> Optional[Dict[str, Any]]:
    """Load `retention_config.json` and run full B-Rep + force-source audit for `design`."""
    mech = design.mechanical or {}
    ret_cfg_rel = mech.get("retention_config")
    if not ret_cfg_rel:
        return None
    ret_cfg_path = design.resolve_path(ret_cfg_rel)
    if not ret_cfg_path.exists():
        return None

    try:
        cfg = json.loads(ret_cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    declared_joints = list(cfg.get("declared_joints") or [])
    if not declared_joints:
        return {
            "total_declared_joints": 0,
            "passed": 0,
            "failed": 0,
            "warned": 0,
            "meshes_verified": False,
            "pass": True,
            "joints": [],
            "culprits": [],
        }

    # Check lockfile to tag each declared joint as LOCKED vs UNAPPROVED
    locked_keys: Optional[Set[str]] = None
    lock_fp = design.manifest_path.parent / "requirements.lock.json"
    if lock_fp.exists():
        try:
            ldoc = json.loads(lock_fp.read_text(encoding="utf-8"))
            ldj = (ldoc.get("snapshot") or {}).get("retention_declared_joints")
            if isinstance(ldj, list):
                locked_keys = {
                    f"{str(j.get('a', '')).strip()}|{str(j.get('b', '')).strip()}|{str(j.get('mechanism', 'unknown')).strip().lower()}"
                    for j in ldj
                    if isinstance(j, dict)
                }
        except Exception:
            pass

    # Optionally load required bodies from shared content-hashed STL cache (zero redundant tessellation!)
    meshes: Optional[Dict[str, trimesh.Trimesh]] = None
    mesh_load_error: Optional[str] = None
    asm_sc = design.resolve_path(mech["assembly_sc"]) if "assembly_sc" in mech else None
    if load_meshes and asm_sc and asm_sc.exists():
        needed: Set[str] = set()
        for dj in declared_joints:
            for k in ("a", "b", "clamp_mate", "clamp_band", "pin_body", "nut_body", "retainer_body"):
                if dj.get(k):
                    needed.add(str(dj[k]))
            for k in ("clamp_fasteners", "locating_pins", "stop_bodies", "pin_bodies", "drive_pins", "magnets"):
                for fn in (dj.get(k) or []):
                    needed.add(str(fn))
        has_escape_joints = any(
            str(dj.get("mechanism", "")).strip().lower() not in (CLAMP_ALL_MECHANISMS | THREAD_OR_SEAL_MECHANISMS | ADHESIVE_MECHANISMS | CAPTIVE_PIN_MECHANISMS)
            for dj in declared_joints
            if isinstance(dj, dict)
        )
        cache_root = design.project_root / ".stl_cache"
        try:
            all_bodies = discover_sc_bodies(asm_sc, cache_root=cache_root)
            if has_escape_joints:
                # Load all assembly bodies (not just 8 keyword tokens) so structural stops like Housing_Base/Frame_Plate are included
                for bn in all_bodies:
                    if not bn.startswith("Ref_KeepOut"):
                        needed.add(bn)
            existing_needed = [b for b in sorted(needed) if b in all_bodies]
            if existing_needed:
                meshes = load_cached_sc_meshes(asm_sc, existing_needed, cache_root, quality="standard")
            elif declared_joints:
                mesh_load_error = f"None of the referenced declared_joint bodies were found in {asm_sc.name}"
        except Exception as exc:
            meshes = None
            mesh_load_error = f"{type(exc).__name__}: {exc}"

    # Default axial load heuristic (50 N conservative baseline) unless overridden per joint
    default_axial_n = 50.0

    verified_bolted = _extract_verified_bolted_fasteners(rdata)
    verified_pairs = _extract_verified_bolted_pairs(rdata)
    return verify_declared_joints_against_meshes(
        declared_joints,
        meshes=meshes,
        verified_bolted_fasteners=verified_bolted,
        verified_bolted_pairs=verified_pairs,
        default_axial_load_n=default_axial_n,
        locked_joint_keys=locked_keys,
        mesh_load_error=mesh_load_error,
    )
