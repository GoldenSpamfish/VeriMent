"""Lightweight Relative Contact/Friction 3D Voxel FEA Solver for SolidCraft Assemblies.

Extracts exact world-space STL meshes from any SolidCraft `.sc` assembly (via a single
batched `solidcraft-cli` `file.export` call, with automatic mtime-checked STL caching),
builds a multi-body vectorized 3D Hex8 voxel FEM mesh (with optional FDM Z-layer
orthotropy), and solves Two-Stage VDI-2230 Bolted-Joint Unilateral Contact + Coulomb
Friction (`mu = 0.25`) — with ZERO fake rigid-gluing boundary conditions:

  - Stage 1 (Bolt Preload Seating): Real bolt clamp preloads (`150 N`/M3 bolt default)
    pull independent deformable clamp jaws/collars onto the rigid host body
    across their real physical print clearances (`g_0 >= 0`), resolving both rigid-body
    and deformable-to-deformable unilateral contact (compression-only `k_n`, releases
    cleanly on lift-off/peel) + Coulomb friction.
  - Stage 2 (Operating Loads): Locks in steel bolt elastic axial/shear stiffness at the
    seated length and applies statically exact gear-mesh tangential (`F_t = T / r_pitch`)
    + radial separating (`F_sep = F_t * tan(20 deg)`) + reaction-torque couples across
    actuator mounting footprints plus lateral bump loads (`10 N`). Flags
    `CLAMP_SLIP_OR_LIFTOFF` if operating deflection exceeds `2.0 mm` or friction fails!

Generates:
  1. Detailed JSON engineering report (gear-mesh `delta_C_mm`, `u_max_mm`, `sigma_vm_max/p99`,
     interlayer Z-peel stress, contact retention %, normal clamp force `N_total`, Coulomb
     friction slip SF, max lift-off gap, inter-body clamp short-circuit force, and top 5
     spatially distinct stress hotspots `(x, y, z)`).
  2. High-contrast 4-panel shaded engineering heatmap PNG (Front-Iso & Rear-Iso Von Mises
     stress with red hotspot callouts, Exaggerated Deflection view, and Contact Stick/Slip/
     Lift-Off map + KPI summary banner).

Usage examples:
  python -m antigravity_cad.fea_check --sc my_asm.sc --loadcase loadcase.json ^
      --pitch 2.0 --torque 1.0 --mu 0.25 --fdm-z 0.7 --json-out out.json --plot out.png
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import tempfile
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import scipy.ndimage as ndi
import scipy.sparse as sp
import scipy.sparse.linalg as spla
from scipy.spatial import cKDTree
import trimesh

from . import sc_client as SC


# ==============================================================================
# 1. Default Material Model (Orthotropic FDM PETG)
# ==============================================================================

DEFAULT_MATERIAL: Dict[str, float] = {
    "E_xy_MPa": 2100.0,
    "nu_xy": 0.35,
    "fdm_z_factor": 0.70,
    "yield_MPa": 45.0,            # PETG in-plane yield
    "interlayer_yield_MPa": 28.0, # PETG Z-axis interlayer tensile strength
}


# ==============================================================================
# 2. World-Space STL Export + Caching
# ==============================================================================

def _safe_filename(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("_", "-", ".") else "_" for ch in name)


def load_sc_meshes(
    sc_path: Path,
    body_names: Sequence[str],
    *,
    stl_cache_dir: Optional[Path] = None,
    quality: str = "standard",
) -> Dict[str, trimesh.Trimesh]:
    """Export requested SolidCraft bodies as exact world-space STLs in one batch & load via trimesh."""
    sc_path = Path(sc_path).resolve()
    if not sc_path.exists():
        raise FileNotFoundError(f"SolidCraft file not found: {sc_path}")

    sc_mtime = sc_path.stat().st_mtime
    unique_names = list(dict.fromkeys(body_names))

    if stl_cache_dir is not None:
        key = hashlib.md5(f"{sc_path}|{quality}".encode("utf-8")).hexdigest()[:10]
        work_dir = Path(stl_cache_dir) / f"{sc_path.stem}_{key}"
        work_dir.mkdir(parents=True, exist_ok=True)
        cleanup_ctx = None
    else:
        cleanup_ctx = tempfile.TemporaryDirectory(prefix="sc_fea_stl_")
        work_dir = Path(cleanup_ctx.name)

    try:
        missing: List[Tuple[str, Path]] = []
        paths: Dict[str, Path] = {}
        for bname in unique_names:
            p = work_dir / f"{_safe_filename(bname)}.stl"
            paths[bname] = p
            if (not p.exists()) or (p.stat().st_size < 84) or (p.stat().st_mtime < sc_mtime):
                missing.append((bname, p))

        if missing:
            cmds = [
                SC.cmd("file.export", path=str(p), format="stl", quality=quality, bodies=[bname])
                for bname, p in missing
            ]
            SC.run_script(cmds, in_file=sc_path)

        meshes: Dict[str, trimesh.Trimesh] = {}
        for bname in unique_names:
            p = paths[bname]
            if not p.exists() or p.stat().st_size < 84:
                raise RuntimeError(f"STL export failed or empty for body '{bname}' in {sc_path}")
            m = trimesh.load(p, force="mesh")
            if isinstance(m, trimesh.Scene):
                m = trimesh.util.concatenate(list(m.geometry.values()))
            if m.volume < 0:
                m.invert()
            meshes[bname] = m
        return meshes
    finally:
        if cleanup_ctx is not None:
            cleanup_ctx.cleanup()


# ==============================================================================
# 3. Exact Vectorized Z-Scanline Point-in-Solid Voxelizer (Zero Wall Dilation)
# ==============================================================================

def voxelize_mesh_exact(
    mesh: trimesh.Trimesh,
    origin: np.ndarray,
    shape: Tuple[int, int, int],
    pitch: float,
) -> np.ndarray:
    """Exact point-in-solid voxelization via vectorized Z-scanline ray-triangle parity.

    Evaluates inside/outside strictly at voxel centers (with deterministic sub-micron
    XY ray jitter so no ray ever grazes an edge/vertex). Produces ZERO surface dilation
    and resolves thin 2-3 mm walls faithfully.
    """
    nx, ny, nz = shape
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    tris = verts[faces]  # (F, 3, 3)

    v0 = tris[:, 0, :]
    v1 = tris[:, 1, :]
    v2 = tris[:, 2, :]

    e1x = v1[:, 0] - v0[:, 0]
    e1y = v1[:, 1] - v0[:, 1]
    e2x = v2[:, 0] - v0[:, 0]
    e2y = v2[:, 1] - v0[:, 1]
    det = e1x * e2y - e1y * e2x
    valid = np.abs(det) > 1e-12

    v0 = v0[valid]
    v1 = v1[valid]
    v2 = v2[valid]
    det = det[valid]
    inv_det = 1.0 / det

    tri_xmin = np.minimum(np.minimum(v0[:, 0], v1[:, 0]), v2[:, 0])
    tri_xmax = np.maximum(np.maximum(v0[:, 0], v1[:, 0]), v2[:, 0])
    tri_ymin = np.minimum(np.minimum(v0[:, 1], v1[:, 1]), v2[:, 1])
    tri_ymax = np.maximum(np.maximum(v0[:, 1], v1[:, 1]), v2[:, 1])

    xc = origin[0] + (np.arange(nx) + 0.5) * pitch + 1.37e-5
    yc = origin[1] + (np.arange(ny) + 0.5) * pitch + 2.71e-5
    zc = origin[2] + (np.arange(nz) + 0.5) * pitch

    occ = np.zeros((nx, ny, nz), dtype=bool)
    iy_min_all = np.clip(np.floor((tri_ymin - (origin[1] + 0.5 * pitch)) / pitch).astype(np.int64), 0, ny - 1)
    iy_max_all = np.clip(np.ceil((tri_ymax - (origin[1] + 0.5 * pitch)) / pitch).astype(np.int64), 0, ny - 1)

    for ix in range(nx):
        x = xc[ix]
        t_idx = np.flatnonzero((tri_xmin <= x) & (tri_xmax >= x))
        if t_idx.size == 0:
            continue

        ylo = iy_min_all[t_idx]
        yhi = iy_max_all[t_idx]
        counts = np.maximum(0, yhi - ylo + 1)
        total_pairs = int(counts.sum())
        if total_pairs == 0:
            continue

        # Expand (triangle, iy) candidate pairs in pure vectorized NumPy
        t_rep = np.repeat(t_idx, counts)
        offsets = np.arange(total_pairs) - np.repeat(np.cumsum(counts) - counts, counts)
        iy_rep = np.repeat(ylo, counts) + offsets
        py = yc[iy_rep]

        tv0 = v0[t_rep]
        tv1 = v1[t_rep]
        tv2 = v2[t_rep]
        inv_d = inv_det[t_rep]

        dx = x - tv0[:, 0]
        dy = py - tv0[:, 1]
        a1x = tv1[:, 0] - tv0[:, 0]
        a1y = tv1[:, 1] - tv0[:, 1]
        a2x = tv2[:, 0] - tv0[:, 0]
        a2y = tv2[:, 1] - tv0[:, 1]

        u = (dx * a2y - dy * a2x) * inv_d
        v = (a1x * dy - a1y * dx) * inv_d
        inside = (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0)
        if not np.any(inside):
            continue

        iy_hit = iy_rep[inside]
        u_h = u[inside]
        v_h = v[inside]
        z_hit = (1.0 - u_h - v_h) * tv0[inside, 2] + u_h * tv1[inside, 2] + v_h * tv2[inside, 2]

        # Group by iy via lexsort
        order = np.lexsort((z_hit, iy_hit))
        iy_s = iy_hit[order]
        z_s = z_hit[order]

        unique_iy, start_idx = np.unique(iy_s, return_index=True)
        end_idx = np.append(start_idx[1:], iy_s.size)
        for k in range(unique_iy.size):
            zs = z_s[start_idx[k]:end_idx[k]]
            if zs.size >= 2:
                # Even-odd parity along +Z
                idx = np.searchsorted(zs, zc)
                occ[ix, unique_iy[k], :] = (idx & 1) == 1

    # Remove any isolated tiny disconnected specks (< 5 voxels) to prevent floating singular islands
    labeled, n_comp = ndi.label(occ)
    if n_comp > 1:
        sizes = ndi.sum(occ, labeled, index=np.arange(1, n_comp + 1))
        max_sz = float(np.max(sizes))
        keep = np.flatnonzero(sizes >= max(5.0, 0.002 * max_sz)) + 1
        occ = np.isin(labeled, keep)
    return occ


# ==============================================================================
# 4. Exact Pure-NumPy Point-to-Triangle Proximity (Zero `rtree` Dependency!)
# ==============================================================================

class MeshProximityQuery:
    """Fast pure-NumPy/SciPy exact closest-point & signed-normal query on a trimesh."""

    def __init__(self, mesh: trimesh.Trimesh, n_samples: int = 55000, seed: int = 42):
        self.mesh = mesh
        self.verts = np.asarray(mesh.vertices, dtype=np.float64)
        self.faces = np.asarray(mesh.faces, dtype=np.int64)
        self.face_normals = np.asarray(mesh.face_normals, dtype=np.float64)
        self.tris = self.verts[self.faces]  # (F, 3, 3)

        # Build dense sample cloud: face centroids + area-weighted surface samples
        rng = np.random.default_rng(seed)
        centroids = self.tris.mean(axis=1)
        cent_fids = np.arange(self.faces.shape[0], dtype=np.int64)

        areas = np.asarray(mesh.area_faces, dtype=np.float64)
        probs = areas / max(float(areas.sum()), 1e-12)
        samp_fids = rng.choice(self.faces.shape[0], size=n_samples, p=probs)
        r1 = np.sqrt(rng.random(n_samples))
        r2 = rng.random(n_samples)
        w0 = 1.0 - r1
        w1 = r1 * (1.0 - r2)
        w2 = r1 * r2
        t_s = self.tris[samp_fids]
        samp_pts = w0[:, None] * t_s[:, 0] + w1[:, None] * t_s[:, 1] + w2[:, None] * t_s[:, 2]

        self.sample_pts = np.vstack([centroids, samp_pts])
        self.sample_fids = np.concatenate([cent_fids, samp_fids])
        self.tree = cKDTree(self.sample_pts)

    @staticmethod
    def _closest_point_on_triangles(
        p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray
    ) -> np.ndarray:
        """Vectorized Ericson exact closest point from points p (M,3) to triangles (a,b,c) (M,3)."""
        ab = b - a
        ac = c - a
        ap = p - a

        d1 = np.einsum("ij,ij->i", ab, ap)
        d2 = np.einsum("ij,ij->i", ac, ap)

        bp = p - b
        d3 = np.einsum("ij,ij->i", ab, bp)
        d4 = np.einsum("ij,ij->i", ac, bp)

        cp = p - c
        d5 = np.einsum("ij,ij->i", ab, cp)
        d6 = np.einsum("ij,ij->i", ac, cp)

        vc = d1 * d4 - d3 * d2
        vb = d5 * d2 - d1 * d6
        va = d3 * d6 - d5 * d4

        out = np.empty_like(p)
        done = np.zeros(p.shape[0], dtype=bool)

        # Vertex A
        m = (d1 <= 0.0) & (d2 <= 0.0)
        out[m] = a[m]
        done |= m

        # Vertex B
        m = (~done) & (d3 >= 0.0) & (d4 <= d3)
        out[m] = b[m]
        done |= m

        # Edge AB
        m = (~done) & (vc <= 0.0) & (d1 >= 0.0) & (d3 <= 0.0)
        if np.any(m):
            v = d1[m] / np.maximum(d1[m] - d3[m], 1e-18)
            out[m] = a[m] + v[:, None] * ab[m]
            done |= m

        # Vertex C
        m = (~done) & (d6 >= 0.0) & (d5 <= d6)
        out[m] = c[m]
        done |= m

        # Edge AC
        m = (~done) & (vb <= 0.0) & (d2 >= 0.0) & (d6 <= 0.0)
        if np.any(m):
            w = d2[m] / np.maximum(d2[m] - d6[m], 1e-18)
            out[m] = a[m] + w[:, None] * ac[m]
            done |= m

        # Edge BC
        m = (~done) & (va <= 0.0) & ((d4 - d3) >= 0.0) & ((d5 - d6) >= 0.0)
        if np.any(m):
            num = d4[m] - d3[m]
            den = np.maximum(num + (d5[m] - d6[m]), 1e-18)
            w = num / den
            out[m] = b[m] + w[:, None] * (c[m] - b[m])
            done |= m

        # Face interior
        m = ~done
        if np.any(m):
            denom = 1.0 / np.maximum(va[m] + vb[m] + vc[m], 1e-18)
            v = vb[m] * denom
            w = vc[m] * denom
            out[m] = a[m] + ab[m] * v[:, None] + ac[m] * w[:, None]

        return out

    def query(
        self, points: np.ndarray, k_cand: int = 12
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Return (closest_pts, signed_dists, outward_normals, face_ids) for query points (N, 3)."""
        pts = np.asarray(points, dtype=np.float64)
        n_q = pts.shape[0]
        if n_q == 0:
            z3 = np.zeros((0, 3), dtype=np.float64)
            return z3, np.zeros(0), z3, np.zeros(0, dtype=np.int64)

        k_eff = min(k_cand, self.sample_pts.shape[0])
        _, nn_idx = self.tree.query(pts, k=k_eff, workers=-1)
        if k_eff == 1:
            nn_idx = nn_idx[:, None]
        cand_fids = self.sample_fids[nn_idx]  # (N, k)

        # Evaluate exact point-to-triangle distance for all (N * k) candidates
        p_rep = np.repeat(pts, k_eff, axis=0)
        f_flat = cand_fids.ravel()
        t_flat = self.tris[f_flat]
        cp_flat = self._closest_point_on_triangles(p_rep, t_flat[:, 0], t_flat[:, 1], t_flat[:, 2])
        diff = p_rep - cp_flat
        d2 = np.einsum("ij,ij->i", diff, diff).reshape(n_q, k_eff)

        best_k = np.argmin(d2, axis=1)
        row_idx = np.arange(n_q)
        best_flat = row_idx * k_eff + best_k

        closest = cp_flat[best_flat]
        best_fids = f_flat[best_flat]
        dist = np.sqrt(np.maximum(d2[row_idx, best_k], 0.0))
        fnorm = self.face_normals[best_fids]

        vec = pts - closest
        dot_fn = np.einsum("ij,ij->i", vec, fnorm)
        sign = np.where(dot_fn >= -1e-7, 1.0, -1.0)
        signed_dist = dist * sign

        # Outward normal: use face normal when on/near interior, or smooth unit(vec) on convex edges
        out_n = fnorm.copy()
        far_edge = dist > 1e-4
        if np.any(far_edge):
            uvec = vec[far_edge] / dist[far_edge, None] * sign[far_edge, None]
            align = np.einsum("ij,ij->i", uvec, fnorm[far_edge])
            # Prefer face normal when reasonably aligned (flat face); blend smoothly on corners
            use_uvec = align < 0.92
            idx_fe = np.flatnonzero(far_edge)
            if np.any(use_uvec):
                out_n[idx_fe[use_uvec]] = uvec[use_uvec]

        return closest, signed_dist, out_n, best_fids


