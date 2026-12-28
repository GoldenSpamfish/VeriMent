"""Automated Assembleability Planner & Visual Assembly Instruction Animator (`antigravity_cad.assembly_planner`).

Autonomous backward-disassembly motion planner & visual instruction generator for SolidCraft assemblies:
  1. Extracts exact world-frame watertight triangle meshes for every body in any
     SolidCraft `.sc` assembly via `solidcraft-cli` (`inspect.measure` +
     `component.list` world-transform tree + single-call batched `model.mesh`).
  2. Builds real 3D screw & 40 mm hex-driver clearance meshes (`trimesh`) for every
     fastener, and automatically infers `pins_parts` + `bench_subassemblies` from
     either a dedicated planner config OR verification manifest JSON files.
  3. Runs a real **Assembly-by-Disassembly Motion Planner** (NOT hardcoded vectors!):
     - Enforces fastener precedence (40 mm hex-driver clearance required before part moves).
     - Searches **26 spherical unit directions** + **2-stage L-path** escapes (`v1 -> v2`,
       including exact pre-contact backoff `d1_hit - margin` for tight clearance slots!).
     - Supports legal operator prep states (`adjustable_axes` in config/manifest).
     - Recursively disassembles each extracted `bench_subassembly` on the bench to verify
       bench screw access AND exact internal hardware insertion order!
     - Reverses the verified disassembly graph into a proven forward Step-by-Step Assembly
       Sequence (Phase A: Bench Sub-Assemblies -> Phase B: On-Host Installation),
       or pinpoints exact TRAPPED / BLOCKED parts & fasteners with blocking bodies & XYZ!
  4. Renders crisp shaded 3D **Visual Assembly Instructions**:
     - Animated GIF (`--out-gif`): smooth interpolated straight & L-path insertion moves,
       color-highlighted active parts, metallic 3D screws + green hex-driver rods, dashed
       trajectory arrows, automatic camera framing, and step progress bar!
     - Multi-panel Illustrated Storyboard PNG (`--out-storyboard`): print-ready grid of
       every assembly step with step badges, exact move vectors, and verification summary!

CLI Usage:
  python -m antigravity_cad.assembly_planner my_asm.sc \\
      --manifest my_manifest.json \\
      --out-json assembly_plan.json \\
      --out-gif assembly.gif \\
      --out-storyboard assembly_storyboard.png
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import zipfile

import numpy as np
from PIL import Image
import trimesh

from . import sc_client as SC

# Default stationary host body prefixes (project-agnostic; configure per-project via
# `stationary_bodies` / `ref_bodies` in your manifest or `--config` JSON).
DEFAULT_STATIONARY_PREFIXES: Tuple[str, ...] = ()

# Optional host prep-motion bodies (configure via `adjustable_axes` in config/manifest).
DEFAULT_PREP_BODIES: Set[str] = set()


# ==============================================================================
# 1. Exact World-Frame SolidCraft Mesh & Appearance Extraction
# ==============================================================================

def _build_26_directions() -> List[np.ndarray]:
    """Return 26 spherical unit directions: 6 cardinal, 12 edge-diagonals, 8 corner-diagonals."""
    cardinals = [
        [1, 0, 0], [-1, 0, 0],
        [0, 1, 0], [0, -1, 0],
        [0, 0, 1], [0, 0, -1],
    ]
    edge_diags = [
        [sx, sy, 0] for sx in (-1, 1) for sy in (-1, 1)
    ] + [
        [sx, 0, sz] for sx in (-1, 1) for sz in (-1, 1)
    ] + [
        [0, sy, sz] for sy in (-1, 1) for sz in (-1, 1)
    ]
    corner_diags = [
        [sx, sy, sz] for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)
    ]
    dirs: List[np.ndarray] = []
    for raw in cardinals + edge_diags + corner_diags:
        v = np.asarray(raw, dtype=np.float64)
        dirs.append(v / np.linalg.norm(v))
    return dirs


DIRS_26 = _build_26_directions()
DIRS_CARDINAL = DIRS_26[:6]
DIRS_18 = DIRS_26[:18]


def _fmt_vec_label(v: np.ndarray) -> str:
    """Human-readable axis tag such as '+X', '-Z', '+X/-Y'."""
    axes = ("X", "Y", "Z")
    parts = []
    for i, ax in enumerate(axes):
        if abs(v[i]) > 0.25:
            parts.append(("+" if v[i] > 0 else "-") + ax)
    return "/".join(parts) if parts else "+Z"


def _compute_occ_world_transforms(comp_list_res: Dict[str, Any]) -> Tuple[Dict[int, np.ndarray], Dict[int, Dict[str, Any]]]:
    """Compute world 4x4 row-vector transform matrices for every occurrence id.

    SolidCraft stores occurrence transforms in row-vector convention:
      v_parent = v_local @ M[:3, :3] + M[3, :3]
    so chaining child -> parent gives M_world = M_child @ M_parent.
    """
    comps = {int(c["id"]): c for c in comp_list_res.get("components", [])}
    occs_by_id: Dict[int, Dict[str, Any]] = {}
    for c in comps.values():
        for ch in c.get("children", []):
            occs_by_id[int(ch["id"])] = ch
        for oc in c.get("occurrences", []):
            occs_by_id.setdefault(int(oc["id"]), oc)

    # Map component_id -> list of occurrence dicts placing that component
    world_cache: Dict[int, np.ndarray] = {0: np.eye(4, dtype=np.float64)}

    def _get_world(occ_id: int) -> np.ndarray:
        if occ_id in world_cache:
            return world_cache[occ_id]
        oc = occs_by_id.get(occ_id)
        if oc is None:
            return np.eye(4, dtype=np.float64)
        m_local = np.asarray(oc.get("transform", np.eye(4).tolist()), dtype=np.float64)
        parent_id = int(oc.get("parent", 0))
        if parent_id == 0 or parent_id == occ_id:
            m_world = m_local
        else:
            # Find parent occurrence whose component == parent_id (if nested)
            parent_occ_id = parent_id if parent_id in occs_by_id else 0
            m_world = m_local @ _get_world(parent_occ_id)
        world_cache[occ_id] = m_world
        return m_world

    for oid in list(occs_by_id.keys()):
        _get_world(oid)
    return world_cache, occs_by_id


def _apply_row_transform(verts: np.ndarray, m4: np.ndarray) -> np.ndarray:
    """Apply SolidCraft 4x4 row-vector transform `v_out = v @ M[:3,:3] + M[3,:3]`."""
    return verts @ m4[:3, :3] + m4[3, :3]


def _default_body_color(name: str) -> Tuple[float, float, float]:
    """Fallback realistic RGB [0..1] colors when `.sc` appearance colors are unavailable."""
    low = name.lower()
    if "frame" in low or "chassis" in low or "host" in low or "base" in low:
        return (0.86, 0.88, 0.91)  # Neutral light metallic/enamel
    if "rail" in low or "carriage" in low or "shaft" in low:
        return (0.62, 0.65, 0.70)  # Brushed silver
    if "knob" in low or "wheel" in low:
        return (0.24, 0.25, 0.28)  # Dark graphite
    if "servo" in low or "motor" in low or "actuator" in low:
        return (0.16, 0.17, 0.20)  # Charcoal actuator
    if "pinion" in low:
        return (0.14, 0.66, 0.66)  # Teal-Cyan pinion
    if "gear" in low:
        return (0.88, 0.56, 0.14)  # Amber-Orange gear
    if "clamp" in low or "collar" in low or "saddle" in low or "strap" in low:
        return (0.28, 0.44, 0.62)  # Slate-Blue clamp
    return (0.23, 0.37, 0.54)      # Slate-Blue bracket/part


def _extract_sc_colors(sc_path: Path) -> Dict[str, Tuple[float, float, float]]:
    """Best-effort read of appearance colors embedded in a SolidCraft `.sc` container."""
    colors: Dict[str, Tuple[float, float, float]] = {}
    try:
        with zipfile.ZipFile(sc_path, "r") as zf:
            if "document.json" not in zf.namelist():
                return colors
            doc = json.loads(zf.read("document.json"))
            apps = doc.get("appearances", [])
            if isinstance(apps, list):
                for a in apps:
                    rgb = a.get("color") or a.get("rgb")
                    if isinstance(rgb, list) and len(rgb) >= 3:
                        c = tuple(float(x) / 255.0 if float(x) > 1.0 else float(x) for x in rgb[:3])
                        for b in a.get("bodies", []):
                            colors[str(b)] = c
    except Exception:
        pass
    return colors


@dataclass
class MeshBody:
    """World-frame solid mesh + precomputed fast spatial query structures."""
    name: str
    mesh: trimesh.Trimesh
    vertices: np.ndarray        # (V, 3) float64 world mm
    faces: np.ndarray           # (F, 3) int32
    face_normals: np.ndarray    # (F, 3) float64 unit outward normals
    bbox_min: np.ndarray        # (3,) float64
    bbox_max: np.ndarray        # (3,) float64
    color_rgb: Tuple[float, float, float]
    volume_mm3: float = 0.0
    # Precomputed 2D XY triangle-hash for sub-millisecond exact ray-parity containment
    grid_n: int = 24
    grid_origin: np.ndarray = field(default_factory=lambda: np.zeros(2))
    grid_step: np.ndarray = field(default_factory=lambda: np.ones(2))
    grid_cells: List[np.ndarray] = field(default_factory=list)
    cell_zmin: np.ndarray = field(default_factory=lambda: np.zeros(0))
    cell_zmax: np.ndarray = field(default_factory=lambda: np.zeros(0))
    # Precomputed triangle plane/edge arrays for vectorized ray-triangle test
    tri_v0: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    tri_e1: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    tri_e2: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    tri_xy_det: np.ndarray = field(default_factory=lambda: np.zeros(0))
    # Precomputed dense inward-inset solid test points (strictly inside by `penetration_tol`)
    sample_pts: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    coarse_pts: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))

    def build_spatial_index(self, penetration_tol: float = 0.22, max_samples: int = 650) -> None:
        """Build 2D XY triangle spatial hash + strictly-interior inset surface samples."""
        v = self.vertices
        f = self.faces
        self.tri_v0 = v[f[:, 0]]
        v1 = v[f[:, 1]]
        v2 = v[f[:, 2]]
        self.tri_e1 = v1 - self.tri_v0
        self.tri_e2 = v2 - self.tri_v0
        # 2D XY determinant for vertical +Z ray (with tiny irrational tilt applied to query points)
        self.tri_xy_det = self.tri_e1[:, 0] * self.tri_e2[:, 1] - self.tri_e1[:, 1] * self.tri_e2[:, 0]

        # Build 2D XY grid hash of non-degenerate XY triangles
        valid_mask = np.abs(self.tri_xy_det) > 1e-10
        valid_idx = np.nonzero(valid_mask)[0].astype(np.int32)
        n = self.grid_n
        xy_min = self.bbox_min[:2] - 0.05
        xy_max = self.bbox_max[:2] + 0.05
        span = np.maximum(xy_max - xy_min, 1e-3)
        self.grid_origin = xy_min
        self.grid_step = span / n

        cells: List[List[int]] = [[] for _ in range(n * n)]
        if len(valid_idx) > 0:
            tv0 = self.tri_v0[valid_idx, :2]
            tv1 = v1[valid_idx, :2]
            tv2 = v2[valid_idx, :2]
            tmin_x = np.minimum(np.minimum(tv0[:, 0], tv1[:, 0]), tv2[:, 0])
            tmax_x = np.maximum(np.maximum(tv0[:, 0], tv1[:, 0]), tv2[:, 0])
            tmin_y = np.minimum(np.minimum(tv0[:, 1], tv1[:, 1]), tv2[:, 1])
            tmax_y = np.maximum(np.maximum(tv0[:, 1], tv1[:, 1]), tv2[:, 1])

            ix0 = np.clip(np.floor((tmin_x - xy_min[0]) / self.grid_step[0]).astype(np.int32), 0, n - 1)
            ix1 = np.clip(np.floor((tmax_x - xy_min[0]) / self.grid_step[0]).astype(np.int32), 0, n - 1)
            iy0 = np.clip(np.floor((tmin_y - xy_min[1]) / self.grid_step[1]).astype(np.int32), 0, n - 1)
            iy1 = np.clip(np.floor((tmax_y - xy_min[1]) / self.grid_step[1]).astype(np.int32), 0, n - 1)

            for k, tid in enumerate(valid_idx):
                tid_int = int(tid)
                for iy in range(int(iy0[k]), int(iy1[k]) + 1):
                    row_off = iy * n
                    for ix in range(int(ix0[k]), int(ix1[k]) + 1):
                        cells[row_off + ix].append(tid_int)

        self.grid_cells = [np.asarray(c, dtype=np.int32) for c in cells]
        czmin = np.full(n * n, np.inf, dtype=np.float64)
        czmax = np.full(n * n, -np.inf, dtype=np.float64)
        tzmin = np.minimum(np.minimum(self.tri_v0[:, 2], v1[:, 2]), v2[:, 2])
        tzmax = np.maximum(np.maximum(self.tri_v0[:, 2], v1[:, 2]), v2[:, 2])
        for ci, arr in enumerate(self.grid_cells):
            if len(arr) > 0:
                czmin[ci] = float(np.min(tzmin[arr]))
                czmax[ci] = float(np.max(tzmax[arr]))
        self.cell_zmin = czmin
        self.cell_zmax = czmax

        # Build dense interior sample points (inset inward by `penetration_tol` along normals!)
        # 1. Face centroids & dense face points (for large triangles so thin plates/walls are covered!)
        cross = np.cross(self.tri_e1, self.tri_e2)
        areas = 0.5 * np.linalg.norm(cross, axis=1)
        fn = self.face_normals
        centroids = (self.tri_v0 + v1 + v2) / 3.0

        pts_list: List[np.ndarray] = []
        # Vertex normals (area-weighted) -> catches every sharp corner & gear tooth tip!
        v_norm = np.zeros_like(v)
        np.add.at(v_norm, f[:, 0], cross)
        np.add.at(v_norm, f[:, 1], cross)
        np.add.at(v_norm, f[:, 2], cross)
        vn_len = np.linalg.norm(v_norm, axis=1, keepdims=True)
        vn_unit = np.divide(v_norm, np.maximum(vn_len, 1e-12))

        # Inset vertices & face centroids inward by `penetration_tol`
        cand_v = v - vn_unit * penetration_tol
        cand_f = centroids - fn * penetration_tol
        pts_list.append(cand_v)
        pts_list.append(cand_f)

        # Subsample large planar faces (area > 4 mm^2) so big flat plates never miss thin pins/walls!
        large_idx = np.nonzero(areas > 4.0)[0]
        if len(large_idx) > 0:
            # Deterministic area-proportional sampling via barycentric grid
            rng = np.random.default_rng(42)
            extra_budget = min(1400, int(np.sum(areas[large_idx]) / 3.5) + len(large_idx))
            probs = areas[large_idx] / np.sum(areas[large_idx])
            chosen = rng.choice(large_idx, size=max(1, extra_budget), p=probs)
            r1 = np.sqrt(rng.random(len(chosen)))
            r2 = rng.random(len(chosen))
            b0 = 1.0 - r1
            b1 = r1 * (1.0 - r2)
            b2 = r1 * r2
            extra_surf = (
                b0[:, None] * self.tri_v0[chosen]
                + b1[:, None] * v1[chosen]
                + b2[:, None] * v2[chosen]
            )
            pts_list.append(extra_surf - fn[chosen] * penetration_tol)

        all_cand = np.vstack(pts_list)
        # Deduplicate tightly clustered vertices (~0.8 mm spatial voxel quantization) while preserving extremes
        if len(all_cand) > max_samples:
            # Keep extreme bounding points + evenly thinned grid
            q_scale = max(0.6, float(np.max(self.bbox_max - self.bbox_min)) / 75.0)
            keys = np.floor((all_cand - self.bbox_min) / q_scale).astype(np.int64)
            _, uniq_idx = np.unique(keys, axis=0, return_index=True)
            all_cand = all_cand[np.sort(uniq_idx)]
            if len(all_cand) > max_samples:
                stride = np.linspace(0, len(all_cand) - 1, max_samples, dtype=np.int64)
                all_cand = all_cand[stride]

        # Validate that every sample point truly lies strictly INSIDE `self` (rejects flipped sharp corners!)
        inside_self = self.contains_points(all_cand)
        valid_pts = all_cand[inside_self]
        if len(valid_pts) < 16:
            # Fallback for very thin bodies: retry with half inset
            cand_half = centroids - fn * (penetration_tol * 0.4)
            inside_half = self.contains_points(cand_half)
            valid_pts = cand_half[inside_half]
            if len(valid_pts) == 0:
                valid_pts = centroids
        self.sample_pts = np.ascontiguousarray(valid_pts, dtype=np.float64)
        stride_c = max(1, len(self.sample_pts) // 160)
        self.coarse_pts = np.ascontiguousarray(self.sample_pts[::stride_c], dtype=np.float64)

    def first_inside_point(self, pts: np.ndarray) -> Optional[np.ndarray]:
        """Early-exit exact +Z ray-parity check: returns the FIRST point inside `self`, or `None`."""
        n_pts = len(pts)
        if n_pts == 0 or len(self.tri_v0) == 0:
            return None

        in_box = (
            (pts[:, 0] >= self.bbox_min[0]) & (pts[:, 0] <= self.bbox_max[0])
            & (pts[:, 1] >= self.bbox_min[1]) & (pts[:, 1] <= self.bbox_max[1])
            & (pts[:, 2] >= self.bbox_min[2]) & (pts[:, 2] <= self.bbox_max[2])
        )
        cand_idx = np.nonzero(in_box)[0]
        if len(cand_idx) == 0:
            return None

        p = pts[cand_idx]
        px = p[:, 0] + 1.3719e-5
        py = p[:, 1] + 2.9173e-5
        pz = p[:, 2]

        gn = self.grid_n
        ix = np.clip(np.floor((px - self.grid_origin[0]) / self.grid_step[0]).astype(np.int32), 0, gn - 1)
        iy = np.clip(np.floor((py - self.grid_origin[1]) / self.grid_step[1]).astype(np.int32), 0, gn - 1)
        cell_ids = iy * gn + ix

        order = np.argsort(cell_ids)
        sorted_cells = cell_ids[order]
        unique_cells, split_pos = np.unique(sorted_cells, return_index=True)
        split_ends = np.append(split_pos[1:], len(order))

        v0 = self.tri_v0
        e1 = self.tri_e1
        e2 = self.tri_e2
        det = self.tri_xy_det

        for ci, s0, s1 in zip(unique_cells, split_pos, split_ends):
            c_idx = int(ci)
            tids = self.grid_cells[c_idx]
            if len(tids) == 0:
                continue
            p_local = order[s0:s1]
            # Per-cell Z-interval reject (skips empty air above/below local mesh geometry in ~1 us!)
            z_loc = pz[p_local]
            z_ok = (z_loc >= self.cell_zmin[c_idx]) & (z_loc <= self.cell_zmax[c_idx])
            if not np.any(z_ok):
                continue
            p_local = p_local[z_ok]
            dx = px[p_local, None] - v0[None, tids, 0]
            dy = py[p_local, None] - v0[None, tids, 1]
            e1x = e1[None, tids, 0]
            e1y = e1[None, tids, 1]
            e2x = e2[None, tids, 0]
            e2y = e2[None, tids, 1]
            inv_d = 1.0 / det[None, tids]

            u = (dx * e2y - dy * e2x) * inv_d
            v = (e1x * dy - e1y * dx) * inv_d
            in_tri = (u >= 0.0) & (v >= 0.0) & ((u + v) <= 1.0)
            if not np.any(in_tri):
                continue
            z_hit = v0[None, tids, 2] + u * e1[None, tids, 2] + v * e2[None, tids, 2]
            hits = np.sum(in_tri & (z_hit > pz[p_local, None]), axis=1)
            odd = np.nonzero((hits & 1) == 1)[0]
            if len(odd) > 0:
                return p[p_local[odd]].mean(axis=0)
        return None

    def contains_points(self, pts: np.ndarray) -> np.ndarray:
        """Exact vectorized +Z ray-parity point-in-mesh test using 2D XY triangle grid hash."""
        n_pts = len(pts)
        inside = np.zeros(n_pts, dtype=bool)
        if n_pts == 0 or len(self.tri_v0) == 0:
            return inside

        # Fast AABB pre-filter
        in_box = (
            (pts[:, 0] >= self.bbox_min[0]) & (pts[:, 0] <= self.bbox_max[0])
            & (pts[:, 1] >= self.bbox_min[1]) & (pts[:, 1] <= self.bbox_max[1])
            & (pts[:, 2] >= self.bbox_min[2]) & (pts[:, 2] <= self.bbox_max[2])
        )
        cand_idx = np.nonzero(in_box)[0]
        if len(cand_idx) == 0:
            return inside

        # Micro-perturbation avoids exact alignment with axis-aligned CAD triangle edges/vertices!
        p = pts[cand_idx]
        px = p[:, 0] + 1.3719e-5
        py = p[:, 1] + 2.9173e-5
        pz = p[:, 2]

        gn = self.grid_n
        ix = np.clip(np.floor((px - self.grid_origin[0]) / self.grid_step[0]).astype(np.int32), 0, gn - 1)
        iy = np.clip(np.floor((py - self.grid_origin[1]) / self.grid_step[1]).astype(np.int32), 0, gn - 1)
        cell_ids = iy * gn + ix

        # Group points by cell for fully vectorized triangle evaluation per occupied cell!
        order = np.argsort(cell_ids)
        sorted_cells = cell_ids[order]
        unique_cells, split_pos = np.unique(sorted_cells, return_index=True)
        split_ends = np.append(split_pos[1:], len(order))

        hits_count = np.zeros(len(cand_idx), dtype=np.int32)
        v0 = self.tri_v0
        e1 = self.tri_e1
        e2 = self.tri_e2
        det = self.tri_xy_det

        for ci, s0, s1 in zip(unique_cells, split_pos, split_ends):
            tids = self.grid_cells[int(ci)]
            if len(tids) == 0:
                continue
            p_local = order[s0:s1]
            # Broadcast (P_cell, T_cell)
            dx = px[p_local, None] - v0[None, tids, 0]
            dy = py[p_local, None] - v0[None, tids, 1]
            e1x = e1[None, tids, 0]
            e1y = e1[None, tids, 1]
            e2x = e2[None, tids, 0]
            e2y = e2[None, tids, 1]
            inv_d = 1.0 / det[None, tids]

            u = (dx * e2y - dy * e2x) * inv_d
            v = (e1x * dy - e1y * dx) * inv_d
            in_tri = (u >= 0.0) & (v >= 0.0) & ((u + v) <= 1.0)
            if not np.any(in_tri):
                continue
            z_hit = v0[None, tids, 2] + u * e1[None, tids, 2] + v * e2[None, tids, 2]
            above = in_tri & (z_hit > pz[p_local, None])
            hits_count[p_local] = np.sum(above, axis=1)

        inside[cand_idx] = (hits_count & 1) == 1
        return inside


def extract_assembly_meshes(
    sc_path: Path,
    *,
    penetration_tol: float = 0.22,
) -> Dict[str, MeshBody]:
    """Extract world-frame watertight meshes for every body in a SolidCraft `.sc` file."""
    t0 = time.time()
    meta_res = SC.run_script(
        [SC.cmd("inspect.measure"), SC.cmd("component.list", bodies=True)],
        in_file=sc_path,
        results=True,
        param_check="strict",
        timeout=180,
    )
    meas_bodies = meta_res[0].get("bodies", [])
    comp_res = meta_res[1]
    body_names = [str(b["name"]) for b in meas_bodies]
    meas_by_name = {str(b["name"]): b for b in meas_bodies}

    world_by_occ, occs_by_id = _compute_occ_world_transforms(comp_res)
    # Build mapping: component_id -> list of world 4x4 transforms of all occurrences of that component
    comp_world_mats: Dict[int, List[np.ndarray]] = {}
    for oc in occs_by_id.values():
        cid = int(oc["component"])
        oid = int(oc["id"])
        comp_world_mats.setdefault(cid, []).append(world_by_occ[oid])

    # Batch-extract all body meshes in ONE single solidcraft-cli call (~1.5s)!
    # Use coarser chord tolerance (0.25 mm) on very high-face-count bodies (>400 faces)
    # to stay within SolidCraft's 16,384-triangle transfer budget while keeping exact 0.05 mm on normal parts.
    def _mesh_cmd(bn: str) -> SC.Cmd:
        info = meas_by_name.get(bn, {})
        ft = info.get("face_types") or {}
        n_faces = sum(int(v) for v in ft.values()) if isinstance(ft, dict) else int(info.get("faces", 0))
        if n_faces > 400:
            return SC.cmd("model.mesh", body=bn, tolerance=0.25)
        return SC.cmd("model.mesh", body=bn)

    try:
        mesh_res = SC.run_script(
            [_mesh_cmd(bn) for bn in body_names],
            in_file=sc_path,
            results=True,
            param_check="strict",
            timeout=240,
        )
    except RuntimeError as exc:
        if "16384" not in str(exc) and "transfer budget" not in str(exc):
            raise
        mesh_res = SC.run_script(
            [SC.cmd("model.mesh", body=bn, tolerance=0.25) for bn in body_names],
            in_file=sc_path,
            results=True,
            param_check="strict",
            timeout=240,
        )
    sc_colors = _extract_sc_colors(sc_path)

    out: Dict[str, MeshBody] = {}
    used_occ_transforms: Dict[int, Set[int]] = {}
    for bn, mdata in zip(body_names, mesh_res):
        verts_local = np.asarray(mdata["positions"], dtype=np.float64)
        tris = np.asarray(mdata["triangles"], dtype=np.int32)
        cid = int(mdata.get("component", 0))
        mb = meas_by_name[bn]
        target_min = np.asarray(mb["bbox"]["min"], dtype=np.float64)
        target_max = np.asarray(mb["bbox"]["max"], dtype=np.float64)

        # Match exact occurrence transform (validates world bbox against inspect.measure!)
        cand_mats = [np.eye(4, dtype=np.float64)] if cid == 0 else comp_world_mats.get(cid, [np.eye(4, dtype=np.float64)])
        # Also include all occurrence transforms as fallback if reused across sub-components
        if not cand_mats:
            cand_mats = [np.eye(4, dtype=np.float64)]

        best_m = cand_mats[0]
        best_err = float("inf")
        best_idx = 0
        for idx, m4 in enumerate(cand_mats):
            vw = _apply_row_transform(verts_local, m4)
            err = float(np.max(np.abs(vw.min(axis=0) - target_min)) + np.max(np.abs(vw.max(axis=0) - target_max)))
            # Prefer unused occurrence if multiple identical-component instances exist
            pen = 1e-3 if idx in used_occ_transforms.get(cid, set()) else 0.0
            if err + pen < best_err:
                best_err = err + pen
                best_m = m4
                best_idx = idx

        # If error > 0.5 mm (e.g. SolidCraft reused same component across different named occs), search ALL occs!
        if best_err > 0.5:
            for oid, m4 in world_by_occ.items():
                vw = _apply_row_transform(verts_local, m4)
                err = float(np.max(np.abs(vw.min(axis=0) - target_min)) + np.max(np.abs(vw.max(axis=0) - target_max)))
                if err < best_err:
                    best_err = err
                    best_m = m4
        else:
            used_occ_transforms.setdefault(cid, set()).add(best_idx)

        v_world = _apply_row_transform(verts_local, best_m)
        # Ensure outward-pointing triangle winding (handle negative-det mirror transforms if any)
        if np.linalg.det(best_m[:3, :3]) < 0:
            tris = tris[:, [0, 2, 1]]

        tm = trimesh.Trimesh(vertices=v_world, faces=tris, process=False)
        fn = np.asarray(tm.face_normals, dtype=np.float64)
        # Flip winding if signed volume is negative
        if tm.volume < 0:
            tris = tris[:, [0, 2, 1]]
            tm = trimesh.Trimesh(vertices=v_world, faces=tris, process=False)
            fn = np.asarray(tm.face_normals, dtype=np.float64)

        col = sc_colors.get(bn) or _default_body_color(bn)
        body = MeshBody(
            name=bn,
            mesh=tm,
            vertices=v_world,
            faces=tris,
            face_normals=fn,
            bbox_min=v_world.min(axis=0),
            bbox_max=v_world.max(axis=0),
            color_rgb=col,
            volume_mm3=float(mb.get("volume_mm3", abs(tm.volume))),
        )
        body.build_spatial_index(penetration_tol=penetration_tol)
        out[bn] = body

    print(f"[Extractor] Loaded {len(out)} world-frame solid meshes from `{sc_path.name}` in {time.time() - t0:.2f}s")
    return out


# ==============================================================================
# 2. 3D Fastener Mesh Generator + Fast Narrow-Phase Collision Engine
# ==============================================================================

def _align_z_to_axis(axis: np.ndarray) -> np.ndarray:
    """Return 4x4 homogeneous rotation matrix aligning +Z to unit `axis`."""
    z = np.asarray(axis, dtype=np.float64)
    z = z / np.linalg.norm(z)
    ref = np.array([1.0, 0.0, 0.0]) if abs(z[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    x = np.cross(ref, z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    m = np.eye(4, dtype=np.float64)
    m[:3, 0] = x
    m[:3, 1] = y
    m[:3, 2] = z
    return m


def _make_cylinder_mesh(base: np.ndarray, axis: np.ndarray, radius: float, height: float, sections: int = 16) -> trimesh.Trimesh:
    """Create a closed 3D cylinder mesh starting at `base` extending `height` along unit `axis`."""
    cyl = trimesh.creation.cylinder(radius=radius, height=height, sections=sections)
    # Default cylinder is centered at z=0 in [-h/2, +h/2]; shift to [0, h]
    cyl.apply_translation([0.0, 0.0, height * 0.5])
    rot = _align_z_to_axis(axis)
    rot[:3, 3] = base
    cyl.apply_transform(rot)
    return cyl


@dataclass
class FastenerSpec:
    """Complete physical fastener + hex-driver representation."""
    name: str
    origin_xyz: np.ndarray       # Outer hole/counterbore entry face (mm)
    axis_dir: np.ndarray         # Outward unit vector toward hex driver
    head_dia: float = 5.5
    shaft_dia: float = 3.0
    shaft_len: float = 16.0
    driver_reach_mm: float = 40.0
    start_offset_mm: float = 0.6
    stage: str = "on_host" # "on_host" | "bench"
    ignore_bodies: List[str] = field(default_factory=list)
    pins_parts: List[str] = field(default_factory=list)
    bench_subassembly: Optional[str] = None
    # Generated 3D meshes for collision + visualization
    screw_mesh: Optional[trimesh.Trimesh] = None
    driver_mesh: Optional[trimesh.Trimesh] = None
    driver_sample_pts: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))

    def build_meshes(self) -> None:
        """Build 3D SHCS screw mesh (socket head + threaded shank) + hex-driver clearance rod."""
        ax = self.axis_dir / np.linalg.norm(self.axis_dir)
        self.axis_dir = ax
        # Infer shaft_dia from head_dia if not explicitly provided
        if self.shaft_dia <= 0:
            if self.head_dia >= 5.2:
                self.shaft_dia = 3.0
            elif self.head_dia >= 4.2:
                self.shaft_dia = 2.5
            else:
                self.shaft_dia = 2.0
        head_h = min(3.0, self.shaft_dia)
        # Screw head sits flush/counterbored near origin_xyz; shank extends along -axis_dir
        head = _make_cylinder_mesh(self.origin_xyz - ax * (head_h * 0.6), ax, self.head_dia * 0.5, head_h, sections=14)
        shank = _make_cylinder_mesh(self.origin_xyz - ax * self.shaft_len, ax, self.shaft_dia * 0.5, self.shaft_len, sections=12)
        self.screw_mesh = trimesh.util.concatenate([head, shank])

        # Hex-driver clearance cylinder: diameter = head_dia + 1.2 mm, length = driver_reach_mm
        probe_r = (self.head_dia + 1.2) * 0.5
        probe_base = self.origin_xyz + ax * self.start_offset_mm
        self.driver_mesh = _make_cylinder_mesh(probe_base, ax, probe_r, self.driver_reach_mm, sections=16)

        # Build dense interior test samples for the hex-driver cylinder (inset 0.18 mm from outer surface)
        r_in = max(0.4, probe_r - 0.18)
        rot = _align_z_to_axis(ax)[:3, :3]
        zs = np.linspace(0.3, self.driver_reach_mm - 0.3, max(18, int(self.driver_reach_mm / 1.8)))
        angles = np.linspace(0.0, 2.0 * math.pi, 12, endpoint=False)
        pts = []
        for z in zs:
            # Center axis point + 12 perimeter points
            pts.append([0.0, 0.0, z])
            for th in angles:
                pts.append([r_in * math.cos(th), r_in * math.sin(th), z])
                pts.append([r_in * 0.5 * math.cos(th), r_in * 0.5 * math.sin(th), z])
        pts_local = np.asarray(pts, dtype=np.float64)
        self.driver_sample_pts = pts_local @ rot.T + probe_base


class CollisionEngine:
    """Fast exact hierarchical narrow-phase collision checker for rigid bodies & fasteners."""

    def __init__(self, bodies: Dict[str, MeshBody], penetration_tol: float = 0.22):
        self.bodies = bodies
        self.tol = penetration_tol

    def pair_collides(
        self,
        a: MeshBody,
        b: MeshBody,
        delta_a: np.ndarray,
    ) -> Optional[np.ndarray]:
        """Check if body `a` translated by `delta_a` penetrates `b`.

        Returns approximate world collision coordinate `[x, y, z]` or `None`.
        """
        a_min = a.bbox_min + delta_a
        a_max = a.bbox_max + delta_a
        # Tier 0: Exact AABB separation check (with `tol` margin)
        if (
            a_max[0] <= b.bbox_min[0] + self.tol or a_min[0] >= b.bbox_max[0] - self.tol
            or a_max[1] <= b.bbox_min[1] + self.tol or a_min[1] >= b.bbox_max[1] - self.tol
            or a_max[2] <= b.bbox_min[2] + self.tol or a_min[2] >= b.bbox_max[2] - self.tol
        ):
            return None

        # Tier 1: Coarse-to-fine early-exit exact narrow-phase containment (both directions!)
        hit_a = b.first_inside_point(a.coarse_pts + delta_a)
        if hit_a is not None:
            return hit_a
        hit_b = a.first_inside_point(b.coarse_pts - delta_a)
        if hit_b is not None:
            return hit_b + delta_a

        hit_a2 = b.first_inside_point(a.sample_pts + delta_a)
        if hit_a2 is not None:
            return hit_a2
        hit_b2 = a.first_inside_point(b.sample_pts - delta_a)
        if hit_b2 is not None:
            return hit_b2 + delta_a

        return None

    def group_collides_at(
        self,
        moving_names: Sequence[str],
        obstacle_names: Sequence[str],
        delta: np.ndarray,
        obstacle_shifts: Optional[Dict[str, np.ndarray]] = None,
    ) -> Optional[Tuple[str, str, np.ndarray]]:
        """Check whether moving bodies shifted by `delta` collide with any obstacle body."""
        for mn in moving_names:
            ma = self.bodies[mn]
            for on in obstacle_names:
                mb = self.bodies[on]
                rel_delta = delta if not obstacle_shifts or on not in obstacle_shifts else (delta - obstacle_shifts[on])
                hit = self.pair_collides(ma, mb, rel_delta)
                if hit is not None:
                    if obstacle_shifts and on in obstacle_shifts:
                        hit = hit + obstacle_shifts[on]
                    return mn, on, hit
        return None

    def check_fastener_access(
        self,
        fastener: FastenerSpec,
        present_bodies: Iterable[str],
        *,
        strict_movable: Optional[Set[str]] = None,
    ) -> List[Tuple[str, np.ndarray]]:
        """Verify unobstructed `head_dia + 1.2 mm` x `driver_reach_mm` hex-driver access.

        When `strict_movable` is provided, movable parts currently present inside the SAME
        planning scope are NEVER ignored (forces true causal disassembly order: e.g., remove
        Pinion before removing Servo M2.5 screws behind it!).
        """
        ignore_set = set(fastener.ignore_bodies)
        if strict_movable:
            ignore_set = ignore_set - strict_movable
        pts = fastener.driver_sample_pts
        pmin = pts.min(axis=0)
        pmax = pts.max(axis=0)
        blockers: List[Tuple[str, np.ndarray]] = []
        for bn in present_bodies:
            if bn in ignore_set:
                continue
            mb = self.bodies[bn]
            if (
                pmax[0] <= mb.bbox_min[0] + 0.1 or pmin[0] >= mb.bbox_max[0] - 0.1
                or pmax[1] <= mb.bbox_min[1] + 0.1 or pmin[1] >= mb.bbox_max[1] - 0.1
                or pmax[2] <= mb.bbox_min[2] + 0.1 or pmin[2] >= mb.bbox_max[2] - 0.1
            ):
                continue
            hits = mb.contains_points(pts)
            if np.any(hits):
                blockers.append((bn, pts[hits].mean(axis=0)))
        return blockers


# ==============================================================================
# 3. Manifest Loader + Automatic `pins_parts` & `bench_subassemblies` Inference
# ==============================================================================

def _infer_pins_parts(
    f: FastenerSpec,
    bodies: Dict[str, MeshBody],
    movable_set: Set[str],
) -> List[str]:
    """Automatically infer which movable parts a fastener physically passes through / threads into.

    Samples an annular ring around the screw shank (from `r_hole_wall = shaft_dia/2 + 0.65 mm`
    out to `head_dia/2 + 0.5 mm`) along `-axis_dir` over `[0.3, shaft_len + 1.0]`, catching
    both clearance-hole bodies and tapped-hole bodies!
    """
    ax = f.axis_dir / np.linalg.norm(f.axis_dir)
    rot = _align_z_to_axis(-ax)[:3, :3]  # +Z_local points INWARD along screw shank
    radii = [max(1.8, f.shaft_dia * 0.5 + 0.65), max(2.6, f.head_dia * 0.5 + 0.65)]
    # Probe 3.8 mm past nominal `shaft_len` so horn/boss blind threads (e.g. M2 pinion -> XL430 horn) are detected!
    probe_len = f.shaft_len + 3.8
    ts = np.linspace(0.5, probe_len, max(16, int(probe_len / 1.0)))
    angles = np.linspace(0.0, 2.0 * math.pi, 10, endpoint=False)
    pts = []
    for t in ts:
        for r in radii:
            for th in angles:
                pts.append([r * math.cos(th), r * math.sin(th), t])
    ring_pts = np.asarray(pts, dtype=np.float64) @ rot.T + f.origin_xyz

    pmin, pmax = ring_pts.min(axis=0), ring_pts.max(axis=0)
    hits_scored: List[Tuple[int, str]] = []
    for bn in sorted(movable_set):
        if bn in f.ignore_bodies:
            continue
        mb = bodies[bn]
        if (
            pmax[0] < mb.bbox_min[0] or pmin[0] > mb.bbox_max[0]
            or pmax[1] < mb.bbox_min[1] or pmin[1] > mb.bbox_max[1]
            or pmax[2] < mb.bbox_min[2] or pmin[2] > mb.bbox_max[2]
        ):
            continue
        cnt = int(np.sum(mb.contains_points(ring_pts)))
        if cnt >= 4:
            hits_scored.append((cnt, bn))
    hits_scored.sort(reverse=True)
    return [bn for _, bn in hits_scored]


def _classify_stationary_and_movable(
    all_body_names: Sequence[str],
    plan_config: Optional[Dict[str, Any]],
    manifest_stationary: Optional[Sequence[str]] = None,
) -> Tuple[Set[str], Set[str]]:
    all_set = set(all_body_names)
    if plan_config and plan_config.get("stationary_bodies"):
        stat = {b for b in plan_config["stationary_bodies"] if b in all_set}
    elif manifest_stationary:
        prefixes = tuple(manifest_stationary)
        stat = {
            b for b in all_set
            if any(b == p or b.startswith(p + " ") for p in prefixes)
        }
    else:
        stat = {
            b for b in all_set
            if b.lower().startswith("ref_") or any(b == p or b.startswith(p + " ") for p in DEFAULT_STATIONARY_PREFIXES)
        }
    if plan_config and plan_config.get("movable_parts"):
        mov = {b for b in plan_config["movable_parts"] if b in all_set and b not in stat}
    else:
        mov = all_set - stat
    return stat, mov


def load_planner_inputs(
    bodies: Dict[str, MeshBody],
    manifest_paths: Sequence[Path],
    plan_config_path: Optional[Path] = None,
) -> Tuple[Set[str], Set[str], List[FastenerSpec], Dict[str, List[str]], List[Dict[str, Any]]]:
    """Load stationary/movable sets, fasteners, bench sub-assemblies, and adjustable axes."""
    plan_cfg = json.loads(plan_config_path.read_text(encoding="utf-8")) if plan_config_path else None

    raw_fasteners: List[Dict[str, Any]] = []
    manifest_stationary: List[str] = []
    manifest_adj_axes: List[Dict[str, Any]] = []
    for mp in manifest_paths:
        data = json.loads(mp.read_text(encoding="utf-8"))
        raw_fasteners.extend(data.get("fasteners", []))
        for sb in data.get("stationary_bodies", data.get("ref_bodies", [])):
            if sb not in manifest_stationary:
                manifest_stationary.append(sb)
        if data.get("adjustable_axes"):
            manifest_adj_axes.extend(data["adjustable_axes"])

    stationary, movable = _classify_stationary_and_movable(
        list(bodies.keys()), plan_cfg, manifest_stationary=manifest_stationary
    )
    if plan_cfg and plan_cfg.get("fasteners"):
        raw_fasteners = list(plan_cfg["fasteners"])

    fasteners: List[FastenerSpec] = []
    seen_fnames: Set[str] = set()
    for idx, rf in enumerate(raw_fasteners):
        fname = str(rf.get("name", f"Fastener_{idx + 1}"))
        if fname in seen_fnames:
            fname = f"{fname}_{idx + 1}"
        seen_fnames.add(fname)
        fs = FastenerSpec(
            name=fname,
            origin_xyz=np.asarray(rf["origin_xyz"], dtype=np.float64),
            axis_dir=np.asarray(rf["axis_dir"], dtype=np.float64),
            head_dia=float(rf.get("head_dia", 5.5)),
            shaft_dia=float(rf.get("shaft_dia", 0.0)),
            shaft_len=float(rf.get("shaft_len", 16.0)),
            driver_reach_mm=float(rf.get("driver_reach_mm", 40.0)),
            start_offset_mm=float(rf.get("start_offset_mm", 0.6)),
            stage=str(rf.get("stage", "on_host")).lower(),
            ignore_bodies=list(rf.get("ignore_bodies", [])),
            pins_parts=list(rf.get("pins_parts", [])),
            bench_subassembly=rf.get("bench_subassembly"),
        )
        fs.build_meshes()
        if not fs.pins_parts:
            fs.pins_parts = _infer_pins_parts(fs, bodies, movable)
        fasteners.append(fs)

    # Build bench sub-assemblies (explicit in plan_cfg OR auto-inferred from `stage=="bench"` fastener graph!)
    bench_subs: Dict[str, List[str]] = {}
    if plan_cfg and plan_cfg.get("bench_subassemblies"):
        for sname, plist in plan_cfg["bench_subassemblies"].items():
            bench_subs[str(sname)] = [p for p in plist if p in movable]
    else:
        parent: Dict[str, str] = {}

        def _find(x: str) -> str:
            while parent.get(x, x) != x:
                parent[x] = parent.get(parent[x], parent[x])
                x = parent[x]
            return x

        def _union(a: str, b: str) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        bench_nodes: Set[str] = set()
        for f in fasteners:
            if f.stage == "bench" and len(f.pins_parts) >= 1:
                for p in f.pins_parts:
                    bench_nodes.add(p)
                    parent.setdefault(p, p)
                for p in f.pins_parts[1:]:
                    _union(f.pins_parts[0], p)

        groups: Dict[str, List[str]] = {}
        for p in sorted(bench_nodes):
            groups.setdefault(_find(p), []).append(p)

        for g_parts in groups.values():
            if len(g_parts) < 2:
                continue
            anchor = max(
                [p for p in g_parts if "servo" not in p.lower() and "motor" not in p.lower() and "pinion" not in p.lower()] or g_parts,
                key=lambda p: bodies[p].volume_mm3,
            )
            sub_name = f"SubAsm_{anchor}"
            bench_subs[sub_name] = sorted(g_parts)

    # Assign each bench fastener to its owning bench sub-assembly
    for f in fasteners:
        if f.stage == "bench" and not f.bench_subassembly:
            for sname, sparts in bench_subs.items():
                if any(p in sparts for p in f.pins_parts):
                    f.bench_subassembly = sname
                    break

    # Legal operator adjustable host states (default: nominal only unless configured)
    if plan_cfg and plan_cfg.get("adjustable_axes"):
        adjustable_axes = list(plan_cfg["adjustable_axes"])
    elif manifest_adj_axes:
        adjustable_axes = list(manifest_adj_axes)
    else:
        adjustable_axes = [
            {
                "name": "nominal",
                "label": "Nominal host position",
                "shifts": {},
            },
        ]

    return stationary, movable, fasteners, bench_subs, adjustable_axes


# ==============================================================================
# 4. Assembly-by-Disassembly Motion Planner (26 Directions + 2-Stage L-Paths!)
# ==============================================================================

@dataclass
class EscapeTrajectory:
    """Verified collision-free escape trajectory (1-segment straight or 2-segment L-path)."""
    segments: List[Tuple[List[float], float]]  # [(unit_vec, dist_mm), ...]
    prep_state: str = "nominal"
    prep_label: str = ""

    def total_distance(self) -> float:
        return sum(d for _, d in self.segments)

    def description(self, forward: bool = True) -> str:
        """Human-readable motion string. `forward=True` reverses escape into insertion!"""
        segs = list(reversed(self.segments)) if forward else list(self.segments)
        parts = []
        for vec, dist in segs:
            v = -np.asarray(vec, dtype=np.float64) if forward else np.asarray(vec, dtype=np.float64)
            parts.append(f"{_fmt_vec_label(v)} {dist:.1f} mm")
        return " -> ".join(parts)


class AssemblyPlanner:
    """Real Assembly-by-Disassembly planner with recursive bench sub-assembly verification."""

    def __init__(self, collider: CollisionEngine):
        self.collider = collider
        self.bodies = collider.bodies

    def _group_bbox(self, names: Sequence[str], shifts: Optional[Dict[str, np.ndarray]] = None) -> Tuple[np.ndarray, np.ndarray]:
        mins, maxs = [], []
        for n in names:
            s = shifts.get(n, np.zeros(3)) if shifts else np.zeros(3)
            mins.append(self.bodies[n].bbox_min + s)
            maxs.append(self.bodies[n].bbox_max + s)
        return np.min(mins, axis=0), np.max(maxs, axis=0)

    def _escape_distance(
        self,
        moving: Sequence[str],
        obstacles: Sequence[str],
        vec: np.ndarray,
        obs_shifts: Optional[Dict[str, np.ndarray]] = None,
        mov_shift: Optional[np.ndarray] = None,
    ) -> float:
        """Compute exact separation distance along unit `vec` so moving AABB clears obstacles AABB by +12 mm."""
        if not obstacles:
            return 40.0
        m_min, m_max = self._group_bbox(moving)
        if mov_shift is not None:
            m_min = m_min + mov_shift
            m_max = m_max + mov_shift
        o_min, o_max = self._group_bbox(obstacles, obs_shifts)
        # Project AABB intervals onto `vec`: max_{p in M}(p.v) vs min_{q in O}(q.v)
        # To separate completely along `vec`, shift so min(M.v) > max(O.v) + 12 mm!
        m_corners = np.array([[m_min[0] if ix == 0 else m_max[0],
                               m_min[1] if iy == 0 else m_max[1],
                               m_min[2] if iz == 0 else m_max[2]]
                              for ix in (0, 1) for iy in (0, 1) for iz in (0, 1)])
        o_corners = np.array([[o_min[0] if ix == 0 else o_max[0],
                               o_min[1] if iy == 0 else o_max[1],
                               o_min[2] if iz == 0 else o_max[2]]
                              for ix in (0, 1) for iy in (0, 1) for iz in (0, 1)])
        m_proj_min = float(np.min(m_corners @ vec))
        o_proj_max = float(np.max(o_corners @ vec))
        needed = (o_proj_max - m_proj_min) + 12.0
        # Scale upper bound to full assembly diagonal (never cap at 115 mm on larger assemblies!).
        all_min, all_max = self._group_bbox(list(self.bodies.keys()))
        global_diag = float(np.linalg.norm(all_max - all_min))
        upper_cap = max(250.0, 1.5 * global_diag)
        return float(np.clip(needed, 28.0, upper_cap))

    def _sweep_linear(
        self,
        moving: Sequence[str],
        obstacles: Sequence[str],
        start_delta: np.ndarray,
        vec: np.ndarray,
        dist: float,
        obs_shifts: Optional[Dict[str, np.ndarray]] = None,
        fine_step: float = 1.5,
        coarse_step: float = 4.5,
    ) -> Tuple[bool, float, Optional[Tuple[str, str, np.ndarray]]]:
        """Sweep `moving` from `start_delta` along `vec` up to `dist`.

        Returns `(clear, max_clear_dist, first_collision)`.
        Uses adaptive fine->coarse stepping PLUS binary-search refinement on the exact hit distance!
        """
        # Build step schedule: fine steps near start (catches tight lips/lugs), coarser farther out
        dists: List[float] = []
        d = fine_step
        while d < min(dist, 24.0):
            dists.append(d)
            d += fine_step
        d = max(d, 24.0)
        while d < dist:
            dists.append(d)
            d += coarse_step
        if not dists or dists[-1] < dist:
            dists.append(dist)

        prev_clear = 0.0
        for sd in dists:
            hit = self.collider.group_collides_at(moving, obstacles, start_delta + vec * sd, obstacle_shifts=obs_shifts)
            if hit is not None:
                # Binary search exact collision boundary within 0.15 mm (unlocks tight L-path windows!)
                lo, hi = prev_clear, sd
                for _ in range(7):
                    mid = 0.5 * (lo + hi)
                    if self.collider.group_collides_at(moving, obstacles, start_delta + vec * mid, obstacle_shifts=obs_shifts) is None:
                        lo = mid
                    else:
                        hi = mid
                return False, lo, hit
            prev_clear = sd
        return True, dist, None

    def find_escape_path(
        self,
        moving: Sequence[str],
        obstacles: Sequence[str],
        obs_shifts: Optional[Dict[str, np.ndarray]] = None,
        mov_base_shift: Optional[np.ndarray] = None,
        prep_state: str = "nominal",
        prep_label: str = "",
        cardinal_only: bool = False,
    ) -> Tuple[Optional[EscapeTrajectory], List[Dict[str, Any]]]:
        """Autonomously discover a collision-free straight (26-dir) or 2-stage L-path escape!"""
        base_delta = np.zeros(3, dtype=np.float64) if mov_base_shift is None else mov_base_shift.copy()
        diagnostics: List[Dict[str, Any]] = []

        # --- Stage 1: Direct Linear Escape (6 cardinals first, then remaining 20 spherical directions!) ---
        dir_list = DIRS_CARDINAL if cardinal_only else DIRS_26
        cardinal_hits: List[Tuple[np.ndarray, float, Optional[Tuple[str, str, np.ndarray]]]] = []
        best_straight: Optional[Tuple[float, EscapeTrajectory]] = None
        for idx, vec in enumerate(dir_list):
            esc_d = self._escape_distance(moving, obstacles, vec, obs_shifts, base_delta)
            ok, max_d, hit = self._sweep_linear(moving, obstacles, base_delta, vec, esc_d, obs_shifts=obs_shifts)
            if idx < 18:
                cardinal_hits.append((vec, max_d, hit))
            if ok:
                tier_pen = 0.0 if idx < 6 else (25.0 if idx < 18 else 50.0)
                rep_d = min(esc_d, 65.0) if esc_d > 65.0 else esc_d
                score = tier_pen + rep_d
                traj = EscapeTrajectory(
                    segments=[(vec.tolist(), round(rep_d, 2))],
                    prep_state=prep_state,
                    prep_label=prep_label,
                )
                if best_straight is None or score < best_straight[0]:
                    best_straight = (score, traj)
            elif idx < 6 and hit is not None:
                diagnostics.append({
                    "dir": _fmt_vec_label(vec),
                    "clear_mm": round(max_d, 2),
                    "blocked_by": hit[1],
                    "moving_body": hit[0],
                    "collision_xyz": [round(float(c), 2) for c in hit[2]],
                })
            if idx == 5 and best_straight is not None:
                return best_straight[1], diagnostics

        if best_straight is not None:
            return best_straight[1], diagnostics

        # --- Stage 2: Tiered 2-Stage L-Path Discovery (v1 -> v2) ---
        v1_card = [(vec, max_d) for idx_c, (vec, max_d, _) in enumerate(cardinal_hits) if idx_c < 6 and max_d >= 1.8]
        v1_diag = [(vec, max_d) for idx_c, (vec, max_d, _) in enumerate(cardinal_hits) if idx_c >= 6 and max_d >= 2.5]
        v1_card.sort(key=lambda item: -item[1])
        v1_diag.sort(key=lambda item: -item[1])

        tiers = ((v1_card, DIRS_CARDINAL),) if cardinal_only else ((v1_card, DIRS_CARDINAL), (v1_card, DIRS_18), (v1_diag[:4], DIRS_18))
        best_lpath: Optional[Tuple[float, EscapeTrajectory]] = None
        for tier_idx, (v1_pool, v2_pool) in enumerate(tiers):
            for v1, max_d1 in v1_pool:
                # Candidate elbow distances: key structural clearances + exact boundary backoff!
                milestones: List[float] = []
                for d_try in (4.5, 10.0, 14.0, 16.0, 24.0):
                    if d_try <= max_d1 - 0.15:
                        milestones.append(d_try)
                for backoff in (0.18, 0.6, 1.8):
                    d_near = max_d1 - backoff
                    if d_near >= 1.8:
                        milestones.append(round(d_near, 2))
                milestones = sorted(set(round(m, 2) for m in milestones))

                v2_cands = [v2 for v2 in v2_pool if abs(float(np.dot(v1, v2))) < 0.72]
                for d1 in milestones:
                    p1_delta = base_delta + v1 * d1
                    if self.collider.group_collides_at(moving, obstacles, p1_delta, obstacle_shifts=obs_shifts) is not None:
                        continue
                    for v2 in v2_cands:
                        esc_d2 = self._escape_distance(moving, obstacles, v2, obs_shifts, p1_delta)
                        # Quick-reject at d=2.5 mm and d=10 mm before full fine sweep!
                        if self.collider.group_collides_at(moving, obstacles, p1_delta + v2 * min(2.5, esc_d2), obstacle_shifts=obs_shifts) is not None:
                            continue
                        if esc_d2 > 10.0 and self.collider.group_collides_at(moving, obstacles, p1_delta + v2 * 10.0, obstacle_shifts=obs_shifts) is not None:
                            continue
                        ok2, _, _ = self._sweep_linear(moving, obstacles, p1_delta, v2, esc_d2, obs_shifts=obs_shifts, fine_step=2.0, coarse_step=5.0)
                        if ok2:
                            rep_d2 = min(esc_d2, 55.0) if esc_d2 > 55.0 else esc_d2
                            v1_pen = 0.0 if np.max(np.abs(v1)) > 0.99 else 20.0
                            v2_pen = 0.0 if np.max(np.abs(v2)) > 0.99 else 15.0
                            score = v1_pen + v2_pen + d1 + rep_d2 * 0.5
                            traj = EscapeTrajectory(
                                segments=[(v1.tolist(), round(d1, 2)), (v2.tolist(), round(rep_d2, 2))],
                                prep_state=prep_state,
                                prep_label=prep_label,
                            )
                            if best_lpath is None or score < best_lpath[0]:
                                best_lpath = (score, traj)
                            if tier_idx == 0:
                                return best_lpath[1], diagnostics
            if best_lpath is not None:
                return best_lpath[1], diagnostics

        return None, diagnostics

    def _plan_scope(
        self,
        *,
        scope_name: str,
        stationary_bodies: Set[str],
        units: Dict[str, List[str]],
        fasteners: List[FastenerSpec],
        adjustable_axes: List[Dict[str, Any]],
    ) -> Tuple[bool, List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Run backward disassembly search inside one scope (full microscope OR isolated bench sub-assembly).

        Returns `(success, forward_steps, trapped_items)`.
        """
        rem_units: Dict[str, List[str]] = {u: list(bs) for u, bs in units.items()}
        rem_fasteners: Dict[str, FastenerSpec] = {f.name: f for f in fasteners}
        disasm_steps: List[Dict[str, Any]] = []

        def _present_bodies() -> List[str]:
            out = list(stationary_bodies)
            for bs in rem_units.values():
                out.extend(bs)
            return out

        def _unit_is_pinned(u_name: str) -> List[str]:
            u_set = set(rem_units[u_name])
            pinning = []
            for fn, f in rem_fasteners.items():
                if any(p in u_set for p in f.pins_parts):
                    pinning.append(fn)
            return pinning

        while rem_units or rem_fasteners:
            made_progress = False
            present = _present_bodies()
            active_mov_set: Set[str] = set()
            for bs in rem_units.values():
                active_mov_set.update(bs)

            # 1. Try removing accessible fasteners (strict causal precedence: NEVER ignore active parts in same scope!)
            #    Smart grouping: wait until ALL fasteners sharing the same `(axis, pins_parts)` are accessible
            #    before removing them as a single logical step (falls back to partial removal only if needed!).
            acc_fasteners: List[FastenerSpec] = []
            for fn, f in list(rem_fasteners.items()):
                blockers = self.collider.check_fastener_access(f, present, strict_movable=active_mov_set)
                if not blockers:
                    acc_fasteners.append(f)

            # Count total remaining fasteners per `(axis, pins_parts)` group
            total_by_grp: Dict[Tuple[str, Tuple[str, ...]], int] = {}
            for f in rem_fasteners.values():
                k = (_fmt_vec_label(f.axis_dir), tuple(sorted(f.pins_parts)))
                total_by_grp[k] = total_by_grp.get(k, 0) + 1

            acc_by_grp: Dict[Tuple[str, Tuple[str, ...]], List[FastenerSpec]] = {}
            for f in acc_fasteners:
                k = (_fmt_vec_label(f.axis_dir), tuple(sorted(f.pins_parts)))
                acc_by_grp.setdefault(k, []).append(f)

            # Prefer complete groups first (e.g., all 4x Servo M2.5 together once Pinion is removed!)
            complete_grps = {k: fl for k, fl in acc_by_grp.items() if len(fl) == total_by_grp[k]}
            chosen_grps = complete_grps

            if chosen_grps:
                for (ax_key, pin_key), flist in chosen_grps.items():
                    for f in flist:
                        del rem_fasteners[f.name]
                    f0 = flist[0]
                    size_lbl = f"M{f0.shaft_dia:.1f}".replace(".0", "")
                    len_lbl = f"{int(round(f0.shaft_len))}"
                    count_str = f"{len(flist)}x " if len(flist) > 1 else "1x "
                    common_target = ", ".join(pin_key) if pin_key else scope_name
                    disasm_steps.append({
                        "kind": "fasteners",
                        "scope": scope_name,
                        "fastener_names": [f.name for f in flist],
                        "pins_parts": list(pin_key),
                        "axis_dir": f0.axis_dir.tolist(),
                        "driver_reach_mm": f0.driver_reach_mm,
                        "label": f"Insert {count_str}{size_lbl}x{len_lbl} SHCS ({ax_key}) -> {common_target}",
                        "short_label": f"{count_str}{size_lbl}x{len_lbl} ({ax_key})",
                        "present_after_install": list(present),
                    })
                made_progress = True
                continue

            # 2. Try removing an unpinned movable unit:
            #    Pass A: fast cardinal straight + cardinal-cardinal L-path across all operator prep poses (nominal -> stage_z_top)
            #    Pass B: full 26-dir spherical + diagonal L-path fallback ONLY if Pass A found nothing!
            unpinned = [u for u in sorted(rem_units.keys()) if not _unit_is_pinned(u)]
            unpinned.sort(key=lambda u: (len(rem_units[u]), sum(self.bodies[b].volume_mm3 for b in rem_units[u])))

            chosen_u: Optional[str] = None
            chosen_traj: Optional[EscapeTrajectory] = None
            fail_notes: Dict[str, Any] = {}

            for card_pass in (True, False):
                for adj in adjustable_axes:
                    prep_name = str(adj.get("name", "nominal"))
                    prep_label = str(adj.get("label", ""))
                    raw_shifts = adj.get("shifts", {})
                    shift_map = {bn: np.asarray(v, dtype=np.float64) for bn, v in raw_shifts.items()}

                    for u in unpinned:
                        u_bodies = rem_units[u]
                        u_set = set(u_bodies)
                        obstacles = [b for b in present if b not in u_set]
                        u_shifts = [shift_map[b] for b in u_bodies if b in shift_map]
                        mov_base = u_shifts[0] if u_shifts else np.zeros(3, dtype=np.float64)
                        traj, diags = self.find_escape_path(
                            u_bodies,
                            obstacles,
                            obs_shifts=shift_map,
                            mov_base_shift=mov_base,
                            prep_state=prep_name,
                            prep_label=prep_label,
                            cardinal_only=card_pass,
                        )
                        if traj is not None:
                            chosen_u = u
                            chosen_traj = traj
                            break
                        elif not card_pass or prep_name == "nominal":
                            fail_notes[u] = diags
                    if chosen_u is not None:
                        break
                if chosen_u is not None:
                    break

            if chosen_u is not None and chosen_traj is not None:
                u_bodies = rem_units.pop(chosen_u)
                # Remaining bodies AFTER removing chosen_u (= bodies already installed BEFORE installing chosen_u!)
                before_bodies = _present_bodies()
                print(f"  [{scope_name}] Disassembled `{chosen_u}` via escape {chosen_traj.description(forward=False)} (prep={chosen_traj.prep_state})", flush=True)
                disasm_steps.append({
                    "kind": "part",
                    "scope": scope_name,
                    "unit": chosen_u,
                    "bodies": u_bodies,
                    "escape_segments": chosen_traj.segments,
                    "prep_state": chosen_traj.prep_state,
                    "prep_label": chosen_traj.prep_label,
                    "motion_desc": chosen_traj.description(forward=True),
                    "label": f"Install {chosen_u} ({chosen_traj.description(forward=True)})",
                    "short_label": f"{chosen_u} ({chosen_traj.description(forward=True)})",
                    "installed_before": before_bodies,
                })
                made_progress = True
                continue

            # 2b. Fallback: if no complete fastener group and no part moved, remove any partial accessible fasteners!
            if acc_by_grp:
                for (ax_key, pin_key), flist in acc_by_grp.items():
                    for f in flist:
                        del rem_fasteners[f.name]
                    f0 = flist[0]
                    size_lbl = f"M{f0.shaft_dia:.1f}".replace(".0", "")
                    len_lbl = f"{int(round(f0.shaft_len))}"
                    count_str = f"{len(flist)}x " if len(flist) > 1 else "1x "
                    common_target = ", ".join(pin_key) if pin_key else scope_name
                    disasm_steps.append({
                        "kind": "fasteners",
                        "scope": scope_name,
                        "fastener_names": [f.name for f in flist],
                        "pins_parts": list(pin_key),
                        "axis_dir": f0.axis_dir.tolist(),
                        "driver_reach_mm": f0.driver_reach_mm,
                        "label": f"Insert {count_str}{size_lbl}x{len_lbl} SHCS ({ax_key}) -> {common_target}",
                        "short_label": f"{count_str}{size_lbl}x{len_lbl} ({ax_key})",
                        "present_after_install": list(present),
                    })
                made_progress = True
                continue

            # 3. No fastener and no unit could be removed -> genuinely TRAPPED / BLOCKED!
            trapped: List[Dict[str, Any]] = []
            for fn, f in rem_fasteners.items():
                blockers = self.collider.check_fastener_access(f, present, strict_movable=active_mov_set)
                trapped.append({
                    "kind": "fastener",
                    "scope": scope_name,
                    "name": fn,
                    "pins_parts": f.pins_parts,
                    "reason": "Blocked 40 mm hex-driver access",
                    "blockers": [{"body": b, "xyz": [round(float(c), 2) for c in pt]} for b, pt in blockers],
                })
            for u, bs in rem_units.items():
                pins = _unit_is_pinned(u)
                trapped.append({
                    "kind": "part",
                    "scope": scope_name,
                    "name": u,
                    "bodies": bs,
                    "enclosing_bodies": sorted(stationary_bodies),
                    "reason": f"Pinned by blocked fasteners {pins}" if pins else "No collision-free straight or L-path escape (SHIP-IN-A-BOTTLE TRAP)",
                    "direction_diagnostics": fail_notes.get(u, []),
                })
            return False, list(reversed(disasm_steps)), trapped

        # Reverse disassembly steps -> proven FORWARD installation sequence!
        return True, list(reversed(disasm_steps)), []

    def plan_full_assembly(
        self,
        stationary: Set[str],
        movable: Set[str],
        fasteners: List[FastenerSpec],
        bench_subs: Dict[str, List[str]],
        adjustable_axes: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Run full hierarchical planning: on-microscope disassembly + recursive bench disassembly!"""
        t0 = time.time()
        # Partition movable bodies into top-level microscope installation units
        in_bench: Set[str] = set()
        top_units: Dict[str, List[str]] = {}
        for sname, sparts in bench_subs.items():
            top_units[sname] = list(sparts)
            in_bench.update(sparts)
        for bn in sorted(movable - in_bench):
            top_units[bn] = [bn]

        on_scope_fasteners = [f for f in fasteners if f.stage != "bench"]

        # 1. Plan on-microscope disassembly -> forward on-microscope assembly steps
        ok_top, top_steps, top_trapped = self._plan_scope(
            scope_name="on_host",
            stationary_bodies=stationary,
            units=top_units,
            fasteners=on_scope_fasteners,
            adjustable_axes=adjustable_axes,
        )

        # 2. Recursively plan EVERY bench sub-assembly in isolation!
        bench_results: Dict[str, Any] = {}
        all_bench_steps: List[Dict[str, Any]] = []
        all_trapped: List[Dict[str, Any]] = list(top_trapped)
        ok_bench_all = True

        for sname, sparts in bench_subs.items():
            # Anchor the largest-volume structural part on the workbench as stationary base!
            anchor = max(sparts, key=lambda p: self.bodies[p].volume_mm3)
            sub_units = {p: [p] for p in sparts if p != anchor}
            sub_fasteners = [f for f in fasteners if f.stage == "bench" and f.bench_subassembly == sname]
            ok_sub, sub_steps, sub_trapped = self._plan_scope(
                scope_name=f"bench:{sname}",
                stationary_bodies={anchor},
                units=sub_units,
                fasteners=sub_fasteners,
                adjustable_axes=[{"name": "bench", "label": "Workbench fixture", "shifts": {}}],
            )
            if not ok_sub:
                ok_bench_all = False
                all_trapped.extend(sub_trapped)
            # Tag bench anchor so renderer knows what sits on the bench at start of sub-assembly!
            for st in sub_steps:
                st["bench_anchor"] = anchor
                st["bench_all_parts"] = list(sparts)
            bench_results[sname] = {
                "anchor": anchor,
                "parts": list(sparts),
                "fastener_count": len(sub_fasteners),
                "assembleable": ok_sub,
                "steps": sub_steps,
                "trapped": sub_trapped,
            }
            all_bench_steps.extend(sub_steps)

        # Combine into numbered master Forward Assembly Sequence (Phase A: Bench -> Phase B: On-Microscope)
        master_steps: List[Dict[str, Any]] = []
        for idx, st in enumerate(all_bench_steps + top_steps, start=1):
            rec = dict(st)
            rec["step_num"] = idx
            rec["phase"] = "BENCH" if str(st["scope"]).startswith("bench:") else "HOST"
            master_steps.append(rec)

        overall_ok = ok_top and ok_bench_all
        return {
            "assembleable": overall_ok,
            "elapsed_s": round(time.time() - t0, 2),
            "stationary_count": len(stationary),
            "movable_part_count": len(movable),
            "bench_subassembly_count": len(bench_subs),
            "fastener_count": len(fasteners),
            "total_steps": len(master_steps),
            "bench_subassemblies": bench_results,
            "steps": master_steps,
            "trapped": all_trapped,
        }


# ==============================================================================
# 5. Shaded 3D Visual Assembly Instruction Renderer (GIF + Multi-Panel Storyboard)
# ==============================================================================

def _camera_basis(yaw_deg: float, pitch_deg: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal `(right, up, view_dir)` vectors for orthographic 3D projection."""
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    # view_dir points FROM target TOWARD camera
    vx = math.cos(pitch) * math.cos(yaw)
    vy = math.cos(pitch) * math.sin(yaw)
    vz = math.sin(pitch)
    view_dir = np.array([vx, vy, vz], dtype=np.float64)
    view_dir /= np.linalg.norm(view_dir)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    right = np.cross(world_up, view_dir)
    if np.linalg.norm(right) < 1e-6:
        right = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    else:
        right /= np.linalg.norm(right)
    up = np.cross(view_dir, right)
    up /= np.linalg.norm(up)
    return right, up, view_dir


def _decimate_display_tris(verts: np.ndarray, faces: np.ndarray, max_tris: int) -> Tuple[np.ndarray, np.ndarray]:
    """Fast area-preserving face thinning ONLY for very dense background meshes (> max_tris)."""
    if len(faces) <= max_tris:
        return verts, faces
    # Keep all triangles if reasonably sized; otherwise sample evenly (for crisp visual rendering)
    # Note: for smooth shading without holes, we keep full mesh for all mod parts (max_tris=12000)
    # and gently skip tiny micro-fillet slivers on distant microscope context!
    v0 = verts[faces[:, 0]]
    v1 = verts[faces[:, 1]]
    v2 = verts[faces[:, 2]]
    areas = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
    keep = np.argsort(areas)[-max_tris:]
    return verts, faces[np.sort(keep)]


def _render_scene_frame(
    *,
    mesh_items: Sequence[Tuple[np.ndarray, np.ndarray, Tuple[float, float, float], float, bool]],
    # Each item: (vertices_world, faces, rgb, alpha, highlight_edges)
    arrows: Sequence[Tuple[np.ndarray, np.ndarray, str]],
    cam_target: np.ndarray,
    cam_yaw: float,
    cam_pitch: float,
    cam_half_span: float,
    title: str,
    subtitle: str,
    badge: str,
    badge_color: str,
    progress_frac: float,
    width_px: int = 800,
    height_px: int = 600,
    dpi: int = 100,
    markers: Sequence[Tuple[np.ndarray, str]] = (),
) -> Image.Image:
    """Render one crisp studio-lit shaded 3D assembly frame using vectorized painter's algorithm."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import PolyCollection
    from matplotlib.patches import FancyBboxPatch

    right, up, view_dir = _camera_basis(cam_yaw, cam_pitch)
    # Studio 2-point lighting in camera-relative frame (key top-front-right + cool fill left)
    light_key = 0.55 * right + 0.65 * up + 0.52 * view_dir
    light_key /= np.linalg.norm(light_key)
    light_fill = -0.65 * right + 0.35 * up + 0.67 * view_dir
    light_fill /= np.linalg.norm(light_fill)

    all_polys: List[np.ndarray] = []
    all_rgba: List[np.ndarray] = []
    all_edge_rgba: List[np.ndarray] = []
    all_depths: List[np.ndarray] = []

    for verts, faces, rgb, alpha, highlight_edges in mesh_items:
        if len(faces) == 0:
            continue
        v0 = verts[faces[:, 0]]
        v1 = verts[faces[:, 1]]
        v2 = verts[faces[:, 2]]
        cross = np.cross(v1 - v0, v2 - v0)
        nlen = np.linalg.norm(cross, axis=1, keepdims=True)
        normals = np.divide(cross, np.maximum(nlen, 1e-12))

        # Back-face culling for opaque bodies (cuts triangle count in half -> 2x faster & cleaner!)
        ndotv = normals @ view_dir
        vis = ndotv > -0.02 if alpha >= 0.85 else np.ones(len(faces), dtype=bool)
        if not np.any(vis):
            continue

        vf0, vf1, vf2 = v0[vis], v1[vis], v2[vis]
        fn = normals[vis]
        if alpha < 0.85:
            # Two-sided shading for translucent ghost bodies
            flip = (ndotv[vis] < 0)[:, None]
            fn = np.where(flip, -fn, fn)

        # Studio Lambertian + subtle Blinn-Phong specular highlight
        diff_key = np.maximum(0.0, fn @ light_key)
        diff_fill = np.maximum(0.0, fn @ light_fill)
        half_vec = light_key + view_dir
        half_vec /= np.linalg.norm(half_vec)
        spec = np.power(np.maximum(0.0, fn @ half_vec), 24.0) * (0.28 if highlight_edges else 0.14)

        shade = np.clip(0.30 + 0.58 * diff_key + 0.20 * diff_fill, 0.22, 1.05)
        base_rgb = np.asarray(rgb, dtype=np.float64)[None, :]
        lit_rgb = np.clip(base_rgb * shade[:, None] + spec[:, None], 0.0, 1.0)
        rgba = np.empty((len(fn), 4), dtype=np.float64)
        rgba[:, :3] = lit_rgb
        rgba[:, 3] = alpha

        # Orthographic 2D projection around cam_target
        rel0 = vf0 - cam_target
        rel1 = vf1 - cam_target
        rel2 = vf2 - cam_target

        p2d = np.empty((len(fn), 3, 2), dtype=np.float64)
        p2d[:, 0, 0] = rel0 @ right
        p2d[:, 0, 1] = rel0 @ up
        p2d[:, 1, 0] = rel1 @ right
        p2d[:, 1, 1] = rel1 @ up
        p2d[:, 2, 0] = rel2 @ right
        p2d[:, 2, 1] = rel2 @ up

        # Depth along view_dir (larger = closer to camera -> drawn last in painter's order!)
        depth = ((rel0 + rel1 + rel2) / 3.0) @ view_dir
        # Push translucent background slightly behind active highlights when nearly coplanar
        if alpha < 0.5:
            depth = depth - 1.5

        all_polys.append(p2d)
        all_rgba.append(rgba)
        if highlight_edges:
            ec = np.empty((len(fn), 4), dtype=np.float64)
            ec[:, :3] = np.clip(lit_rgb * 0.65, 0.0, 1.0)
            ec[:, 3] = 0.22
            all_edge_rgba.append(ec)
        else:
            ec = np.zeros((len(fn), 4), dtype=np.float64)
            all_edge_rgba.append(ec)
        all_depths.append(depth)

    fig = plt.figure(figsize=(width_px / dpi, height_px / dpi), dpi=dpi, facecolor="#F5F7FA")
    ax = fig.add_axes([0.02, 0.06, 0.96, 0.80], facecolor="#F5F7FA")
    ax.set_aspect("equal")
    ax.axis("off")

    aspect = (width_px * 0.96) / (height_px * 0.80)
    ax.set_xlim(-cam_half_span * aspect, cam_half_span * aspect)
    ax.set_ylim(-cam_half_span, cam_half_span)

    if all_polys:
        polys = np.concatenate(all_polys, axis=0)
        rgba = np.concatenate(all_rgba, axis=0)
        edge_rgba = np.concatenate(all_edge_rgba, axis=0)
        depths = np.concatenate(all_depths, axis=0)
        order = np.argsort(depths)
        pc = PolyCollection(
            polys[order],
            facecolors=rgba[order],
            edgecolors=edge_rgba[order],
            linewidths=0.18,
            antialiaseds=False,
        )
        ax.add_collection(pc)

    # Overlay bold dashed 3D-projected assembly trajectory arrows!
    for p_start, p_end, col in arrows:
        rs = p_start - cam_target
        re = p_end - cam_target
        x0, y0 = float(rs @ right), float(rs @ up)
        x1, y1 = float(re @ right), float(re @ up)
        if math.hypot(x1 - x0, y1 - y0) > 1.5:
            ax.annotate(
                "",
                xy=(x1, y1),
                xytext=(x0, y0),
                arrowprops=dict(
                    arrowstyle="-|>,head_length=0.75,head_width=0.45",
                    color=col,
                    lw=2.6,
                    ls="--",
                    shrinkA=0,
                    shrinkB=0,
                ),
                zorder=50,
            )

    # Overlay crisp crimson collision callout markers (staggered cleanly to avoid overlap!)
    m_offsets = [(0.05, 0.06), (-0.34, 0.08), (0.06, -0.09), (-0.34, -0.10)]
    for mi, (m_pt, m_lbl) in enumerate(markers):
        rm = m_pt - cam_target
        mx, my = float(rm @ right), float(rm @ up)
        ox, oy = m_offsets[mi % len(m_offsets)]
        ax.scatter([mx], [my], s=95, c="#DC2626", marker="X", edgecolors="white", linewidths=1.2, zorder=60)
        tx = mx + cam_half_span * ox
        ty = my + cam_half_span * oy
        ax.annotate(
            m_lbl,
            xy=(mx, my),
            xytext=(tx, ty),
            color="#991B1B",
            fontsize=8.2,
            fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#FEF2F2", edgecolor="#DC2626", lw=1.0),
            arrowprops=dict(arrowstyle="-", color="#DC2626", lw=1.0),
            zorder=65,
        )

    def _clip_txt(s: str, n: int) -> str:
        return s if len(s) <= n else (s[: n - 3].rstrip() + "...")

    # Crisp magazine-style header bar + phase badge + progress bar
    fig.patches.append(
        FancyBboxPatch(
            (0.015, 0.885), 0.97, 0.10,
            boxstyle="round,pad=0.008,rounding_size=0.012",
            transform=fig.transFigure,
            facecolor="#1E293B",
            edgecolor="none",
            zorder=10,
        )
    )
    fig.patches.append(
        FancyBboxPatch(
            (0.025, 0.905), 0.155, 0.06,
            boxstyle="round,pad=0.004,rounding_size=0.01",
            transform=fig.transFigure,
            facecolor=badge_color,
            edgecolor="none",
            zorder=11,
        )
    )
    fig.text(0.1025, 0.935, badge, color="white", fontsize=9.2, fontweight="bold", ha="center", va="center", zorder=12)
    fig.text(0.195, 0.950, _clip_txt(title, 66), color="white", fontsize=10.5, fontweight="bold", ha="left", va="center", zorder=12)
    fig.text(0.195, 0.910, _clip_txt(subtitle, 84), color="#CBD5E1", fontsize=8.4, ha="left", va="center", zorder=12)

    # Subtle bottom progress bar
    fig.patches.append(
        FancyBboxPatch(
            (0.02, 0.018), 0.96, 0.022,
            boxstyle="round,pad=0.0,rounding_size=0.008",
            transform=fig.transFigure,
            facecolor="#E2E8F0",
            edgecolor="none",
            zorder=10,
        )
    )
    fig.patches.append(
        FancyBboxPatch(
            (0.02, 0.018), max(0.02, 0.96 * progress_frac), 0.022,
            boxstyle="round,pad=0.0,rounding_size=0.008",
            transform=fig.transFigure,
            facecolor=badge_color,
            edgecolor="none",
            zorder=11,
        )
    )

    fig.canvas.draw()
    rgba_buf = np.asarray(fig.canvas.buffer_rgba())
    img = Image.fromarray(rgba_buf[:, :, :3].copy(), mode="RGB")
    plt.close(fig)
    return img


def _select_step_camera(
    step: Dict[str, Any],
    bodies: Dict[str, MeshBody],
    fastener_map: Dict[str, FastenerSpec],
) -> Tuple[np.ndarray, float, float, float]:
    """Auto-frame camera `(target, yaw, pitch, half_span)` dynamically from active + context bounding boxes."""
    if step["phase"] == "BENCH":
        bnames = [b for b in step.get("bench_all_parts", []) if b in bodies]
        if bnames:
            mins = np.min([bodies[b].bbox_min for b in bnames], axis=0)
            maxs = np.max([bodies[b].bbox_max for b in bnames], axis=0)
            target = 0.5 * (mins + maxs)
            span = float(np.max(maxs - mins))
            return target, -42.0, 22.0, max(45.0, span * 0.80)

    # On-host step: frame dynamically around active bodies/fasteners + nearby assembly context
    pts_min: List[np.ndarray] = []
    pts_max: List[np.ndarray] = []
    if step["kind"] == "part":
        for b in step.get("bodies", []):
            if b in bodies:
                pts_min.append(bodies[b].bbox_min)
                pts_max.append(bodies[b].bbox_max)
        # Include sweep start position so trajectory arrow stays inside viewport
        segs = step.get("escape_segments", [])
        if segs and pts_min:
            sweep_vec = np.zeros(3, dtype=np.float64)
            for v, d in segs:
                sweep_vec = sweep_vec + np.asarray(v, dtype=np.float64) * min(float(d), 80.0)
            c0 = 0.5 * (np.min(pts_min, axis=0) + np.max(pts_max, axis=0))
            pts_min.append(c0 + sweep_vec * 0.5)
            pts_max.append(c0 + sweep_vec * 0.5)
    else:
        for fn in step.get("fastener_names", []):
            f = fastener_map.get(fn)
            if f is not None:
                pts_min.append(f.origin_xyz - 18.0)
                pts_max.append(f.origin_xyz + 18.0)
                pts_min.append(f.origin_xyz + f.axis_dir * 34.0)
                pts_max.append(f.origin_xyz + f.axis_dir * 34.0)

    if not pts_min and bodies:
        all_mins = np.min([mb.bbox_min for mb in bodies.values()], axis=0)
        all_maxs = np.max([mb.bbox_max for mb in bodies.values()], axis=0)
        target = 0.5 * (all_mins + all_maxs)
        span = float(np.linalg.norm(all_maxs - all_mins))
        return target, -44.0, 22.0, max(50.0, span * 0.55)

    act_min = np.min(pts_min, axis=0)
    act_max = np.max(pts_max, axis=0)
    act_center = 0.5 * (act_min + act_max)
    act_diag = float(np.linalg.norm(act_max - act_min))

    # Blend with nearby context bodies within 1.5x active diagonal so user sees where part mounts
    ctx_min = act_min.copy()
    ctx_max = act_max.copy()
    search_r = max(65.0, act_diag * 1.35)
    for mb in bodies.values():
        bc = 0.5 * (mb.bbox_min + mb.bbox_max)
        if float(np.linalg.norm(bc - act_center)) <= search_r:
            ctx_min = np.minimum(ctx_min, mb.bbox_min)
            ctx_max = np.maximum(ctx_max, mb.bbox_max)

    # Bias camera target 70% toward active part, 30% toward local context
    ctx_center = 0.5 * (ctx_min + ctx_max)
    target = 0.70 * act_center + 0.30 * ctx_center
    ctx_span = float(np.max(ctx_max - ctx_min))
    act_span = float(np.max(act_max - act_min))
    half_span = max(48.0, min(max(act_span * 1.25, ctx_span * 0.62), max(act_span * 2.4, 220.0)))

    # Pick viewing azimuth facing the active side relative to global assembly center
    all_center = 0.5 * (
        np.min([mb.bbox_min for mb in bodies.values()], axis=0)
        + np.max([mb.bbox_max for mb in bodies.values()], axis=0)
    )
    rel = act_center - all_center
    yaw = -135.0 if (rel[0] < -10.0 and rel[1] > 10.0) else -44.0
    return target, yaw, 20.0, half_span


def _interp_forward_offset(escape_segments: Sequence[Tuple[Sequence[float], float]], t: float) -> Tuple[np.ndarray, List[Tuple[np.ndarray, np.ndarray]]]:
    """Interpolate forward insertion offset for `t in [0, 1]` (t=0 far away, t=1 seated at 0!).

    Also returns arrow waypoint segments `(start_offset, end_offset)` in forward direction!
    """
    # Forward insertion is the exact reverse of escape:
    # Start offset = sum(v_i * d_i), move along -v_last first, ..., then -v_first to [0,0,0]!
    fwd_segs = [(np.asarray(v, dtype=np.float64), float(d)) for v, d in reversed(escape_segments)]
    total = sum(d for _, d in fwd_segs)
    if total < 1e-6:
        return np.zeros(3), []

    # Build cumulative offsets from start (t=0) down to seated [0,0,0] (t=1)
    waypoints: List[np.ndarray] = [np.zeros(3)]
    acc = np.zeros(3)
    for v, d in escape_segments:
        acc = acc + np.asarray(v, dtype=np.float64) * float(d)
        waypoints.append(acc.copy())
    # Reverse waypoints so index 0 = start (far out), index -1 = [0,0,0] (seated!)
    waypoints.reverse()
    arrow_pairs = [(waypoints[i], waypoints[i + 1]) for i in range(len(waypoints) - 1)]

    # Smooth ease-out cubic interpolation along arc length
    t_eased = 1.0 - (1.0 - np.clip(t, 0.0, 1.0)) ** 2.2
    dist_done = t_eased * total
    rem = dist_done
    for i, (v, d) in enumerate(fwd_segs):
        if rem <= d or i == len(fwd_segs) - 1:
            frac = min(1.0, rem / max(d, 1e-6))
            pos = waypoints[i] + (waypoints[i + 1] - waypoints[i]) * frac
            return pos, arrow_pairs
        rem -= d
    return np.zeros(3), arrow_pairs


def render_visual_instructions(
    plan: Dict[str, Any],
    bodies: Dict[str, MeshBody],
    stationary: Set[str],
    fasteners: List[FastenerSpec],
    *,
    out_gif: Optional[Path] = None,
    out_storyboard: Optional[Path] = None,
    width_px: int = 960,
    height_px: int = 720,
    frames_per_step: int = 5,
) -> None:
    """Render crisp shaded 3D animated GIF + illustrated multi-panel storyboard PNG."""
    t0 = time.time()
    fastener_map = {f.name: f for f in fasteners}
    steps = plan.get("steps", [])
    if not steps:
        return

    # Keep full meshes for movable parts; gently thin ultra-dense stationary context meshes (>16k tris)
    disp_cache: Dict[str, Tuple[np.ndarray, np.ndarray]] = {
        bn: (
            _decimate_display_tris(mb.vertices, mb.faces, 16000)
            if (bn in stationary and len(mb.faces) > 16000)
            else (mb.vertices, mb.faces)
        )
        for bn, mb in bodies.items()
    }

    # Track trapped parts per bench sub-assembly so bench fastener frames show trapped servo in place
    trapped_by_scope: Dict[str, Set[str]] = {}
    for tr in plan.get("trapped", []):
        if tr.get("kind") == "part":
            trapped_by_scope.setdefault(str(tr.get("scope", "")), set()).update(tr.get("bodies", []))

    # Track installed fasteners chronologically so they stay visible once inserted!
    gif_frames: List[Image.Image] = []
    storyboard_panels: List[Image.Image] = []

    bench_installed_parts: Dict[str, Set[str]] = {}
    bench_installed_fasteners: Dict[str, List[FastenerSpec]] = {}
    scope_installed_parts: Set[str] = set()
    scope_installed_fasteners: List[FastenerSpec] = []

    total_steps = len(steps)
    ACTIVE_PART_RGB = (0.98, 0.45, 0.12)      # High-contrast vibrant safety-coral highlight!
    ACTIVE_FASTENER_RGB = (0.95, 0.78, 0.16)  # Metallic bright brass/gold screw!
    SEATED_FASTENER_RGB = (0.76, 0.79, 0.84)  # Stainless steel socket screw!
    DRIVER_RGB = (0.12, 0.76, 0.42)           # Crisp emerald hex-driver indicator!

    for s_idx, step in enumerate(steps):
        step_num = step["step_num"]
        phase = step["phase"]
        is_bench = (phase == "BENCH")
        cam_target, cam_yaw, cam_pitch, cam_span = _select_step_camera(step, bodies, fastener_map)
        badge = "BENCH SUB-ASM" if is_bench else "ON-HOST"
        badge_col = "#0D9488" if is_bench else "#2563EB"
        title = f"Step {step_num}/{total_steps}: {step['label']}"
        if step["kind"] == "part" and step.get("prep_state") not in (None, "nominal", "bench"):
            subtitle = f"Prep: {step['prep_label']}  |  Verified collision-free 0 mm3 overlap"
        elif step["kind"] == "fasteners":
            subtitle = f"40 mm hex-driver access VERIFIED  |  Fasteners: {', '.join(step['fastener_names'][:4])}"
        else:
            subtitle = f"Trajectory: {step['motion_desc']}  |  Autonomous 26-dir + L-path verified"

        sub_key = step["scope"] if is_bench else "microscope"
        if is_bench and sub_key not in bench_installed_parts:
            bench_installed_parts[sub_key] = {step["bench_anchor"]} | set(trapped_by_scope.get(sub_key, set()))
            bench_installed_fasteners[sub_key] = []

        # Build keyframes for GIF (t = 0.0 .. 1.0) and pick mid-flight keyframe (t = 0.35) for Storyboard!
        ts = list(np.linspace(0.0, 1.0, max(2, frames_per_step))) if out_gif else [0.35]
        # Add brief dwell frame at seated pose in GIF
        if out_gif:
            ts.append(1.0)
        story_t_idx = min(1, len(ts) - 1) if out_gif else 0

        for fi, t in enumerate(ts):
            items: List[Tuple[np.ndarray, np.ndarray, Tuple[float, float, float], float, bool]] = []
            arrows: List[Tuple[np.ndarray, np.ndarray, str]] = []

            if is_bench:
                # Render already-installed bench parts & screws
                for bn in sorted(bench_installed_parts[sub_key]):
                    v, f = disp_cache[bn]
                    items.append((v, f, bodies[bn].color_rgb, 0.92, False))
                for sf in bench_installed_fasteners[sub_key]:
                    if sf.screw_mesh is not None:
                        items.append((np.asarray(sf.screw_mesh.vertices), np.asarray(sf.screw_mesh.faces), SEATED_FASTENER_RGB, 0.95, False))
            else:
                # Render translucent stationary host context (skip distant off-screen bodies)
                for bn in sorted(stationary):
                    mb = bodies[bn]
                    if mb.bbox_min[2] > cam_target[2] + cam_span * 1.45:
                        continue
                    v, f = disp_cache[bn]
                    items.append((v, f, mb.color_rgb, 0.20, False))
                # Render already-installed mod parts & screws
                for bn in sorted(scope_installed_parts):
                    v, f = disp_cache[bn]
                    items.append((v, f, bodies[bn].color_rgb, 0.90, False))
                for sf in scope_installed_fasteners:
                    if sf.screw_mesh is not None:
                        items.append((np.asarray(sf.screw_mesh.vertices), np.asarray(sf.screw_mesh.faces), SEATED_FASTENER_RGB, 0.95, False))

            # Render ACTIVE moving part(s) or active fasteners + hex driver!
            if step["kind"] == "part":
                offset, arrow_pairs = _interp_forward_offset(step["escape_segments"], t)
                active_bodies = step["bodies"]
                # Compute active centroid for crisp trajectory arrow
                c_active = 0.5 * (
                    np.min([bodies[b].bbox_min for b in active_bodies], axis=0)
                    + np.max([bodies[b].bbox_max for b in active_bodies], axis=0)
                )
                for b in active_bodies:
                    v, f = disp_cache[b]
                    items.append((v + offset, f, ACTIVE_PART_RGB, 0.98, True))
                if t < 0.95:
                    for a0, a1 in arrow_pairs:
                        arrows.append((c_active + a0, c_active + a1, "#EF4444"))
            else:
                # Active fasteners sliding in along -axis_dir + emerald hex driver rod!
                slide_dist = 24.0 * (1.0 - t)
                for fn in step["fastener_names"]:
                    fs = fastener_map[fn]
                    shift = fs.axis_dir * slide_dist
                    if fs.screw_mesh is not None:
                        items.append((np.asarray(fs.screw_mesh.vertices) + shift, np.asarray(fs.screw_mesh.faces), ACTIVE_FASTENER_RGB, 1.0, True))
                    if fs.driver_mesh is not None and t < 0.95:
                        items.append((np.asarray(fs.driver_mesh.vertices) + shift * 0.6, np.asarray(fs.driver_mesh.faces), DRIVER_RGB, 0.35, False))
                    if t < 0.95:
                        arrows.append((fs.origin_xyz + fs.axis_dir * 34.0, fs.origin_xyz + fs.axis_dir * 3.0, "#059669"))

            prog = (s_idx + t) / max(1, total_steps)
            frame_img = _render_scene_frame(
                mesh_items=items,
                arrows=arrows,
                cam_target=cam_target,
                cam_yaw=cam_yaw,
                cam_pitch=cam_pitch,
                cam_half_span=cam_span,
                title=title,
                subtitle=subtitle,
                badge=badge,
                badge_color=badge_col,
                progress_frac=prog,
                width_px=width_px,
                height_px=height_px,
            )
            if out_gif:
                gif_frames.append(frame_img)
            if fi == story_t_idx:
                storyboard_panels.append(frame_img)

        # Update installed state AFTER completing this step
        if is_bench:
            if step["kind"] == "part":
                bench_installed_parts[sub_key].update(step["bodies"])
            else:
                for fn in step["fastener_names"]:
                    bench_installed_fasteners[sub_key].append(fastener_map[fn])
        else:
            if step["kind"] == "part":
                scope_installed_parts.update(step["bodies"])
            else:
                for fn in step["fastener_names"]:
                    scope_installed_fasteners.append(fastener_map[fn])

    # If ANY parts/fasteners are genuinely TRAPPED, render zoomed-in CRIMSON DIAGNOSTIC CALLOUT panels!
    for tr in plan.get("trapped", []):
        if tr.get("kind") != "part":
            continue
        tbodies = [b for b in tr.get("bodies", []) if b in bodies]
        ebodies = [b for b in tr.get("enclosing_bodies", []) if b in bodies]
        if not tbodies:
            continue
        t_items: List[Tuple[np.ndarray, np.ndarray, Tuple[float, float, float], float, bool]] = []
        for eb in ebodies:
            v, f = disp_cache[eb]
            t_items.append((v, f, (0.28, 0.44, 0.62), 0.24, False))
        for tb in tbodies:
            v, f = disp_cache[tb]
            t_items.append((v, f, (0.88, 0.14, 0.14), 0.96, True))
        all_vis = tbodies + ebodies
        t_min = np.min([bodies[b].bbox_min for b in all_vis], axis=0)
        t_max = np.max([bodies[b].bbox_max for b in all_vis], axis=0)
        t_center = 0.5 * (t_min + t_max)
        t_span = max(42.0, float(np.max(t_max - t_min)) * 0.72)
        t_yaw = -142.0 if t_center[0] < 0 else -44.0

        diag_markers: List[Tuple[np.ndarray, str]] = []
        diag_summary_bits: List[str] = []
        for dg in tr.get("direction_diagnostics", [])[:4]:
            pt = np.asarray(dg["collision_xyz"], dtype=np.float64)
            lbl = f"{dg['dir']}: {dg['clear_mm']}mm"
            diag_markers.append((pt, lbl))
            diag_summary_bits.append(lbl)

        trap_img = _render_scene_frame(
            mesh_items=t_items,
            arrows=[],
            markers=diag_markers,
            cam_target=t_center,
            cam_yaw=t_yaw,
            cam_pitch=22.0,
            cam_half_span=t_span,
            title=f"TRAPPED PART DETECTED: {tr['name']} inside {', '.join(ebodies) or tr.get('scope', '')}",
            subtitle=f"Blocked all 26 dirs & L-paths ({' | '.join(diag_summary_bits)}) — redesign open servo bay!",
            badge="TRAP ALERT",
            badge_color="#DC2626",
            progress_frac=1.0,
            width_px=width_px,
            height_px=height_px,
        )
        if out_gif:
            for _ in range(8):
                gif_frames.append(trap_img)
        if out_storyboard:
            storyboard_panels.append(trap_img)

    # Add a final FULL-ASSEMBLY HERO SUMMARY frame (auto-framed from world bounding box)
    hero_items: List[Tuple[np.ndarray, np.ndarray, Tuple[float, float, float], float, bool]] = []
    for bn in sorted(stationary):
        v, f = disp_cache[bn]
        hero_items.append((v, f, bodies[bn].color_rgb, 0.42, False))
    for bn in sorted(scope_installed_parts):
        v, f = disp_cache[bn]
        hero_items.append((v, f, bodies[bn].color_rgb, 0.96, False))
    for sf in scope_installed_fasteners:
        if sf.screw_mesh is not None:
            hero_items.append((np.asarray(sf.screw_mesh.vertices), np.asarray(sf.screw_mesh.faces), SEATED_FASTENER_RGB, 0.98, False))

    all_bb_mins = [b.bbox_min for b in bodies.values()]
    all_bb_maxs = [b.bbox_max for b in bodies.values()]
    if all_bb_mins:
        gmin = np.min(np.vstack(all_bb_mins), axis=0)
        gmax = np.max(np.vstack(all_bb_maxs), axis=0)
        hero_target = 0.5 * (gmin + gmax)
        hero_half_span = max(35.0, 0.62 * float(np.linalg.norm(gmax - gmin)))
    else:
        hero_target = np.zeros(3)
        hero_half_span = 100.0

    status_badge = "ASSEMBLED" if plan["assembleable"] else "BLOCKED"
    status_col = "#16A34A" if plan["assembleable"] else "#DC2626"
    hero_title = (
        f"COMPLETE ASSEMBLY VERIFIED ({plan['movable_part_count']} parts + {plan['fastener_count']} fasteners)"
        if plan["assembleable"]
        else f"DIAGNOSTIC COMPLETE: {len(plan['trapped'])} TRAP(S) DETECTED"
    )
    hero_sub = (
        f"{plan['total_steps']} steps  |  {plan['bench_subassembly_count']} bench sub-assemblies  |  0 collisions  |  0 trapped parts"
        if plan["assembleable"]
        else f"Sequence partial ({plan['total_steps']} steps)  |  Trapped: {', '.join(t['name'] for t in plan['trapped'])}"
    )
    hero_img = _render_scene_frame(
        mesh_items=hero_items,
        arrows=[],
        cam_target=hero_target,
        cam_yaw=-52.0,
        cam_pitch=22.0,
        cam_half_span=hero_half_span,
        title=hero_title,
        subtitle=hero_sub,
        badge=status_badge,
        badge_color=status_col,
        progress_frac=1.0,
        width_px=width_px,
        height_px=height_px,
    )
    if out_gif:
        # Dwell on completed hero view at end of GIF loop!
        for _ in range(6):
            gif_frames.append(hero_img)
        out_gif.parent.mkdir(parents=True, exist_ok=True)
        # Quantize cleanly with adaptive palette for crisp small GIF file size
        pal_frames = [im.convert("P", palette=Image.Palette.ADAPTIVE, colors=256) for im in gif_frames]
        durations = [160] * len(pal_frames)
        pal_frames[0].save(
            out_gif,
            save_all=True,
            append_images=pal_frames[1:],
            duration=durations,
            loop=0,
            optimize=True,
        )
        print(f"[Animator] Saved smooth {len(pal_frames)}-frame GIF -> {out_gif} ({out_gif.stat().st_size / 1024:.0f} KB)")

    if out_storyboard:
        storyboard_panels.append(hero_img)
        n_pan = len(storyboard_panels)
        cols = 4 if n_pan >= 9 else 3
        rows = int(math.ceil(n_pan / cols))
        pw, ph = 640, 480
        pad = 14
        header_h = 72
        canvas = Image.new("RGB", (cols * pw + (cols + 1) * pad, rows * ph + (rows + 1) * pad + header_h), (241, 245, 249))

        # Draw banner header using matplotlib text rasterized cleanly
        fig_h = plt.figure(figsize=(canvas.width / 100.0, header_h / 100.0), dpi=100, facecolor="#0F172A")
        fig_h.text(
            0.018, 0.62,
            f"AUTOMATED ASSEMBLY INSTRUCTION STORYBOARD — {plan.get('design_name', 'SolidCraft Assembly')}",
            color="white", fontsize=17, fontweight="bold", ha="left", va="center",
        )
        verdict = "PASS: 100% ASSEMBLEABLE (0 TRAPPED)" if plan["assembleable"] else f"FAIL: {len(plan['trapped'])} TRAPPED ITEMS"
        fig_h.text(
            0.018, 0.24,
            f"{verdict}   |   {plan['movable_part_count']} Movable Parts   |   {plan['fastener_count']} Fasteners (40 mm Hex-Driver Checked)   |   {plan['total_steps']} Verified Steps",
            color="#94A3B8" if plan["assembleable"] else "#FCA5A5", fontsize=11.5, ha="left", va="center",
        )
        hb = io.BytesIO()
        fig_h.savefig(hb, format="png", dpi=100, facecolor="#0F172A")
        plt.close(fig_h)
        hb.seek(0)
        canvas.paste(Image.open(hb).convert("RGB").resize((canvas.width, header_h)), (0, 0))

        for idx, pim in enumerate(storyboard_panels):
            r, c = divmod(idx, cols)
            x = pad + c * (pw + pad)
            y = header_h + pad + r * (ph + pad)
            canvas.paste(pim.resize((pw, ph), Image.Resampling.LANCZOS), (x, y))

        out_storyboard.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_storyboard, optimize=True)
        print(f"[Animator] Saved {n_pan}-panel Storyboard PNG -> {out_storyboard} ({canvas.width}x{canvas.height})")

    print(f"[Animator] Visual rendering complete in {time.time() - t0:.2f}s")


# ==============================================================================
# 6. CLI Orchestrator
# ==============================================================================

def run_assembly_planner(
    sc_path: Path,
    manifest_paths: Sequence[Path],
    *,
    plan_config_path: Optional[Path] = None,
    penetration_tol: float = 0.22,
    out_json: Optional[Path] = None,
    out_gif: Optional[Path] = None,
    out_storyboard: Optional[Path] = None,
    width_px: int = 960,
    height_px: int = 720,
    frames_per_step: int = 5,
    no_render: bool = False,
) -> Dict[str, Any]:
    """End-to-end automated assembleability planning + visual instruction generation."""
    t_total = time.time()
    print("=" * 72)
    print(f"AUTOMATED ASSEMBLEABILITY PLANNER: {sc_path.name}")
    print("=" * 72)

    bodies = extract_assembly_meshes(sc_path, penetration_tol=penetration_tol)
    stationary, movable, fasteners, bench_subs, adjustable_axes = load_planner_inputs(
        bodies, manifest_paths, plan_config_path=plan_config_path,
    )
    print(f"[Setup] Stationary={len(stationary)} | Movable={len(movable)} | "
          f"BenchSubAsms={len(bench_subs)} {list(bench_subs.keys())} | Fasteners={len(fasteners)}")

    collider = CollisionEngine(bodies, penetration_tol=penetration_tol)
    planner = AssemblyPlanner(collider)
    plan = planner.plan_full_assembly(stationary, movable, fasteners, bench_subs, adjustable_axes)
    plan["design_name"] = sc_path.stem
    plan["target_sc"] = str(sc_path)
    plan["penetration_tol_mm"] = penetration_tol

    # Tool-aware ergonomic & torque audit (drill vs. bit extension vs. right-angle ratchet vs. L-key)
    try:
        from env_core.assembleability import audit_fastener_assembleability, build_assembleability_scene
        from env_core.live_viewer import LiveSessionHub
        import os as _os

        obs_meshes = {k: v.mesh for k, v in bodies.items() if v.mesh is not None}
        fastener_dicts = [
            {
                "name": f.name,
                "origin_xyz": f.origin_xyz.tolist(),
                "axis_dir": f.axis_dir.tolist(),
                "head_dia_mm": f.head_dia,
                "size": f"M{int(round(f.shaft_dia))}" if abs(f.shaft_dia - round(f.shaft_dia)) < 0.15 else f"M{f.shaft_dia:.1f}",
                "ignore_bodies": list(f.ignore_bodies),
            }
            for f in fasteners
        ]
        if fastener_dicts:
            tool_rep = audit_fastener_assembleability(fastener_dicts, obs_meshes)
            plan["tool_ergonomics"] = tool_rep
            print(
                f"[Tools] Power-tool ready: {tool_rep['power_tool_ready_pct']:.0f}% | "
                f"Ergonomics: {tool_rep['mean_ergonomic_score']:.0f}/100 | Issues={len(tool_rep['issues'])}"
            )
            if not _os.environ.get("VERIMENT_LIVE_DISABLE"):
                asm_scene = build_assembleability_scene(obs_meshes, tool_rep, scene_id=f"asm_{sc_path.stem}")
                LiveSessionHub().publish_scene3d(
                    f"asm_{sc_path.stem}",
                    f"Assembly · {sc_path.stem}",
                    asm_scene,
                    badge=f"{tool_rep['power_tool_ready_pct']:.0f}% power",
                    status="ready",
                )
    except Exception:
        pass

    print(f"\n[Planner] {'100% ASSEMBLEABLE' if plan['assembleable'] else 'BLOCKED / TRAPPED'} "
          f"({plan['elapsed_s']}s) | Steps={plan['total_steps']} | Trapped={len(plan['trapped'])}")
    for st in plan["steps"]:
        prep = f"  [Prep: {st['prep_label']}]" if st.get("prep_state") not in (None, "nominal", "bench") else ""
        print(f"  Step {st['step_num']:2d} [{st['phase']:10s}] {st['label']}{prep}")
    for tr in plan["trapped"]:
        print(f"  !! TRAPPED ({tr['kind']}): {tr['name']} — {tr['reason']}")
        if tr.get("blockers"):
            print(f"       blockers: {tr['blockers']}")
        if tr.get("direction_diagnostics"):
            print(f"       dirs: {tr['direction_diagnostics'][:4]}")

    if not no_render and (out_gif is not None or out_storyboard is not None):
        render_visual_instructions(
            plan,
            bodies,
            stationary,
            fasteners,
            out_gif=out_gif,
            out_storyboard=out_storyboard,
            width_px=width_px,
            height_px=height_px,
            frames_per_step=frames_per_step,
        )

    plan["total_elapsed_s"] = round(time.time() - t_total, 2)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        # Strip verbose per-step present_after_install lists to keep report compact & readable
        report_clean = dict(plan)
        report_clean["steps"] = [
            {k: v for k, v in st.items() if k not in ("present_after_install", "installed_before")}
            for st in plan["steps"]
        ]
        out_json.write_text(json.dumps(report_clean, indent=2), encoding="utf-8")
        print(f"[Report] Saved assembly plan JSON -> {out_json}")

    print("=" * 72)
    print(f"DONE in {plan['total_elapsed_s']}s -> {'PASS (ASSEMBLEABLE)' if plan['assembleable'] else 'FAIL (TRAPPED)'}")
    print("=" * 72)
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Automated Assembleability Planner & Visual Assembly Instruction Animator",
    )
    parser.add_argument("target_sc", type=Path, help="Path to bottom-up SolidCraft assembly .sc file")
    parser.add_argument("--manifest", type=Path, nargs="*", default=[], help="1+ manifest JSON files (fasteners/slew)")
    parser.add_argument("--plan-config", type=Path, default=None, help="Optional dedicated assembly planner JSON config")
    parser.add_argument("--tol-mm", type=float, default=0.22, help="Narrow-phase penetration tolerance in mm (default: 0.22)")
    parser.add_argument("--out-json", type=Path, default=None, help="Output assembly plan JSON report path")
    parser.add_argument("--out-gif", type=Path, default=None, help="Output animated assembly instructions .gif path")
    parser.add_argument("--out-storyboard", type=Path, default=None, help="Output multi-panel storyboard .png path")
    parser.add_argument("--gif-width", type=int, default=800, help="Animation frame width in px (default: 800)")
    parser.add_argument("--gif-height", type=int, default=600, help="Animation frame height in px (default: 600)")
    parser.add_argument("--frames-per-step", type=int, default=3, help="Interpolated frames per assembly step (default: 3)")
    parser.add_argument("--no-render", action="store_true", help="Skip GIF and storyboard rendering")
    parser.add_argument("--no-fail-exit", action="store_true", help="Always exit 0 after writing report/visuals even if traps are found")
    args = parser.parse_args()

    plan = run_assembly_planner(
        args.target_sc.resolve(),
        [m.resolve() for m in args.manifest],
        plan_config_path=args.plan_config.resolve() if args.plan_config else None,
        penetration_tol=args.tol_mm,
        out_json=args.out_json,
        out_gif=args.out_gif,
        out_storyboard=args.out_storyboard,
        width_px=args.gif_width,
        height_px=args.gif_height,
        frames_per_step=args.frames_per_step,
        no_render=args.no_render,
    )
    sys.exit(0 if (plan["assembleable"] or args.no_fail_exit) else 1)


if __name__ == "__main__":
    main()