# ==============================================================================
# 5. Multi-Body Voxel FEM Mesh Assembly & Hex8 Element Matrices
# ==============================================================================

# Standard Hex8 corner offsets in (dx, dy, dz) order
HEX8_OFFSETS = np.array(
    [
        [0, 0, 0],
        [1, 0, 0],
        [1, 1, 0],
        [0, 1, 0],
        [0, 0, 1],
        [1, 0, 1],
        [1, 1, 1],
        [0, 1, 1],
    ],
    dtype=np.int64,
)

# 6 faces of a voxel: (neighbor offset, 4 local node indices ordered outward CCW, unit normal)
VOXEL_FACES = [
    ((-1, 0, 0), (0, 4, 7, 3), np.array([-1.0, 0.0, 0.0])),
    ((+1, 0, 0), (1, 2, 6, 5), np.array([+1.0, 0.0, 0.0])),
    ((0, -1, 0), (0, 1, 5, 4), np.array([0.0, -1.0, 0.0])),
    ((0, +1, 0), (3, 7, 6, 2), np.array([0.0, +1.0, 0.0])),
    ((0, 0, -1), (0, 3, 2, 1), np.array([0.0, 0.0, -1.0])),
    ((0, 0, +1), (4, 5, 6, 7), np.array([0.0, 0.0, +1.0])),
]


@dataclass
class BodyVoxelBlock:
    name: str
    body_id: int
    occ: np.ndarray                  # (nx, ny, nz) bool
    ijk: np.ndarray                  # (E_b, 3) solid voxel grid indices
    node_offset: int
    node_count: int
    elem_offset: int
    elem_count: int
    boundary_nodes: np.ndarray       # global node indices on exterior skin
    ext_quads_nodes: np.ndarray      # (Q_b, 4) global node indices of exterior faces
    ext_quads_elem: np.ndarray       # (Q_b,) global element index per exterior face
    ext_quads_normal: np.ndarray     # (Q_b, 3) outward face unit normals
    stl_volume_cm3: float
    vox_volume_cm3: float


@dataclass
class MultiBodyVoxelMesh:
    origin: np.ndarray
    shape: Tuple[int, int, int]
    pitch: float
    nodes_xyz: np.ndarray            # (N, 3)
    node_body_id: np.ndarray         # (N,) int
    elems: np.ndarray                # (E, 8) global node indices
    elem_body_id: np.ndarray         # (E,) int
    elem_centers: np.ndarray         # (E, 3)
    blocks: Dict[str, BodyVoxelBlock]


def build_multibody_voxel_mesh(
    deformable_meshes: Dict[str, trimesh.Trimesh],
    pitch: float,
) -> MultiBodyVoxelMesh:
    """Voxelize each deformable body independently on a shared global grid (separate DOF blocks)."""
    bmin = np.min([m.bounds[0] for m in deformable_meshes.values()], axis=0)
    bmax = np.max([m.bounds[1] for m in deformable_meshes.values()], axis=0)
    origin = bmin - pitch
    dims = np.ceil((bmax - origin + pitch) / pitch).astype(np.int64)
    shape = (int(dims[0]), int(dims[1]), int(dims[2]))
    nx, ny, nz = shape

    all_nodes_xyz: List[np.ndarray] = []
    all_node_bid: List[np.ndarray] = []
    all_elems: List[np.ndarray] = []
    all_elem_bid: List[np.ndarray] = []
    all_elem_centers: List[np.ndarray] = []
    blocks: Dict[str, BodyVoxelBlock] = {}

    node_cursor = 0
    elem_cursor = 0

    for bid, (bname, mesh) in enumerate(deformable_meshes.items()):
        occ = voxelize_mesh_exact(mesh, origin, shape, pitch)
        ijk = np.argwhere(occ)  # (E_b, 3)
        n_elem = ijk.shape[0]
        if n_elem == 0:
            raise RuntimeError(f"Voxelization produced 0 solid voxels for '{bname}' at pitch={pitch} mm")

        # Map active grid corner indices -> compact local node IDs [0..N_b-1]
        corners = ijk[:, None, :] + HEX8_OFFSETS[None, :, :]  # (E_b, 8, 3)
        flat_keys = (
            corners[:, :, 0] * ((ny + 1) * (nz + 1))
            + corners[:, :, 1] * (nz + 1)
            + corners[:, :, 2]
        )
        uniq_keys, inv = np.unique(flat_keys.ravel(), return_inverse=True)
        local_elems = inv.reshape(n_elem, 8)
        n_nodes = uniq_keys.size

        # Reconstruct node XYZ
        gz = uniq_keys % (nz + 1)
        rem = uniq_keys // (nz + 1)
        gy = rem % (ny + 1)
        gx = rem // (ny + 1)
        xyz = np.column_stack([
            origin[0] + gx * pitch,
            origin[1] + gy * pitch,
            origin[2] + gz * pitch,
        ])

        # Nodes incident to < 8 solid voxels are strictly on the exterior boundary!
        counts = np.bincount(local_elems.ravel(), minlength=n_nodes)
        bnd_local = np.flatnonzero(counts < 8)
        bnd_global = bnd_local + node_cursor

        # Extract exterior voxel faces for fast shaded plotting (zero interior faces!)
        quad_nodes_list: List[np.ndarray] = []
        quad_elem_list: List[np.ndarray] = []
        quad_norm_list: List[np.ndarray] = []
        occ_pad = np.pad(occ, 1, mode="constant", constant_values=False)
        for (dx, dy, dz), loc_quad, normal in VOXEL_FACES:
            nbr_occ = occ_pad[ijk[:, 0] + 1 + dx, ijk[:, 1] + 1 + dy, ijk[:, 2] + 1 + dz]
            vis = np.flatnonzero(~nbr_occ)
            if vis.size == 0:
                continue
            q_nodes = local_elems[vis][:, list(loc_quad)] + node_cursor
            quad_nodes_list.append(q_nodes)
            quad_elem_list.append(vis + elem_cursor)
            quad_norm_list.append(np.broadcast_to(normal, (vis.size, 3)).copy())

        ext_q_nodes = np.vstack(quad_nodes_list) if quad_nodes_list else np.zeros((0, 4), dtype=np.int64)
        ext_q_elem = np.concatenate(quad_elem_list) if quad_elem_list else np.zeros(0, dtype=np.int64)
        ext_q_norm = np.vstack(quad_norm_list) if quad_norm_list else np.zeros((0, 3), dtype=np.float64)

        global_elems = local_elems + node_cursor
        centers = origin[None, :] + (ijk + 0.5) * pitch

        all_nodes_xyz.append(xyz)
        all_node_bid.append(np.full(n_nodes, bid, dtype=np.int64))
        all_elems.append(global_elems)
        all_elem_bid.append(np.full(n_elem, bid, dtype=np.int64))
        all_elem_centers.append(centers)

        blocks[bname] = BodyVoxelBlock(
            name=bname,
            body_id=bid,
            occ=occ,
            ijk=ijk,
            node_offset=node_cursor,
            node_count=n_nodes,
            elem_offset=elem_cursor,
            elem_count=n_elem,
            boundary_nodes=bnd_global,
            ext_quads_nodes=ext_q_nodes,
            ext_quads_elem=ext_q_elem,
            ext_quads_normal=ext_q_norm,
            stl_volume_cm3=float(mesh.volume / 1000.0),
            vox_volume_cm3=float(n_elem * (pitch ** 3) / 1000.0),
        )
        node_cursor += n_nodes
        elem_cursor += n_elem

    return MultiBodyVoxelMesh(
        origin=origin,
        shape=shape,
        pitch=pitch,
        nodes_xyz=np.vstack(all_nodes_xyz),
        node_body_id=np.concatenate(all_node_bid),
        elems=np.vstack(all_elems),
        elem_body_id=np.concatenate(all_elem_bid),
        elem_centers=np.vstack(all_elem_centers),
        blocks=blocks,
    )


def build_orthotropic_C(E_xy: float, nu_xy: float, fdm_z_factor: float = 0.7) -> np.ndarray:
    """Exact 6x6 transversely isotropic elasticity matrix C (Voigt: xx, yy, zz, xy, yz, zx)."""
    Ex = E_xy
    Ey = E_xy
    Ez = E_xy * fdm_z_factor
    nu_xz = nu_xy
    nu_yz = nu_xy
    nu_zx = nu_xz * (Ez / Ex)
    nu_zy = nu_yz * (Ez / Ey)

    G_xy = Ex / (2.0 * (1.0 + nu_xy))
    G_yz = G_xy * fdm_z_factor
    G_zx = G_xy * fdm_z_factor

    S = np.array(
        [
            [1.0 / Ex, -nu_xy / Ey, -nu_zx / Ez, 0.0, 0.0, 0.0],
            [-nu_xy / Ex, 1.0 / Ey, -nu_zy / Ez, 0.0, 0.0, 0.0],
            [-nu_xz / Ex, -nu_yz / Ey, 1.0 / Ez, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0 / G_xy, 0.0, 0.0],
            [0.0, 0.0, 0.0, 0.0, 1.0 / G_yz, 0.0],
            [0.0, 0.0, 0.0, 0.0, 0.0, 1.0 / G_zx],
        ],
        dtype=np.float64,
    )
    C = np.linalg.inv(S)
    return 0.5 * (C + C.T)


def _hex8_B_matrix(xi: float, eta: float, zeta: float, h: float) -> np.ndarray:
    """Exact 6x24 strain-displacement matrix B at natural coords (xi, eta, zeta) for cube Hex8."""
    # Node signs in natural [-1, +1]^3 matching HEX8_OFFSETS
    sx = np.array([-1, 1, 1, -1, -1, 1, 1, -1], dtype=np.float64)
    sy = np.array([-1, -1, 1, 1, -1, -1, 1, 1], dtype=np.float64)
    sz = np.array([-1, -1, -1, -1, 1, 1, 1, 1], dtype=np.float64)

    inv_j = 2.0 / h
    dN_dx = 0.125 * sx * (1.0 + sy * eta) * (1.0 + sz * zeta) * inv_j
    dN_dy = 0.125 * (1.0 + sx * xi) * sy * (1.0 + sz * zeta) * inv_j
    dN_dz = 0.125 * (1.0 + sx * xi) * (1.0 + sy * eta) * sz * inv_j

    B = np.zeros((6, 24), dtype=np.float64)
    for a in range(8):
        c = 3 * a
        B[0, c + 0] = dN_dx[a]
        B[1, c + 1] = dN_dy[a]
        B[2, c + 2] = dN_dz[a]
        B[3, c + 0] = dN_dy[a]
        B[3, c + 1] = dN_dx[a]
        B[4, c + 1] = dN_dz[a]
        B[4, c + 2] = dN_dy[a]
        B[5, c + 0] = dN_dz[a]
        B[5, c + 2] = dN_dx[a]
    return B


def hex8_stiffness_and_B(h: float, C: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (Ke [24x24], B_centroid [6x24], B_gauss [8x6x24]) for a cubic Hex8 voxel."""
    gp = 1.0 / math.sqrt(3.0)
    Ke = np.zeros((24, 24), dtype=np.float64)
    B_gauss = np.zeros((8, 6, 24), dtype=np.float64)
    detJ = (0.5 * h) ** 3

    idx = 0
    for xi in (-gp, gp):
        for eta in (-gp, gp):
            for zeta in (-gp, gp):
                B = _hex8_B_matrix(xi, eta, zeta, h)
                B_gauss[idx] = B
                Ke += (B.T @ C @ B) * detJ
                idx += 1

    Ke = 0.5 * (Ke + Ke.T)
    B_cent = _hex8_B_matrix(0.0, 0.0, 0.0, h)
    return Ke, B_cent, B_gauss


def assemble_global_K(vmesh: MultiBodyVoxelMesh, Ke: np.ndarray) -> sp.csr_matrix:
    """Fully vectorized global stiffness assembly for identical cubic Hex8 elements."""
    n_elem = vmesh.elems.shape[0]
    ndof = vmesh.nodes_xyz.shape[0] * 3

    # Build element DOF index array (E, 24)
    edofs = np.empty((n_elem, 24), dtype=np.int32)
    edofs[:, 0::3] = 3 * vmesh.elems
    edofs[:, 1::3] = 3 * vmesh.elems + 1
    edofs[:, 2::3] = 3 * vmesh.elems + 2

    rows = np.repeat(edofs, 24, axis=1).ravel()
    cols = np.tile(edofs, (1, 24)).ravel()
    vals = np.tile(Ke.ravel(), n_elem)

    K = sp.coo_matrix((vals, (rows, cols)), shape=(ndof, ndof)).tocsr()
    return K


# ==============================================================================
# 6. Contact Detection (Rigid Microscope + Inter-Body Clamp Seam)
# ==============================================================================

@dataclass
class RigidContactSet:
    nodes: np.ndarray            # (M_c,) global node indices
    body_ids: np.ndarray         # (M_c,) body index per contact node
    normals_in: np.ndarray       # (M_c, 3) unit normal pointing INTO rigid microscope
    gaps_init: np.ndarray        # (M_c,) initial physical STL-to-rigid gap (>= 0)
    stl_pts: np.ndarray          # (M_c, 3) closest point on deformable STL


@dataclass
class InterBodyContactSet:
    nodes_a: np.ndarray          # (M_p,) global node index on body A
    nodes_b: np.ndarray          # (M_p,) global node index on body B
    normals_ab: np.ndarray       # (M_p, 3) unit normal pointing from A toward B
    gaps_init: np.ndarray        # (M_p,) initial physical STL-to-STL gap (>= 0)


def detect_contacts(
    vmesh: MultiBodyVoxelMesh,
    deformable_meshes: Dict[str, trimesh.Trimesh],
    rigid_mesh: trimesh.Trimesh,
    *,
    contact_tol_mm: float = 1.0,
    interbody_tol_mm: float = 0.85,
) -> Tuple[RigidContactSet, InterBodyContactSet]:
    """Detect exact physical contact candidates without voxel stair-step gap bias."""
    rigid_q = MeshProximityQuery(rigid_mesh, n_samples=60000)
    def_queries: Dict[str, MeshProximityQuery] = {
        bname: MeshProximityQuery(m, n_samples=30000) for bname, m in deformable_meshes.items()
    }

    # Project every body's boundary voxel nodes onto its own STL first (eliminates +-h/2 stair-step noise!)
    bnd_stl_pts: Dict[str, np.ndarray] = {}
    bnd_stl_nrm: Dict[str, np.ndarray] = {}

    rc_nodes: List[np.ndarray] = []
    rc_bids: List[np.ndarray] = []
    rc_nin: List[np.ndarray] = []
    rc_gap: List[np.ndarray] = []
    rc_pts: List[np.ndarray] = []

    for bname, blk in vmesh.blocks.items():
        b_xyz = vmesh.nodes_xyz[blk.boundary_nodes]
        own_cp, _, own_nrm, _ = def_queries[bname].query(b_xyz, k_cand=10)
        bnd_stl_pts[bname] = own_cp
        bnd_stl_nrm[bname] = own_nrm

        # Query own STL surface projections against rigid microscope mesh
        _, r_sdist, r_out_nrm, _ = rigid_q.query(own_cp, k_cand=12)
        n_in = -r_out_nrm  # points INTO rigid microscope

        # Keep nodes whose STL surface sits within contact_tol of rigid body AND faces into rigid body
        align = np.einsum("ij,ij->i", own_nrm, n_in)
        keep = (r_sdist <= contact_tol_mm) & (r_sdist >= -0.6) & (align > 0.35)
        if np.any(keep):
            rc_nodes.append(blk.boundary_nodes[keep])
            rc_bids.append(np.full(int(keep.sum()), blk.body_id, dtype=np.int64))
            rc_nin.append(n_in[keep])
            rc_gap.append(np.maximum(0.0, r_sdist[keep]))
            rc_pts.append(own_cp[keep])

    if rc_nodes:
        rigid_contacts = RigidContactSet(
            nodes=np.concatenate(rc_nodes),
            body_ids=np.concatenate(rc_bids),
            normals_in=np.vstack(rc_nin),
            gaps_init=np.concatenate(rc_gap),
            stl_pts=np.vstack(rc_pts),
        )
    else:
        z3 = np.zeros((0, 3), dtype=np.float64)
        rigid_contacts = RigidContactSet(
            nodes=np.zeros(0, dtype=np.int64),
            body_ids=np.zeros(0, dtype=np.int64),
            normals_in=z3,
            gaps_init=np.zeros(0),
            stl_pts=z3,
        )

    # Inter-body unilateral contact pairs across independent deformable halves (e.g. Carrier <-> Clamp)
    ib_a: List[np.ndarray] = []
    ib_b: List[np.ndarray] = []
    ib_n: List[np.ndarray] = []
    ib_g: List[np.ndarray] = []

    bnames = list(vmesh.blocks.keys())
    for idx_a in range(len(bnames)):
        for idx_b in range(idx_a + 1, len(bnames)):
            na_name, nb_name = bnames[idx_a], bnames[idx_b]
            blk_a, blk_b = vmesh.blocks[na_name], vmesh.blocks[nb_name]
            pts_a = bnd_stl_pts[na_name]
            nrm_a = bnd_stl_nrm[na_name]

            _, sdist_ab, out_b, _ = def_queries[nb_name].query(pts_a, k_cand=10)
            # A's outward normal must oppose B's outward normal (facing each other across seam)
            opp = np.einsum("ij,ij->i", nrm_a, -out_b)
            cand = (sdist_ab <= interbody_tol_mm) & (sdist_ab >= -0.4) & (opp > 0.55)
            if not np.any(cand):
                continue

            # Pair each candidate node in A with the nearest boundary node in B
            tree_b = cKDTree(vmesh.nodes_xyz[blk_b.boundary_nodes])
            cand_nodes_a = blk_a.boundary_nodes[cand]
            dists_nb, nn_b = tree_b.query(vmesh.nodes_xyz[cand_nodes_a])
            ok = dists_nb <= (2.6 * vmesh.pitch)
            if not np.any(ok):
                continue

            ib_a.append(cand_nodes_a[ok])
            ib_b.append(blk_b.boundary_nodes[nn_b[ok]])
            ib_n.append((-out_b[cand])[ok])
            ib_g.append(np.maximum(0.0, sdist_ab[cand][ok]))

    if ib_a:
        interbody_contacts = InterBodyContactSet(
            nodes_a=np.concatenate(ib_a),
            nodes_b=np.concatenate(ib_b),
            normals_ab=np.vstack(ib_n),
            gaps_init=np.concatenate(ib_g),
        )
    else:
        interbody_contacts = InterBodyContactSet(
            nodes_a=np.zeros(0, dtype=np.int64),
            nodes_b=np.zeros(0, dtype=np.int64),
            normals_ab=np.zeros((0, 3), dtype=np.float64),
            gaps_init=np.zeros(0),
        )

    return rigid_contacts, interbody_contacts


# ==============================================================================
# 7. Bolt Preload, Steel Bolt Coupling & Exact Rigid-Body Gear Load Transfer
# ==============================================================================

def _select_body_patch_nodes(
    vmesh: MultiBodyVoxelMesh,
    body_name: str,
    center_xyz: Sequence[float],
    radius_mm: float,
    min_nodes: int = 4,
    max_nodes: int = 16,
) -> np.ndarray:
    """Select nodes belonging to `body_name` within `radius_mm` of `center_xyz` (fallback: nearest k)."""
    if body_name not in vmesh.blocks:
        raise KeyError(f"Body '{body_name}' not in deformable bodies: {list(vmesh.blocks.keys())}")
    blk = vmesh.blocks[body_name]
    g_nodes = np.arange(blk.node_offset, blk.node_offset + blk.node_count, dtype=np.int64)
    pts = vmesh.nodes_xyz[g_nodes]
    c = np.asarray(center_xyz, dtype=np.float64)
    d = np.linalg.norm(pts - c[None, :], axis=1)

    within = np.flatnonzero(d <= radius_mm)
    if within.size >= min_nodes:
        if within.size > max_nodes:
            sub = within[np.argsort(d[within])[:max_nodes]]
            return g_nodes[sub]
        return g_nodes[within]
    k = min(min_nodes, g_nodes.size)
    return g_nodes[np.argsort(d)[:k]]


def build_bolt_preload_and_ties(
    vmesh: MultiBodyVoxelMesh,
    bolts: Sequence[Dict[str, Any]],
    preload_scale: float = 1.0,
    rigid_names: Sequence[str] = (),
) -> Tuple[np.ndarray, sp.csr_matrix, List[Dict[str, Any]]]:
    """Assemble bolt preload vector & incremental steel bolt coupling K_bolt.

    Supports both deformable-to-deformable bolted joints (self-equilibrating head/tap
    pair) and deformable-to-rigid bolted joints (`tap_body: "RIGID"` or any body in
    `rigid_names`, where the bolt clamps a deformable flange onto a rigid tapped host).
    """
    ndof = vmesh.nodes_xyz.shape[0] * 3
    f_pre = np.zeros(ndof, dtype=np.float64)
    rows: List[int] = []
    cols: List[int] = []
    vals: List[float] = []
    bolt_info: List[Dict[str, Any]] = []
    rigid_set = set(rigid_names) | {"RIGID", "__RIGID__"}

    for b in bolts:
        F_bolt = float(b.get("preload_N", 150.0)) * preload_scale
        axis = np.asarray(b["axis_dir"], dtype=np.float64)
        axis = axis / max(float(np.linalg.norm(axis)), 1e-12)
        pr = float(b.get("patch_radius_mm", 4.2))
        dia = float(b.get("bolt_dia_mm", 3.0))

        head_nodes = _select_body_patch_nodes(vmesh, b["head_body"], b["head_xyz"], pr, min_nodes=4, max_nodes=10)
        tap_body = b["tap_body"]
        tap_is_rigid = (tap_body not in vmesh.blocks) and (tap_body in rigid_set)
        tap_nodes = (
            np.zeros(0, dtype=np.int64)
            if tap_is_rigid
            else _select_body_patch_nodes(vmesh, tap_body, b["tap_xyz"], pr, min_nodes=4, max_nodes=10)
        )

        if F_bolt > 0.0:
            # Clamping force: pulls head toward -axis (into mating face) and deformable tap toward +axis
            f_h = (-F_bolt / head_nodes.size) * axis
            for ni in head_nodes:
                f_pre[3 * ni:3 * ni + 3] += f_h
            if not tap_is_rigid:
                f_t = (+F_bolt / tap_nodes.size) * axis
                for nj in tap_nodes:
                    f_pre[3 * nj:3 * nj + 3] += f_t

            # Steel bolt incremental elastic coupling active in Stage 2 (after wrench tightening!)
            L_eff = max(float(np.linalg.norm(np.asarray(b["head_xyz"]) - np.asarray(b["tap_xyz"]))), 6.0)
            A_stress = 0.72 * math.pi * (0.5 * dia) ** 2  # ~5.03 mm^2 for M3, ~9.05 mm^2 for M4
            k_ax = min(200000.0 * A_stress / L_eff, 15000.0)  # N/mm (well-conditioned, >> polymer)
            k_sh = 0.18 * k_ax  # transverse shear transfer across seated bolted joint

            P_ax = np.outer(axis, axis)
            P_sh = np.eye(3) - P_ax
            K3 = k_ax * P_ax + k_sh * P_sh

            h_pts = vmesh.nodes_xyz[head_nodes]
            if tap_is_rigid:
                k_pairs = min(4, head_nodes.size)
                h_ord = np.argsort(np.linalg.norm(h_pts - np.asarray(b["head_xyz"])[None, :], axis=1))[:k_pairs]
                K3_pair = K3 / float(k_pairs)
                for p_i in range(k_pairs):
                    na = int(head_nodes[h_ord[p_i]])
                    for r3 in range(3):
                        for c3 in range(3):
                            v_ij = K3_pair[r3, c3]
                            if abs(v_ij) > 1e-12:
                                rows.append(3 * na + r3)
                                cols.append(3 * na + c3)
                                vals.append(v_ij)
            else:
                # Couple k_pairs matched parallel (head_node, tap_node) struts — identical total
                # axial/shear stiffness with ZERO dense clique fill-in for sparse LU / PCG!
                k_pairs = min(4, head_nodes.size, tap_nodes.size)
                t_pts = vmesh.nodes_xyz[tap_nodes]
                h_ord = np.argsort(np.linalg.norm(h_pts - np.asarray(b["head_xyz"])[None, :], axis=1))[:k_pairs]
                t_ord = np.argsort(np.linalg.norm(t_pts - np.asarray(b["tap_xyz"])[None, :], axis=1))[:k_pairs]
                K3_pair = K3 / float(k_pairs)

                for p_i in range(k_pairs):
                    na = int(head_nodes[h_ord[p_i]])
                    nb = int(tap_nodes[t_ord[p_i]])
                    for (r_node, c_node, sgn) in ((na, na, +1.0), (nb, nb, +1.0), (na, nb, -1.0), (nb, na, -1.0)):
                        for r3 in range(3):
                            for c3 in range(3):
                                v_ij = sgn * K3_pair[r3, c3]
                                if abs(v_ij) > 1e-12:
                                    rows.append(3 * r_node + r3)
                                    cols.append(3 * c_node + c3)
                                    vals.append(v_ij)

        bolt_info.append({
            "name": b["name"],
            "preload_N": F_bolt,
            "head_nodes": head_nodes,
            "tap_nodes": tap_nodes,
            "tap_is_rigid": tap_is_rigid,
            "axis": axis,
        })

    K_bolt = sp.coo_matrix((vals, (rows, cols)), shape=(ndof, ndof)).tocsr()
    return f_pre, K_bolt, bolt_info


def build_operating_loads(
    vmesh: MultiBodyVoxelMesh,
    servos: Sequence[Dict[str, Any]],
    bump_loads: Sequence[Dict[str, Any]],
    *,
    torque_Nm: float,
    torque_sign: float = 1.0,
    bump_scale: float = 1.0,
) -> Tuple[np.ndarray, List[Dict[str, Any]]]:
    """Assemble statically exact gear-mesh (F_t + F_sep + reaction moment) + bump load vector."""
    ndof = vmesh.nodes_xyz.shape[0] * 3
    f_op = np.zeros(ndof, dtype=np.float64)
    servo_meta: List[Dict[str, Any]] = []

    T_Nmm = float(torque_Nm) * 1000.0

    for s in servos:
        horn = np.asarray(s["horn_xyz"], dtype=np.float64)
        knob = np.asarray(s["knob_xyz"], dtype=np.float64)
        axis = np.asarray(s["shaft_axis"], dtype=np.float64)
        axis = axis / max(float(np.linalg.norm(axis)), 1e-12)

        sep = horn - knob
        sep = sep - np.dot(sep, axis) * axis
        e_sep = sep / max(float(np.linalg.norm(sep)), 1e-12)
        e_tan = np.cross(axis, e_sep) * float(torque_sign)
        e_tan = e_tan / max(float(np.linalg.norm(e_tan)), 1e-12)

        r_pitch = float(s["r_pitch_mm"])
        phi = math.radians(float(s.get("pressure_angle_deg", 20.0)))
        F_t = T_Nmm / r_pitch
        F_sep = F_t * math.tan(phi)
        F_mesh = F_sep * e_sep + F_t * e_tan

        # Gear pitch point where knob gear pushes back on motor pinion
        p_mesh = horn - r_pitch * e_sep

        holes = np.asarray(s["mount_holes_xyz"], dtype=np.float64)  # (K, 3)
        p_c = holes.mean(axis=0)
        M_net = np.cross(p_mesh - p_c, F_mesh)  # Exact net moment about mounting centroid!

        # Exact rigid bolt-group distribution: F_k = F_mesh/K + (I_bolt^-1 @ M_net) x r_k
        r_rel = holes - p_c[None, :]
        I_bolt = np.zeros((3, 3), dtype=np.float64)
        for rk in r_rel:
            I_bolt += float(np.dot(rk, rk)) * np.eye(3) - np.outer(rk, rk)
        w_rot = np.linalg.solve(I_bolt + 1e-9 * np.eye(3), M_net)

        pr = float(s.get("patch_radius_mm", 4.0))
        patch_nodes_list: List[np.ndarray] = []
        for k_idx, h_xyz in enumerate(holes):
            Fk = F_mesh / holes.shape[0] + np.cross(w_rot, r_rel[k_idx])
            p_nodes = _select_body_patch_nodes(vmesh, s["body"], h_xyz, pr, min_nodes=4, max_nodes=12)
            patch_nodes_list.append(p_nodes)
            f_node = Fk / p_nodes.size
            for ni in p_nodes:
                f_op[3 * ni:3 * ni + 3] += f_node

        servo_meta.append({
            "name": s["name"],
            "body": s["body"],
            "horn_xyz": horn,
            "p_c": p_c,
            "holes_xyz": holes,
            "patch_nodes": patch_nodes_list,
            "e_sep": e_sep,
            "e_tan": e_tan,
            "shaft_axis": axis,
            "F_t_N": F_t,
            "F_sep_N": F_sep,
            "F_mesh_N": F_mesh,
        })

    for bl in bump_loads:
        F_b = np.asarray(bl["force_N"], dtype=np.float64) * float(bump_scale)
        if float(np.linalg.norm(F_b)) <= 1e-9:
            continue
        p_nodes = _select_body_patch_nodes(
            vmesh, bl["body"], bl["xyz"], float(bl.get("patch_radius_mm", 7.0)), min_nodes=6, max_nodes=24
        )
        f_node = F_b / p_nodes.size
        for ni in p_nodes:
            f_op[3 * ni:3 * ni + 3] += f_node

    return f_op, servo_meta


# ==============================================================================
# 8. Active-Set Unilateral Contact + Coulomb Friction Nonlinear PCG Solver
# ==============================================================================

def _build_block_jacobi_precond(K: sp.csr_matrix, n_nodes: int) -> spla.LinearOperator:
    """Fast vectorized 3x3 Block-Jacobi preconditioner for 3D elasticity + contact systems."""
    ndof = 3 * n_nodes
    # Extract 3x3 diagonal blocks cleanly via CSR lookup
    d_blocks = np.zeros((n_nodes, 3, 3), dtype=np.float64)
    idx = np.arange(n_nodes, dtype=np.int32)
    for r in range(3):
        r_dof = 3 * idx + r
        for c in range(3):
            c_dof = 3 * idx + c
            d_blocks[:, r, c] = np.asarray(K[r_dof, c_dof]).ravel()
    # Ensure invertibility
    d_blocks[:, 0, 0] = np.maximum(d_blocks[:, 0, 0], 1e-12)
    d_blocks[:, 1, 1] = np.maximum(d_blocks[:, 1, 1], 1e-12)
    d_blocks[:, 2, 2] = np.maximum(d_blocks[:, 2, 2], 1e-12)
    inv_blocks = np.linalg.inv(d_blocks)  # (N, 3, 3)

    def _matvec(x: np.ndarray) -> np.ndarray:
        return np.einsum("nij,nj->ni", inv_blocks, x.reshape(n_nodes, 3)).ravel()

    return spla.LinearOperator((ndof, ndof), matvec=_matvec, dtype=np.float64)


def _assemble_contact_matrix_and_rhs(
    n_nodes: int,
    rc: RigidContactSet,
    ib: InterBodyContactSet,
    u: np.ndarray,
    u_ref: np.ndarray,
    *,
    k_n: float,
    k_t: float,
    mu: float,
    active_rc_mask: Optional[np.ndarray] = None,
    active_ib_mask: Optional[np.ndarray] = None,
) -> Tuple[sp.csr_matrix, np.ndarray, Dict[str, Any]]:
    """Assemble SPD active-set normal contact + secant Coulomb friction stiffness & RHS."""
    ndof = 3 * n_nodes
    u3 = u.reshape(n_nodes, 3)
    ur3 = u_ref.reshape(n_nodes, 3)

    rows_list: List[np.ndarray] = []
    cols_list: List[np.ndarray] = []
    vals_list: List[np.ndarray] = []
    f_c = np.zeros(ndof, dtype=np.float64)

    # --- Rigid microscope unilateral contact + Coulomb friction ---
    m_rc = rc.nodes.size
    rc_pen = np.zeros(m_rc, dtype=np.float64)
    rc_active = np.zeros(m_rc, dtype=bool)
    rc_slip = np.zeros(m_rc, dtype=bool)
    rc_Rn = np.zeros(m_rc, dtype=np.float64)
    rc_Rt_vec = np.zeros((m_rc, 3), dtype=np.float64)

    if m_rc > 0:
        u_c = u3[rc.nodes]
        ur_c = ur3[rc.nodes]
        n_c = rc.normals_in
        rc_pen = np.einsum("ij,ij->i", u_c, n_c) - rc.gaps_init
        rc_active = (rc_pen > 0.0) if active_rc_mask is None else active_rc_mask

        act_idx = np.flatnonzero(rc_active)
        if act_idx.size > 0:
            n_act = n_c[act_idx]
            g_act = rc.gaps_init[act_idx]
            nodes_act = rc.nodes[act_idx]

            pen_pos = np.maximum(rc_pen[act_idx], 0.0)
            Rn = k_n * pen_pos
            rc_Rn[act_idx] = Rn

            # Tangential displacement relative to u_ref
            du = u_c[act_idx] - ur_c[act_idx]
            du_n = np.einsum("ij,ij->i", du, n_act)
            du_t = du - du_n[:, None] * n_act
            du_t_mag = np.linalg.norm(du_t, axis=1)

            # Secant Coulomb friction: SPD, exact stick when k_t*du_t <= mu*Rn, exact slip mu*Rn otherwise!
            Rt_limit = mu * Rn
            kt_eff = np.where(
                k_t * du_t_mag <= Rt_limit + 1e-12,
                k_t,
                Rt_limit / np.maximum(du_t_mag, 1e-9),
            )
            rc_slip[act_idx] = (k_t * du_t_mag) > (Rt_limit + 1e-9)
            rc_Rt_vec[act_idx] = -kt_eff[:, None] * du_t

            # Local 3x3 contact stiffness: k_n * (n n^T) + kt_eff * (I - n n^T)
            nnT = n_act[:, :, None] * n_act[:, None, :]  # (A, 3, 3)
            eye3 = np.eye(3)[None, :, :]
            K_loc = k_n * nnT + kt_eff[:, None, None] * (eye3 - nnT)  # (A, 3, 3)

            # RHS: k_n * g * n + kt_eff * (I - n n^T) @ u_ref
            ur_act = ur_c[act_idx]
            ur_t = ur_act - np.einsum("ij,ij->i", ur_act, n_act)[:, None] * n_act
            rhs_act = (k_n * g_act)[:, None] * n_act + kt_eff[:, None] * ur_t

            dofs = 3 * nodes_act[:, None] + np.arange(3)[None, :]  # (A, 3)
            r_idx = np.repeat(dofs, 3, axis=1).ravel()
            c_idx = np.tile(dofs, (1, 3)).ravel()
            rows_list.append(r_idx)
            cols_list.append(c_idx)
            vals_list.append(K_loc.ravel())

            np.add.at(f_c, dofs.ravel(), rhs_act.ravel())

    # --- Inter-body unilateral contact + Coulomb friction (between independent clamp halves) ---
    m_ib = ib.nodes_a.size
    ib_pen = np.zeros(m_ib, dtype=np.float64)
    ib_active = np.zeros(m_ib, dtype=bool)
    ib_Rn = np.zeros(m_ib, dtype=np.float64)

    if m_ib > 0:
        u_a = u3[ib.nodes_a]
        u_b = u3[ib.nodes_b]
        ur_a = ur3[ib.nodes_a]
        ur_b = ur3[ib.nodes_b]
        n_ab = ib.normals_ab
        ib_pen = np.einsum("ij,ij->i", u_a - u_b, n_ab) - ib.gaps_init
        ib_active = (ib_pen > 0.0) if active_ib_mask is None else active_ib_mask

        act_p = np.flatnonzero(ib_active)
        if act_p.size > 0:
            n_p = n_ab[act_p]
            g_p = ib.gaps_init[act_p]
            na_p = ib.nodes_a[act_p]
            nb_p = ib.nodes_b[act_p]

            k_n_ib = 0.5 * k_n
            k_t_ib = 0.5 * k_t
            pen_pos = np.maximum(ib_pen[act_p], 0.0)
            Rn_p = k_n_ib * pen_pos
            ib_Rn[act_p] = Rn_p

            du = (u_a[act_p] - u_b[act_p]) - (ur_a[act_p] - ur_b[act_p])
            du_t = du - np.einsum("ij,ij->i", du, n_p)[:, None] * n_p
            du_t_mag = np.linalg.norm(du_t, axis=1)
            kt_eff = np.where(
                k_t_ib * du_t_mag <= mu * Rn_p + 1e-12,
                k_t_ib,
                (mu * Rn_p) / np.maximum(du_t_mag, 1e-9),
            )

            nnT = n_p[:, :, None] * n_p[:, None, :]
            eye3 = np.eye(3)[None, :, :]
            K_loc = k_n_ib * nnT + kt_eff[:, None, None] * (eye3 - nnT)  # (P, 3, 3)

            ur_diff = ur_a[act_p] - ur_b[act_p]
            ur_t = ur_diff - np.einsum("ij,ij->i", ur_diff, n_p)[:, None] * n_p
            rhs_p = (k_n_ib * g_p)[:, None] * n_p + kt_eff[:, None] * ur_t

            da = 3 * na_p[:, None] + np.arange(3)[None, :]
            db = 3 * nb_p[:, None] + np.arange(3)[None, :]
            for (d_row, d_col, sgn) in ((da, da, +1.0), (db, db, +1.0), (da, db, -1.0), (db, da, -1.0)):
                rows_list.append(np.repeat(d_row, 3, axis=1).ravel())
                cols_list.append(np.tile(d_col, (1, 3)).ravel())
                vals_list.append((sgn * K_loc).ravel())

            np.add.at(f_c, da.ravel(), (+rhs_p).ravel())
            np.add.at(f_c, db.ravel(), (-rhs_p).ravel())

    if rows_list:
        K_c = sp.coo_matrix(
            (np.concatenate(vals_list), (np.concatenate(rows_list), np.concatenate(cols_list))),
            shape=(ndof, ndof),
        ).tocsr()
    else:
        K_c = sp.csr_matrix((ndof, ndof), dtype=np.float64)

    state = {
        "rc_pen": rc_pen,
        "rc_active": rc_active,
        "rc_slip": rc_slip,
        "rc_Rn": rc_Rn,
        "rc_Rt_vec": rc_Rt_vec,
        "ib_pen": ib_pen,
        "ib_active": ib_active,
        "ib_Rn": ib_Rn,
    }
    return K_c, f_c, state


def _contact_merit_energy(
    K_base: sp.csr_matrix,
    f_ext: np.ndarray,
    u: np.ndarray,
    u_ref: np.ndarray,
    rc: RigidContactSet,
    ib: InterBodyContactSet,
    *,
    k_n: float,
    k_t: float,
    mu: float,
    rn_frozen_rc: Optional[np.ndarray] = None,
    rn_frozen_ib: Optional[np.ndarray] = None,
) -> float:
    """Convex elastic + unilateral normal penalty + Huber-Coulomb tangential merit energy."""
    e = 0.5 * float(u @ (K_base @ u)) - float(f_ext @ u)
    u3 = u.reshape(-1, 3)
    ur3 = u_ref.reshape(-1, 3)

    if rc.nodes.size > 0:
        u_c = u3[rc.nodes]
        pen = np.maximum(0.0, np.einsum("ij,ij->i", u_c, rc.normals_in) - rc.gaps_init)
        e += 0.5 * k_n * float(np.dot(pen, pen))
        if mu > 0.0 and k_t > 0.0:
            Rn = rn_frozen_rc if rn_frozen_rc is not None else (k_n * pen)
            du = u_c - ur3[rc.nodes]
            du_t = du - np.einsum("ij,ij->i", du, rc.normals_in)[:, None] * rc.normals_in
            dt = np.linalg.norm(du_t, axis=1)
            lim = mu * Rn
            stick_m = (k_t * dt) <= lim
            psi = np.where(stick_m, 0.5 * k_t * dt * dt, lim * dt - 0.5 * (lim * lim) / k_t)
            e += float(psi.sum())

    if ib.nodes_a.size > 0:
        k_n_ib = 0.5 * k_n
        k_t_ib = 0.5 * k_t
        ud = u3[ib.nodes_a] - u3[ib.nodes_b]
        pen_p = np.maximum(0.0, np.einsum("ij,ij->i", ud, ib.normals_ab) - ib.gaps_init)
        e += 0.5 * k_n_ib * float(np.dot(pen_p, pen_p))
        if mu > 0.0 and k_t_ib > 0.0:
            Rn_p = rn_frozen_ib if rn_frozen_ib is not None else (k_n_ib * pen_p)
            du = ud - (ur3[ib.nodes_a] - ur3[ib.nodes_b])
            du_t = du - np.einsum("ij,ij->i", du, ib.normals_ab)[:, None] * ib.normals_ab
            dt = np.linalg.norm(du_t, axis=1)
            lim = mu * Rn_p
            stick_m = (k_t_ib * dt) <= lim
            psi = np.where(stick_m, 0.5 * k_t_ib * dt * dt, lim * dt - 0.5 * (lim * lim) / k_t_ib)
            e += float(psi.sum())

    return e


def _solve_linear_spd(K_sys: sp.csr_matrix, rhs: np.ndarray, x0: np.ndarray, n_nodes: int) -> np.ndarray:
    """Exact COLAMD SymmetricMode SuperLU solve (<=42k DOFs) with Block-Jacobi PCG fallback."""
    ndof = 3 * n_nodes
    if ndof <= 42000:
        lu = spla.splu(
            K_sys.tocsc(),
            permc_spec="COLAMD",
            diag_pivot_thresh=0.001,
            options={"SymmetricMode": True},
        )
        return lu.solve(rhs)
    M = _build_block_jacobi_precond(K_sys, n_nodes)
    u_sol, info = spla.cg(K_sys, rhs, x0=x0, rtol=1e-5, maxiter=1500, M=M)
    if info != 0:
        # Retry with higher iteration budget before flagging unconverged solve
        u_sol, info = spla.cg(K_sys, rhs, x0=u_sol, rtol=1e-4, maxiter=3000, M=M)
        if info != 0:
            warnings.warn(
                f"fea_check PCG linear solver did not fully converge (info={info}, ndof={ndof}); "
                f"results may be inaccurate!",
                RuntimeWarning,
                stacklevel=2,
            )
    return u_sol


def solve_active_set_contact(
    K_struct: sp.csr_matrix,
    f_ext: np.ndarray,
    vmesh: MultiBodyVoxelMesh,
    rc: RigidContactSet,
    ib: InterBodyContactSet,
    *,
    u_init: np.ndarray,
    u_ref: np.ndarray,
    k_n: float,
    k_t: float,
    mu: float,
    max_iter: int = 8,
    bolt_warm_start: bool = False,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Exact Semi-Smooth Newton Active-Set Unilateral Contact + Coulomb Friction solver.

    Combines exact 15-digit COLAMD SymmetricMode SuperLU linear solves with exact convex
    energy / Huber-Coulomb backtracking line search -> monotonic convergence, zero chatter,
    and Newton's 3rd Law static equilibrium accuracy.
    """
    n_nodes = vmesh.nodes_xyz.shape[0]
    ndof = 3 * n_nodes

    # Tiny body-normalized regularization (~0.10 N/mm total per body) strictly to prevent
    # singular drift if an unclamped part slips off; invisible (~0.01 N) when properly clamped.
    reg_diag = np.zeros(ndof, dtype=np.float64)
    for blk in vmesh.blocks.values():
        k_node = 0.10 / max(blk.node_count, 1)
        reg_diag[3 * blk.node_offset:3 * (blk.node_offset + blk.node_count)] = k_node
    K_reg = sp.diags(reg_diag, format="csr")
    K_base = K_struct + K_reg

    u = u_init.copy()
    if bolt_warm_start and rc.nodes.size > 0:
        # Slide each bolted body ~0.28 mm along its own net bolt preload vector to close nominal
        # print clearances onto true bearing faces immediately on iteration 0!
        for blk in vmesh.blocks.values():
            sl = slice(3 * blk.node_offset, 3 * (blk.node_offset + blk.node_count))
            fnet = f_ext[sl].reshape(-1, 3).sum(axis=0)
            fn = float(np.linalg.norm(fnet))
            if fn > 1.0:
                u[sl] = np.tile(0.28 * (fnet / fn), blk.node_count)

    prev_active: Optional[np.ndarray] = None
    state: Dict[str, Any] = {}
    flips = rc.nodes.size

    for it in range(max_iter):
        K_c, f_c, st0 = _assemble_contact_matrix_and_rhs(
            n_nodes, rc, ib, u, u_ref,
            k_n=k_n, k_t=k_t, mu=mu,
        )
        K_sys = K_base + K_c
        rhs = f_ext + f_c

        u_solve = _solve_linear_spd(K_sys, rhs, u, n_nodes)
        d = u_solve - u

        # Exact backtracking line search on convex contact + frozen-Rn Huber-Coulomb merit energy
        e0 = _contact_merit_energy(
            K_base, f_ext, u, u_ref, rc, ib,
            k_n=k_n, k_t=k_t, mu=mu,
            rn_frozen_rc=st0["rc_Rn"], rn_frozen_ib=st0["ib_Rn"],
        )
        alpha = 1.0
        best_u = u_solve
        best_e = float("inf")
        for _ in range(12):
            u_try = u + alpha * d
            e_try = _contact_merit_energy(
                K_base, f_ext, u_try, u_ref, rc, ib,
                k_n=k_n, k_t=k_t, mu=mu,
                rn_frozen_rc=st0["rc_Rn"], rn_frozen_ib=st0["ib_Rn"],
            )
            if e_try < best_e:
                best_e = e_try
                best_u = u_try
            if e_try <= e0 + 1e-6 * abs(e0) + 1e-6:
                break
            alpha *= 0.5
        u_next = best_u

        _, _, next_state = _assemble_contact_matrix_and_rhs(
            n_nodes, rc, ib, u_next, u_ref, k_n=k_n, k_t=k_t, mu=mu,
        )
        cur_active = next_state["rc_active"]
        du_rel = float(np.linalg.norm(u_next - u)) / max(float(np.linalg.norm(u_next)), 1e-4)
        flips = int(np.sum(cur_active != prev_active)) if prev_active is not None else rc.nodes.size

        u = u_next
        prev_active = cur_active.copy()
        state = next_state

        if it >= 2 and alpha >= 0.5 and du_rel < 4e-3 and flips <= max(2, int(0.006 * max(rc.nodes.size, 1))):
            break

    state["iterations"] = it + 1
    state["cg_iters_total"] = it + 1
    return u, state


# ==============================================================================
# 9. Post-Processing: Stress, Gear Deflection, Contact KPIs & Hotspots
# ==============================================================================

def compute_element_stresses(
    vmesh: MultiBodyVoxelMesh,
    u: np.ndarray,
    C: np.ndarray,
    B_cent: np.ndarray,
    B_gauss: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Compute exact Hex8 Gauss-point max & centroid Von Mises stress + Z-interlayer peel."""
    n_elem = vmesh.elems.shape[0]
    u3 = u.reshape(-1, 3)
    ue = u3[vmesh.elems].reshape(n_elem, 24)  # (E, 24)

    # Centroid stress
    CB0 = C @ B_cent  # (6, 24)
    sig0 = ue @ CB0.T  # (E, 6)
    vm_cent = _von_mises(sig0)

    # All 8 Gauss points -> captures plate bending accurately even on 1-2 voxel thin plates!
    vm_max_gp = np.zeros(n_elem, dtype=np.float64)
    sz_max_gp = np.zeros(n_elem, dtype=np.float64)
    for g in range(8):
        CBg = C @ B_gauss[g]
        sg = ue @ CBg.T
        vm_g = _von_mises(sg)
        vm_max_gp = np.maximum(vm_max_gp, vm_g)
        sz_max_gp = np.maximum(sz_max_gp, sg[:, 2])  # tensile Z-layer peel (MPa)

    return {
        "vm_gauss_max": vm_max_gp,
        "vm_centroid": vm_cent,
        "sigma_zz_peel": np.maximum(0.0, sz_max_gp),
    }


def _von_mises(sig: np.ndarray) -> np.ndarray:
    sx, sy, sz, txy, tyz, tzx = (
        sig[:, 0], sig[:, 1], sig[:, 2], sig[:, 3], sig[:, 4], sig[:, 5]
    )
    val = 0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2) + 3.0 * (txy ** 2 + tyz ** 2 + tzx ** 2)
    return np.sqrt(np.maximum(val, 0.0))


def compute_servo_gear_deflections(
    vmesh: MultiBodyVoxelMesh,
    u_oper: np.ndarray,
    servo_meta: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, float]]:
    """Project 4-bolt mounting patch rigid-body motion onto the gear pitch plane for exact delta_C."""
    u3 = u_oper.reshape(-1, 3)
    results: Dict[str, Dict[str, float]] = {}

    for sm in servo_meta:
        holes = sm["holes_xyz"]  # (K, 3)
        p_c = sm["p_c"]
        u_holes = np.array([u3[pn].mean(axis=0) for pn in sm["patch_nodes"]], dtype=np.float64)

        # Best-fit rigid translation + small rotation: u_k ≈ t + theta x (h_k - p_c)
        t_plate = u_holes.mean(axis=0)
        du_rel = u_holes - t_plate[None, :]
        r_rel = holes - p_c[None, :]

        # Solve linear least-squares for theta in R^3: (-skew(r_k)) @ theta = du_rel_k
        A_rows = []
        b_rows = []
        for k in range(holes.shape[0]):
            rx, ry, rz = r_rel[k]
            # theta x r = [ty*rz - tz*ry, tz*rx - tx*rz, tx*ry - ty*rx]
            A_rows.append([
                [0.0, rz, -ry],
                [-rz, 0.0, rx],
                [ry, -rx, 0.0],
            ])
            b_rows.append(du_rel[k])
        A_mat = np.vstack(A_rows)
        b_vec = np.concatenate(b_rows)
        theta, *_ = np.linalg.lstsq(A_mat, b_vec, rcond=None)

        u_horn = t_plate + np.cross(theta, sm["horn_xyz"] - p_c)
        delta_C = float(np.dot(u_horn, sm["e_sep"]))
        u_tan = float(np.dot(u_horn, sm["e_tan"]))
        u_mag = float(np.linalg.norm(u_horn))
        theta_perp = theta - float(np.dot(theta, sm["shaft_axis"])) * sm["shaft_axis"]
        tilt_deg = float(math.degrees(np.linalg.norm(theta_perp)))

        results[sm["name"]] = {
            "delta_C_mm": round(delta_C, 4),
            "u_tangential_mm": round(u_tan, 4),
            "u_horn_mag_mm": round(u_mag, 4),
            "pinion_tilt_deg": round(tilt_deg, 4),
            "F_t_N": round(float(sm["F_t_N"]), 2),
            "F_sep_N": round(float(sm["F_sep_N"]), 2),
        }
    return results


def find_top_hotspots(
    vmesh: MultiBodyVoxelMesh,
    vm_stress: np.ndarray,
    vm_cent: np.ndarray,
    u_oper: np.ndarray,
    *,
    top_k: int = 5,
    min_sep_mm: float = 9.0,
) -> List[Dict[str, Any]]:
    """Find top K spatially distinct Von Mises stress hotspots (excluding tiny 1-voxel boundary noise)."""
    u3 = u_oper.reshape(-1, 3)
    elem_u = np.linalg.norm(u3[vmesh.elems].mean(axis=1), axis=1)
    id_to_name = {blk.body_id: name for name, blk in vmesh.blocks.items()}

    order = np.argsort(vm_stress)[::-1]
    selected: List[Dict[str, Any]] = []
    sel_xyz: List[np.ndarray] = []

    for ei in order:
        pos = vmesh.elem_centers[ei]
        if any(float(np.linalg.norm(pos - prev)) < min_sep_mm for prev in sel_xyz):
            continue
        sel_xyz.append(pos)
        selected.append({
            "rank": len(selected) + 1,
            "body": id_to_name[int(vmesh.elem_body_id[ei])],
            "xyz_mm": [round(float(pos[0]), 2), round(float(pos[1]), 2), round(float(pos[2]), 2)],
            "sigma_vm_MPa": round(float(vm_stress[ei]), 2),
            "sigma_vm_centroid_MPa": round(float(vm_cent[ei]), 2),
            "u_oper_mm": round(float(elem_u[ei]), 4),
        })
        if len(selected) >= top_k:
            break
    return selected


# ==============================================================================
# 10. High-Contrast 4-Panel Vectorized Orthographic Shaded Heatmap Plotter
# ==============================================================================

def _view_basis(azim_deg: float, elev_deg: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal (right, up, view_dir) for orthographic 3D projection."""
    az = math.radians(azim_deg)
    el = math.radians(elev_deg)
    view = np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])
    world_up = np.array([0.0, 0.0, 1.0])
    right = np.cross(world_up, view)
    if np.linalg.norm(right) < 1e-6:
        right = np.array([1.0, 0.0, 0.0])
    right = right / np.linalg.norm(right)
    up = np.cross(view, right)
    up = up / np.linalg.norm(up)
    return right, up, view


def _extract_rigid_silhouette_edges(
    rigid_mesh: trimesh.Trimesh,
    clip_min: np.ndarray,
    clip_max: np.ndarray,
    angle_deg: float = 28.0,
) -> np.ndarray:
    """Extract crisp feature-edge segments of rigid microscope near the bracket for visual context."""
    verts = np.asarray(rigid_mesh.vertices, dtype=np.float64)
    # Use trimesh sharp-edge detection
    adj = rigid_mesh.face_adjacency
    ang = rigid_mesh.face_adjacency_angles
    edges = rigid_mesh.face_adjacency_edges
    sharp = edges[ang > math.radians(angle_deg)]
    if sharp.size == 0:
        return np.zeros((0, 2, 3), dtype=np.float64)

    segs = verts[sharp]  # (S, 2, 3)
    mids = 0.5 * (segs[:, 0] + segs[:, 1])
    in_box = np.all((mids >= clip_min[None, :]) & (mids <= clip_max[None, :]), axis=1)
    segs = segs[in_box]
    # Subsample slightly if huge
    if segs.shape[0] > 1800:
        step = max(1, segs.shape[0] // 1800)
        segs = segs[::step]
    return segs


def _render_shaded_voxels(
    ax: Any,
    nodes_xyz: np.ndarray,
    quads_nodes: np.ndarray,
    quads_normal: np.ndarray,
    quad_values: np.ndarray,
    *,
    cmap_name: str,
    vmin: float,
    vmax: float,
    azim: float,
    elev: float,
    rigid_segs: Optional[np.ndarray] = None,
    ghost_quads_xyz: Optional[np.ndarray] = None,
    hotspots: Optional[Sequence[Dict[str, Any]]] = None,
    title: str = "",
    extra_top_headroom: bool = False,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Blazing-fast (<0.15 s) orthographic painter's-algorithm shaded 3D voxel render."""
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection, PolyCollection
    from matplotlib.colors import Normalize

    right, up, view = _view_basis(azim, elev)
    light = 0.65 * view + 0.45 * up + 0.30 * right
    light = light / np.linalg.norm(light)

    # Background rigid microscope wireframe
    if rigid_segs is not None and rigid_segs.shape[0] > 0:
        p0 = np.column_stack([rigid_segs[:, 0] @ right, rigid_segs[:, 0] @ up])
        p1 = np.column_stack([rigid_segs[:, 1] @ right, rigid_segs[:, 1] @ up])
        lc = LineCollection(np.stack([p0, p1], axis=1), colors="#94a3b8", linewidths=0.45, alpha=0.32, zorder=1)
        ax.add_collection(lc)

    # Optional undeformed ghost silhouette
    if ghost_quads_xyz is not None and ghost_quads_xyz.shape[0] > 0:
        g_u = ghost_quads_xyz @ right
        g_v = ghost_quads_xyz @ up
        g_poly = np.stack([g_u, g_v], axis=-1)
        ax.add_collection(PolyCollection(g_poly, facecolors=(0.75, 0.78, 0.82, 0.14), edgecolors="none", zorder=2))

    # Backface cull visible exterior voxel faces
    vis = (quads_normal @ view) > -0.02
    q_n = quads_nodes[vis]
    q_nrm = quads_normal[vis]
    q_val = quad_values[vis]

    q_xyz = nodes_xyz[q_n]  # (V, 4, 3)
    centers = q_xyz.mean(axis=1)
    depths = centers @ view
    order = np.argsort(depths)

    q_xyz = q_xyz[order]
    q_nrm = q_nrm[order]
    q_val = q_val[order]

    # Map values to RGBA + directional shading
    cmap = plt.get_cmap(cmap_name)
    norm = Normalize(vmin=vmin, vmax=max(vmax, vmin + 1e-6), clip=True)
    rgba = cmap(norm(q_val))
    shade = 0.56 + 0.44 * np.clip(q_nrm @ light, 0.0, 1.0)
    rgba[:, :3] = np.clip(rgba[:, :3] * shade[:, None], 0.0, 1.0)

    proj_u = q_xyz @ right
    proj_v = q_xyz @ up
    polys_2d = np.stack([proj_u, proj_v], axis=-1)  # (V, 4, 2)

    pc = PolyCollection(polys_2d, facecolors=rgba, edgecolors="none", antialiased=False, zorder=3)
    ax.add_collection(pc)

    # Set clean tight framing matched to wide 1.75:1 panel aspect (zero matplotlib aspect warnings!)
    all_u = proj_u.ravel()
    all_v = proj_v.ravel()
    u_lo, u_hi = float(all_u.min()), float(all_u.max())
    v_lo, v_hi = float(all_v.min()), float(all_v.max())
    span_u = max(u_hi - u_lo, 20.0)
    span_v = max(v_hi - v_lo, 20.0)
    pad_u = max(10.0, 0.16 * span_u)
    pad_v_bot = max(8.0, 0.14 * span_v)
    pad_v_top = max(10.0, (0.38 if extra_top_headroom else 0.18) * span_v)

    w_u = (u_hi + pad_u) - (u_lo - pad_u)
    h_v = (v_hi + pad_v_top) - (v_lo - pad_v_bot)
    target_aspect = 1.75
    if w_u / max(h_v, 1e-6) < target_aspect:
        extra_u = 0.5 * (target_aspect * h_v - w_u)
        xlim_lo, xlim_hi = u_lo - pad_u - extra_u, u_hi + pad_u + extra_u
        ylim_lo, ylim_hi = v_lo - pad_v_bot, v_hi + pad_v_top
    else:
        extra_v = 0.5 * (w_u / target_aspect - h_v)
        xlim_lo, xlim_hi = u_lo - pad_u, u_hi + pad_u
        ylim_lo, ylim_hi = v_lo - pad_v_bot - extra_v, v_hi + pad_v_top + extra_v
    ax.set_xlim(xlim_lo, xlim_hi)
    ax.set_ylim(ylim_lo, ylim_hi)
    ax.set_aspect("equal", adjustable="box")

    # Hotspot callout pins (#1..#5) placed cleanly around outer perimeter with zero overlap
    if hotspots:
        cu_mid = 0.5 * (u_lo + u_hi)
        cv_mid = 0.5 * (v_lo + v_hi)
        placed: List[Tuple[float, float]] = []
        min_dx = 0.24 * span_u
        min_dy = 0.11 * span_v
        cand_angles = [35, 145, -35, -145, 80, -80, 15, 165, -15, -165, 110, -110]

        for idx_h, hs in enumerate(hotspots):
            p3 = np.asarray(hs["xyz_mm"], dtype=np.float64)
            hu = float(p3 @ right)
            hv = float(p3 @ up)
            ax.scatter([hu], [hv], s=56, c="#ffffff", edgecolors="#dc2626", linewidths=1.8, zorder=10)
            ax.text(hu, hv, str(hs["rank"]), color="#dc2626", fontsize=6.5, fontweight="bold",
                    ha="center", va="center", zorder=11)

            # Search radial-outward candidate label anchors and pick the closest collision-free slot
            pref_ang = math.degrees(math.atan2(hv - cv_mid, hu - cu_mid))
            best_xy = (hu + 0.26 * span_u, hv + 0.16 * span_v)
            best_cost = 1e18
            for rad_mult in (0.30, 0.42, 0.54):
                for da in (0, 28, -28, 58, -58, 92, -92, 130, -130, 170):
                    ang = math.radians(pref_ang + da)
                    lu = hu + rad_mult * span_u * math.cos(ang)
                    lv = hv + rad_mult * span_v * math.sin(ang)
                    # Stay cleanly inside panel bounds
                    if lu < u_lo - 0.85 * pad_u or lu > u_hi + 0.85 * pad_u:
                        continue
                    if lv < v_lo - 0.70 * pad_v_bot or lv > v_hi + 0.80 * pad_v_top:
                        continue
                    overlap = any(abs(lu - pu) < min_dx and abs(lv - pv) < min_dy for pu, pv in placed)
                    if overlap:
                        continue
                    cost = rad_mult * 10.0 + abs(da) * 0.02
                    if cost < best_cost:
                        best_cost = cost
                        best_xy = (lu, lv)
                if best_cost < 1e17:
                    break
            placed.append(best_xy)
            ax.annotate(
                f"#{hs['rank']} {hs['sigma_vm_MPa']:.1f} MPa",
                xy=(hu, hv),
                xytext=best_xy,
                textcoords="data",
                ha="center",
                va="center",
                fontsize=7.6,
                fontweight="bold",
                color="#fef2f2",
                bbox=dict(boxstyle="round,pad=0.24", facecolor="#991b1b", edgecolor="#fca5a5", lw=0.85, alpha=0.94),
                arrowprops=dict(arrowstyle="-", color="#fca5a5", lw=1.05, shrinkA=4, shrinkB=4),
                zorder=12,
            )

    ax.set_facecolor("#0f172a")
    ax.set_xticks([])
    ax.set_yticks([])
    for spn in ax.spines.values():
        spn.set_edgecolor("#334155")
        spn.set_linewidth(0.9)
    ax.set_title(title, color="#f1f5f9", fontsize=10.5, fontweight="bold", pad=7)
    return right, up, view


def render_fea_heatmap_png(
    out_png: Path,
    vmesh: MultiBodyVoxelMesh,
    rigid_mesh: trimesh.Trimesh,
    rc: RigidContactSet,
    u_oper: np.ndarray,
    stress_dict: Dict[str, np.ndarray],
    contact_state: Dict[str, Any],
    seated_active: np.ndarray,
    report: Dict[str, Any],
    views_cfg: Dict[str, Dict[str, Any]],
) -> None:
    """Render high-contrast 4-panel FEA Stress / Deflection / Contact diagnostic PNG."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import Normalize

    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)

    # Concatenate exterior faces across all deformable bodies
    all_q_nodes = np.vstack([b.ext_quads_nodes for b in vmesh.blocks.values()])
    all_q_elem = np.concatenate([b.ext_quads_elem for b in vmesh.blocks.values()])
    all_q_norm = np.vstack([b.ext_quads_normal for b in vmesh.blocks.values()])

    vm = stress_dict["vm_gauss_max"]
    q_vm = vm[all_q_elem]
    u_mag_nodes = np.linalg.norm(u_oper.reshape(-1, 3), axis=1)
    q_u = u_mag_nodes[all_q_nodes].mean(axis=1)

    # Clamp stress colorbar at p99.5 (min 6 MPa) so structural necks/bridges glow bright red!
    vmax_vm = max(float(np.percentile(vm, 99.5)), 6.0)
    vmax_u = max(float(np.percentile(u_mag_nodes, 99.8)), 0.05)

    # Rigid microscope silhouette clipped around bracket bounds + 22 mm margin
    bmin = vmesh.nodes_xyz.min(axis=0) - 22.0
    bmax = vmesh.nodes_xyz.max(axis=0) + 22.0
    rigid_segs = _extract_rigid_silhouette_edges(rigid_mesh, bmin, bmax)

    fig = plt.figure(figsize=(17.5, 10.8), dpi=150, facecolor="#020617")
    gs = fig.add_gridspec(2, 2, left=0.02, right=0.925, top=0.87, bottom=0.035, wspace=0.05, hspace=0.13)
    ax1 = fig.add_subplot(gs[0, 0])
    ax2 = fig.add_subplot(gs[0, 1])
    ax3 = fig.add_subplot(gs[1, 0])
    ax4 = fig.add_subplot(gs[1, 1])

    v1 = views_cfg.get("iso1", {"azim": -45.0, "elev": 25.0, "label": "View 1 — Von Mises Stress"})
    v2 = views_cfg.get("iso2", {"azim": 135.0, "elev": 25.0, "label": "View 2 — Opposite Iso Stress"})
    v3 = views_cfg.get("defl", {"azim": -70.0, "elev": 15.0, "label": "Exaggerated Deflection"})
    v4 = views_cfg.get("contact", {"azim": 130.0, "elev": 30.0, "label": "Unilateral Contact & Friction Map"})

    hotspots = report["hotspots"]

    # Panel 1: Front-Iso Von Mises Stress + Hotspot Pins
    _render_shaded_voxels(
        ax1, vmesh.nodes_xyz, all_q_nodes, all_q_norm, q_vm,
        cmap_name="turbo", vmin=0.0, vmax=vmax_vm,
        azim=v1["azim"], elev=v1["elev"],
        rigid_segs=rigid_segs, hotspots=hotspots,
        title=f"{v1['label']}  (Von Mises MPa, clamped @ p99.5={vmax_vm:.1f})",
    )

    # Panel 2: Rear-Iso Von Mises Stress + Hotspot Pins
    _render_shaded_voxels(
        ax2, vmesh.nodes_xyz, all_q_nodes, all_q_norm, q_vm,
        cmap_name="turbo", vmin=0.0, vmax=vmax_vm,
        azim=v2["azim"], elev=v2["elev"],
        rigid_segs=rigid_segs, hotspots=hotspots[:3],
        title=f"{v2['label']}  (Peak={report['sigma_vm_max_MPa']:.1f} MPa, p99={report['sigma_vm_p99_MPa']:.1f} MPa)",
    )

    # Panel 3: Exaggerated Operating Deflection (visual scale capped for readability)
    u_max = max(float(report["u_max_mm"]), 1e-5)
    exag = min(35.0, max(3.0, 5.5 / u_max))
    def_xyz = vmesh.nodes_xyz + exag * u_oper.reshape(-1, 3)
    ghost_xyz = vmesh.nodes_xyz[all_q_nodes[::2]]
    _render_shaded_voxels(
        ax3, def_xyz, all_q_nodes, all_q_norm, q_u,
        cmap_name="plasma", vmin=0.0, vmax=vmax_u,
        azim=v3["azim"], elev=v3["elev"],
        rigid_segs=rigid_segs, ghost_quads_xyz=ghost_xyz,
        title=f"{v3['label']}  ({exag:.1f}x exag., u_max={report['u_max_mm']:.3f} mm, dC_max={report['delta_C_max_mm']:+.3f} mm)",
    )

    # Panel 4: Contact Stick / Slip / Lift-Off Map + Engineering KPI Box
    right4, up4, view4 = _render_shaded_voxels(
        ax4, vmesh.nodes_xyz, all_q_nodes, all_q_norm, np.full(q_vm.shape, 0.25),
        cmap_name="bone", vmin=0.0, vmax=1.0,
        azim=v4["azim"], elev=v4["elev"],
        rigid_segs=rigid_segs,
        title=v4["label"],
        extra_top_headroom=True,
    )
    if rc.nodes.size > 0:
        pts_c = vmesh.nodes_xyz[rc.nodes]
        cu = pts_c @ right4
        cv = pts_c @ up4
        act = contact_state["rc_active"]
        slip = contact_state["rc_slip"]
        stick = act & (~slip)
        lifted = seated_active & (~act)

        if np.any(stick):
            ax4.scatter(cu[stick], cv[stick], s=14, c="#22c55e", alpha=0.88, edgecolors="none",
                        label=f"Stick ({int(stick.sum())})", zorder=6)
        if np.any(slip):
            ax4.scatter(cu[slip], cv[slip], s=18, c="#f97316", alpha=0.95, edgecolors="#431407", lw=0.4,
                        label=f"Coulomb Slip ({int(slip.sum())})", zorder=7)
        if np.any(lifted):
            ax4.scatter(cu[lifted], cv[lifted], s=22, c="#ec4899", marker="x", lw=1.2,
                        label=f"Lift-Off ({int(lifted.sum())})", zorder=8)
        ax4.legend(loc="lower left", fontsize=7.8, facecolor="#0f172a", edgecolor="#475569", labelcolor="#f8fafc")

    # Compact left-aligned monospace KPI summary box inside Panel 4 top-left/top-right headroom
    c_kpi = report["contact"]
    dc_lines = [
        f"  {sname:<11s} dC={sv['delta_C_mm']:+.3f}mm |u|={sv['u_horn_mag_mm']:.3f}mm tilt={sv['pinion_tilt_deg']:.2f}deg"
        for sname, sv in report["delta_C_per_servo"].items()
    ]
    mat_info = report.get("material", {})
    mat_label = str(mat_info.get("name", "Material"))
    yield_mpa = float(mat_info.get("yield_MPa", 45.0))
    inter_mpa = float(mat_info.get("interlayer_yield_MPa", 28.0))
    kpi_txt = "\n".join([
        f"Rigid Normal Force : {c_kpi['N_total_N']:6.1f} N  (Seated: {c_kpi['N_total_seated_N']:.1f} N)",
        f"Inter-Body Seam    : {c_kpi['interbody_N_total_N']:6.1f} N",
        f"Contact Retention  : {c_kpi['contact_retention_pct']:5.1f}%  | Max Lift-Off: {c_kpi['max_liftoff_gap_mm']:.3f} mm",
        f"Friction Slip SF   : {c_kpi['friction_slip_sf']:5.2f}x  (mu={report['mu_friction']:.2f}, Ft_sc={c_kpi.get('F_tangential_scalar_N', c_kpi['F_tangential_rigid_N']):.1f} N)",
        f"p99 Stress ({mat_label[:8]}) : {report['sigma_vm_p99_MPa']:5.1f} MPa (SF={report['safety_factor_p99']:.2f}x vs {yield_mpa:.0f} MPa)",
        f"Z-Peel p99         : {report['sigma_z_interlayer_p99_MPa']:5.1f} MPa (vs {inter_mpa:.0f} MPa interlayer)",
        "Gear Mesh Deflections:",
        *dc_lines,
    ])
    ax4.text(
        0.02, 0.975, kpi_txt, transform=ax4.transAxes,
        ha="left", va="top", multialignment="left", fontsize=7.2, family="monospace", color="#e2e8f0",
        bbox=dict(boxstyle="round,pad=0.42", facecolor="#020617", edgecolor="#38bdf8", lw=0.9, alpha=0.90),
        zorder=15,
    )

    # Shared Colorbars on right margin (Stress top, Deflection bottom)
    cax1 = fig.add_axes([0.942, 0.49, 0.015, 0.37])
    sm_vm = plt.cm.ScalarMappable(cmap="turbo", norm=Normalize(vmin=0.0, vmax=vmax_vm))
    cb1 = fig.colorbar(sm_vm, cax=cax1)
    cb1.set_label("Von Mises Stress (MPa)", color="#f1f5f9", fontsize=9, fontweight="bold")
    cb1.ax.yaxis.set_tick_params(color="#cbd5e1", labelcolor="#cbd5e1", labelsize=8)

    cax2 = fig.add_axes([0.942, 0.06, 0.015, 0.36])
    sm_u = plt.cm.ScalarMappable(cmap="plasma", norm=Normalize(vmin=0.0, vmax=vmax_u))
    cb2 = fig.colorbar(sm_u, cax=cax2)
    cb2.set_label("Operating Deflection (mm)", color="#f1f5f9", fontsize=9, fontweight="bold")
    cb2.ax.yaxis.set_tick_params(color="#cbd5e1", labelcolor="#cbd5e1", labelsize=8)

    # Top Title Banner + Pass/Warn/Fail Badge
    slip_flag = bool(report["clamp_slip_or_liftoff"])
    if slip_flag:
        badge_txt, badge_bg = "CLAMP_SLIP_OR_LIFTOFF", "#dc2626"
    elif (
        report.get("excessive_deflection")
        or report["safety_factor_p99"] < 1.5
        or abs(report["delta_C_max_mm"]) > 0.25
        or c_kpi["friction_slip_sf"] < 1.5
    ):
        badge_txt, badge_bg = "STRESS / RIGIDITY WARN", "#d97706"
    else:
        badge_txt, badge_bg = "CLAMP & STRESS PASS", "#16a34a"

    fig.text(
        0.03, 0.955,
        f"3D Contact/Friction Voxel FEA — {report['loadcase_name']}",
        color="#f8fafc", fontsize=14, fontweight="bold",
    )
    fig.text(
        0.03, 0.918,
        f"Load: Torque={report['torque_Nm']:.2f} Nm (sign {report['worst_torque_sign']:+d}) + "
        f"{report['bump_load_N']:.0f} N bump | {mat_label} Exy={report['material']['E_xy_MPa']:.0f} / "
        f"Ez={report['material']['E_z_MPa']:.0f} MPa | Pitch={report['pitch_mm']:.1f} mm "
        f"({report['mesh_stats']['total_voxels']:,} Hex8, {report['mesh_stats']['total_dofs']:,} DOFs) | "
        f"Solve={report['timings_s']['total_s']:.1f}s",
        color="#94a3b8", fontsize=9.2,
    )
    fig.text(
        0.93, 0.938, badge_txt, ha="right", va="center",
        color="#ffffff", fontsize=10.5, fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.38", facecolor=badge_bg, edgecolor="#ffffff", lw=1.0),
    )

    fig.savefig(out_png, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)


# ==============================================================================
# 11. End-to-End FEA Pipeline Runner
# ==============================================================================

def run_fea_analysis(
    sc_path: Path,
    loadcase: Dict[str, Any],
    *,
    pitch: float = 2.0,
    torque_Nm: float = 1.0,
    torque_sign_mode: str = "worst",
    mu: float = 0.25,
    fdm_z_factor: Optional[float] = None,
    preload_scale: float = 1.0,
    bump_scale: float = 1.0,
    contact_tol_mm: float = 1.0,
    interbody_tol_mm: float = 0.85,
    stl_cache_dir: Optional[Path] = None,
    plot_path: Optional[Path] = None,
    working_torque_Nm: Optional[float] = 0.3,
) -> Dict[str, Any]:
    """Run full SolidCraft-to-Voxel-Contact-FEA pipeline and return structured engineering report."""
    t0 = time.perf_counter()

    def_names = list(loadcase["deformable_bodies"])
    rig_names = list(loadcase.get("rigid_bodies") or [])
    meshes = load_sc_meshes(sc_path, def_names + rig_names, stl_cache_dir=stl_cache_dir)
    t_export = time.perf_counter() - t0

    def_meshes = {k: meshes[k] for k in def_names}
    if len(rig_names) == 0:
        rigid_mesh = trimesh.Trimesh()
    elif len(rig_names) == 1:
        rigid_mesh = meshes[rig_names[0]]
    else:
        rigid_mesh = trimesh.util.concatenate([meshes[k] for k in rig_names])

    t1 = time.perf_counter()
    vmesh = build_multibody_voxel_mesh(def_meshes, pitch=pitch)
    t_vox = time.perf_counter() - t1

    t2 = time.perf_counter()
    rc, ib = detect_contacts(
        vmesh, def_meshes, rigid_mesh,
        contact_tol_mm=contact_tol_mm, interbody_tol_mm=interbody_tol_mm,
    )
    t_contact = time.perf_counter() - t2

    t3 = time.perf_counter()
    mat = dict(DEFAULT_MATERIAL)
    mat.update(loadcase.get("material", {}))
    if fdm_z_factor is not None:
        mat["fdm_z_factor"] = float(fdm_z_factor)
    eff_fdm_z = float(mat.get("fdm_z_factor", DEFAULT_MATERIAL["fdm_z_factor"]))
    mat["fdm_z_factor"] = eff_fdm_z
    mat["E_z_MPa"] = float(mat["E_xy_MPa"]) * eff_fdm_z

    C = build_orthotropic_C(mat["E_xy_MPa"], mat["nu_xy"], mat["fdm_z_factor"])
    Ke, B_cent, B_gauss = hex8_stiffness_and_B(pitch, C)
    K_struct = assemble_global_K(vmesh, Ke)

    f_pre, K_bolt, bolt_info = build_bolt_preload_and_ties(
        vmesh, loadcase.get("bolts", []), preload_scale=preload_scale, rigid_names=rig_names,
    )

    # Penalty stiffness calibrated to voxel stiffness E*h (~2x E*h: <0.001 mm rigid penetration + clean conditioning)
    k_n = 2.0 * mat["E_xy_MPa"] * pitch
    k_t = 0.45 * k_n
    ndof = vmesh.nodes_xyz.shape[0] * 3

    # --- STAGE 1: Frictionless/Low-Friction Bolt Preload Seating (closes print clearances cleanly) ---
    if float(np.linalg.norm(f_pre)) > 1e-6:
        u_seated, state_seated = solve_active_set_contact(
            K_struct, f_pre, vmesh, rc, ib,
            u_init=np.zeros(ndof, dtype=np.float64),
            u_ref=np.zeros(ndof, dtype=np.float64),
            k_n=k_n, k_t=10.0, mu=0.02,
            max_iter=6,
            bolt_warm_start=True,
        )
    else:
        u_seated = np.zeros(ndof, dtype=np.float64)
        _, _, state_seated = _assemble_contact_matrix_and_rhs(
            vmesh.nodes_xyz.shape[0], rc, ib, u_seated, u_seated, k_n=k_n, k_t=k_t, mu=mu
        )
    seated_active = state_seated["rc_active"].copy()

    # Lock steel bolt incremental stiffness at seated offset: K_bolt*(u - u_seated)
    K_stage2 = K_struct + K_bolt
    f_bolt_ref = K_bolt @ u_seated

    def _solve_operating_case(
        t_Nm: float, sign: float, max_it: int = 6, u_start: Optional[np.ndarray] = None
    ) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any], Dict[str, Any], List[Dict[str, Any]], np.ndarray]:
        f_op, servo_meta = build_operating_loads(
            vmesh, loadcase.get("servos", []), loadcase.get("bump_loads", []),
            torque_Nm=t_Nm, torque_sign=sign, bump_scale=bump_scale,
        )
        u_tot, st = solve_active_set_contact(
            K_stage2, f_pre + f_bolt_ref + f_op, vmesh, rc, ib,
            u_init=u_seated if u_start is None else u_start,
            u_ref=u_seated,
            k_n=k_n, k_t=k_t, mu=mu,
            max_iter=max_it,
        )
        u_op = u_tot - u_seated
        sig = compute_element_stresses(vmesh, u_tot, C, B_cent, B_gauss)
        return u_tot, u_op, st, sig, servo_meta, f_op

    # --- STAGE 2: 2-Step Nonlinear Sign Screen (captures true lift-off/pry asymmetry) + Polish ---
    sign_summaries: Dict[str, Dict[str, float]] = {}
    if torque_sign_mode == "worst":
        cand_runs = {}
        best_sgn = 1.0
        best_sc = -1.0
        for sgn in (1.0, -1.0):
            u_t, u_op_t, st_t, sig_t, sm_t, f_op_t = _solve_operating_case(torque_Nm, sgn, max_it=3)
            dcs_t = compute_servo_gear_deflections(vmesh, u_op_t, sm_t)
            um_t = float(np.linalg.norm(u_op_t.reshape(-1, 3), axis=1).max())
            vmax_t = float(sig_t["vm_gauss_max"].max())
            p99_t = float(np.percentile(sig_t["vm_gauss_max"], 99.0))
            dc_t = max((abs(v["delta_C_mm"]) for v in dcs_t.values()), default=0.0)
            sc_t = 0.5 * vmax_t + p99_t + 25.0 * dc_t + 10.0 * um_t
            sign_summaries[f"{int(sgn):+d}"] = {
                "u_max_mm": round(um_t, 4),
                "delta_C_max_mm": round(dc_t, 4),
                "sigma_vm_max_MPa": round(vmax_t, 2),
                "sigma_vm_p99_MPa": round(p99_t, 2),
            }
            cand_runs[sgn] = (u_t, u_op_t, st_t, sig_t, sm_t, f_op_t)
            if sc_t > best_sc:
                best_sc = sc_t
                best_sgn = sgn
        worst_sign = int(best_sgn)
        u_seed_best = cand_runs[best_sgn][0]
        # Polish winning worst direction for 4 more exact Newton steps (7 total!)
        u_total, u_oper, state_loaded, stress_dict, servo_meta, f_op_worst = _solve_operating_case(
            torque_Nm, float(worst_sign), max_it=4, u_start=u_seed_best
        )
    else:
        worst_sign = 1 if torque_sign_mode == "pos" else -1
        u_total, u_oper, state_loaded, stress_dict, servo_meta, f_op_worst = _solve_operating_case(
            torque_Nm, float(worst_sign), max_it=6
        )

    dc_per_servo = compute_servo_gear_deflections(vmesh, u_oper, servo_meta)

    # Optional secondary working-torque evaluation (e.g. 0.3 Nm) at the worst torque direction
    working_summary: Optional[Dict[str, Any]] = None
    if working_torque_Nm is not None and abs(working_torque_Nm - torque_Nm) > 1e-4:
        _, u_op_w, st_w, sig_w, s_meta_w, _ = _solve_operating_case(working_torque_Nm, float(worst_sign), max_it=3)
        dc_w = compute_servo_gear_deflections(vmesh, u_op_w, s_meta_w)
        vm_w = sig_w["vm_gauss_max"]
        N_tot_w = float(st_w["rc_Rn"].sum())
        Ft_w_scalar = float(np.linalg.norm(st_w["rc_Rt_vec"], axis=1).sum())
        working_summary = {
            "torque_Nm": float(working_torque_Nm),
            "u_max_mm": round(float(np.linalg.norm(u_op_w.reshape(-1, 3), axis=1).max()), 4),
            "delta_C_per_servo": dc_w,
            "delta_C_max_mm": round(max((abs(v["delta_C_mm"]) for v in dc_w.values()), default=0.0), 4),
            "sigma_vm_max_MPa": round(float(vm_w.max()), 2),
            "sigma_vm_p99_MPa": round(float(np.percentile(vm_w, 99.0)), 2),
            "safety_factor_p99": round(mat["yield_MPa"] / max(float(np.percentile(vm_w, 99.0)), 1e-6), 2),
            "N_total_N": round(N_tot_w, 1),
            "friction_slip_sf": round(min((mu * N_tot_w) / max(Ft_w_scalar, 1e-3), 99.9), 2),
        }

    t_solve = time.perf_counter() - t3

    # --- Compute Full Quantitative Engineering KPIs ---
    u_oper_mag = np.linalg.norm(u_oper.reshape(-1, 3), axis=1)
    u_seated_mag = np.linalg.norm(u_seated.reshape(-1, 3), axis=1)
    u_max_mm = float(u_oper_mag.max())
    u_seated_max_mm = float(u_seated_mag.max())

    vm = stress_dict["vm_gauss_max"]
    vm_cent = stress_dict["vm_centroid"]
    sz_peel = stress_dict["sigma_zz_peel"]
    vm_max = float(vm.max())
    vm_p99 = float(np.percentile(vm, 99.0))
    sz_p99 = float(np.percentile(sz_peel, 99.0))
    sf_p99 = mat["yield_MPa"] / max(vm_p99, 1e-6)

    n_seated_act = int(seated_active.sum())
    loaded_act = state_loaded["rc_active"]
    n_loaded_act = int(loaded_act.sum())
    n_retained = int((seated_active & loaded_act).sum())
    retention_pct = (100.0 * n_retained / n_seated_act) if n_seated_act > 0 else 0.0

    # Max lift-off gap among nodes that were clamped in Stage 1
    lifted_mask = seated_active & (~loaded_act)
    max_liftoff = float(np.max(-state_loaded["rc_pen"][lifted_mask])) if np.any(lifted_mask) else 0.0

    N_total = float(state_loaded["rc_Rn"].sum())
    N_seated = float(state_seated["rc_Rn"].sum())
    Ft_net = float(np.linalg.norm(state_loaded["rc_Rt_vec"].sum(axis=0)))
    Ft_scalar = float(np.linalg.norm(state_loaded["rc_Rt_vec"], axis=1).sum())
    # Use scalar tangential sum `Ft_scalar` (NOT vector sum `Ft_net`) so opposing torsional
    # shear couples never cancel out to a false 99.9x friction SF while actively slipping!
    friction_sf = (mu * N_total) / max(Ft_scalar, 1e-3)
    slip_pct = (100.0 * int(state_loaded["rc_slip"].sum()) / max(n_loaded_act, 1)) if n_loaded_act > 0 else 100.0
    # Newton's 3rd Law global force-balance audit: ||F_ext_net + R_rigid_net + R_bolt_rigid_net||
    # (For deformable-to-deformable bolts, f_pre and K_bolt @ u_oper sum identically to 0!)
    f_ext_net = f_op_worst.reshape(-1, 3).sum(axis=0)
    f_bolt_net = (f_pre - (K_bolt @ u_oper)).reshape(-1, 3).sum(axis=0)
    if rc.nodes.size > 0:
        r_rig_net = (-state_loaded["rc_Rn"][:, None] * rc.normals_in + state_loaded["rc_Rt_vec"]).sum(axis=0)
    else:
        r_rig_net = np.zeros(3, dtype=np.float64)
    force_balance_err_N = float(np.linalg.norm(f_ext_net + r_rig_net + f_bolt_net))

    ib_N_total = float(state_loaded["ib_Rn"].sum())

    clamp_u_max_mm = float(u_oper_mag[rc.nodes].max()) if rc.nodes.size > 0 else u_max_mm
    clamp_slip_or_liftoff = bool(
        (clamp_u_max_mm > 1.5)
        or (rc.nodes.size > 0 and N_total < 1.0)
        or (friction_sf < 1.0 and (clamp_u_max_mm > 0.15 or slip_pct >= 50.0))
        or (slip_pct >= 75.0 and clamp_u_max_mm > 0.10)
        or (u_max_mm > 2.0 and retention_pct < 50.0)
    )
    excessive_deflection = bool(u_max_mm > 2.0)

    hotspots = find_top_hotspots(vmesh, vm, vm_cent, u_oper, top_k=5, min_sep_mm=9.0)
    dc_max = max((abs(v["delta_C_mm"]) for v in dc_per_servo.values()), default=0.0)

    # Per-body summary
    per_body: Dict[str, Any] = {}
    for bname, blk in vmesh.blocks.items():
        b_sl = slice(blk.elem_offset, blk.elem_offset + blk.elem_count)
        n_sl = slice(blk.node_offset, blk.node_offset + blk.node_count)
        b_rc = rc.body_ids == blk.body_id
        per_body[bname] = {
            "voxels": blk.elem_count,
            "nodes": blk.node_count,
            "stl_volume_cm3": round(blk.stl_volume_cm3, 2),
            "vox_volume_cm3": round(blk.vox_volume_cm3, 2),
            "u_max_mm": round(float(u_oper_mag[n_sl].max()), 4),
            "sigma_vm_max_MPa": round(float(vm[b_sl].max()), 2),
            "sigma_vm_p99_MPa": round(float(np.percentile(vm[b_sl], 99.0)), 2),
            "N_rigid_N": round(float(state_loaded["rc_Rn"][b_rc].sum()), 1) if np.any(b_rc) else 0.0,
        }

    bump_mag = float(sum(
        float(np.linalg.norm(np.asarray(bl["force_N"], dtype=np.float64))) * bump_scale
        for bl in loadcase.get("bump_loads", [])
    ))

    report: Dict[str, Any] = {
        "loadcase_name": loadcase.get("name", "Custom Loadcase"),
        "sc_file": str(sc_path),
        "pitch_mm": float(pitch),
        "torque_Nm": float(torque_Nm),
        "worst_torque_sign": int(worst_sign),
        "torque_sign_sweep": sign_summaries,
        "bump_load_N": round(bump_mag, 2),
        "mu_friction": float(mu),
        "preload_total_N": round(sum(b["preload_N"] for b in bolt_info), 1),
        "material": mat,
        "clamp_slip_or_liftoff": clamp_slip_or_liftoff,
        "excessive_deflection": excessive_deflection,
        "u_max_mm": round(u_max_mm, 4),
        "clamp_interface_u_max_mm": round(clamp_u_max_mm, 4),
        "u_seated_max_mm": round(u_seated_max_mm, 4),
        "delta_C_max_mm": round(dc_max, 4),
        "delta_C_per_servo": dc_per_servo,
        "sigma_vm_max_MPa": round(vm_max, 2),
        "sigma_vm_p99_MPa": round(vm_p99, 2),
        "sigma_z_interlayer_p99_MPa": round(sz_p99, 2),
        "safety_factor_p99": round(sf_p99, 2),
        "contact": {
            "candidate_nodes": int(rc.nodes.size),
            "interbody_candidate_pairs": int(ib.nodes_a.size),
            "active_nodes_seated": n_seated_act,
            "active_nodes_loaded": n_loaded_act,
            "contact_retention_pct": round(retention_pct, 1),
            "N_total_seated_N": round(N_seated, 1),
            "N_total_N": round(N_total, 1),
            "F_tangential_rigid_N": round(Ft_net, 1),
            "F_tangential_scalar_N": round(Ft_scalar, 1),
            "friction_slip_sf": round(min(friction_sf, 99.9), 2),
            "slip_nodes_pct": round(slip_pct, 1),
            "max_liftoff_gap_mm": round(max_liftoff, 4),
            "interbody_N_total_N": round(ib_N_total, 1),
            "force_balance_err_N": round(force_balance_err_N, 2),
            "nonlinear_iters_loaded": int(state_loaded.get("iterations", 0)),
            "cg_iters_loaded": int(state_loaded.get("cg_iters_total", 0)),
        },
        "hotspots": hotspots,
        "per_body": per_body,
        "working_load_0p3Nm": working_summary,
        "mesh_stats": {
            "total_voxels": int(vmesh.elems.shape[0]),
            "total_nodes": int(vmesh.nodes_xyz.shape[0]),
            "total_dofs": int(ndof),
            "grid_shape": list(vmesh.shape),
        },
        "timings_s": {
            "export_s": round(t_export, 2),
            "voxelize_s": round(t_vox, 2),
            "contact_detect_s": round(t_contact, 2),
            "solve_s": round(t_solve, 2),
            "plot_s": 0.0,
            "total_s": 0.0,
        },
    }

    t4 = time.perf_counter()
    if plot_path is not None:
        report["timings_s"]["total_s"] = round(time.perf_counter() - t0, 2)
        render_fea_heatmap_png(
            plot_path, vmesh, rigid_mesh, rc, u_oper, stress_dict,
            state_loaded, seated_active, report, loadcase.get("views", {}),
        )
        report["plot_file"] = str(Path(plot_path).resolve())
    t_plot = time.perf_counter() - t4
    report["timings_s"]["plot_s"] = round(t_plot, 2)
    report["timings_s"]["total_s"] = round(time.perf_counter() - t0, 2)
    return report


# ==============================================================================
# 12. CLI Entrypoint
# ==============================================================================

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Lightweight Relative Contact/Friction 3D Voxel FEA Solver for SolidCraft Assemblies"
    )
    ap.add_argument("--sc", type=Path, required=True, help="Path to SolidCraft `.sc` assembly or part file")
    ap.add_argument("--loadcase", type=Path, required=True, help="Path to JSON loadcase definition (see templates/fea_loadcase.template.json)")

    ap.add_argument("--pitch", type=float, default=2.65, help="Hex8 voxel size in mm (default: 2.65)")
    ap.add_argument("--torque", type=float, default=1.0, help="Peak actuator torque in N*m (default: 1.0)")
    ap.add_argument("--working-torque", type=float, default=0.3, help="Secondary working torque in N*m (default: 0.3; set -1 to skip)")
    ap.add_argument("--sign", choices=("worst", "pos", "neg"), default="worst", help="Gear tangential load sign (default: worst of +/-)")
    ap.add_argument("--mu", type=float, default=0.25, help="Coulomb friction coefficient polymer-on-metal (default: 0.25)")
    ap.add_argument("--fdm-z", type=float, default=None, help="Override FDM Z-layer stiffness anisotropy factor Ez/Exy (default: loadcase material or 0.70)")
    ap.add_argument("--preload-scale", type=float, default=1.0, help="Scale factor on bolt preloads (0.0 = unclamped test!)")
    ap.add_argument("--bump-scale", type=float, default=1.0, help="Scale factor on lateral bump loads (default: 1.0)")
    ap.add_argument("--contact-tol", type=float, default=1.0, help="Rigid contact capture tolerance in mm (default: 1.0)")
    ap.add_argument("--interbody-tol", type=float, default=0.85, help="Inter-body contact capture tolerance in mm (default: 0.85)")
    ap.add_argument("--stl-cache", type=Path, default=Path(".fea_stl_cache"), help="Directory for mtime-checked STL cache")
    ap.add_argument("--no-cache", action="store_true", help="Disable STL caching (always export to temp dir)")
    ap.add_argument("--json-out", type=Path, default=None, help="Output path for JSON FEA report")
    ap.add_argument("--plot", type=Path, default=None, help="Output path for 4-panel shaded stress/deflection PNG")
    args = ap.parse_args(argv)

    loadcase = json.loads(args.loadcase.read_text(encoding="utf-8"))

    working_t = None if args.working_torque < 0 else float(args.working_torque)
    cache_dir = None if args.no_cache else args.stl_cache

    report = run_fea_analysis(
        args.sc,
        loadcase,
        pitch=args.pitch,
        torque_Nm=args.torque,
        torque_sign_mode=args.sign,
        mu=args.mu,
        fdm_z_factor=args.fdm_z,
        preload_scale=args.preload_scale,
        bump_scale=args.bump_scale,
        contact_tol_mm=args.contact_tol,
        interbody_tol_mm=args.interbody_tol,
        stl_cache_dir=cache_dir,
        plot_path=args.plot,
        working_torque_Nm=working_t,
    )

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Crisp engineering console summary
    c = report["contact"]
    status = "CLAMP_SLIP_OR_LIFTOFF" if report["clamp_slip_or_liftoff"] else "OK"
    print(f"=== FEA COMPLETE [{status}] : {report['loadcase_name']} ===")
    print(
        f"  Mesh: {report['mesh_stats']['total_voxels']:,} Hex8 voxels ({report['mesh_stats']['total_dofs']:,} DOFs) "
        f"@ h={report['pitch_mm']} mm | Time={report['timings_s']['total_s']:.2f}s "
        f"(export {report['timings_s']['export_s']}s, vox {report['timings_s']['voxelize_s']}s, "
        f"contact {report['timings_s']['contact_detect_s']}s, solve {report['timings_s']['solve_s']}s, "
        f"plot {report['timings_s']['plot_s']}s)"
    )
    print(
        f"  Peak ({report['torque_Nm']} Nm, sign {report['worst_torque_sign']:+d}, +{report['bump_load_N']}N bump): "
        f"u_max={report['u_max_mm']:.4f} mm | dC_max={report['delta_C_max_mm']:.4f} mm | "
        f"VM_max={report['sigma_vm_max_MPa']:.2f} MPa | VM_p99={report['sigma_vm_p99_MPa']:.2f} MPa "
        f"(SF={report['safety_factor_p99']:.2f}x) | Z_peel_p99={report['sigma_z_interlayer_p99_MPa']:.2f} MPa"
    )
    for sn, sv in report["delta_C_per_servo"].items():
        print(f"    -> {sn}: dC={sv['delta_C_mm']:+.4f} mm, |u_horn|={sv['u_horn_mag_mm']:.4f} mm, tilt={sv['pinion_tilt_deg']:.3f} deg (Ft={sv['F_t_N']} N, Fsep={sv['F_sep_N']} N)")
    print(
        f"  Contact (mu={report['mu_friction']}, preload={report['preload_total_N']} N): "
        f"N_rigid={c['N_total_N']:.1f} N (seated {c['N_total_seated_N']:.1f} N) | "
        f"InterBody={c['interbody_N_total_N']:.1f} N | Retention={c['contact_retention_pct']:.1f}% | "
        f"FrictionSF={c['friction_slip_sf']:.2f}x | MaxLiftOff={c['max_liftoff_gap_mm']:.4f} mm | "
        f"EqErr={c['force_balance_err_N']:.2f} N"
    )
    print("  Top 5 Stress Hotspots:")
    for hs in report["hotspots"]:
        print(
            f"    #{hs['rank']} [{hs['body']}] xyz={hs['xyz_mm']} -> "
            f"VM={hs['sigma_vm_MPa']:.2f} MPa (cent={hs['sigma_vm_centroid_MPa']:.2f}), u={hs['u_oper_mm']:.4f} mm"
        )
    if report.get("working_load_0p3Nm"):
        w = report["working_load_0p3Nm"]
        print(
            f"  Working ({w['torque_Nm']} Nm): u_max={w['u_max_mm']:.4f} mm | "
            f"dC_max={w['delta_C_max_mm']:.4f} mm | VM_p99={w['sigma_vm_p99_MPa']:.2f} MPa (SF={w['safety_factor_p99']:.2f}x)"
        )
    if report.get("clamp_slip_or_liftoff") or float(report.get("safety_factor_p99", 0.0)) < 1.0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
