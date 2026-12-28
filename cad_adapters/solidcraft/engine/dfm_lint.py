"""B-Rep DFM, Hole-Ligament, Thin-Neck, Fillet-Continuity & Mating-Corner Linter (`antigravity_cad.dfm_lint`).

Directly audits any SolidCraft 0.49.1+ `.sc` part or assembly using exact `model.faces`,
`model.edges`, and `model.mesh` B-Rep topology + pure-NumPy/SciPy solid-angle winding numbers
(ZERO `rtree` / `shapely` dependencies — works cleanly even on non-watertight B-Rep tessellations!).

Six Automated DFM Checks + Isolated 4-View Studio Sheet Visual Report:
  Check 1 — Breached / Thin-Ligament Hole & Slot Detector (`HOLE_BREACHED`, `THIN_HOLE_WALL`)
            Detects circular holes, counterbores, and stadium slots whose perimeter wall breaks
            into open air (< 360 deg enclosed material) or falls below radial wall thresholds
            (< 1.5 mm clearance, < 2.2 mm direct-tap M3 Ø2.8 mm).
  Check 2 — Structural Thin-Neck / Cross-Section Bottleneck Detector (`THIN_STRUCTURAL_NECK`)
            Slices along X, Y, Z to find BOTH global cross-sectional bottlenecks bridging two
            major sub-volumes AND 2D morphological pinch-points / single-point corner joins.
  Check 3 — Interior-First Fillet & Edge-Continuity Audit (`UNFILLETED_INTERIOR_CORNER`,
            `INCONSISTENT_PARTIAL_FILLET`, `CHAMFER_CHAIN_BREAK`, `PINCHED_FILLET_JUNCTION`,
            `SHARP_EXTERIOR_EDGE`)
            Uses exact SolidCraft `faceA|faceB` topology + `:blend(`/`:chamfer(` tags to catch
            sharp concave interior stress risers, abrupt partial-fillet/chamfer breaks, and
            pinched concave junctions.
  Check 4 — FDM Printability & Overhang Audit (`UNSUPPORTED_OVERHANG`)
            Evaluates bed contact area and >45-deg downward overhang area (smartly excluding
            <=12 mm FDM-bridgeable spans & horizontal screw holes) across candidate bed normals
            (including top-3 largest non-axis planar face normals for tilted brackets/gears).
  Check 5 — Multi-Body Mating Corner Radius Match (`MATING_CORNER_MISMATCH`)
            Detects flush/clamped mating parts where one has a rounded exterior corner and the
            mating part has an unmatched protruding sharp corner.
  Check 6 — Clean-Boolean Slivers, Hole-Fillet Collisions & Dead-End Concave Fillets
            (`SLIVER_STEP_ARTIFACT`, `HOLE_FILLET_COLLISION`, `DEAD_END_CONCAVE_FILLET`)
            Catches poking-through additive rib ears, skinny step strips, counterbores
            crowding/clipping interior fillets, and incomplete dead-end concave fillets.
  Visual  — Isolated Per-Part "Studio Sheet" + Worst Thin-Neck Cross-Section Heatmap PNG
            with numbered red callout markers pinpointing every defect in 3D & 2D.

CLI Usage:
  python -m antigravity_cad.dfm_lint <target.sc>
      [--bodies PartA,PartB]
      [--exclude-bodies Host_Frame,COTS_Servo]
      [--include-gears]
      [--bed-normal auto|0,0,-1|1,0,0|...]
      [--slice-step 2.0]
      [--min-neck-area 60.0]
      [--min-wall-clear 1.5]
      [--min-wall-tap 2.2]
      [--out-json dfm_report.json]
      [--out-png dfm_audit.png]
      [--out-dir dfm_sheets]
      [--no-fail-exit]

Exit code: 0 if no CRITICAL/FAIL defects (or `--no-fail-exit`), 1 if any CRITICAL/FAIL defect found.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import math
import os
import sys
import tempfile
import threading
import time
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree
import trimesh

try:
    import cv2  # type: ignore[import-not-found]
    _HAS_CV2 = True
except Exception:
    cv2 = None  # type: ignore[assignment]
    _HAS_CV2 = False

from . import sc_client as SC


def _import_matplotlib():
    """Lazy-import matplotlib only when rendering PNG studio sheets so headless CLI linting has zero GUI/plot deps."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, FancyBboxPatch
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    return plt, Circle, FancyBboxPatch, Poly3DCollection

# Reference/excluded body names skipped when auditing an assembly with --bodies omitted
# (configured per-run via `--exclude-bodies`; any body starting with `Ref_` is also skipped).
DEFAULT_EXCLUDE_BODIES: set[str] = set()

SEVERITY_RANK = {"CRITICAL": 3, "FAIL": 2, "WARN": 1, "INFO": 0}


# ==============================================================================
# Pure-NumPy Exact Solid-Angle Winding Number & Mesh Helpers (Zero rtree/shapely!)
# ==============================================================================

def _norm(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else np.zeros_like(v)


def _ortho_basis(axis: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    ax = _norm(np.asarray(axis, dtype=np.float64))
    ref = np.array([1.0, 0.0, 0.0]) if abs(ax[0]) < 0.85 else np.array([0.0, 1.0, 0.0])
    u = _norm(np.cross(ax, ref))
    v = _norm(np.cross(ax, u))
    return u, v


class WindingTester:
    """Blazing-fast pure-NumPy 3-axis CSR grid-binned ray-parity point-in-mesh oracle.

    Zero `rtree`/`shapely` needed, ~500x faster than brute-force solid angle, and 100% immune
    to non-watertight B-Rep tessellation edge seams. Uses contiguous CSR triangle arrays,
    pre-multiplied barycentric edge factors, degenerate-triangle culling, lazy 3rd-axis
    tie-breaking (exact majority vote of 3 axes), and vectorized multi-cell grid construction.
    """

    _AXES_SPEC: Tuple[Tuple[int, int, int, float, float], ...] = (
        (2, 0, 1, 1.137e-4, 2.719e-4),
        (0, 1, 2, 1.931e-4, -1.417e-4),
        (1, 2, 0, -2.113e-4, 1.619e-4),
    )

    def __init__(self, vertices: np.ndarray, faces: np.ndarray, *, grid_n: Optional[int] = None) -> None:
        self.V = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
        self.F = np.asarray(faces, dtype=np.int32).reshape(-1, 3)
        self._lock = threading.Lock()
        self._grids: List[Optional[Dict[str, Any]]] = [None, None, None]
        self._axis_order: List[int] = [0, 1, 2]
        if len(self.V) == 0 or len(self.F) == 0:
            self.grid_n = int(grid_n) if grid_n is not None else 28
            self.A = np.zeros((0, 3), dtype=np.float64)
            self.B = np.zeros((0, 3), dtype=np.float64)
            self.C = np.zeros((0, 3), dtype=np.float64)
            self.bbox_min = np.zeros(3, dtype=np.float64)
            self.bbox_max = np.zeros(3, dtype=np.float64)
            self._tri_min = np.zeros((0, 3), dtype=np.float64)
            self._tri_max = np.zeros((0, 3), dtype=np.float64)
            self._grids = []
            return

        if grid_n is None:
            self.grid_n = min(64, max(32, int(round(math.sqrt(max(1, len(self.F)) / 3.0)))))
        else:
            self.grid_n = int(grid_n)

        self.A = self.V[self.F[:, 0]]
        self.B = self.V[self.F[:, 1]]
        self.C = self.V[self.F[:, 2]]
        self._e1 = self.B - self.A
        self._e2 = self.C - self.A
        self.bbox_min = self.V.min(axis=0)
        self.bbox_max = self.V.max(axis=0)
        self._tri_min = np.minimum(np.minimum(self.A, self.B), self.C)
        self._tri_max = np.maximum(np.maximum(self.A, self.B), self.C)

        # Rank the 3 ray axes by valid non-degenerate triangle count so the two sparsest
        # grids answer majority-vote queries and the 3rd grid is built lazily only on ties!
        self._dets: List[np.ndarray] = []
        valid_counts: List[Tuple[int, int]] = []
        for idx_ax, (ray_ax, u_ax, v_ax, _, _) in enumerate(self._AXES_SPEC):
            det = self._e1[:, u_ax] * self._e2[:, v_ax] - self._e1[:, v_ax] * self._e2[:, u_ax]
            self._dets.append(det)
            valid_counts.append((int(np.count_nonzero(np.abs(det) > 1e-12)), idx_ax))
        valid_counts.sort()
        self._axis_order = [idx_ax for _, idx_ax in valid_counts]

        # Build the two primary grids eagerly; defer 3rd tie-breaker grid until needed.
        self._grids[self._axis_order[0]] = self._build_grid(self._axis_order[0])
        self._grids[self._axis_order[1]] = self._build_grid(self._axis_order[1])

    def _build_grid(self, spec_idx: int) -> Dict[str, Any]:
        ray_ax, u_ax, v_ax, ju, jv = self._AXES_SPEC[spec_idx]
        gn = self.grid_n
        n_cells = gn * gn
        det_full = self._dets[spec_idx]
        valid = np.abs(det_full) > 1e-12

        u0 = float(self.bbox_min[u_ax]) - 1e-2
        u1 = float(self.bbox_max[u_ax]) + 1e-2
        v0 = float(self.bbox_min[v_ax]) - 1e-2
        v1 = float(self.bbox_max[v_ax]) + 1e-2
        du = max(1e-6, (u1 - u0) / gn)
        dv = max(1e-6, (v1 - v0) / gn)
        inv_du = 1.0 / du
        inv_dv = 1.0 / dv

        if not np.any(valid):
            empty_f = np.empty(0, dtype=np.float64)
            z_i32 = np.zeros(n_cells, dtype=np.int32)
            return {
                "ray_ax": ray_ax, "u_ax": u_ax, "v_ax": v_ax, "ju": ju, "jv": jv,
                "u0": u0, "v0": v0, "inv_du": inv_du, "inv_dv": inv_dv,
                "cell_starts": z_i32, "cell_ends": z_i32,
                "cell_rmax": np.full(n_cells, -np.inf, dtype=np.float64),
                "c_Au": empty_f, "c_Av": empty_f, "c_Ar": empty_f,
                "c_e1r": empty_f, "c_e2r": empty_f,
                "c_e2v_id": empty_f, "c_e2u_id": empty_f,
                "c_e1u_id": empty_f, "c_e1v_id": empty_f,
                "c_rmax": empty_f,
            }

        v_idx = np.nonzero(valid)[0]
        Au = self.A[v_idx, u_ax]
        Av = self.A[v_idx, v_ax]
        Ar = self.A[v_idx, ray_ax]
        e1u = self._e1[v_idx, u_ax]
        e1v = self._e1[v_idx, v_ax]
        e1r = self._e1[v_idx, ray_ax]
        e2u = self._e2[v_idx, u_ax]
        e2v = self._e2[v_idx, v_ax]
        e2r = self._e2[v_idx, ray_ax]
        inv_det = 1.0 / det_full[v_idx]
        e2v_id = e2v * inv_det
        e2u_id = e2u * inv_det
        e1u_id = e1u * inv_det
        e1v_id = e1v * inv_det
        rmax_v = self._tri_max[v_idx, ray_ax]

        iu0 = np.clip(np.floor((self._tri_min[v_idx, u_ax] - u0) * inv_du).astype(np.int32), 0, gn - 1)
        iu1 = np.clip(np.floor((self._tri_max[v_idx, u_ax] - u0) * inv_du).astype(np.int32), 0, gn - 1)
        iv0 = np.clip(np.floor((self._tri_min[v_idx, v_ax] - v0) * inv_dv).astype(np.int32), 0, gn - 1)
        iv1 = np.clip(np.floor((self._tri_max[v_idx, v_ax] - v0) * inv_dv).astype(np.int32), 0, gn - 1)

        du_cnt = iu1 - iu0 + 1
        dv_cnt = iv1 - iv0 + 1
        single_mask = (du_cnt == 1) & (dv_cnt == 1)
        cid_parts: List[np.ndarray] = []
        tri_parts: List[np.ndarray] = []

        if np.any(single_mask):
            s_idx = np.nonzero(single_mask)[0].astype(np.int32)
            cid_parts.append(iv0[s_idx] * gn + iu0[s_idx])
            tri_parts.append(s_idx)

        multi_idx = np.nonzero(~single_mask)[0].astype(np.int32)
        if len(multi_idx) > 0:
            m_du = du_cnt[multi_idx]
            m_dv = dv_cnt[multi_idx]
            n_per = (m_du * m_dv).astype(np.int32)
            total_m = int(np.sum(n_per))
            if total_m > 0:
                m_tris = np.repeat(multi_idx, n_per)
                cum = np.cumsum(n_per, dtype=np.int32)
                local_off = np.arange(total_m, dtype=np.int32) - np.repeat(cum - n_per, n_per)
                rep_du = np.repeat(m_du, n_per)
                local_iv = local_off // rep_du
                local_iu = local_off - local_iv * rep_du
                m_cids = (np.repeat(iv0[multi_idx], n_per) + local_iv) * gn + (np.repeat(iu0[multi_idx], n_per) + local_iu)
                cid_parts.append(m_cids)
                tri_parts.append(m_tris)

        all_cids = np.concatenate(cid_parts) if len(cid_parts) > 1 else cid_parts[0]
        all_tris = np.concatenate(tri_parts) if len(tri_parts) > 1 else tri_parts[0]

        ord_c = np.argsort(all_cids)
        stris = all_tris[ord_c]
        counts = np.bincount(all_cids, minlength=n_cells).astype(np.int32)
        cell_ends = np.cumsum(counts, dtype=np.int32)
        cell_starts = cell_ends - counts

        c_rmax = rmax_v[stris]
        cell_rmax = np.full(n_cells, -np.inf, dtype=np.float64)
        nonempty = np.nonzero(counts > 0)[0]
        if len(nonempty) > 0:
            cell_rmax[nonempty] = np.maximum.reduceat(c_rmax, cell_starts[nonempty])

        return {
            "ray_ax": ray_ax, "u_ax": u_ax, "v_ax": v_ax, "ju": ju, "jv": jv,
            "u0": u0, "v0": v0, "inv_du": inv_du, "inv_dv": inv_dv,
            "cell_starts": cell_starts, "cell_ends": cell_ends,
            "cell_rmax": cell_rmax,
            "c_Au": Au[stris], "c_Av": Av[stris], "c_Ar": Ar[stris],
            "c_e1r": e1r[stris], "c_e2r": e2r[stris],
            "c_e2v_id": e2v_id[stris], "c_e2u_id": e2u_id[stris],
            "c_e1u_id": e1u_id[stris], "c_e1v_id": e1v_id[stris],
            "c_rmax": c_rmax,
        }

    def _get_grid(self, spec_idx: int) -> Dict[str, Any]:
        g = self._grids[spec_idx]
        if g is not None:
            return g
        with self._lock:
            g = self._grids[spec_idx]
            if g is None:
                g = self._build_grid(spec_idx)
                self._grids[spec_idx] = g
            return g

    def _ray_parity_axis(self, pts: np.ndarray, g: Dict[str, Any], jitter_u: float, jitter_v: float) -> np.ndarray:
        """Zero-loop vectorized ray-parity along +ray_ax using contiguous CSR triangle arrays."""
        n = len(pts)
        gn = self.grid_n
        cell_starts = g["cell_starts"]
        cell_ends = g["cell_ends"]
        cell_rmax = g["cell_rmax"]
        c_Au, c_Av, c_Ar = g["c_Au"], g["c_Av"], g["c_Ar"]
        c_e1r, c_e2r = g["c_e1r"], g["c_e2r"]
        c_e2v_id, c_e2u_id = g["c_e2v_id"], g["c_e2u_id"]
        c_e1u_id, c_e1v_id = g["c_e1u_id"], g["c_e1v_id"]
        c_rmax = g["c_rmax"]

        # Fast path for single-point queries
        if n == 1:
            pu0 = float(pts[0, g["u_ax"]]) + jitter_u
            pv0 = float(pts[0, g["v_ax"]]) + jitter_v
            pr0 = float(pts[0, g["ray_ax"]])
            iu0 = int(math.floor((pu0 - g["u0"]) * g["inv_du"]))
            iv0 = int(math.floor((pv0 - g["v0"]) * g["inv_dv"]))
            iu0 = 0 if iu0 < 0 else (gn - 1 if iu0 >= gn else iu0)
            iv0 = 0 if iv0 < 0 else (gn - 1 if iv0 >= gn else iv0)
            uc = iv0 * gn + iu0
            cs = int(cell_starts[uc])
            ce = int(cell_ends[uc])
            if cs == ce or pr0 >= float(cell_rmax[uc]):
                return np.zeros(1, dtype=bool)
            du = pu0 - c_Au[cs:ce]
            dv = pv0 - c_Av[cs:ce]
            alpha = du * c_e2v_id[cs:ce] - dv * c_e2u_id[cs:ce]
            ti = np.nonzero((alpha >= 0.0) & (alpha <= 1.0))[0]
            if len(ti) == 0:
                return np.zeros(1, dtype=bool)
            a = alpha[ti]
            ati = cs + ti
            b = c_e1u_id[ati] * dv[ti] - c_e1v_id[ati] * du[ti]
            ok = (b >= 0.0) & (a + b <= 1.0)
            if not np.any(ok):
                return np.zeros(1, dtype=bool)
            ati_ok = ati[ok]
            r_hit = c_Ar[ati_ok] + a[ok] * c_e1r[ati_ok] + b[ok] * c_e2r[ati_ok]
            return np.array([(int(np.count_nonzero(r_hit > pr0)) & 1) == 1], dtype=bool)

        pu = pts[:, g["u_ax"]] + jitter_u
        pv = pts[:, g["v_ax"]] + jitter_v
        pr = pts[:, g["ray_ax"]]

        iu = np.clip(np.floor((pu - g["u0"]) * g["inv_du"]).astype(np.int32), 0, gn - 1)
        iv = np.clip(np.floor((pv - g["v0"]) * g["inv_dv"]).astype(np.int32), 0, gn - 1)
        cid = iv * gn + iu

        deg = cell_ends[cid] - cell_starts[cid]
        active = (deg > 0) & (pr < cell_rmax[cid])
        if not np.any(active):
            return np.zeros(n, dtype=bool)

        act_p = np.nonzero(active)[0].astype(np.int32)
        act_deg = deg[act_p]
        act_cs = cell_starts[cid[act_p]]

        # Fully vectorized flat pair expansion in cache-friendly chunks (zero Python cell loops, releases GIL!)
        cum = np.cumsum(act_deg, dtype=np.int64)
        n_act = len(act_p)
        counts = np.zeros(n, dtype=np.int32)
        chunk_pairs = 300_000
        s_i = 0
        while s_i < n_act:
            base_cum = int(cum[s_i - 1]) if s_i > 0 else 0
            e_i = int(np.searchsorted(cum, base_cum + chunk_pairs, side="right"))
            if e_i <= s_i:
                e_i = s_i + 1
            sub_p = act_p[s_i:e_i]
            sub_deg = act_deg[s_i:e_i]
            sub_cs = act_cs[s_i:e_i]
            sub_cum = np.cumsum(sub_deg, dtype=np.int32)
            m = int(sub_cum[-1])

            p_idx = np.repeat(sub_p, sub_deg)
            t_idx = np.repeat(sub_cs, sub_deg) + (np.arange(m, dtype=np.int32) - np.repeat(sub_cum - sub_deg, sub_deg))
            du = pu[p_idx] - c_Au[t_idx]
            dv = pv[p_idx] - c_Av[t_idx]
            alpha = du * c_e2v_id[t_idx] - dv * c_e2u_id[t_idx]
            m1 = (alpha >= 0.0) & (alpha <= 1.0)
            if np.any(m1):
                p1 = p_idx[m1]
                t1 = t_idx[m1]
                a1 = alpha[m1]
                b1 = c_e1u_id[t1] * dv[m1] - c_e1v_id[t1] * du[m1]
                m2 = (b1 >= 0.0) & (a1 + b1 <= 1.0)
                if np.any(m2):
                    p2 = p1[m2]
                    t2 = t1[m2]
                    a2 = a1[m2]
                    b2 = b1[m2]
                    r_hit = c_Ar[t2] + a2 * c_e1r[t2] + b2 * c_e2r[t2]
                    pos = r_hit > pr[p2]
                    if np.any(pos):
                        counts += np.bincount(p2[pos], minlength=n)
            s_i = e_i
        return (counts & 1) == 1

    def winding_numbers(self, points: np.ndarray, *, chunk: int = 64) -> np.ndarray:
        """Fast 3-axis majority-vote inside oracle returning 1.0 (inside) or 0.0 (outside)."""
        return self.contains(points).astype(np.float32)

    def contains(self, points: np.ndarray, *, threshold: float = 0.5) -> np.ndarray:
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        n = len(pts)
        if n == 0 or not self._grids:
            return np.zeros((n,), dtype=bool)
        pad = 1e-3
        in_box = np.all((pts >= self.bbox_min - pad) & (pts <= self.bbox_max + pad), axis=1)
        out = np.zeros(n, dtype=bool)
        idx = np.nonzero(in_box)[0]
        if len(idx) == 0:
            return out

        sub = pts[idx]
        # Exact 3-axis majority vote: evaluate the 2 sparsest axes first; only evaluate the
        # 3rd axis on the rare points where v0 != v1 (100% mathematically identical to (v0+v1+v2)>=2!).
        g0 = self._get_grid(self._axis_order[0])
        g1 = self._get_grid(self._axis_order[1])
        v0 = self._ray_parity_axis(sub, g0, g0["ju"], g0["jv"])
        v1 = self._ray_parity_axis(sub, g1, g1["ju"], g1["jv"])
        dis = np.nonzero(v0 != v1)[0]
        if len(dis) == 0:
            out[idx] = v0
            return out
        res = v0.copy()
        g2 = self._get_grid(self._axis_order[2])
        res[dis] = self._ray_parity_axis(sub[dis], g2, g2["ju"], g2["jv"])
        out[idx] = res
        return out


def _split_edge_faces(edge_name: str) -> Tuple[str, str]:
    """Parse SolidCraft `edge.name` = '<faceA>|<faceB>' cleanly even with nested `blend(A|B)`!"""
    depth = 0
    for i, ch in enumerate(edge_name):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif ch == "|" and depth == 0:
            return edge_name[:i], edge_name[i + 1 :]
    return edge_name, ""


def _feature_prefix(face_name: str) -> str:
    """Extract leading feature ID (e.g. 'F48' from 'F48:side:a2#[F48:side:l1]')."""
    return face_name.split(":", 1)[0]


def _is_gear_body_name(name: str) -> bool:
    low = name.lower()
    return ("gear" in low) or ("pinion" in low)


def _is_ref_body_name(name: str, exclude_bodies: Optional[Sequence[str]] = None) -> bool:
    if name.lower().startswith("ref_"):
        return True
    excl = exclude_bodies if exclude_bodies is not None else DEFAULT_EXCLUDE_BODIES
    for ref in excl:
        if name == ref or name.startswith(ref + " ("):
            return True
    return False


# ==============================================================================
# Single-Shot SolidCraft B-Rep Extraction
# ==============================================================================

_STL_BIN_DTYPE = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])


def _load_stl_fast(stl_path: Path) -> Tuple[np.ndarray, np.ndarray]:
    """Fast binary STL reader (skips trimesh vertex-welding overhead) with trimesh fallback for ASCII STL."""
    raw = stl_path.read_bytes()
    if len(raw) >= 84:
        n_tri = struct.unpack_from("<I", raw, 80)[0]
        if len(raw) == 84 + n_tri * 50:
            if n_tri == 0:
                return np.zeros((0, 3), dtype=np.float64), np.zeros((0, 3), dtype=np.int32)
            arr = np.frombuffer(raw, dtype=_STL_BIN_DTYPE, offset=84, count=n_tri)
            V = np.ascontiguousarray(arr["v"].reshape(-1, 3), dtype=np.float64)
            F = np.arange(n_tri * 3, dtype=np.int32).reshape(n_tri, 3)
            return V, F
    mesh = trimesh.load(str(stl_path), force="mesh", process=False)
    V = np.asarray(mesh.vertices, dtype=np.float64).reshape(-1, 3)
    F = np.asarray(mesh.faces, dtype=np.int32).reshape(-1, 3)
    return V, F


def extract_brep_data(
    sc_path: Path,
    *,
    requested_bodies: Optional[Sequence[str]] = None,
    exclude_bodies: Optional[Sequence[str]] = None,
    include_gears: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Extract `model.faces`, `model.edges`, `model.mesh`, and bbox for all target bodies in 1-2 CLI calls."""
    # Step 1: Discover available bodies via `inspect.measure`
    meas_res = SC.run_script([SC.cmd("inspect.measure")], in_file=sc_path, results=True, param_check="strict")
    meas = meas_res[0] if isinstance(meas_res, list) else meas_res
    all_bodies_info = {b["name"]: b for b in (meas.get("bodies") or [])}
    all_names = list(all_bodies_info.keys())

    if requested_bodies:
        targets: List[str] = []
        for req in requested_bodies:
            if req in all_bodies_info:
                targets.append(req)
            else:
                matches = [n for n in all_names if req.lower() in n.lower()]
                if matches:
                    targets.extend(matches)
                else:
                    print(f"[WARN] Requested body {req!r} not found in {sc_path.name}; available: {all_names}")
        targets = list(dict.fromkeys(targets))
    else:
        targets = []
        for n in all_names:
            if _is_ref_body_name(n, exclude_bodies):
                continue
            if not include_gears and _is_gear_body_name(n):
                continue
            targets.append(n)
        if not targets:
            targets = list(all_names)

    if not targets:
        raise RuntimeError(f"No auditable bodies found in {sc_path}")

    # Step 2: Fetch faces + edges + binary STL mesh for ALL target bodies in ONE single SolidCraft invocation!
    # Using batched `file.export` STL avoids SolidCraft's 16,384-triangle JSON `model.mesh` transfer cap on curved/lofted parts!
    out: Dict[str, Dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cmds: List[SC.Cmd] = []
        stl_paths: List[Path] = []
        for idx, bn in enumerate(targets):
            stl_p = td_path / f"body_{idx}.stl"
            stl_paths.append(stl_p)
            cmds.append(SC.cmd("model.faces", body=bn))
            cmds.append(SC.cmd("model.edges", body=bn))
            cmds.append(SC.cmd("file.export", path=str(stl_p), bodies=[bn]))

        res = SC.run_script(cmds, in_file=sc_path, results=True, param_check="strict", timeout=240)
        for i, bn in enumerate(targets):
            f_res = res[3 * i]
            e_res = res[3 * i + 1]
            V, F = _load_stl_fast(stl_paths[i])
            out[bn] = {
                "name": bn,
                "measure": all_bodies_info[bn],
                "faces": f_res.get("faces") or [],
                "edges": e_res.get("edges") or [],
                "vertices": V,
                "triangles": F,
                "is_gear": _is_gear_body_name(bn),
            }
    return out


def _classify_faces_geometric(
    faces: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, str], Dict[str, List[Dict[str, Any]]]]:
    """Classify every face purely geometrically into {'blend', 'chamfer', 'plane', 'cyl', 'other'}.

    Works IDENTICALLY on native `.sc` parts (which carry `:blend(` / `:chamfer(` tags),
    linked assemblies `asm_*.sc` (where SolidCraft anonymizes linked face names to `F18:face_N`),
    and imported STEP files like `Fridge_Bracket.step`!
    """
    face_by_name = {f["name"]: f for f in faces}
    edges_by_face: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for e in edges:
        fa, fb = _split_edge_faces(e["name"])
        if fa:
            edges_by_face[fa].append(e)
        if fb:
            edges_by_face[fb].append(e)

    kinds: Dict[str, str] = {}
    for f in faces:
        nm = f["name"]
        if ":blend(" in nm:
            kinds[nm] = "blend"
            continue
        if ":chamfer(" in nm:
            kinds[nm] = "chamfer"
            continue

        cyl = f.get("cylinder")
        pnorm = f.get("plane_normal")
        area = float(f.get("area", 0.0))

        # Torus / sphere / freeform corner blend (non-plane, non-cylinder small surface)
        if cyl is None and pnorm is None:
            kinds[nm] = "blend" if area < 250.0 else "other"
            continue

        if cyl is not None:
            r = float(cyl["radius"])
            ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
            org = np.asarray(cyl["origin"], dtype=np.float64)
            f_edges = edges_by_face.get(nm, [])
            s_vals: List[float] = []
            for e in f_edges:
                for key in ("start", "mid", "end"):
                    s_vals.append(float(np.dot(np.asarray(e[key], dtype=np.float64), ax)))
            L = (max(s_vals) - min(s_vals)) if s_vals else 1.0
            area_frac = area / max(1e-6, 2.0 * math.pi * r * max(0.2, L))

            # Inspect adjacent planar faces along axial seam edges
            tangent_planes: List[np.ndarray] = []
            non_tangent_planes = 0
            adj_blends = 0
            for e in f_edges:
                fa, fb = _split_edge_faces(e["name"])
                other_nm = fb if fa == nm else fa
                other_f = face_by_name.get(other_nm)
                if not other_f:
                    continue
                if ":blend(" in other_nm or (other_f.get("plane_normal") is None and other_f.get("cylinder") is None):
                    adj_blends += 1
                e_vec = np.asarray(e["end"], dtype=np.float64) - np.asarray(e["start"], dtype=np.float64)
                elen = float(np.linalg.norm(e_vec))
                if elen < 0.25 or abs(float(np.dot(e_vec / elen, ax))) < 0.88:
                    continue
                if other_f.get("plane_normal") is not None:
                    pn = _norm(np.asarray(other_f["plane_normal"], dtype=np.float64))
                    mid = np.asarray(e["mid"], dtype=np.float64)
                    rv = (mid - org) - float(np.dot(mid - org, ax)) * ax
                    tg = abs(float(np.dot(pn, _norm(rv))))
                    if tg > 0.90:
                        if not any(float(np.dot(pn, q)) > 0.98 for q in tangent_planes):
                            tangent_planes.append(pn)
                    else:
                        non_tangent_planes += 1

            # Pure geometric cylindrical fillet signature:
            #   radius 0.3..10.0 mm, partial arc < 160 deg (area_frac < 0.44),
            #   meets G1-tangent planar wall(s) that are NOT anti-parallel slot walls (dot > -0.94):
            #   - >=2 tangent planes & 0 breach planes, OR
            #   - <=122 deg quarter-cylinder fillet (area_frac <= 0.34) meeting >=1 tangent plane!
            is_fillet = False
            if 0.3 <= r <= 10.0 and area_frac < 0.44:
                has_opposing_slot = any(
                    float(np.dot(tangent_planes[i], tangent_planes[j])) < -0.94
                    for i in range(len(tangent_planes))
                    for j in range(i + 1, len(tangent_planes))
                )
                if not has_opposing_slot:
                    if len(tangent_planes) >= 2 and non_tangent_planes == 0:
                        is_fillet = True
                    elif area_frac <= 0.34 and len(tangent_planes) >= 1 and (non_tangent_planes == 0 or area_frac <= 0.29):
                        is_fillet = True
                    elif len(tangent_planes) == 1 and adj_blends >= 1 and area_frac < 0.34:
                        is_fillet = True
            kinds[nm] = "blend" if is_fillet else "cyl"
            continue

        # Planar face: check if it's a narrow ~45-deg chamfer strip (width <= 2.2 mm between two ~90-deg faces)
        if pnorm is not None:
            kinds[nm] = "plane"
            if area < 160.0:
                pn = _norm(np.asarray(pnorm, dtype=np.float64))
                f_edges = edges_by_face.get(nm, [])
                max_elen = max((float(e.get("length", 0.0)) for e in f_edges), default=0.0)
                est_width = area / max(0.2, max_elen) if max_elen > 0.2 else 99.0
                min_edge_len = 0.6 if est_width <= 1.6 else 2.0
                ang45_neighbors: List[np.ndarray] = []
                for e in f_edges:
                    if float(e.get("length", 0.0)) < min_edge_len:
                        continue
                    fa, fb = _split_edge_faces(e["name"])
                    other_nm = fb if fa == nm else fa
                    other_f = face_by_name.get(other_nm)
                    if other_f and other_f.get("plane_normal") is not None:
                        qn = _norm(np.asarray(other_f["plane_normal"], dtype=np.float64))
                        ang = math.degrees(math.acos(float(np.clip(np.dot(pn, qn), -1.0, 1.0))))
                        if 35.0 <= ang <= 55.0:
                            ang45_neighbors.append(qn)
                if len(ang45_neighbors) >= 2 and est_width <= 2.4:
                    # Two adjacent ~45-deg planes meeting at ~90 deg -> chamfer strip!
                    if any(abs(float(np.dot(ang45_neighbors[i], ang45_neighbors[j]))) < 0.25
                           for i in range(len(ang45_neighbors))
                           for j in range(i + 1, len(ang45_neighbors))):
                        kinds[nm] = "chamfer"
            continue

        kinds[nm] = "other"

    return kinds, edges_by_face


# ==============================================================================
# CHECK 1 — Breached / Thin-Ligament Hole & Slot Detector
# ==============================================================================

def check_holes_and_slots(
    faces: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    tester: WindingTester,
    *,
    face_kinds: Optional[Dict[str, str]] = None,
    edges_by_face: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    min_wall_clear: float = 1.5,
    min_wall_tap: float = 2.2,
    is_gear: bool = False,
) -> Dict[str, Any]:
    """Detect breached (<360 deg enclosed) and thin-ligament circular holes, counterbores & stadium slots."""
    face_by_name = {f["name"]: f for f in faces}
    if face_kinds is None or edges_by_face is None:
        face_kinds, edges_by_face = _classify_faces_geometric(faces, edges)

    # 1A. Collect all non-blend, non-chamfer cylindrical faces with fastener/bore radii (0.8..13.5 mm)
    cand_cyls: List[Dict[str, Any]] = []
    probe_in: List[np.ndarray] = []
    probe_out: List[np.ndarray] = []

    for f in faces:
        cyl = f.get("cylinder")
        if not cyl:
            continue
        nm = f["name"]
        if face_kinds.get(nm) in ("blend", "chamfer"):
            continue
        r = float(cyl["radius"])
        if r < 0.8 or r > 13.5:
            continue
        ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
        org = np.asarray(cyl["origin"], dtype=np.float64)
        pt = np.asarray(f.get("point") or f.get("centroid"), dtype=np.float64)
        rv = (pt - org) - float(np.dot(pt - org, ax)) * ax
        rlen = float(np.linalg.norm(rv))
        if rlen < 1e-4:
            continue
        r_hat = rv / rlen
        eps = min(0.15, 0.2 * r)
        cand_cyls.append({"face": f, "ax": ax, "org": org, "r": r, "pt": pt, "r_hat": r_hat})
        probe_in.append(pt - eps * r_hat)
        probe_out.append(pt + eps * r_hat)

    if not cand_cyls:
        return {"holes_checked": 0, "slots_checked": 0, "defects": [], "details": []}

    # Batch concavity test via exact winding number (1 combined call instead of 2)
    n_cc = len(probe_in)
    wn_both = tester.contains(np.vstack([np.asarray(probe_in, dtype=np.float64), np.asarray(probe_out, dtype=np.float64)]))
    wn_in = wn_both[:n_cc]
    wn_out = wn_both[n_cc:]
    concave_cyls = [
        c for i, c in enumerate(cand_cyls)
        if (not wn_in[i]) and wn_out[i]
    ]
    if not concave_cyls:
        return {"holes_checked": 0, "slots_checked": 0, "defects": [], "details": []}

    # 1B. Group co-axial concave cylinder fragments (same axis, same perp origin, same radius) into Bore Elements
    elements: List[Dict[str, Any]] = []
    for c in concave_cyls:
        ax = c["ax"].copy()
        # Canonicalize axis sign so parallel axes match cleanly
        for k in range(3):
            if abs(ax[k]) > 1e-3:
                if ax[k] < 0:
                    ax = -ax
                break
        org = c["org"]
        org_perp = org - float(np.dot(org, ax)) * ax
        r = c["r"]

        # Compute axial extent [s_min, s_max] from face's incident edges
        f_edges = edges_by_face.get(c["face"]["name"], [])
        s_vals: List[float] = []
        for e in f_edges:
            for key in ("start", "mid", "end"):
                s_vals.append(float(np.dot(np.asarray(e[key], dtype=np.float64), ax)))
        if not s_vals:
            s0 = float(np.dot(c["pt"], ax))
            s_vals = [s0 - 0.5, s0 + 0.5]
        s_lo, s_hi = min(s_vals), max(s_vals)
        if s_hi - s_lo < 0.35:
            continue

        # Merge into existing coaxial overlapping element if exact match
        merged = False
        for el in elements:
            if (
                abs(el["r"] - r) < 0.05
                and abs(float(np.dot(el["ax"], ax))) > 0.998
                and float(np.linalg.norm(el["org_perp"] - org_perp)) < 0.08
                and not (s_hi < el["s_min"] - 0.15 or s_lo > el["s_max"] + 0.15)
            ):
                el["faces"].append(c["face"])
                el["s_min"] = min(el["s_min"], s_lo)
                el["s_max"] = max(el["s_max"], s_hi)
                el["total_area"] += float(c["face"].get("area", 0.0))
                merged = True
                break
        if not merged:
            elements.append({
                "ax": ax,
                "org_perp": org_perp,
                "r": r,
                "s_min": s_lo,
                "s_max": s_hi,
                "faces": [c["face"]],
                "total_area": float(c["face"].get("area", 0.0)),
                "feat": _feature_prefix(c["face"]["name"]),
            })

    # 1C. Filter out 2D sketch-filleted pocket corners (e.g. triangular truss pocket R3.5 corners)
    #     while preserving BOTH stadium slot end-caps AND severely breached holes!
    bore_elements: List[Dict[str, Any]] = []
    for el in elements:
        L = max(1e-3, el["s_max"] - el["s_min"])
        full_area = 2.0 * math.pi * el["r"] * L
        area_frac = el["total_area"] / full_area
        el["area_frac"] = area_frac
        el["length"] = L

        # Gather adjacent planar walls along axial seams (edges roughly parallel to ax)
        adj_planes: List[Tuple[np.ndarray, float]] = []  # (plane_normal, tangency_dot)
        f_names = {f["name"] for f in el["faces"]}
        for fn in f_names:
            for e in edges_by_face.get(fn, []):
                e_vec = np.asarray(e["end"], dtype=np.float64) - np.asarray(e["start"], dtype=np.float64)
                elen = float(np.linalg.norm(e_vec))
                if elen < 0.25:
                    continue
                # Axial seam edge (parallel to cylinder axis)
                if abs(float(np.dot(e_vec / elen, el["ax"]))) < 0.90:
                    continue
                fa, fb = _split_edge_faces(e["name"])
                other_nm = fb if fa == fn else fa
                other_f = face_by_name.get(other_nm)
                if not other_f or not other_f.get("plane_normal"):
                    continue
                pn = _norm(np.asarray(other_f["plane_normal"], dtype=np.float64))
                mid = np.asarray(e["mid"], dtype=np.float64)
                rv = (mid - el["org_perp"]) - float(np.dot(mid - el["org_perp"], el["ax"])) * el["ax"]
                r_hat = _norm(rv)
                tangency = abs(float(np.dot(pn, r_hat)))
                adj_planes.append((pn, tangency))

        # Deduplicate adjacent plane normals
        uniq_planes: List[Tuple[np.ndarray, float]] = []
        for pn, tg in adj_planes:
            if not any(float(np.dot(pn, qn)) > 0.99 for qn, _ in uniq_planes):
                uniq_planes.append((pn, tg))

        # Pocket corner signature (including acute 25°-45° Onshape-Lighten Warren-truss triangle vertices!):
        #   - arc < 208 deg (area_frac < 0.58; standard 90° pocket corner is 0.25, 30° Warren apex is ~0.42..0.52)
        #   - meets TWO tangent planar pocket walls (tangency > 0.90) at NON-parallel angle (dot > -0.95)!
        #   - Notice: a stadium slot has dot(n1, n2) == -1.00 (anti-parallel!), and a breached circular bore
        #     meets the outer housing face at a sharp non-tangent angle (tangency < 0.85, len(non_tangent) >= 1)!
        is_pocket_corner = False
        if area_frac < 0.58 and len(uniq_planes) >= 2:
            tangent_planes = [pn for pn, tg in uniq_planes if tg > 0.90]
            non_tangent = [pn for pn, tg in uniq_planes if tg <= 0.85]
            if len(tangent_planes) >= 2 and len(non_tangent) == 0:
                # Check if ALL pairs of tangent planes are non-anti-parallel (not opposing slot walls)
                has_opposing_slot_walls = False
                for i in range(len(tangent_planes)):
                    for j in range(i + 1, len(tangent_planes)):
                        if float(np.dot(tangent_planes[i], tangent_planes[j])) < -0.95:
                            has_opposing_slot_walls = True
                            break
                if not has_opposing_slot_walls:
                    is_pocket_corner = True

        # Also skip huge non-fastener concave arches/cutouts (e.g. R > 11.8 mm gear/servo cutouts)
        # unless it's a small/medium bore (R <= 11.8 mm)
        if is_pocket_corner:
            continue
        bore_elements.append(el)

    # 1D. Pair parallel opposing Bore Elements into Stadium Slots
    used = [False] * len(bore_elements)
    slots: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    singles: List[Dict[str, Any]] = []

    for i in range(len(bore_elements)):
        if used[i]:
            continue
        ei = bore_elements[i]
        # Full circular holes (area_frac > 0.75) are NEVER stadium-slot semicircular ends!
        if ei["area_frac"] > 0.75:
            used[i] = True
            singles.append(ei)
            continue
        best_j = -1
        best_d = 1e9
        for j in range(i + 1, len(bore_elements)):
            if used[j]:
                continue
            ej = bore_elements[j]
            if ej["area_frac"] > 0.75:
                continue
            if abs(ei["r"] - ej["r"]) > 0.08:
                continue
            if abs(float(np.dot(ei["ax"], ej["ax"]))) < 0.998:
                continue
            # Must overlap axially significantly
            ov = min(ei["s_max"], ej["s_max"]) - max(ei["s_min"], ej["s_min"])
            if ov < 0.5 * min(ei["length"], ej["length"]):
                continue
            # Center-to-center distance in perpendicular plane
            dvec = ej["org_perp"] - ei["org_perp"]
            dvec -= float(np.dot(dvec, ei["ax"])) * ei["ax"]
            dist = float(np.linalg.norm(dvec))
            if 0.6 <= dist <= 16.0 and dist < best_d:
                # Confirm the ENTIRE slot channel (25%, 50%, 75%) between centers is open air!
                s_mid = 0.5 * (max(ei["s_min"], ej["s_min"]) + min(ei["s_max"], ej["s_max"]))
                chord_pts = np.array([
                    (1.0 - t) * ei["org_perp"] + t * ej["org_perp"] + s_mid * ei["ax"]
                    for t in (0.25, 0.50, 0.75)
                ])
                if np.all(tester.winding_numbers(chord_pts) < 0.5):
                    best_d = dist
                    best_j = j
        if best_j >= 0:
            used[i] = True
            used[best_j] = True
            slots.append((ei, bore_elements[best_j]))
        else:
            used[i] = True
            singles.append(ei)

    defects: List[Dict[str, Any]] = []
    details: List[Dict[str, Any]] = []

    # Offsets (mm) for radial wall thickness probing
    dr_grid = np.array([0.35, 0.7, 1.0, 1.3, 1.5, 1.8, 2.0, 2.2, 2.5, 3.0, 3.5, 4.5], dtype=np.float64)

    def _audit_perimeter(
        *,
        kind: str,
        feat: str,
        radius: float,
        axis: np.ndarray,
        s_min: float,
        s_max: float,
        center_3d: np.ndarray,
        base_pts_2d: List[Tuple[np.ndarray, np.ndarray]],  # list of (surface_pt_perp, outward_unit_dir)
        area_frac: float = 1.0,
    ) -> None:
        dia = 2.0 * radius
        # Large horn/cable cutouts (R > 6.5 mm, dia > 13 mm) are not fastener holes:
        # check only whether they're deliberate split collars or skip thin-wall warnings on >13mm bores
        is_large_opening = radius > 6.5
        is_tap_m3 = kind.startswith("circular") and (2.55 <= dia <= 3.00)
        req_wall = min_wall_tap if is_tap_m3 else min_wall_clear

        L = s_max - s_min
        s_stations = [s_min + 0.22 * L, 0.5 * (s_min + s_max), s_max - 0.22 * L] if L >= 1.2 else [0.5 * (s_min + s_max)]

        # Build query tensor: (n_stations, n_angles, n_dr, 3) via vectorized broadcasting
        n_st = len(s_stations)
        n_ang = len(base_pts_2d)
        n_dr = len(dr_grid)
        p0_arr = np.asarray([p[0] for p in base_pts_2d], dtype=np.float64)
        od_arr = np.asarray([p[1] for p in base_pts_2d], dtype=np.float64)
        s_arr = np.asarray(s_stations, dtype=np.float64)[:, None, None, None] * axis[None, None, None, :]
        q_pts = p0_arr[None, :, None, :] + s_arr + dr_grid[None, None, :, None] * od_arr[None, :, None, :]

        inside = tester.contains(q_pts.reshape(-1, 3)).reshape(n_st, n_ang, n_dr)

        # Evaluate at mid-depth AND across stations (an angle is breached if outside at dr=0.35 mm at mid-depth
        # OR outside across >=2 stations!)
        mid_si = n_st // 2
        breached_angles_mid = ~inside[mid_si, :, 0]
        breached_angles_any = np.sum(~inside[:, :, 0], axis=0) >= max(1, (n_st + 1) // 2)
        breached_mask = breached_angles_mid | breached_angles_any
        breached_count = int(np.sum(breached_mask))
        enclosed_pct = round(100.0 * (1.0 - breached_count / max(1, n_ang)), 1)

        # Compute minimum radial wall thickness across all perimeter angles (worst across axial stations)
        # For each (station, angle), find first dr where inside becomes False
        min_wall = float(dr_grid[-1])
        worst_pt = center_3d.copy()
        for si in range(n_st):
            for ai in range(n_ang):
                if not inside[si, ai, 0]:
                    min_wall = 0.0
                    worst_pt = q_pts[si, ai, 0]
                    break
                # First index where solid ends
                outs = np.nonzero(~inside[si, ai, :])[0]
                if len(outs) > 0:
                    k = int(outs[0])
                    # Refine wall thickness between dr_grid[k-1] and dr_grid[k]
                    w_est = float(dr_grid[k - 1]) if k > 0 else 0.0
                    if w_est < min_wall:
                        min_wall = w_est
                        worst_pt = q_pts[si, ai, max(0, k - 1)]

        # Refine exact wall thickness to ~0.1 mm at worst angle if > 0 and < req_wall + 0.5
        if 0.0 < min_wall < req_wall + 0.8:
            # Find the exact (si, ai) matching min_wall
            best_loc = None
            for si in range(n_st):
                for ai in range(n_ang):
                    outs = np.nonzero(~inside[si, ai, :])[0]
                    if len(outs) > 0:
                        k = int(outs[0])
                        w_lo = float(dr_grid[k - 1]) if k > 0 else 0.0
                        if abs(w_lo - min_wall) < 1e-6:
                            best_loc = (si, ai, w_lo, float(dr_grid[k]))
                            break
                if best_loc:
                    break
            if best_loc:
                si, ai, w_lo, w_hi = best_loc
                p0, out_dir = base_pts_2d[ai]
                fine_dr = np.linspace(w_lo, w_hi, 10)
                fine_pts = np.array([p0 + s_stations[si] * axis + d * out_dir for d in fine_dr])
                fine_in = tester.contains(fine_pts)
                f_outs = np.nonzero(~fine_in)[0]
                if len(f_outs) > 0:
                    idx_f = int(f_outs[0])
                    min_wall = float(fine_dr[max(0, idx_f - 1)])
                    worst_pt = fine_pts[idx_f]

        # Check for intentional split-collar slit on clamp gears (large bore R >= 8 mm with tiny ~1.6 mm slit)
        deliberate_split = False
        if is_gear and is_large_opening and breached_count > 0:
            arc_breached_mm = (breached_count / max(1, n_ang)) * (2.0 * math.pi * radius)
            if arc_breached_mm <= 3.5:
                deliberate_split = True

        rec = {
            "kind": kind,
            "feature": feat,
            "diameter_mm": round(dia, 2),
            "depth_mm": round(L, 2),
            "center_xyz": [round(float(c), 2) for c in center_3d],
            "axis": [round(float(c), 3) for c in axis],
            "enclosed_pct": enclosed_pct,
            "min_wall_mm": round(min_wall, 2),
            "required_wall_mm": req_wall,
            "is_direct_tap_m3": is_tap_m3,
            "deliberate_split": deliberate_split,
        }
        details.append(rec)

        if deliberate_split or is_large_opening:
            # Skip large openings (>13 mm dia horn/cable cutouts) unless fastener-sized
            return

        # Open acute Warren-truss pocket corner fillet (< 194° concave arc, R >= 2.5 mm, <= 62% enclosed)
        # is NOT a closed 360° circular fastener bore; breached fastener bores have area_frac >= 0.65 or dia < 5 mm!
        if kind.startswith("circular") and area_frac < 0.54 and enclosed_pct <= 62.0 and dia >= 5.0:
            return

        if breached_count > 0:
            # Compute centroid of breached perimeter points
            b_idx = np.nonzero(breached_mask)[0]
            b_pts = np.array([q_pts[mid_si, bi, 0] for bi in b_idx])
            breach_xyz = b_pts.mean(axis=0)
            defects.append({
                "check": "Check 1: Hole/Slot Ligament",
                "code": "HOLE_BREACHED",
                "severity": "CRITICAL",
                "feature": feat,
                "xyz": [round(float(c), 2) for c in breach_xyz],
                "center_xyz": rec["center_xyz"],
                "diameter_mm": rec["diameter_mm"],
                "enclosed_pct": enclosed_pct,
                "min_wall_mm": 0.0,
                "message": (
                    f"Breached {kind} ({feat}, Ø{dia:.2f} mm, depth {L:.1f} mm): "
                    f"perimeter breaks into open air ({enclosed_pct:.0f}% enclosed) at "
                    f"({breach_xyz[0]:.1f}, {breach_xyz[1]:.1f}, {breach_xyz[2]:.1f})!"
                ),
            })
        elif min_wall < req_wall:
            defects.append({
                "check": "Check 1: Hole/Slot Ligament",
                "code": "THIN_HOLE_WALL",
                "severity": "FAIL",
                "feature": feat,
                "xyz": [round(float(c), 2) for c in worst_pt],
                "center_xyz": rec["center_xyz"],
                "diameter_mm": rec["diameter_mm"],
                "enclosed_pct": 100.0,
                "min_wall_mm": round(min_wall, 2),
                "required_wall_mm": req_wall,
                "message": (
                    f"Thin wall around {kind} ({feat}, Ø{dia:.2f} mm): "
                    f"min radial ligament {min_wall:.2f} mm < {req_wall:.1f} mm "
                    f"({'direct-tap M3' if is_tap_m3 else 'clearance'}) at "
                    f"({worst_pt[0]:.1f}, {worst_pt[1]:.1f}, {worst_pt[2]:.1f})."
                ),
            })

    # Audit every circular hole / counterbore
    for el in singles:
        ax = el["ax"]
        u, v = _ortho_basis(ax)
        r = el["r"]
        base_pts = []
        for deg in range(0, 360, 10):
            rad = math.radians(deg)
            out_dir = math.cos(rad) * u + math.sin(rad) * v
            base_pts.append((el["org_perp"] + r * out_dir, out_dir))
        s_mid = 0.5 * (el["s_min"] + el["s_max"])
        _audit_perimeter(
            kind="circular hole/counterbore",
            feat=el["feat"],
            radius=r,
            axis=ax,
            s_min=el["s_min"],
            s_max=el["s_max"],
            center_3d=el["org_perp"] + s_mid * ax,
            base_pts_2d=base_pts,
            area_frac=float(el.get("area_frac", 1.0)),
        )

    # Audit every stadium slot (BOTH semicircular end-caps + BOTH straight sidewalls!)
    for e1, e2 in slots:
        ax = e1["ax"]
        r = 0.5 * (e1["r"] + e2["r"])
        s_min = max(e1["s_min"], e2["s_min"])
        s_max = min(e1["s_max"], e2["s_max"])
        c1 = e1["org_perp"]
        c2 = e2["org_perp"]
        u_dir = _norm((c2 - c1) - float(np.dot(c2 - c1, ax)) * ax)
        v_dir = _norm(np.cross(ax, u_dir))

        base_pts: List[Tuple[np.ndarray, np.ndarray]] = []
        # Outer 180 deg semicircle on e1 (pointing -u_dir: 90..270 deg)
        for deg in range(90, 271, 12):
            rad = math.radians(deg)
            out_dir = math.cos(rad) * u_dir + math.sin(rad) * v_dir
            base_pts.append((c1 + r * out_dir, out_dir))
        # Outer 180 deg semicircle on e2 (pointing +u_dir: -90..+90 deg)
        for deg in range(-90, 91, 12):
            rad = math.radians(deg)
            out_dir = math.cos(rad) * u_dir + math.sin(rad) * v_dir
            base_pts.append((c2 + r * out_dir, out_dir))
        # Both straight side walls connecting c1 -> c2
        for t in (0.2, 0.5, 0.8):
            cm = (1.0 - t) * c1 + t * c2
            base_pts.append((cm + r * v_dir, v_dir))
            base_pts.append((cm - r * v_dir, -v_dir))

        s_mid = 0.5 * (s_min + s_max)
        _audit_perimeter(
            kind="stadium slot/counterbore",
            feat=e1["feat"],
            radius=r,
            axis=ax,
            s_min=s_min,
            s_max=s_max,
            center_3d=0.5 * (c1 + c2) + s_mid * ax,
            base_pts_2d=base_pts,
        )

    # Sort Check 1 defects: breached counterbores/slots first (largest Ø & worst open breach first!), then thin walls
    defects.sort(key=lambda d: (
        0 if d["code"] == "HOLE_BREACHED" else 1,
        0 if "slot" in d["message"] else 1,
        -float(d.get("diameter_mm", 0.0)),
        float(d.get("enclosed_pct", 100.0)),
    ))
    return {
        "holes_checked": len(singles),
        "slots_checked": len(slots),
        "defects": defects,
        "details": details,
    }


# ==============================================================================
# CHECK 2 — Structural Thin-Neck / Cross-Section Bottleneck Detector
# ==============================================================================

def _rasterize_segments_2d(
    segs_2d: np.ndarray,
    u_min: float,
    v_min: float,
    nu: int,
    nv: int,
    px: float,
) -> np.ndarray:
    """Zero-loop vectorized exact scanline even-odd polygon fill from unordered 2D intersection segments."""
    if len(segs_2d) == 0:
        return np.zeros((nv, nu), dtype=bool)
    return _rasterize_segments_2d_uv(
        segs_2d[:, 0, 0], segs_2d[:, 0, 1], segs_2d[:, 1, 0], segs_2d[:, 1, 1],
        u_min, v_min, nu, nv, px,
    )


def _rasterize_segments_2d_uv(
    u0: np.ndarray,
    v0: np.ndarray,
    u1: np.ndarray,
    v1: np.ndarray,
    u_min: float,
    v_min: float,
    nu: int,
    nv: int,
    px: float,
) -> np.ndarray:
    """Vectorized exact scanline even-odd polygon fill from split (u0, v0, u1, v1) segment arrays."""
    if len(u0) == 0:
        return np.zeros((nv, nu), dtype=bool)
    dv = v1 - v0
    mask = np.abs(dv) > 1e-7
    if not np.any(mask):
        return np.zeros((nv, nu), dtype=bool)
    u0, v0, u1, v1, dv = u0[mask], v0[mask], u1[mask], v1[mask], dv[mask]

    v_lo = np.minimum(v0, v1)
    v_hi = np.maximum(v0, v1)
    inv_dv = (u1 - u0) / dv
    inv_px = 1.0 / px

    # Exact scanline interval [r_lo, r_hi) for half-open [v_lo, v_hi) at vy = v_min + (r + 0.5)*px
    r_lo = np.maximum(0, np.ceil((v_lo - v_min) * inv_px - 0.5).astype(np.int32))
    r_hi = np.minimum(nv, np.ceil((v_hi - v_min) * inv_px - 0.5).astype(np.int32))
    cnt = np.maximum(0, r_hi - r_lo)
    active = cnt > 0
    if not np.any(active):
        return np.zeros((nv, nu), dtype=bool)

    act_idx = np.nonzero(active)[0].astype(np.int32)
    act_cnt = cnt[act_idx]
    total_x = int(np.sum(act_cnt))
    if total_x < 2:
        return np.zeros((nv, nu), dtype=bool)
    seg_idx = np.repeat(act_idx, act_cnt)
    cum = np.cumsum(act_cnt, dtype=np.int32)
    rows = np.repeat(r_lo[act_idx], act_cnt) + (np.arange(total_x, dtype=np.int32) - np.repeat(cum - act_cnt, act_cnt))
    vy = v_min + (rows.astype(np.float64) + 0.5) * px

    xs = u0[seg_idx] + (vy - v0[seg_idx]) * inv_dv[seg_idx]
    # Fast 1D float64 composite key sort (3-4x faster than np.lexsort!)
    u_span = max(1.0, float(nu) * px + 4.0)
    key = rows.astype(np.float64) + np.clip((xs - (u_min - 2.0)) * (0.999999 / u_span), 0.0, 0.999999)
    order = np.argsort(key)
    rows_s = rows[order]
    xs_s = xs[order]

    changes = np.flatnonzero(rows_s[1:] != rows_s[:-1]) + 1
    if (len(rows_s) & 1) or (len(changes) > 0 and np.any(changes & 1)):
        starts = np.empty(len(changes) + 1, dtype=np.int32)
        starts[0] = 0
        starts[1:] = changes
        ends = np.empty_like(starts)
        ends[:-1] = changes
        ends[-1] = len(rows_s)
        row_counts = ends - starts
        if np.any(row_counts & 1):
            keep = np.ones(len(rows_s), dtype=bool)
            keep[ends[(row_counts & 1) != 0] - 1] = False
            rows_s = rows_s[keep]
            xs_s = xs_s[keep]
            if len(rows_s) < 2:
                return np.zeros((nv, nu), dtype=bool)

    r_pairs = rows_s[0::2]
    c0 = np.clip(np.floor((xs_s[0::2] - u_min) * inv_px).astype(np.int32), 0, nu)
    c1 = np.clip(np.ceil((xs_s[1::2] - u_min) * inv_px).astype(np.int32), 0, nu)
    valid = c1 > c0
    if not np.any(valid):
        return np.zeros((nv, nu), dtype=bool)

    stride = nu + 1
    sz = nv * stride
    row_base = r_pairs[valid] * stride
    diff = (
        np.bincount(row_base + c0[valid], minlength=sz)
        - np.bincount(row_base + c1[valid], minlength=sz)
    ).reshape(nv, stride)
    return np.cumsum(diff[:, :-1], axis=1) > 0


def _slice_axis_triangles_2d(
    na: np.ndarray, nb: np.ndarray, nc: np.ndarray,
    n_min: np.ndarray, n_max: np.ndarray,
    ua: np.ndarray, ub: np.ndarray, uc: np.ndarray,
    va: np.ndarray, vb: np.ndarray, vc: np.ndarray,
    s_coord: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Exact vectorized axis-aligned plane-triangle slicer returning (su0, sv0, su1, sv1).

    Uses strict half-open vertex classification (`d >= 0` vs `d < 0`) so coplanar faces are
    ignored cleanly and every crossing triangle yields exactly one watertight boundary segment.
    """
    mask = (n_min < s_coord) & (n_max >= s_coord)
    if not np.any(mask):
        empty = np.empty(0, dtype=np.float64)
        return empty, empty, empty, empty

    da = na[mask] - s_coord
    db = nb[mask] - s_coord
    dc = nc[mask] - s_coord
    u_a, u_b, u_c = ua[mask], ub[mask], uc[mask]
    v_a, v_b, v_c = va[mask], vb[mask], vc[mask]

    a_gt = da >= 0.0
    b_gt = db >= 0.0
    c_gt = dc >= 0.0
    lone_a = (a_gt != b_gt) & (a_gt != c_gt)
    lone_b = (b_gt != a_gt) & (b_gt != c_gt)

    d0 = np.where(lone_a, da, np.where(lone_b, db, dc))
    d1 = np.where(lone_a, db, np.where(lone_b, dc, da))
    d2 = np.where(lone_a, dc, np.where(lone_b, da, db))

    u0 = np.where(lone_a, u_a, np.where(lone_b, u_b, u_c))
    u1 = np.where(lone_a, u_b, np.where(lone_b, u_c, u_a))
    u2 = np.where(lone_a, u_c, np.where(lone_b, u_a, u_b))

    v0 = np.where(lone_a, v_a, np.where(lone_b, v_b, v_c))
    v1 = np.where(lone_a, v_b, np.where(lone_b, v_c, v_a))
    v2 = np.where(lone_a, v_c, np.where(lone_b, v_a, v_b))

    t1 = d0 / (d0 - d1)
    t2 = d0 / (d0 - d2)
    su0 = u0 + t1 * (u1 - u0)
    sv0 = v0 + t1 * (v1 - v0)
    su1 = u0 + t2 * (u2 - u0)
    sv1 = v0 + t2 * (v2 - v0)
    return su0, sv0, su1, sv1


def _edt_2d_mm(mask: np.ndarray, px: float) -> np.ndarray:
    """Exact 2D Euclidean distance transform in mm (OpenCV C++ when available, SciPy fallback)."""
    if _HAS_CV2:
        return cv2.distanceTransform(np.ascontiguousarray(mask, dtype=np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE).astype(np.float64) * px
    return ndimage.distance_transform_edt(mask) * px


def _label_2d_fast(mask_u8: np.ndarray) -> Tuple[np.ndarray, int]:
    """4-connected 2D connected components (OpenCV C++ when available, SciPy fallback)."""
    if _HAS_CV2:
        n_lbl, lbl = cv2.connectedComponents(mask_u8, connectivity=4, ltype=cv2.CV_32S)
        return lbl, int(n_lbl) - 1
    lbl, n_comp = ndimage.label(mask_u8.astype(bool))
    return lbl, int(n_comp)


def _erode_2d_fast(mask_u8: np.ndarray, st_u8: np.ndarray, st_bool: np.ndarray) -> np.ndarray:
    if _HAS_CV2:
        return cv2.erode(mask_u8, st_u8, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return ndimage.binary_erosion(mask_u8.astype(bool), structure=st_bool).astype(np.uint8)


def _dilate_2d_fast(mask_u8: np.ndarray, st_u8: np.ndarray, st_bool: np.ndarray) -> np.ndarray:
    if _HAS_CV2:
        return cv2.dilate(mask_u8, st_u8, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return ndimage.binary_dilation(mask_u8.astype(bool), structure=st_bool).astype(np.uint8)


def _disk_struct(radius_px: int) -> np.ndarray:
    y, x = np.ogrid[-radius_px : radius_px + 1, -radius_px : radius_px + 1]
    return (x * x + y * y) <= (radius_px * radius_px + 0.25)


def check_structural_thin_necks(
    mesh: trimesh.Trimesh,
    *,
    slice_step: float = 2.0,
    min_neck_area_mm2: float = 60.0,
    pinch_width_mm: float = 4.2,
    px: float = 0.5,
) -> Dict[str, Any]:
    """Slice along X, Y, Z to catch BOTH global plane-cut bottlenecks AND 2D narrow corner-join pinches!"""
    V = np.asarray(mesh.vertices, dtype=np.float64)
    F = np.asarray(mesh.faces, dtype=np.int32)
    f0, f1, f2 = F[:, 0], F[:, 1], F[:, 2]
    bmin = V.min(axis=0)
    bmax = V.max(axis=0)
    extents = bmax - bmin
    _v0 = V[f0] - bmin
    _v1 = V[f1] - bmin
    _v2 = V[f2] - bmin
    total_vol_cm3 = abs(float(np.einsum("ij,ij->i", _v0, np.cross(_v1, _v2)).sum())) / 6000.0
    px2 = px * px

    # Axis definitions: (axis_name, normal_idx, u_idx, v_idx)
    axes_spec = [
        ("X", 0, 1, 2),
        ("Y", 1, 0, 2),
        ("Z", 2, 0, 1),
    ]

    axis_profiles: Dict[str, List[Dict[str, Any]]] = {}
    raw_pinches: List[Dict[str, Any]] = []
    global_necks: List[Dict[str, Any]] = []
    best_visual_slice: Optional[Dict[str, Any]] = None
    best_visual_score = -1.0

    erode_r_px = max(2, int(round((pinch_width_mm / 2.0) / px)))
    erode_st = _disk_struct(erode_r_px)
    dilate_st = _disk_struct(erode_r_px + 2)
    btouch_st = _disk_struct(erode_r_px + 1)
    erode_st_u8 = erode_st.astype(np.uint8)
    dilate_st_u8 = dilate_st.astype(np.uint8)
    btouch_st_u8 = btouch_st.astype(np.uint8)
    axis_tri_cache: Dict[str, Tuple[np.ndarray, ...]] = {}

    for ax_name, ni, ui, vi in axes_spec:
        lo, hi = float(bmin[ni]), float(bmax[ni])
        if hi - lo < 4.0:
            continue

        # Pre-extract & sort per-axis triangles by n_min for O(log N) active-interval sweep!
        na, nb, nc = V[f0, ni], V[f1, ni], V[f2, ni]
        n_min = np.minimum(np.minimum(na, nb), nc)
        n_max = np.maximum(np.maximum(na, nb), nc)
        ua, ub, uc = V[f0, ui], V[f1, ui], V[f2, ui]
        va, vb, vc = V[f0, vi], V[f1, vi], V[f2, vi]
        axis_tri_cache[ax_name] = (na, nb, nc, n_min, n_max, ua, ub, uc, va, vb, vc)

        ord_n = np.argsort(n_min)
        n_min_s = n_min[ord_n]
        n_max_s = n_max[ord_n]
        T_axis = np.column_stack([
            na[ord_n], nb[ord_n], nc[ord_n],
            ua[ord_n], ub[ord_n], uc[ord_n],
            va[ord_n], vb[ord_n], vc[ord_n],
        ])
        # Precompute strict per-triangle verticality along slice axis `ni` (|N_ni| == 0):
        # across any contiguous slab where active_tris is unchanged and ALL active triangles
        # are vertical, the 2D cross-section polygon is mathematically invariant even when
        # vertical quads are split into diagonal triangles whose midpoint shifts linearly with s!
        _dna1 = T_axis[:, 1] - T_axis[:, 0]
        _dna2 = T_axis[:, 2] - T_axis[:, 0]
        _dua1 = T_axis[:, 4] - T_axis[:, 3]
        _dua2 = T_axis[:, 5] - T_axis[:, 3]
        _dva1 = T_axis[:, 7] - T_axis[:, 6]
        _dva2 = T_axis[:, 8] - T_axis[:, 6]
        _n_ni = _dua1 * _dva2 - _dva1 * _dua2
        _n_u = _dva1 * _dna2 - _dna1 * _dva2
        _n_v = _dna1 * _dua2 - _dua1 * _dna2
        _n_ni2 = _n_ni * _n_ni
        is_vert_s = _n_ni2 <= 1e-8 * (_n_ni2 + _n_u * _n_u + _n_v * _n_v)

        u_min, u_max = float(bmin[ui]) - 1.0, float(bmax[ui]) + 1.0
        v_min, v_max = float(bmin[vi]) - 1.0, float(bmax[vi]) + 1.0
        nu = max(8, int(math.ceil((u_max - u_min) / px)))
        nv = max(8, int(math.ceil((v_max - v_min) / px)))

        coords = np.arange(lo + 0.5 * slice_step, hi - 0.25 * slice_step, slice_step)
        slices_data: List[Dict[str, Any]] = []
        areas: List[float] = []
        grids_stack: List[np.ndarray] = []

        min_reg_px = int(math.ceil(140.0 / px2))
        ptr_sweep = 0
        active_tris = np.empty(0, dtype=np.int32)
        prev_active_tris: Optional[np.ndarray] = None
        prev_all_vert = False
        prev_segs: Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = None
        prev_slice_state: Optional[Tuple[np.ndarray, float, int, List[Dict[str, Any]]]] = None

        for s_coord in coords:
            s_val = float(s_coord)
            sv = s_val - 1.37e-7
            prev_len = len(active_tris)
            tris_changed = False
            new_ptr = int(np.searchsorted(n_min_s, sv, side="left"))
            if new_ptr > ptr_sweep:
                added = np.arange(ptr_sweep, new_ptr, dtype=np.int32)
                added = added[n_max_s[added] >= sv]
                if prev_len > 0:
                    kept = active_tris[n_max_s[active_tris] >= sv]
                    if len(kept) != prev_len or len(added) > 0:
                        tris_changed = True
                    active_tris = np.concatenate((kept, added)) if len(added) > 0 else kept
                else:
                    if len(added) > 0:
                        tris_changed = True
                    active_tris = added
                ptr_sweep = new_ptr
            elif prev_len > 0:
                kept = active_tris[n_max_s[active_tris] >= sv]
                if len(kept) != prev_len:
                    tris_changed = True
                    active_tris = kept

            if len(active_tris) == 0:
                prev_active_tris = None
                prev_all_vert = False
                prev_segs = None
                prev_slice_state = None
                areas.append(0.0)
                grids_stack.append(np.zeros((nv, nu), dtype=bool))
                slices_data.append({"coord": s_val, "area_mm2": 0.0, "n_comp": 0})
                continue

            # Tier-1 identical-slice memoization: exact prismatic slab invariance
            # (active triangle set unchanged & every active triangle is vertical along `ni`).
            if (not tris_changed) and prev_all_vert and prev_slice_state is not None:
                prev_grid, prev_area_mm2, prev_n_comp, prev_pinches = prev_slice_state
                grids_stack.append(prev_grid)
                areas.append(prev_area_mm2)
                slices_data.append({
                    "coord": s_val,
                    "area_mm2": round(prev_area_mm2, 2),
                    "n_comp": prev_n_comp,
                })
                for pp in prev_pinches:
                    xyz_c = list(pp["xyz"])
                    xyz_c[ni] = s_val
                    p_copy = dict(pp)
                    p_copy["coord"] = s_val
                    p_copy["xyz"] = xyz_c
                    raw_pinches.append(p_copy)
                continue

            cur_all_vert = bool(np.all(is_vert_s[active_tris])) if (tris_changed or prev_active_tris is None) else prev_all_vert

            sub = T_axis[active_tris]
            da = sub[:, 0] - sv
            db = sub[:, 1] - sv
            dc = sub[:, 2] - sv
            a_gt = da >= 0.0
            b_gt = db >= 0.0
            c_gt = dc >= 0.0
            lone_a = (a_gt != b_gt) & (a_gt != c_gt)
            lone_b = (b_gt != a_gt) & (b_gt != c_gt)
            d0 = np.where(lone_a, da, np.where(lone_b, db, dc))
            d1 = np.where(lone_a, db, np.where(lone_b, dc, da))
            d2 = np.where(lone_a, dc, np.where(lone_b, da, db))
            u0 = np.where(lone_a, sub[:, 3], np.where(lone_b, sub[:, 4], sub[:, 5]))
            u1 = np.where(lone_a, sub[:, 4], np.where(lone_b, sub[:, 5], sub[:, 3]))
            u2 = np.where(lone_a, sub[:, 5], np.where(lone_b, sub[:, 3], sub[:, 4]))
            v0 = np.where(lone_a, sub[:, 6], np.where(lone_b, sub[:, 7], sub[:, 8]))
            v1 = np.where(lone_a, sub[:, 7], np.where(lone_b, sub[:, 8], sub[:, 6]))
            v2 = np.where(lone_a, sub[:, 8], np.where(lone_b, sub[:, 6], sub[:, 7]))
            t1 = d0 / (d0 - d1)
            t2 = d0 / (d0 - d2)
            su0 = u0 + t1 * (u1 - u0)
            sv0 = v0 + t1 * (v1 - v0)
            su1 = u0 + t2 * (u2 - u0)
            sv1 = v0 + t2 * (v2 - v0)

            # Tier-2 identical-slice memoization: exact 2D segment coordinate equality (< 1e-5 mm)
            if prev_segs is not None and prev_slice_state is not None and len(su0) == len(prev_segs[0]):
                if len(su0) == 0 or (
                    float(np.max(np.abs(su0 - prev_segs[0]))) < 1e-5
                    and float(np.max(np.abs(sv0 - prev_segs[1]))) < 1e-5
                    and float(np.max(np.abs(su1 - prev_segs[2]))) < 1e-5
                    and float(np.max(np.abs(sv1 - prev_segs[3]))) < 1e-5
                ):
                    prev_grid, prev_area_mm2, prev_n_comp, prev_pinches = prev_slice_state
                    prev_active_tris = active_tris
                    prev_all_vert = cur_all_vert
                    grids_stack.append(prev_grid)
                    areas.append(prev_area_mm2)
                    slices_data.append({
                        "coord": s_val,
                        "area_mm2": round(prev_area_mm2, 2),
                        "n_comp": prev_n_comp,
                    })
                    for pp in prev_pinches:
                        xyz_c = list(pp["xyz"])
                        xyz_c[ni] = s_val
                        p_copy = dict(pp)
                        p_copy["coord"] = s_val
                        p_copy["xyz"] = xyz_c
                        raw_pinches.append(p_copy)
                    continue

            grid = _rasterize_segments_2d_uv(su0, sv0, su1, sv1, u_min, v_min, nu, nv, px)

            # Tier-3 identical-slice memoization: exact rasterized grid match across triangle-seam transitions
            # or sub-pixel slopes skips OpenCV erosion, connectedComponentsWithStats, and pinch analysis!
            if prev_slice_state is not None and np.array_equal(grid, prev_slice_state[0]):
                prev_grid, prev_area_mm2, prev_n_comp, prev_pinches = prev_slice_state
                prev_active_tris = active_tris
                prev_all_vert = cur_all_vert
                prev_segs = (su0, sv0, su1, sv1)
                grids_stack.append(prev_grid)
                areas.append(prev_area_mm2)
                slices_data.append({
                    "coord": s_val,
                    "area_mm2": round(prev_area_mm2, 2),
                    "n_comp": prev_n_comp,
                })
                for pp in prev_pinches:
                    xyz_c = list(pp["xyz"])
                    xyz_c[ni] = s_val
                    p_copy = dict(pp)
                    p_copy["coord"] = s_val
                    p_copy["xyz"] = xyz_c
                    raw_pinches.append(p_copy)
                continue

            grids_stack.append(grid)
            n_px = int(np.count_nonzero(grid))
            area_mm2 = float(n_px) * px2
            areas.append(area_mm2)

            if n_px < min_reg_px:
                small_n_comp = 1 if n_px > 0 else 0
                slices_data.append({"coord": s_val, "area_mm2": round(area_mm2, 2), "n_comp": small_n_comp})
                prev_active_tris = active_tris
                prev_all_vert = cur_all_vert
                prev_segs = (su0, sv0, su1, sv1)
                prev_slice_state = (grid, area_mm2, small_n_comp, [])
                continue

            # Single-erode optimization: erode(C1 U C2) == erode(C1) U erode(C2) for disjoint components!
            # Skip full-grid connectedComponents completely when <2 substantial eroded islands exist (~90% of slices!).
            grid_u8 = grid.astype(np.uint8)
            eroded_all_u8 = _erode_2d_fast(grid_u8, erode_st_u8, erode_st)
            if _HAS_CV2:
                n_elbl, elbl_all, estats_all, _ = cv2.connectedComponentsWithStats(eroded_all_u8, connectivity=4, ltype=cv2.CV_32S)
                n_isl_all = int(n_elbl) - 1
                e_areas_all = estats_all[1:, cv2.CC_STAT_AREA] if n_isl_all > 0 else np.empty(0, dtype=np.int32)
            else:
                elbl_all, n_isl_all = ndimage.label(eroded_all_u8.astype(bool))
                e_areas_all = np.bincount(elbl_all.ravel())[1:] if n_isl_all > 0 else np.empty(0, dtype=np.int32)

            big_isls_all = [k for k in range(1, n_isl_all + 1) if float(e_areas_all[k - 1]) * px2 >= 22.0]
            slices_data.append({
                "coord": s_val,
                "area_mm2": round(area_mm2, 2),
                "n_comp": 1,
            })
            if len(big_isls_all) < 2:
                prev_active_tris = active_tris
                prev_all_vert = cur_all_vert
                prev_segs = (su0, sv0, su1, sv1)
                prev_slice_state = (grid, area_mm2, 1, [])
                continue

            # Only when >= 2 big eroded islands exist do we partition by parent connected component!
            if _HAS_CV2:
                n_lbl, lbl, stats, _ = cv2.connectedComponentsWithStats(grid_u8, connectivity=4, ltype=cv2.CV_32S)
                n_comp = int(n_lbl) - 1
                comp_areas_px = stats[1:, cv2.CC_STAT_AREA]
            else:
                lbl, n_comp = ndimage.label(grid)
                comp_areas_px = np.bincount(lbl.ravel())[1:]
            slices_data[-1]["n_comp"] = int(n_comp)

            # Map each big eroded island -> its parent connected component in grid (every pixel of island lies inside one cid!)
            parent_to_isls: Dict[int, List[int]] = defaultdict(list)
            for k in big_isls_all:
                if _HAS_CV2:
                    # Pick any pixel inside island k using its bounding box (fast O(1) lookup!)
                    ix0 = int(estats_all[k, cv2.CC_STAT_LEFT])
                    iy0 = int(estats_all[k, cv2.CC_STAT_TOP])
                    iw = int(estats_all[k, cv2.CC_STAT_WIDTH])
                    ih = int(estats_all[k, cv2.CC_STAT_HEIGHT])
                    sub_e = elbl_all[iy0 : iy0 + ih, ix0 : ix0 + iw]
                    ry, rx = np.nonzero(sub_e == k)
                    cid_p = int(lbl[iy0 + int(ry[0]), ix0 + int(rx[0])])
                else:
                    ry, rx = np.nonzero(elbl_all == k)
                    cid_p = int(lbl[int(ry[0]), int(rx[0])])
                if cid_p > 0:
                    parent_to_isls[cid_p].append(k)

            edt: Optional[np.ndarray] = None
            slice_pinches: List[Dict[str, Any]] = []
            for cid, big_isls in parent_to_isls.items():
                if len(big_isls) < 2 or int(comp_areas_px[cid - 1]) * px2 < 140.0:
                    continue
                isl_areas_map = {k: float(e_areas_all[k - 1]) * px2 for k in big_isls}
                if _HAS_CV2:
                    bx = int(stats[cid, cv2.CC_STAT_LEFT])
                    by = int(stats[cid, cv2.CC_STAT_TOP])
                    bw = int(stats[cid, cv2.CC_STAT_WIDTH])
                    bh = int(stats[cid, cv2.CC_STAT_HEIGHT])
                    pad = erode_r_px + 3
                    y0, y1 = max(0, by - pad), min(nv, by + bh + pad)
                    x0, x1 = max(0, bx - pad), min(nu, bx + bw + pad)
                else:
                    y0, y1, x0, x1 = 0, nv, 0, nu

                reg_sub = lbl[y0:y1, x0:x1] == cid
                elbl_sub = elbl_all[y0:y1, x0:x1]
                big_core_sub = np.isin(elbl_sub, big_isls)
                dil_big_sub = _dilate_2d_fast(big_core_sub.astype(np.uint8), dilate_st_u8, dilate_st).astype(bool)
                bridge_cand_sub = reg_sub & (~big_core_sub) & dil_big_sub
                if not np.any(bridge_cand_sub):
                    continue
                blbl_sub, n_bridges = _label_2d_fast(bridge_cand_sub.astype(np.uint8))
                for bid in range(1, n_bridges + 1):
                    bmask_sub = blbl_sub == bid
                    btouch_sub = _dilate_2d_fast(bmask_sub.astype(np.uint8), btouch_st_u8, btouch_st).astype(bool)
                    touched_labels = np.unique(elbl_sub[btouch_sub])
                    touched = [k for k in big_isls if k in touched_labels]
                    if len(touched) < 2:
                        continue
                    if edt is None:
                        edt = _edt_2d_mm(grid, px)
                    edt_sub = edt[y0:y1, x0:x1]
                    b_area = float(np.count_nonzero(bmask_sub)) * px2
                    b_thick = 2.0 * float(np.percentile(edt_sub[bmask_sub], 85)) if np.any(bmask_sub) else 0.0
                    if b_thick > pinch_width_mm:
                        continue
                    vr, ur = np.nonzero(bmask_sub)
                    u_c = u_min + (float(ur.mean()) + x0 + 0.5) * px
                    v_c = v_min + (float(vr.mean()) + y0 + 0.5) * px
                    pt3 = np.zeros(3)
                    pt3[ni] = s_val
                    pt3[ui] = u_c
                    pt3[vi] = v_c
                    lobe_a1 = sorted([isl_areas_map[k] for k in touched], reverse=True)
                    pinch_rec = {
                        "axis": ax_name,
                        "coord": s_val,
                        "xyz": pt3.tolist(),
                        "bridge_thick_mm": round(b_thick, 2),
                        "bridge_2d_area_mm2": round(b_area, 1),
                        "lobe_areas_mm2": [round(lobe_a1[0], 1), round(lobe_a1[1], 1)],
                        "slice_area_mm2": round(area_mm2, 1),
                        "grid": grid,
                        "edt": edt,
                        "u_min": u_min, "u_max": u_max, "v_min": v_min, "v_max": v_max,
                        "ui": ui, "vi": vi, "ni": ni,
                    }
                    raw_pinches.append(pinch_rec)
                    slice_pinches.append(pinch_rec)

            prev_active_tris = active_tris
            prev_all_vert = cur_all_vert
            prev_segs = (su0, sv0, su1, sv1)
            prev_slice_state = (grid, area_mm2, int(n_comp), slice_pinches)

        axis_profiles[ax_name] = slices_data

        # 2A & 2C. Global Plane-Cut & 3D Lobe-to-Lobe Step-Bridge Bottleneck Detection!
        if len(areas) >= 6:
            vox = np.stack(grids_stack, axis=0)  # (ns, nv, nu)
            vols_mm3 = np.array(areas, dtype=np.float64) * slice_step
            cum_l = np.cumsum(vols_mm3) / 1000.0
            tot_v = float(cum_l[-1])
            cum_r = tot_v - cum_l

            for idx_s in range(2, len(coords) - 3):
                vl = float(cum_l[idx_s])
                vr = float(cum_r[idx_s])
                min_v = min(vl, vr)
                if min_v < 6.0:
                    continue

                a_s = float(areas[idx_s])
                a_next = float(areas[idx_s + 1])
                a_avg_adj = 0.5 * (a_s + a_next)
                cut_coord = 0.5 * (float(coords[idx_s]) + float(coords[idx_s + 1]))

                raw_ov_area = float(np.count_nonzero(vox[idx_s] & vox[idx_s + 1])) * px2
                if raw_ov_area <= 0.1:
                    continue
                if a_s >= min_neck_area_mm2 and raw_ov_area >= 0.72 * max(a_s, a_next) and raw_ov_area >= 240.0:
                    continue

                ll, nl = ndimage.label(vox[: idx_s + 1])
                lr, nr = ndimage.label(vox[idx_s + 1 :])
                if nl == 0 or nr == 0:
                    continue
                cnt_l = np.bincount(ll.ravel())[1:]
                cnt_r = np.bincount(lr.ravel())[1:]
                bl = int(np.argmax(cnt_l)) + 1
                br = int(np.argmax(cnt_r)) + 1
                vl_lobe = float(cnt_l[bl - 1]) * (px2 * slice_step) / 1000.0
                vr_lobe = float(cnt_r[br - 1]) * (px2 * slice_step) / 1000.0
                min_lobe_v = min(vl_lobe, vr_lobe)
                if min_lobe_v < 6.0:
                    continue

                left_face = ll[idx_s] == bl
                right_face = lr[0] == br
                bridge = left_face & right_face
                ab = float(np.count_nonzero(bridge)) * px2
                if ab <= 0.1:
                    continue

                is_abs_thin = ab < min_neck_area_mm2
                is_step_neck = (
                    min_lobe_v >= 10.0
                    and ab < 185.0
                    and (ab / min_lobe_v) < 5.5
                    and ab < 0.35 * max(1.0, a_avg_adj)
                )
                if is_abs_thin or is_step_neck:
                    vr_b, ur_b = np.nonzero(bridge)
                    u_c = u_min + (float(ur_b.mean()) + 0.5) * px
                    v_c = v_min + (float(vr_b.mean()) + 0.5) * px
                    c3 = np.zeros(3)
                    c3[ni] = cut_coord
                    c3[ui] = u_c
                    c3[vi] = v_c
                    edt_b = _edt_2d_mm(bridge, px)
                    t_max = round(2.0 * float(edt_b.max()), 2)
                    drop_pct = round(100.0 * (1.0 - ab / max(1.0, a_avg_adj)), 1)
                    global_necks.append({
                        "axis": ax_name,
                        "coord": round(cut_coord, 2),
                        "xyz": [round(float(x), 2) for x in c3],
                        "area_mm2": round(ab, 1),
                        "max_thick_mm": t_max,
                        "area_drop_pct": drop_pct,
                        "vol_left_cm3": round(vl_lobe, 1),
                        "vol_right_cm3": round(vr_lobe, 1),
                        "left_face": left_face,
                        "right_face": right_face,
                        "bridge": bridge,
                        "edt_b": edt_b,
                        "u_min": u_min, "u_max": u_max, "v_min": v_min, "v_max": v_max,
                        "ui": ui, "vi": vi, "ni": ni,
                        "slice_area_mm2": round(a_avg_adj, 1),
                    })

    # Cluster nearby 2D pinch detections into distinct 3D thin-neck zones (radius 10 mm along same axis)
    clusters: List[List[Dict[str, Any]]] = []
    for p in raw_pinches:
        placed = False
        p3 = np.asarray(p["xyz"])
        for cl in clusters:
            if cl[0]["axis"] == p["axis"]:
                c3 = np.asarray(cl[-1]["xyz"])
                if float(np.linalg.norm(p3 - c3)) < 12.0:
                    cl.append(p)
                    placed = True
                    break
        if not placed:
            clusters.append([p])

    defects: List[Dict[str, Any]] = []

    # Deduplicate global / 3D lobe-to-lobe bottlenecks per axis (pick worst cut per axis)
    for ax_name in ("X", "Y", "Z"):
        ax_necks = [g for g in global_necks if g["axis"] == ax_name]
        if not ax_necks:
            continue
        worst = min(ax_necks, key=lambda g: g["area_mm2"])
        lobe_score = 500.0 + (200.0 - worst["area_mm2"]) + 5.0 * min(worst["vol_left_cm3"], worst["vol_right_cm3"])
        if lobe_score > best_visual_score:
            best_visual_score = lobe_score
            best_visual_slice = {
                "axis": worst["axis"],
                "coord": worst["coord"],
                "xyz": worst["xyz"],
                "bridge_thick_mm": worst["max_thick_mm"],
                "bridge_area_mm2": worst["area_mm2"],
                "area_drop_pct": worst["area_drop_pct"],
                "slice_area_mm2": worst["slice_area_mm2"],
                "grid": worst["left_face"] | worst["right_face"],
                "left_face": worst["left_face"],
                "right_face": worst["right_face"],
                "bridge": worst["bridge"],
                "edt": _edt_2d_mm(worst["left_face"] | worst["right_face"], px),
                "u_min": worst["u_min"], "u_max": worst["u_max"],
                "v_min": worst["v_min"], "v_max": worst["v_max"],
                "ui": worst["ui"], "vi": worst["vi"], "ni": worst["ni"],
                "is_lobe_bridge": True,
                "is_pinch": True,
            }
        defects.append({
            "check": "Check 2: Structural Thin-Neck",
            "code": "THIN_STRUCTURAL_NECK",
            "severity": "FAIL",
            "subtype": "lobe_bridge_bottleneck",
            "axis": ax_name,
            "xyz": worst["xyz"],
            "area_mm2": worst["area_mm2"],
            "max_thick_mm": worst["max_thick_mm"],
            "area_drop_pct": worst["area_drop_pct"],
            "supported_volumes_cm3": [worst["vol_left_cm3"], worst["vol_right_cm3"]],
            "message": (
                f"3D lobe-to-lobe structural neck on {ax_name}={worst['coord']:.1f} mm at "
                f"({worst['xyz'][0]:.1f}, {worst['xyz'][1]:.1f}, {worst['xyz'][2]:.1f}): "
                f"only {worst['area_mm2']:.1f} mm² (t={worst['max_thick_mm']:.1f} mm, "
                f"-{worst['area_drop_pct']:.0f}% area drop) bridges {worst['vol_left_cm3']:.1f} cm³ "
                f"& {worst['vol_right_cm3']:.1f} cm³ housings!"
            ),
        })

    # Promote significant 2D pinch clusters
    for cl in clusters:
        axial_span = max(slice_step, (max(x["coord"] for x in cl) - min(x["coord"] for x in cl)) + slice_step)
        worst = min(cl, key=lambda x: x["bridge_thick_mm"])
        est_bridge_area = worst["bridge_thick_mm"] * axial_span
        max_lobe = min(worst["lobe_areas_mm2"])
        if (worst["bridge_thick_mm"] <= 3.6 and max_lobe >= 30.0) or (len(cl) >= 2 and est_bridge_area < min_neck_area_mm2):
            score = (4.5 - worst["bridge_thick_mm"]) * math.sqrt(max_lobe) * (1.0 + 0.2 * len(cl))
            if score > best_visual_score:
                best_visual_score = score
                best_visual_slice = worst
            defects.append({
                "check": "Check 2: Structural Thin-Neck",
                "code": "THIN_STRUCTURAL_NECK",
                "severity": "FAIL",
                "subtype": "narrow_pinch_bridge",
                "axis": worst["axis"],
                "xyz": [round(float(x), 2) for x in worst["xyz"]],
                "bridge_thick_mm": worst["bridge_thick_mm"],
                "axial_span_mm": round(axial_span, 1),
                "est_bridge_area_mm2": round(est_bridge_area, 1),
                "lobe_areas_mm2": worst["lobe_areas_mm2"],
                "message": (
                    f"Narrow pinch/corner bridge on {worst['axis']}={worst['coord']:.1f} mm at "
                    f"({worst['xyz'][0]:.1f}, {worst['xyz'][1]:.1f}, {worst['xyz'][2]:.1f}): "
                    f"wall thickness {worst['bridge_thick_mm']:.2f} mm across {axial_span:.1f} mm span "
                    f"(~{est_bridge_area:.1f} mm²) joining {worst['lobe_areas_mm2'][0]:.0f} & "
                    f"{worst['lobe_areas_mm2'][1]:.0f} mm² lobes!"
                ),
            })

    # If no pinch visual slice yet, capture the worst global minimum slice for the studio sheet
    if best_visual_slice is None:
        target_ax, ni, ui, vi = ("X", 0, 1, 2) if extents[0] >= extents[2] else ("Z", 2, 0, 1)
        prof = axis_profiles.get(target_ax, [])
        mid_coord = float(0.5 * (bmin[ni] + bmax[ni]))
        if global_necks:
            gn = min(global_necks, key=lambda g: g["area_mm2"])
            target_ax = gn["axis"]
            ni, ui, vi = {"X": (0, 1, 2), "Y": (1, 0, 2), "Z": (2, 0, 1)}[target_ax]
            mid_coord = gn["coord"]
        elif prof:
            mid_slices = prof[len(prof) // 4 : max(len(prof) // 4 + 1, 3 * len(prof) // 4)]
            mid_coord = min(mid_slices, key=lambda s: s["area_mm2"])["coord"]
        u_min, u_max = float(bmin[ui]) - 1.0, float(bmax[ui]) + 1.0
        v_min, v_max = float(bmin[vi]) - 1.0, float(bmax[vi]) + 1.0
        nu = max(8, int(math.ceil((u_max - u_min) / px)))
        nv = max(8, int(math.ceil((v_max - v_min) / px)))
        cached_tris = axis_tri_cache.get(target_ax)
        if cached_tris is None:
            na, nb, nc = V[f0, ni], V[f1, ni], V[f2, ni]
            cached_tris = (
                na, nb, nc,
                np.minimum(np.minimum(na, nb), nc),
                np.maximum(np.maximum(na, nb), nc),
                V[f0, ui], V[f1, ui], V[f2, ui],
                V[f0, vi], V[f1, vi], V[f2, vi],
            )
        su0, sv0, su1, sv1 = _slice_axis_triangles_2d(*cached_tris, float(mid_coord))
        grid = _rasterize_segments_2d_uv(su0, sv0, su1, sv1, u_min, v_min, nu, nv, px) if len(su0) > 0 else np.zeros((nv, nu), dtype=bool)
        edt = _edt_2d_mm(grid, px)
        best_visual_slice = {
            "axis": target_ax, "coord": mid_coord, "xyz": [0.5 * (bmin[k] + bmax[k]) for k in range(3)],
            "bridge_thick_mm": round(2.0 * float(edt.max()), 2), "slice_area_mm2": round(float(np.count_nonzero(grid)) * px2, 1),
            "grid": grid, "edt": edt, "u_min": u_min, "u_max": u_max, "v_min": v_min, "v_max": v_max,
            "ui": ui, "vi": vi, "ni": ni, "is_pinch": False,
        }
    else:
        best_visual_slice["is_pinch"] = True

    return {
        "volume_cm3": round(total_vol_cm3, 2),
        "defects": defects,
        "axis_min_area_mm2": {
            ax: round(min((s["area_mm2"] for s in prof[1:-1] if s["area_mm2"] > 0), default=0.0), 1)
            for ax, prof in axis_profiles.items()
        },
        "visual_slice": best_visual_slice,
    }


# ==============================================================================
# CHECK 3 — Interior-First Fillet & Edge-Continuity Audit (Catches Image 3!)
# ==============================================================================

def check_fillets_and_edges(
    faces: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    tester: WindingTester,
    *,
    bed_normal: np.ndarray,
    bbox_min: np.ndarray,
    bbox_max: np.ndarray,
    face_kinds: Optional[Dict[str, str]] = None,
    is_gear: bool = False,
    allow_sharp_bed: bool = False,
    mesh: Optional[trimesh.Trimesh] = None,
) -> Dict[str, Any]:
    """Audit concave interior corners, broken partial-fillet chains, buildplate edge finish, and sharp exterior edges."""
    if is_gear:
        return {
            "skipped_gear": True,
            "unfilleted_interior_count": 0,
            "partial_fillet_breaks_count": 0,
            "buildplate_fillets_count": 0,
            "missing_bed_chamfer_count": 0,
            "sharp_exterior_count": 0,
            "filleted_edge_count": 0,
            "defects": [],
        }

    face_by_name = {f["name"]: f for f in faces}
    if face_kinds is None:
        face_kinds, _ = _classify_faces_geometric(faces, edges)

    def _face_kind(nm: str) -> str:
        return face_kinds.get(nm, "other")

    # Compute bed plane coordinate along bed_normal (d_down points INTO the print bed)
    d_down = _norm(bed_normal)
    # Corners of bbox to find max dot(p, d_down) = print-bed bottom face!
    corners = np.array([
        [x, y, z]
        for x in (bbox_min[0], bbox_max[0])
        for y in (bbox_min[1], bbox_max[1])
        for z in (bbox_min[2], bbox_max[2])
    ])
    bed_proj_max = float(np.max(corners @ d_down))

    def _on_print_bed(pt: np.ndarray) -> bool:
        return abs(float(np.dot(pt, d_down)) - bed_proj_max) < 0.40

    # Classify planar-planar edges (length >= 2.0 mm) via batch winding-number orientation test
    pp_edges: List[Dict[str, Any]] = []
    probe_plus: List[np.ndarray] = []
    probe_minus: List[np.ndarray] = []
    blend_edges: List[Dict[str, Any]] = []

    for e in edges:
        fa_nm, fb_nm = _split_edge_faces(e["name"])
        ka, kb = _face_kind(fa_nm), _face_kind(fb_nm)
        elen = float(e.get("length", 0.0))

        if ka in ("blend", "chamfer") or kb in ("blend", "chamfer"):
            blend_edges.append({
                "edge": e, "fa": fa_nm, "fb": fb_nm, "ka": ka, "kb": kb,
                "start": np.asarray(e["start"], dtype=np.float64),
                "end": np.asarray(e["end"], dtype=np.float64),
                "mid": np.asarray(e["mid"], dtype=np.float64),
            })
            continue

        if ka == "plane" and kb == "plane" and elen >= 2.0:
            fa = face_by_name[fa_nm]
            fb = face_by_name[fb_nm]
            na = _norm(np.asarray(fa["plane_normal"], dtype=np.float64))
            nb = _norm(np.asarray(fb["plane_normal"], dtype=np.float64))
            dot_n = float(np.clip(np.dot(na, nb), -1.0, 1.0))
            turn_deg = math.degrees(math.acos(dot_n))  # 0 = coplanar, 90 = right angle
            if turn_deg < 35.0:
                continue  # Ignore nearly-coplanar seam edges

            st = np.asarray(e["start"], dtype=np.float64)
            en = np.asarray(e["end"], dtype=np.float64)
            mid = np.asarray(e["mid"], dtype=np.float64)
            t_vec = en - st
            t_len = float(np.linalg.norm(t_vec))
            if t_len < 1e-4:
                continue
            t_hat = t_vec / t_len
            u_cand = _norm(np.cross(t_hat, na))
            if float(np.linalg.norm(u_cand)) < 1e-4:
                continue

            # Probe slightly into the solid behind Face A on +u_cand and -u_cand sides to find exact inward face tangent uA
            eps = 0.20
            pp_edges.append({
                "edge": e, "fa": fa_nm, "fb": fb_nm, "na": na, "nb": nb,
                "turn_deg": turn_deg, "length": elen, "start": st, "end": en, "mid": mid,
                "u_cand": u_cand,
                "on_bed": _on_print_bed(st) and _on_print_bed(en),
            })
            probe_plus.append(mid + eps * u_cand - eps * na)
            probe_minus.append(mid - eps * u_cand - eps * na)

    interior_corners: List[Dict[str, Any]] = []
    sharp_exterior: List[Dict[str, Any]] = []

    if pp_edges:
        n_pp = len(pp_edges)
        in_both = tester.contains(np.vstack([np.asarray(probe_plus, dtype=np.float64), np.asarray(probe_minus, dtype=np.float64)]))
        in_p = in_both[:n_pp]
        in_m = in_both[n_pp:]
        for i, pe in enumerate(pp_edges):
            if in_p[i] and not in_m[i]:
                uA = pe["u_cand"]
            elif in_m[i] and not in_p[i]:
                uA = -pe["u_cand"]
            else:
                # Fallback: use centroid of Face A relative to edge midpoint
                ca = np.asarray(face_by_name[pe["fa"]]["centroid"], dtype=np.float64)
                uA = pe["u_cand"] if float(np.dot(ca - pe["mid"], pe["u_cand"])) >= 0 else -pe["u_cand"]

            concavity = float(np.dot(uA, pe["nb"]))
            # concavity > 0 => CONCAVE INTERIOR CORNER (groove/L-root!); concavity < 0 => CONVEX EXTERIOR EDGE!
            if concavity > 0.15:
                # Interior groove opening angle = 180 - turn_deg (90 deg for right-angle L-root)
                groove_deg = 180.0 - pe["turn_deg"]
                if groove_deg <= 135.0 and pe["length"] >= 2.5:
                    pe["kind"] = "concave_interior"
                    pe["groove_deg"] = round(groove_deg, 1)
                    interior_corners.append(pe)
            elif concavity < -0.15:
                if pe["turn_deg"] >= 45.0:
                    pe["kind"] = "convex_exterior"
                    sharp_exterior.append(pe)

    # 3B. Detect INCONSISTENT_PARTIAL_FILLET (Image 3!):
    #     Build vertex adjacency map (0.08 mm grid key) connecting blend edges and sharp convex exterior edges!
    def _vkey(pt: np.ndarray) -> Tuple[int, int, int]:
        return (int(round(pt[0] * 12.5)), int(round(pt[1] * 12.5)), int(round(pt[2] * 12.5)))

    # Map vertex -> list of incident blend faces (and their adjacent planar faces)
    v_blends: Dict[Tuple[int, int, int], List[Dict[str, Any]]] = defaultdict(list)
    for be in blend_edges:
        b_face_nm = be["fa"] if be["ka"] == "blend" else (be["fb"] if be["kb"] == "blend" else "")
        if not b_face_nm:
            continue
        bf = face_by_name.get(b_face_nm, {})
        cyl = bf.get("cylinder")
        rad = float(cyl["radius"]) if cyl else 1.5
        # Only count visible exterior/structural fillets (radius >= 0.8 mm)
        if rad < 0.8:
            continue
        other_nm = be["fb"] if be["fa"] == b_face_nm else be["fa"]
        info = {"blend_face": b_face_nm, "other_face": other_nm, "radius": round(rad, 2), "mid": be["mid"]}
        for pt in (be["start"], be["end"]):
            v_blends[_vkey(pt)].append(info)

    partial_breaks: List[Dict[str, Any]] = []
    for se in sharp_exterior:
        if se["on_bed"] or se["length"] < 2.2:
            continue
        for end_pt in (se["start"], se["end"]):
            vk = _vkey(end_pt)
            # Also check immediate neighbor quantization cells (handles exact half-cell boundaries)
            inc_blends: List[Dict[str, Any]] = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        inc_blends.extend(v_blends.get((vk[0] + dx, vk[1] + dy, vk[2] + dz), []))
            if not inc_blends:
                continue
            # Check if any incident blend touches one of this sharp edge's planar faces (fa or fb)!
            # That means a fillet ran right along one of this sharp edge's flat faces and terminated abruptly!
            matching = [
                b for b in inc_blends
                if b["other_face"] in (se["fa"], se["fb"])
                or se["fa"] in b["blend_face"]
                or se["fb"] in b["blend_face"]
            ]
            if not matching:
                continue
            # Deduplicate vertices within 2.0 mm
            if any(float(np.linalg.norm(end_pt - np.asarray(pb["xyz"]))) < 2.0 for pb in partial_breaks):
                continue
            rad = max(b["radius"] for b in matching)
            partial_breaks.append({
                "xyz": [round(float(c), 2) for c in end_pt],
                "fillet_radius_mm": rad,
                "sharp_edge_len_mm": round(se["length"], 1),
                "sharp_edge_mid": [round(float(c), 2) for c in se["mid"]],
                "sharp_faces": [se["fa"], se["fb"]],
            })

    # 3C. Detect CHAMFER_CHAIN_BREAK (Pass 3 Image 2!):
    #     A chamfer face ending abruptly at a vertex where an unchamfered convex arc (`plane | convex_blend/cyl`)
    #     or unchamfered convex exterior `plane | plane` edge continues along one of the chamfer's parent faces!
    edges_by_face_c3: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for e in edges:
        fa_nm, fb_nm = _split_edge_faces(e["name"])
        if fa_nm:
            edges_by_face_c3[fa_nm].append(e)
        if fb_nm:
            edges_by_face_c3[fb_nm].append(e)

    # Pre-classify cylindrical blend/cyl faces into convex (outer round) vs concave (inner groove/bore)
    # CRITICAL: Project centroid onto the EXACT cylinder surface (r = R) because arc centroids lie inward at ~0.9*R!
    cyl_convexity: Dict[str, str] = {}
    cyl_probe_cands: List[Tuple[str, np.ndarray, np.ndarray]] = []
    for f in faces:
        cyl = f.get("cylinder")
        if not cyl:
            continue
        nm = f["name"]
        rad = float(cyl["radius"])
        ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
        org = np.asarray(cyl["origin"], dtype=np.float64)
        cent = np.asarray(f["centroid"], dtype=np.float64)
        s_c = float(np.dot(cent - org, ax))
        dv = (cent - org) - s_c * ax
        u_rad = _norm(dv)
        if float(np.linalg.norm(u_rad)) < 1e-4:
            continue
        surf_pt = org + s_c * ax + rad * u_rad
        cyl_probe_cands.append((nm, surf_pt - 0.25 * u_rad, surf_pt + 0.25 * u_rad))
    if cyl_probe_cands:
        n_cp = len(cyl_probe_cands)
        p_both = tester.contains(np.vstack([
            np.asarray([x[1] for x in cyl_probe_cands], dtype=np.float64),
            np.asarray([x[2] for x in cyl_probe_cands], dtype=np.float64),
        ]))
        p_in = p_both[:n_cp]
        p_out = p_both[n_cp:]
        for idx_c, (nm, _, _) in enumerate(cyl_probe_cands):
            if p_in[idx_c] and not p_out[idx_c]:
                cyl_convexity[nm] = "convex"
            elif p_out[idx_c] and not p_in[idx_c]:
                cyl_convexity[nm] = "concave"

    # Build vertex -> chamfer parents map for all chamfer faces
    v_chamfers: Dict[Tuple[int, int, int], List[Dict[str, Any]]] = defaultdict(list)
    chamfer_parents: Dict[str, set] = {}
    for f in faces:
        nm = f["name"]
        if _face_kind(nm) != "chamfer":
            continue
        pn = f.get("plane_normal")
        parents: set = set()
        ch_edges = edges_by_face_c3.get(nm, [])
        for e in ch_edges:
            fa_nm, fb_nm = _split_edge_faces(e["name"])
            other_nm = fb_nm if fa_nm == nm else fa_nm
            other_f = face_by_name.get(other_nm)
            if not other_f or _face_kind(other_nm) != "plane":
                continue
            if pn is not None and other_f.get("plane_normal") is not None:
                ang = math.degrees(math.acos(float(np.clip(
                    np.dot(_norm(np.asarray(pn, dtype=np.float64)),
                           _norm(np.asarray(other_f["plane_normal"], dtype=np.float64))), -1.0, 1.0
                ))))
                if 20.0 <= ang <= 70.0 and float(e.get("length", 0.0)) >= 1.2:
                    parents.add(other_nm)
        chamfer_parents[nm] = parents
        if not parents:
            continue
        info = {"chamfer": nm, "parents": parents}
        for e in ch_edges:
            for pt in (np.asarray(e["start"], dtype=np.float64), np.asarray(e["end"], dtype=np.float64)):
                v_chamfers[_vkey(pt)].append(info)

    chamfer_breaks: List[Dict[str, Any]] = []
    # Check 3C-a: unchamfered convex `plane | convex_blend/cyl` arc edges meeting a chamfer on the SAME plane!
    for e in edges:
        elen = float(e.get("length", 0.0))
        if elen < 1.2:
            continue
        fa_nm, fb_nm = _split_edge_faces(e["name"])
        ka, kb = _face_kind(fa_nm), _face_kind(fb_nm)
        if (ka == "plane" and kb in ("blend", "cyl")) or (kb == "plane" and ka in ("blend", "cyl")):
            p_nm = fa_nm if ka == "plane" else fb_nm
            c_nm = fb_nm if ka == "plane" else fa_nm
            cf = face_by_name.get(c_nm, {})
            cyl = cf.get("cylinder")
            if not cyl or cyl_convexity.get(c_nm) != "convex":
                continue
            rad = float(cyl["radius"])
            if rad < 0.7 or rad > 15.0:
                continue
            st = np.asarray(e["start"], dtype=np.float64)
            en = np.asarray(e["end"], dtype=np.float64)
            mid = np.asarray(e["mid"], dtype=np.float64)
            if _on_print_bed(st) and _on_print_bed(en):
                continue
            # Ensure cylinder axis is roughly perpendicular to plane (true outer rounded corner meeting a flat cap!)
            p_norm = _norm(np.asarray(face_by_name[p_nm]["plane_normal"], dtype=np.float64))
            c_ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
            if abs(float(np.dot(p_norm, c_ax))) < 0.85:
                continue
            for end_pt in (st, en):
                vk = _vkey(end_pt)
                inc_ch: List[Dict[str, Any]] = []
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            inc_ch.extend(v_chamfers.get((vk[0] + dx, vk[1] + dy, vk[2] + dz), []))
                if any(p_nm in ch["parents"] for ch in inc_ch):
                    if not any(float(np.linalg.norm(end_pt - np.asarray(cb["xyz"]))) < 2.0 for cb in chamfer_breaks):
                        chamfer_breaks.append({
                            "xyz": [round(float(c), 2) for c in end_pt],
                            "arc_len_mm": round(elen, 2),
                            "corner_radius_mm": round(rad, 2),
                            "kind": "chamfer_stops_at_arc",
                        })
    # Check 3C-b: unchamfered convex `plane | plane` sharp edge meeting a chamfer sharing one of its parent planes!
    for se in sharp_exterior:
        if se["on_bed"] or se["length"] < 2.2:
            continue
        for end_pt in (se["start"], se["end"]):
            vk = _vkey(end_pt)
            inc_ch = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        inc_ch.extend(v_chamfers.get((vk[0] + dx, vk[1] + dy, vk[2] + dz), []))
            if any((se["fa"] in ch["parents"] or se["fb"] in ch["parents"]) for ch in inc_ch):
                if not any(float(np.linalg.norm(end_pt - np.asarray(cb["xyz"]))) < 2.0 for cb in chamfer_breaks):
                    chamfer_breaks.append({
                        "xyz": [round(float(c), 2) for c in end_pt],
                        "arc_len_mm": round(se["length"], 2),
                        "corner_radius_mm": 0.0,
                        "kind": "chamfer_stops_at_sharp_edge",
                    })

    # 3D. Detect PINCHED_FILLET_JUNCTION (Pass 3 Images 1 & 4!):
    #     Subcase A (Image 4): Concave blend cylinder hits a concave ceiling/floor plane (`B_c | P_flat` unfilleted 90° arc)
    #                          right next to another concave blend on `P_flat` without a smooth rolling corner!
    #     Subcase B (Image 1): Concave blend (`R >= 0.8 mm`) collides head-on with a narrow chamfer/bevel notch, splitting
    #                          its straight axial tangent boundary into a main planar edge + tiny `<= 1.2 mm` chamfer stub!
    pinched_junctions: List[Dict[str, Any]] = []
    # Precompute vertices of all concave blend faces touching each planar face
    plane_concave_blend_verts: Dict[str, List[Tuple[str, np.ndarray]]] = defaultdict(list)
    for f in faces:
        nm = f["name"]
        if _face_kind(nm) != "blend":
            continue
        if f.get("cylinder") and cyl_convexity.get(nm) == "convex":
            continue
        for e in edges_by_face_c3.get(nm, []):
            fa_nm, fb_nm = _split_edge_faces(e["name"])
            other_nm = fb_nm if fa_nm == nm else fa_nm
            if _face_kind(other_nm) == "plane":
                plane_concave_blend_verts[other_nm].append((nm, np.asarray(e["start"], dtype=np.float64)))
                plane_concave_blend_verts[other_nm].append((nm, np.asarray(e["end"], dtype=np.float64)))

    # Collect Subcase A probe candidates across all blend faces for ONE batched `tester.contains` call!
    subcase_a_cands: List[Tuple[str, str, float, str, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for f in faces:
        nm = f["name"]
        if _face_kind(nm) != "blend":
            continue
        cyl = f.get("cylinder")
        cvx = cyl_convexity.get(nm)
        if not cyl or cvx not in ("concave", "convex"):
            continue
        rad = float(cyl["radius"])
        if rad < 0.7:
            continue
        ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
        org = np.asarray(cyl["origin"], dtype=np.float64)
        f_edges = edges_by_face_c3.get(nm, [])
        air_sign = +1.0 if cvx == "convex" else -1.0

        # Subcase A (Image 4): collect candidates (only if another concave blend on P_flat is within 1.2 mm!)
        for e in f_edges:
            elen = float(e.get("length", 0.0))
            if elen < 0.7:
                continue
            fa_nm, fb_nm = _split_edge_faces(e["name"])
            other_nm = fb_nm if fa_nm == nm else fa_nm
            if _face_kind(other_nm) != "plane":
                continue
            p_norm = _norm(np.asarray(face_by_name[other_nm]["plane_normal"], dtype=np.float64))
            if abs(float(np.dot(p_norm, ax))) < 0.90:
                continue
            st = np.asarray(e["start"], dtype=np.float64)
            en = np.asarray(e["end"], dtype=np.float64)
            # Cheap geometry pre-filter before ray test: must have another concave blend within 1.2 mm
            adj_other = [
                bnm for (bnm, vpt) in plane_concave_blend_verts.get(other_nm, [])
                if bnm != nm and (float(np.linalg.norm(vpt - st)) < 1.2 or float(np.linalg.norm(vpt - en)) < 1.2)
            ]
            if not adj_other:
                continue
            mid = np.asarray(e["mid"], dtype=np.float64)
            s_m = float(np.dot(mid - org, ax))
            dv = (mid - org) - s_m * ax
            u_rad = _norm(dv)
            if float(np.linalg.norm(u_rad)) < 1e-4:
                continue
            surf_m = org + s_m * ax + rad * u_rad
            p_probe = surf_m + 0.35 * air_sign * u_rad - 0.35 * p_norm
            subcase_a_cands.append((nm, cvx, rad, other_nm, st, en, mid, p_probe))

        # Subcase B (Image 1): straight axial boundary of concave blend (R >= 0.8 mm) split by tiny < 1.0 mm² chamfer-notch sliver plane!
        if cvx == "concave" and rad >= 0.8:
            axial_plane_long = False
            axial_sliver_stubs: List[np.ndarray] = []
            for e in f_edges:
                st = np.asarray(e["start"], dtype=np.float64)
                en = np.asarray(e["end"], dtype=np.float64)
                ev = en - st
                elen = float(np.linalg.norm(ev))
                if elen < 0.12:
                    continue
                if abs(float(np.dot(ev / elen, ax))) < 0.92:
                    continue
                fa_nm, fb_nm = _split_edge_faces(e["name"])
                other_nm = fb_nm if fa_nm == nm else fa_nm
                ok = _face_kind(other_nm)
                if ok == "plane" and elen >= 2.5:
                    axial_plane_long = True
                elif ok in ("plane", "chamfer") and elen <= 1.25:
                    of = face_by_name.get(other_nm, {})
                    if of.get("plane_normal") is not None and float(of.get("area", 99.0)) < 1.0:
                        axial_sliver_stubs.append(np.asarray(e["mid"], dtype=np.float64))
            if axial_plane_long and axial_sliver_stubs:
                for smid in axial_sliver_stubs:
                    if not any(float(np.linalg.norm(smid - np.asarray(pj["xyz"]))) < 3.0 for pj in pinched_junctions):
                        pinched_junctions.append({
                            "xyz": [round(float(c), 2) for c in smid],
                            "radius_mm": round(rad, 2),
                            "subtype": "chamfer_step_notch_pinch",
                            "detail": f"concave R{rad:.1f} mm blend collides with chamfer notch creating pinched sliver",
                        })

    if subcase_a_cands:
        a_in = tester.contains(np.asarray([c[7] for c in subcase_a_cands], dtype=np.float64))
        for idx_a, (_, cvx, rad, _, _, _, mid, _) in enumerate(subcase_a_cands):
            if not a_in[idx_a]:
                continue
            if not any(float(np.linalg.norm(mid - np.asarray(pj["xyz"]))) < 2.5 for pj in pinched_junctions):
                pinched_junctions.append({
                    "xyz": [round(float(c), 2) for c in mid],
                    "radius_mm": round(rad, 2),
                    "subtype": "unrolled_concave_corner",
                    "detail": f"{cvx} R{rad:.1f} mm corner cylinder hits deck/ceiling unfilleted beside separate concave fillets (use corner='rolling')",
                })

    # Prioritize unrolled 3D concave corners first so they are always visible in summary reports
    pinched_junctions.sort(key=lambda pj: (0 if pj["subtype"] == "unrolled_concave_corner" else 1, -pj["radius_mm"]))

    # Build clean structured defects
    defects: List[Dict[str, Any]] = []

    # Report partial fillet breaks (FAIL — Pass 1 Image 3!)
    if partial_breaks:
        # Sort by fillet radius * adjacent sharp edge length (most glaring visual discontinuities first!)
        partial_breaks.sort(key=lambda b: b["fillet_radius_mm"] * b["sharp_edge_len_mm"], reverse=True)
        for pb in partial_breaks[:8]:
            defects.append({
                "check": "Check 3: Fillet & Edge Consistency",
                "code": "INCONSISTENT_PARTIAL_FILLET",
                "severity": "FAIL",
                "xyz": pb["xyz"],
                "fillet_radius_mm": pb["fillet_radius_mm"],
                "sharp_edge_len_mm": pb["sharp_edge_len_mm"],
                "message": (
                    f"Partial fillet break at ({pb['xyz'][0]:.1f}, {pb['xyz'][1]:.1f}, {pb['xyz'][2]:.1f}): "
                    f"R{pb['fillet_radius_mm']:.1f} mm fillet terminates abruptly into unfilleted "
                    f"{pb['sharp_edge_len_mm']:.1f} mm sharp 90° exterior edge!"
                ),
            })

    # Report chamfer chain breaks (FAIL — Pass 3 Image 2!)
    for cb in chamfer_breaks[:8]:
        defects.append({
            "check": "Check 3: Fillet & Edge Consistency",
            "code": "CHAMFER_CHAIN_BREAK",
            "severity": "FAIL",
            "xyz": cb["xyz"],
            "arc_len_mm": cb["arc_len_mm"],
            "corner_radius_mm": cb["corner_radius_mm"],
            "message": (
                f"Chamfer chain break at ({cb['xyz'][0]:.1f}, {cb['xyz'][1]:.1f}, {cb['xyz'][2]:.1f}): "
                f"exterior chamfer stops abruptly at unchamfered {cb['arc_len_mm']:.1f} mm "
                f"{'R' + str(cb['corner_radius_mm']) + ' corner arc' if cb['corner_radius_mm'] > 0 else 'convex edge'} (use tangent_chain=True)!"
            ),
        })

    # Report pinched fillet junctions (FAIL — Pass 3 Images 1 & 4!)
    for pj in pinched_junctions[:8]:
        defects.append({
            "check": "Check 3: Fillet & Edge Consistency",
            "code": "PINCHED_FILLET_JUNCTION",
            "severity": "FAIL",
            "xyz": pj["xyz"],
            "subtype": pj["subtype"],
            "radius_mm": pj["radius_mm"],
            "message": (
                f"Pinched fillet junction at ({pj['xyz'][0]:.1f}, {pj['xyz'][1]:.1f}, {pj['xyz'][2]:.1f}): "
                f"{pj['detail']}!"
            ),
        })

    # Report unfilleted concave interior corners (FAIL for major >= 6 mm corners, WARN for shorter ones)
    interior_corners.sort(key=lambda e: e["length"], reverse=True)
    major_interior = [e for e in interior_corners if e["length"] >= 6.0]
    for ic in interior_corners[:8]:
        sev = "FAIL" if ic["length"] >= 8.0 else "WARN"
        defects.append({
            "check": "Check 3: Fillet & Edge Consistency",
            "code": "UNFILLETED_INTERIOR_CORNER",
            "severity": sev,
            "xyz": [round(float(c), 2) for c in ic["mid"]],
            "length_mm": round(ic["length"], 1),
            "groove_deg": ic["groove_deg"],
            "message": (
                f"Unfilleted concave interior corner ({ic['length']:.1f} mm long, {ic['groove_deg']:.0f}° groove) "
                f"at ({ic['mid'][0]:.1f}, {ic['mid'][1]:.1f}, {ic['mid'][2]:.1f}) — fillet interior corners FIRST!"
            ),
        })

    # 3F. Buildplate-Touching Edge Craftsmanship Audit:
    #     (a) BUILDPLATE_FILLET (FAIL): horizontal convex fillet directly bordering a planar buildplate face
    #         (produces 70-85 deg first-layer overhang curling & elephant's foot).
    #     (b) MISSING_BED_CHAMFER (WARN): sharp >= 75 deg exterior edges on the buildplate face left unchamfered
    #         (recommend 0.4-0.6 mm 45 deg bed chamfer via tangent_chain=True, unless --allow-sharp-bed).
    bed_plane_faces: set = set()
    for f in faces:
        nm = f["name"]
        if _face_kind(nm) != "plane":
            continue
        pn = f.get("plane_normal")
        if pn is None:
            continue
        if float(np.dot(_norm(np.asarray(pn, dtype=np.float64)), d_down)) > 0.985:
            cent = np.asarray(f["centroid"], dtype=np.float64)
            if _on_print_bed(cent):
                bed_plane_faces.add(nm)

    # Precompute steep downward-facing (>57 deg overhang, dot > 0.84) near-bed mesh triangles
    # to cleanly distinguish true curved/toroidal buildplate fillets (70-88 deg tangency to bed)
    # from 45-deg rounded-corner chamfer cones (~45 deg, dot ~0.71) and vertical engraved text walls (dot ~0)!
    steep_bed_tri_pts: Optional[np.ndarray] = None
    if mesh is not None and len(mesh.faces) > 0:
        _V = np.asarray(mesh.vertices, dtype=np.float64)
        _F = np.asarray(mesh.faces, dtype=np.int32)
        _cross = np.cross(_V[_F[:, 1]] - _V[_F[:, 0]], _V[_F[:, 2]] - _V[_F[:, 0]])
        _tlen = np.linalg.norm(_cross, axis=1)
        _ok = _tlen > 1e-8
        if np.any(_ok):
            _tn = _cross[_ok] / _tlen[_ok, None]
            _tc = (_V[_F[_ok, 0]] + _V[_F[_ok, 1]] + _V[_F[_ok, 2]]) / 3.0
            _h = bed_proj_max - (_tc @ d_down)
            _dots = _tn @ d_down
            # True bed fillet curves from 57 deg..87 deg (0.84 < dot < 0.998) right above the bed!
            _smask = (_dots > 0.84) & (_dots < 0.998) & (_h > 0.01) & (_h < 5.0)
            if np.any(_smask):
                steep_bed_tri_pts = _tc[_smask]

    buildplate_fillets: List[Dict[str, Any]] = []
    if bed_plane_faces:
        for be in blend_edges:
            fa_nm, fb_nm = be["fa"], be["fb"]
            if fa_nm in bed_plane_faces and fb_nm not in bed_plane_faces:
                other_nm, other_k = fb_nm, be["kb"]
            elif fb_nm in bed_plane_faces and fa_nm not in bed_plane_faces:
                other_nm, other_k = fa_nm, be["ka"]
            else:
                continue
            if other_k != "blend":
                continue
            st, en, mid = be["start"], be["end"], be["mid"]
            if not (_on_print_bed(st) and _on_print_bed(en)):
                continue
            elen = float(be["edge"].get("length", 0.0))
            if elen < 1.2:
                continue
            of = face_by_name.get(other_nm, {})
            # Flat planar faces (e.g., SolidCraft 45-deg `:blend(...)` chamfers with plane_normal!) are NEVER fillets!
            if of.get("plane_normal") is not None:
                continue
            cyl = of.get("cylinder")
            if cyl:
                c_ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
                # Vertical rounded corner cylinders meeting the bed face are allowed;
                # horizontal fillets rolling along the bed edge (axis parallel to bed) curl!
                if abs(float(np.dot(c_ax, d_down))) >= 0.35:
                    continue
                if cyl_convexity.get(other_nm) == "concave":
                    continue
                rad = float(cyl["radius"])
            else:
                # Curved non-cylindrical surface (toroidal bed corner fillet vs 45-deg chamfer cone vs engraved NURBS text):
                # Only flag if actual mesh triangles adjacent to this bed edge exhibit >57 deg fillet-curling overhang!
                if steep_bed_tri_pts is None or len(steep_bed_tri_pts) == 0:
                    continue
                dists_edge = np.linalg.norm(steep_bed_tri_pts - mid[None, :], axis=1)
                if float(np.min(dists_edge)) > 2.0:
                    continue
                rad = 1.0
                if of.get("torus") and of["torus"].get("minor_radius") is not None:
                    rad = float(of["torus"]["minor_radius"])
            if not any(float(np.linalg.norm(mid - np.asarray(bf["xyz"]))) < 2.5 for bf in buildplate_fillets):
                buildplate_fillets.append({
                    "xyz": [round(float(c), 2) for c in mid],
                    "radius_mm": round(rad, 2),
                    "length_mm": round(elen, 1),
                    "face": other_nm,
                })

    for bf in buildplate_fillets[:6]:
        defects.append({
            "check": "Check 3: Fillet & Edge Consistency",
            "code": "BUILDPLATE_FILLET",
            "severity": "FAIL",
            "xyz": bf["xyz"],
            "radius_mm": bf["radius_mm"],
            "length_mm": bf["length_mm"],
            "message": (
                f"Buildplate-touching fillet (R{bf['radius_mm']:.1f} mm, {bf['length_mm']:.1f} mm long) "
                f"at ({bf['xyz'][0]:.1f}, {bf['xyz'][1]:.1f}, {bf['xyz'][2]:.1f}) — NEVER fillet FDM buildplate edges "
                f"(70-85° overhang curling); use a crisp 0.4-0.6 mm 45° chamfer (tangent_chain=True) instead!"
            ),
        })

    bed_sharp = [
        e for e in sharp_exterior
        if e["on_bed"] and e["turn_deg"] >= 75.0 and e["length"] >= 3.0
    ]
    bed_sharp_total_len = sum(e["length"] for e in bed_sharp)
    if (not allow_sharp_bed) and len(bed_sharp) >= 1 and bed_sharp_total_len >= 10.0:
        worst_bed = max(bed_sharp, key=lambda e: e["length"])
        defects.append({
            "check": "Check 3: Fillet & Edge Consistency",
            "code": "MISSING_BED_CHAMFER",
            "severity": "WARN",
            "xyz": [round(float(c), 2) for c in worst_bed["mid"]],
            "count": len(bed_sharp),
            "total_length_mm": round(bed_sharp_total_len, 1),
            "longest_mm": round(worst_bed["length"], 1),
            "message": (
                f"{len(bed_sharp)} sharp ~90° buildplate-touching exterior edge(s) ({bed_sharp_total_len:.0f} mm total, "
                f"longest {worst_bed['length']:.1f} mm) left unchamfered — finish buildplate edges with a crisp "
                f"0.4-0.6 mm 45° chamfer (tangent_chain=True) to prevent elephant's foot (or pass --allow-sharp-bed)."
            ),
        })

    non_bed_sharp = [e for e in sharp_exterior if not e["on_bed"]]
    if len(non_bed_sharp) >= 4:
        worst_ext = max(non_bed_sharp, key=lambda e: e["length"])
        defects.append({
            "check": "Check 3: Fillet & Edge Consistency",
            "code": "SHARP_EXTERIOR_EDGE",
            "severity": "WARN",
            "xyz": [round(float(c), 2) for c in worst_ext["mid"]],
            "count": len(non_bed_sharp),
            "longest_mm": round(worst_ext["length"], 1),
            "message": (
                f"{len(non_bed_sharp)} sharp exposed exterior edges (longest {worst_ext['length']:.1f} mm) "
                f"left unfilleted — apply a uniform 0.5 mm chamfer or continuous small fillet."
            ),
        })

    # Count distinct filleted blend & chamfer faces (purely geometric — works on asm_*.sc too!)
    blend_face_count = sum(1 for f in faces if face_kinds.get(f["name"]) == "blend")
    chamfer_face_count = sum(1 for f in faces if face_kinds.get(f["name"]) == "chamfer")
    return {
        "skipped_gear": False,
        "unfilleted_interior_count": len(interior_corners),
        "major_interior_count": len(major_interior),
        "partial_fillet_breaks_count": len(partial_breaks),
        "chamfer_chain_breaks_count": len(chamfer_breaks),
        "pinched_fillet_junctions_count": len(pinched_junctions),
        "buildplate_fillets_count": len(buildplate_fillets),
        "missing_bed_chamfer_count": len(bed_sharp) if (not allow_sharp_bed and bed_sharp_total_len >= 10.0) else 0,
        "sharp_exterior_count": len(non_bed_sharp),
        "blend_face_count": blend_face_count,
        "chamfer_face_count": chamfer_face_count,
        "partial_breaks": partial_breaks,
        "chamfer_breaks": chamfer_breaks,
        "pinched_junctions": pinched_junctions,
        "buildplate_fillets": buildplate_fillets,
        "interior_corners": interior_corners,
        "defects": defects,
    }


# ==============================================================================
# CHECK 5 (ASSEMBLY MODE) — Mating Corner Radius Mismatch (Catches Pass 3 Image 3!)
# ==============================================================================

def check_mating_corner_mismatches(
    brep_map: Dict[str, Dict[str, Any]],
    *,
    exclude_bodies: Optional[Sequence[str]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Detect mating/adjacent printed parts sharing a flush seam or <=3.2 mm parallel clamp seam whose
    outer walls align (<=0.6 mm) while one part has a rounded corner (R >= 1.4 mm) and the mating
    part has a sharp 90° (or tiny chamfered) corner protruding across the seam!"""
    mod_names = [bn for bn, bd in brep_map.items() if not bd.get("is_gear") and not _is_ref_body_name(bn, exclude_bodies)]
    per_body_defects: Dict[str, List[Dict[str, Any]]] = {bn: [] for bn in brep_map}
    if len(mod_names) < 2:
        return per_body_defects

    # Reuse WindingTesters, face classifications, and bboxes already computed in audit_body() when available
    cache: Dict[str, Dict[str, Any]] = {}
    for bn in mod_names:
        bd = brep_map[bn]
        V, F = bd["vertices"], bd["triangles"]
        if len(V) == 0 or len(F) == 0:
            continue
        fk = bd.get("_cached_fk")
        ebf = bd.get("_cached_ebf")
        if fk is None or ebf is None:
            fk, ebf = _classify_faces_geometric(bd["faces"], bd["edges"])
        tester = bd.get("_cached_tester")
        if tester is None:
            tester = WindingTester(V, F)
        cache[bn] = {
            "tester": tester,
            "bmin": V.min(axis=0),
            "bmax": V.max(axis=0),
            "faces": bd["faces"],
            "fby": {f["name"]: f for f in bd["faces"]},
            "fk": fk,
            "ebf": ebf,
        }
    mod_names = [bn for bn in mod_names if bn in cache]

    for an in mod_names:
        ca = cache[an]
        tA = ca["tester"]
        # Find all outer convex corner cylindrical blends (R >= 1.4 mm) on Body A with batched ray tests
        cand_a_raw: List[Dict[str, Any]] = []
        probe_pts_a: List[np.ndarray] = []
        for f in ca["faces"]:
            cyl = f.get("cylinder")
            if not cyl:
                continue
            rad = float(cyl["radius"])
            if rad < 1.4 or rad > 15.0:
                continue
            if ca["fk"].get(f["name"]) not in ("blend", "cyl"):
                continue
            ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
            org = np.asarray(cyl["origin"], dtype=np.float64)
            cent = np.asarray(f["centroid"], dtype=np.float64)
            s_c = float(np.dot(cent - org, ax))
            dv = (cent - org) - s_c * ax
            u_rad = _norm(dv)
            if float(np.linalg.norm(u_rad)) < 1e-4:
                continue
            # Find two orthogonal tangent planar walls adjacent to this corner cylinder BEFORE ray testing!
            f_edges = ca["ebf"].get(f["name"], [])
            s_vals: List[float] = []
            t_normals: List[np.ndarray] = []
            for e in f_edges:
                st = np.asarray(e["start"], dtype=np.float64)
                en = np.asarray(e["end"], dtype=np.float64)
                s_vals.append(float(np.dot(st, ax)))
                s_vals.append(float(np.dot(en, ax)))
                fa_nm, fb_nm = _split_edge_faces(e["name"])
                other_nm = fb_nm if fa_nm == f["name"] else fa_nm
                of = ca["fby"].get(other_nm)
                if of and of.get("plane_normal") is not None:
                    on = _norm(np.asarray(of["plane_normal"], dtype=np.float64))
                    if abs(float(np.dot(on, ax))) < 0.15:
                        if not any(float(np.dot(on, q)) > 0.96 for q in t_normals):
                            t_normals.append(on)
            if len(t_normals) < 2 or not s_vals:
                continue
            pair_n = None
            for i in range(len(t_normals)):
                for j in range(i + 1, len(t_normals)):
                    if abs(float(np.dot(t_normals[i], t_normals[j]))) < 0.25:
                        pair_n = (t_normals[i], t_normals[j])
                        break
                if pair_n:
                    break
            if pair_n is None:
                continue
            n1, n2 = pair_n
            org_perp = org - float(np.dot(org, ax)) * ax
            p_sharp_perp = org_perp + rad * n1 + rad * n2
            s_min, s_max = min(s_vals), max(s_vals)
            if s_max - s_min < 2.0:
                continue
            s_mid = 0.5 * (s_min + s_max)
            surf_pt = org + s_c * ax + rad * u_rad
            p_check_a = p_sharp_perp + s_mid * ax - 0.22 * rad * (n1 + n2)
            cand_a_raw.append({
                "r": rad, "ax": ax, "n1": n1, "n2": n2,
                "p_sharp_perp": p_sharp_perp, "s_min": s_min, "s_max": s_max,
            })
            probe_pts_a.append(surf_pt - 0.25 * u_rad)
            probe_pts_a.append(surf_pt + 0.25 * u_rad)
            probe_pts_a.append(p_check_a)

        corners_a: List[Dict[str, Any]] = []
        if cand_a_raw:
            res_a = tA.contains(np.asarray(probe_pts_a, dtype=np.float64)).reshape(len(cand_a_raw), 3)
            for idx_ca, co in enumerate(cand_a_raw):
                if res_a[idx_ca, 0] and (not res_a[idx_ca, 1]) and (not res_a[idx_ca, 2]):
                    corners_a.append(co)

        if not corners_a:
            continue

        probe_offsets = (0.6, 1.5, 2.8, 4.2)
        for bn in mod_names:
            if bn == an:
                continue
            cb = cache[bn]
            # Fast AABB proximity filter (within 3.5 mm)
            if np.any(ca["bmax"] + 3.5 < cb["bmin"]) or np.any(cb["bmax"] + 3.5 < ca["bmin"]):
                continue
            tB = cb["tester"]
            bmin_b = cb["bmin"] - 0.5
            bmax_b = cb["bmax"] + 0.5

            # Batch ALL (corner, end, offset) 5-point probes for (an, bn) into ONE tB.contains() call!
            batch_meta: List[Tuple[int, float, float, float]] = []
            batch_pts: List[np.ndarray] = []
            for ci, co in enumerate(corners_a):
                rad, ax, n1, n2 = co["r"], co["ax"], co["n1"], co["n2"]
                ps = co["p_sharp_perp"]
                for s_end, s_dir in ((co["s_min"], -1.0), (co["s_max"], +1.0)):
                    # Quick AABB filter on sharp corner end before generating probes
                    p_end = ps + s_end * ax
                    if np.any(p_end + 6.0 < bmin_b) or np.any(p_end - 6.0 > bmax_b):
                        continue
                    for off in probe_offsets:
                        s_try = s_end + s_dir * off
                        base_s = ps + s_try * ax
                        w1_in = base_s - 1.6 * rad * n2 - 0.65 * n1
                        w1_out = base_s - 1.6 * rad * n2 + 0.65 * n1
                        w2_in = base_s - 1.6 * rad * n1 - 0.65 * n2
                        w2_out = base_s - 1.6 * rad * n1 + 0.65 * n2
                        sharp_b = base_s - 0.22 * rad * (n1 + n2)
                        batch_meta.append((ci, s_end, s_dir, off))
                        batch_pts.extend((w1_in, w1_out, w2_in, w2_out, sharp_b))

            if not batch_pts:
                continue
            res_b = tB.contains(np.asarray(batch_pts, dtype=np.float64)).reshape(len(batch_meta), 5)
            hit_mask = res_b[:, 0] & (~res_b[:, 1]) & res_b[:, 2] & (~res_b[:, 3]) & res_b[:, 4]
            if not np.any(hit_mask):
                continue

            # Preserve exact first-offset-wins per (corner, s_end, s_dir)
            resolved_ends: set = set()
            for bi in np.nonzero(hit_mask)[0].tolist():
                ci, s_end, s_dir, off = batch_meta[bi]
                end_key = (ci, s_end, s_dir)
                if end_key in resolved_ends:
                    continue
                co = corners_a[ci]
                rad, ax, n1, n2, ps = co["r"], co["ax"], co["n1"], co["n2"], co["p_sharp_perp"]
                ds = np.linspace(0.05, off, 12)
                seam_pts = (ps - 1.6 * rad * n2 - 0.65 * n1)[None, :] + (s_end + s_dir * ds)[:, None] * ax[None, :]
                seam_in = tB.contains(seam_pts)
                first_idx = int(np.argmax(seam_in)) if np.any(seam_in) else 11
                seam_gap = float(ds[first_idx])
                if seam_gap > 3.2:
                    continue
                resolved_ends.add(end_key)
                seam_xyz = [round(float(c), 2) for c in (ps + s_end * ax)]
                if any(
                    d["code"] == "MATING_CORNER_MISMATCH"
                    and float(np.linalg.norm(np.asarray(d["xyz"]) - np.asarray(seam_xyz))) < 4.0
                    for d in per_body_defects[bn]
                ):
                    continue
                per_body_defects[bn].append({
                    "check": "Check 5: Mating Seam Continuity",
                    "code": "MATING_CORNER_MISMATCH",
                    "severity": "FAIL",
                    "xyz": seam_xyz,
                    "mating_body": an,
                    "mating_radius_mm": round(rad, 2),
                    "seam_gap_mm": round(seam_gap, 2),
                    "message": (
                        f"Mating corner mismatch at ({seam_xyz[0]:.1f}, {seam_xyz[1]:.1f}, {seam_xyz[2]:.1f}): "
                        f"{bn} has a sharp 90° corner flush against {an}'s R{rad:.1f} mm rounded corner "
                        f"(seam gap {seam_gap:.2f} mm) — match outer corner radii across mating seams!"
                    ),
                })

    return per_body_defects


# ==============================================================================
# CHECK 4 — FDM Printability & Overhang Audit
# ==============================================================================

def check_fdm_printability(
    mesh: trimesh.Trimesh,
    tester: WindingTester,
    *,
    bed_normal_arg: str = "auto",
    faces: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Evaluate print-bed contact area and >45 deg unsupported overhang % (excluding <=12 mm bridges)."""
    V = np.asarray(mesh.vertices, dtype=np.float64)
    F = np.asarray(mesh.faces, dtype=np.int32)
    tri_v0, tri_v1, tri_v2 = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    cross = np.cross(tri_v1 - tri_v0, tri_v2 - tri_v0)
    tri_areas = 0.5 * np.linalg.norm(cross, axis=1)
    valid = tri_areas > 1e-6
    tri_areas = tri_areas[valid]
    tri_normals = cross[valid] / (2.0 * tri_areas[:, None])
    tri_centroids = (tri_v0[valid] + tri_v1[valid] + tri_v2[valid]) / 3.0
    total_area = float(np.sum(tri_areas))

    # Candidate bed-down directions (pointing INTO the print bed)
    if bed_normal_arg.strip().lower() != "auto":
        vec = _norm(np.array([float(x) for x in bed_normal_arg.split(",")], dtype=np.float64))
        candidates = [(bed_normal_arg, vec)]
    else:
        candidates = [
            ("-Z (upright)", np.array([0.0, 0.0, -1.0])),
            ("+Z (inverted)", np.array([0.0, 0.0, 1.0])),
            ("-X (front plate down)", np.array([-1.0, 0.0, 0.0])),
            ("+X (right side down)", np.array([1.0, 0.0, 0.0])),
            ("-Y (front down)", np.array([0.0, -1.0, 0.0])),
            ("+Y (rear down)", np.array([0.0, 1.0, 0.0])),
        ]
        # Also include top-3 largest non-axis-aligned planar face normals (critical for tilted brackets/gears!)
        if faces:
            planar = [
                (float(f.get("area", 0.0)), _norm(np.asarray(f["plane_normal"], dtype=np.float64)))
                for f in faces
                if f.get("plane_normal") is not None and float(f.get("area", 0.0)) >= 80.0
            ]
            planar.sort(key=lambda x: x[0], reverse=True)
            added = 0
            for area_p, n_p in planar:
                if float(np.linalg.norm(n_p)) < 0.5:
                    continue
                if any(float(np.dot(n_p, cvec)) > 0.992 for _, cvec in candidates):
                    continue
                candidates.append((f"face ({n_p[0]:+.2f},{n_p[1]:+.2f},{n_p[2]:+.2f})", n_p))
                added += 1
                if added >= 3:
                    break

    cos45 = math.cos(math.radians(45.0))  # 0.7071
    results: List[Dict[str, Any]] = []

    for label, d_down in candidates:
        # Height above bed = max_proj - proj(p)
        v_proj = V @ d_down
        bed_proj = float(np.max(v_proj))
        c_heights = bed_proj - (tri_centroids @ d_down)

        dots = tri_normals @ d_down
        # Bed contact faces: aligned with d_down and within 0.35 mm of bed plane
        on_bed = (dots > 0.985) & (c_heights <= 0.35)
        bed_area = float(np.sum(tri_areas[on_bed]))

        # Downward overhang faces steeper than 45 deg above Z_bed + 0.5 mm
        ov_mask = (dots > cos45) & (c_heights > 0.50)
        ov_idx = np.nonzero(ov_mask)[0]
        raw_ov_area = float(np.sum(tri_areas[ov_idx]))

        # Smart bridge filter: sample horizontal support rays in bed plane for overhang centroids
        # A triangle bridges cleanly if along either orthogonal axis in the bed plane it hits solid
        # walls on BOTH +dir and -dir within <= 6.5 mm (total <= 13 mm bridge or horizontal M3 hole top!)
        unsup_area = raw_ov_area
        bridged_area = 0.0
        flat_ceil_area = float(np.sum(tri_areas[ov_idx][dots[ov_idx] > 0.95])) if len(ov_idx) > 0 else 0.0
        worst_ov_xyz = tri_centroids[ov_idx[int(np.argmax(tri_areas[ov_idx]))]].tolist() if len(ov_idx) > 0 else [0.0, 0.0, 0.0]
        worst_fc_xyz = (
            tri_centroids[ov_idx[dots[ov_idx] > 0.95][int(np.argmax(tri_areas[ov_idx][dots[ov_idx] > 0.95]))]].tolist()
            if np.any(dots[ov_idx] > 0.95)
            else worst_ov_xyz
        )

        if len(ov_idx) > 0 and bed_area >= 20.0:
            # Subsample/evaluate unique overhang triangles (group by area; fast for <= 2500 tris!)
            u_b, v_b = _ortho_basis(d_down)
            ov_pts = tri_centroids[ov_idx]
            # Check bridge support at ±2.5, ±5.0, ±6.5 mm slightly ABOVE the overhang ceiling (-0.35*d_down)
            # Wait: a bridge ceiling is supported when there is solid material right at the same height slightly below (+0.4*d_down) at both ends!
            # Even better: check if solid exists at `pt + 0.6*d_down ± s*u_b` (vertical support columns on both sides!)
            # Sample up to 300 largest overhang triangles if huge mesh
            if len(ov_idx) > 300:
                order = np.argsort(tri_areas[ov_idx])[::-1][:300]
                eval_idx = ov_idx[order]
                scale = raw_ov_area / max(1e-6, float(np.sum(tri_areas[eval_idx])))
            else:
                eval_idx = ov_idx
                scale = 1.0

            ep = tri_centroids[eval_idx]
            ea = tri_areas[eval_idx]
            n_ep = len(ep)
            spans = np.array([1.5, 3.0, 4.5, 6.0], dtype=np.float64)
            n_sp = len(spans)
            # 2-stage batched bridge check: test (±u) together, then (±v) only for triangles not already u-bridged!
            ep_base = ep + 0.55 * d_down[None, :]
            off_u = spans[None, :, None] * np.asarray([u_b, -u_b], dtype=np.float64)[:, None, :]  # (2, 4, 3)
            in_u = tester.contains((ep_base[:, None, None, :] + off_u[None, :, :, :]).reshape(-1, 3)).reshape(n_ep, 2, n_sp)
            sup_u = np.any(in_u[:, 0, :], axis=1) & np.any(in_u[:, 1, :], axis=1)
            is_bridged = sup_u.copy()
            idx_rem = np.nonzero(~sup_u)[0]
            if len(idx_rem) > 0:
                off_v = spans[None, :, None] * np.asarray([v_b, -v_b], dtype=np.float64)[:, None, :]
                in_v = tester.contains((ep_base[idx_rem, None, None, :] + off_v[None, :, :, :]).reshape(-1, 3)).reshape(len(idx_rem), 2, n_sp)
                sup_v = np.any(in_v[:, 0, :], axis=1) & np.any(in_v[:, 1, :], axis=1)
                is_bridged[idx_rem] = sup_v
            bridged_area = float(np.sum(ea[is_bridged])) * scale
            unsup_area = max(0.0, raw_ov_area - bridged_area)
            fc_mask = (~is_bridged) & (dots[eval_idx] > 0.95)
            flat_ceil_area = float(np.sum(ea[fc_mask])) * scale
            if np.any(fc_mask):
                fc_sub = eval_idx[fc_mask]
                worst_fc_xyz = tri_centroids[fc_sub[int(np.argmax(tri_areas[fc_sub]))]].tolist()
            if np.any(~is_bridged):
                unb_idx = eval_idx[~is_bridged]
                worst_ov_xyz = tri_centroids[unb_idx[int(np.argmax(tri_areas[unb_idx]))]].tolist()

        unsup_pct = 100.0 * unsup_area / max(1e-6, total_area)
        results.append({
            "orientation": label,
            "bed_normal": [round(float(c), 4) for c in d_down],
            "bed_contact_mm2": round(bed_area, 1),
            "raw_overhang_mm2": round(raw_ov_area, 1),
            "bridged_mm2": round(bridged_area, 1),
            "unsupported_overhang_mm2": round(unsup_area, 1),
            "unsupported_overhang_pct": round(unsup_pct, 2),
            "flat_ceiling_mm2": round(flat_ceil_area, 1),
            "worst_overhang_xyz": [round(float(c), 2) for c in worst_ov_xyz],
            "worst_flat_ceiling_xyz": [round(float(c), 2) for c in worst_fc_xyz],
        })

    # Choose optimal print orientation (require viable bed contact >= 50 mm² if available)
    viable = [r for r in results if r["bed_contact_mm2"] >= 50.0] or results
    best = min(
        viable,
        key=lambda r: (r["flat_ceiling_mm2"] >= 800.0, r["unsupported_overhang_pct"], -r["bed_contact_mm2"]),
    )

    defects: List[Dict[str, Any]] = []
    if best["flat_ceiling_mm2"] >= 250.0:
        fc_sev = "FAIL" if best["flat_ceiling_mm2"] >= 800.0 else "WARN"
        defects.append({
            "check": "Check 4: FDM Printability",
            "code": "UNSUPPORTED_FLAT_CEILING",
            "severity": fc_sev,
            "xyz": best["worst_flat_ceiling_xyz"],
            "orientation": best["orientation"],
            "flat_ceiling_mm2": best["flat_ceiling_mm2"],
            "bed_contact_mm2": best["bed_contact_mm2"],
            "message": (
                f"FDM unsupported horizontal flat ceiling in '{best['orientation']}': "
                f"{best['flat_ceiling_mm2']:.1f} mm² (normal aligned with bed down, >13 mm bridge)."
            ),
        })
    if (best["unsupported_overhang_pct"] > 3.0 and best["unsupported_overhang_mm2"] > 45.0) or best["unsupported_overhang_mm2"] >= 500.0:
        defects.append({
            "check": "Check 4: FDM Printability",
            "code": "UNSUPPORTED_OVERHANG",
            "severity": "WARN",
            "xyz": best["worst_overhang_xyz"],
            "orientation": best["orientation"],
            "unsupported_overhang_mm2": best["unsupported_overhang_mm2"],
            "unsupported_overhang_pct": best["unsupported_overhang_pct"],
            "bed_contact_mm2": best["bed_contact_mm2"],
            "message": (
                f"FDM overhangs in best orientation '{best['orientation']}' "
                f"(bed contact {best['bed_contact_mm2']:.0f} mm²): "
                f"{best['unsupported_overhang_mm2']:.1f} mm² ({best['unsupported_overhang_pct']:.1f}%) "
                f"steep >45° unsupported overhang area."
            ),
        })

    return {
        "best_orientation": best,
        "all_orientations": results,
        "defects": defects,
    }


# ==============================================================================
# CHECK 5 — Isolated Per-Part "Studio Sheet" + Auto Cross-Section Visual Report
# ==============================================================================

def _save_fig_fast(fig: Any, out_png: Path, *, dpi: int = 105) -> None:
    """Save a Matplotlib figure with fast PNG compression (`compress_level=1` / OpenCV C++ imencode)."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if _HAS_CV2:
        fig.canvas.draw()
        rgba = np.asarray(fig.canvas.buffer_rgba())
        bgr = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
        ok, enc = cv2.imencode(".png", bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if ok:
            out_png.write_bytes(enc.tobytes())
            return
    fig.savefig(str(out_png), dpi=dpi, pil_kwargs={"compress_level": 1})


def _render_3d_studio_image(
    V: np.ndarray,
    F: np.ndarray,
    *,
    elev: float,
    azim: float,
    defects: Sequence[Dict[str, Any]],
    width: int = 620,
    height: int = 440,
    base_rgb: Tuple[float, float, float] = (0.34, 0.50, 0.68),
) -> np.ndarray:
    """Blazing-fast OpenCV + NumPy orthographic 3D studio rasterizer with back-face culling and callouts."""
    img = np.full((height, width, 3), (246, 248, 250), dtype=np.uint8)
    if len(V) == 0 or len(F) == 0:
        return img

    el_r, az_r = math.radians(elev), math.radians(azim)
    cam_dir = np.array([math.cos(el_r) * math.cos(az_r), math.cos(el_r) * math.sin(az_r), math.sin(el_r)], dtype=np.float64)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    right = np.cross(world_up, cam_dir)
    rn = float(np.linalg.norm(right))
    if rn < 1e-6:
        right = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    else:
        right /= rn
    up = np.cross(cam_dir, right)
    up /= max(1e-12, float(np.linalg.norm(up)))

    # Project vertices to camera space
    bmin, bmax = V.min(axis=0), V.max(axis=0)
    center = 0.5 * (bmin + bmax)
    Vc = V - center[None, :]
    vx = Vc @ right
    vy = Vc @ up
    vz = Vc @ cam_dir

    # Compute screen transform preserving exact 1:1 aspect ratio with subtle margin
    span_x = max(1e-4, float(vx.max() - vx.min()))
    span_y = max(1e-4, float(vy.max() - vy.min()))
    scale = min((width * 0.84) / span_x, (height * 0.82) / span_y)
    cx_cam = 0.5 * float(vx.min() + vx.max())
    cy_cam = 0.5 * float(vy.min() + vy.max())
    px_all = np.rint((vx - cx_cam) * scale + width * 0.5).astype(np.int32)
    py_all = np.rint(height * 0.5 - (vy - cy_cam) * scale).astype(np.int32)

    # Back-face cull BEFORE computing 3D normal lengths (halves norm work) & drop sub-pixel slivers
    v0, v1, v2 = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    nrm = np.cross(v1 - v0, v2 - v0)
    front_dot = (nrm @ cam_dir) > 0.0
    if np.any(front_dot):
        nrm_c = nrm[front_dot]
        nl = np.linalg.norm(nrm_c, axis=1)
        ok_n = nl > 1e-8
        F_f = F[front_dot][ok_n]
        nrm_f = nrm_c[ok_n] / nl[ok_n, None]
    else:
        nl = np.linalg.norm(nrm, axis=1)
        F_f = F
        nrm_f = nrm / np.maximum(nl[:, None], 1e-8)
    if len(F_f) == 0:
        nl = np.linalg.norm(nrm, axis=1)
        F_f = F
        nrm_f = nrm / np.maximum(nl[:, None], 1e-8)

    # Projected 2D pixel coordinates & sub-pixel area cull (keeps 100% of visible faces watertight!)
    px0, px1, px2 = px_all[F_f[:, 0]], px_all[F_f[:, 1]], px_all[F_f[:, 2]]
    py0, py1, py2 = py_all[F_f[:, 0]], py_all[F_f[:, 1]], py_all[F_f[:, 2]]
    area2_px = np.abs((px1 - px0) * (py2 - py0) - (px2 - px0) * (py1 - py0))
    vis = area2_px >= 1
    if np.any(vis):
        F_f = F_f[vis]
        nrm_f = nrm_f[vis]

    # Studio 2-point directional key + cool rim lighting aligned with camera
    light1 = _norm(cam_dir + np.array([0.25, -0.35, 0.65]))
    light2 = _norm(-cam_dir * 0.4 + np.array([-0.5, 0.6, 0.4]))
    diff1 = np.clip(nrm_f @ light1, 0.0, 1.0)
    diff2 = np.clip(nrm_f @ light2, 0.0, 1.0)
    shade = 0.28 + 0.58 * diff1 + 0.16 * diff2
    cols_u8 = np.clip(np.asarray(base_rgb)[None, :] * shade[:, None] * 255.0, 0, 255).astype(np.uint8)

    # Painter's algorithm back-to-front sort by triangle centroid depth
    z_tri = vz[F_f[:, 0]] + vz[F_f[:, 1]] + vz[F_f[:, 2]]
    order = np.argsort(z_tri)
    F_ord = F_f[order]
    cols_list = cols_u8[order].tolist()

    pts_tri = np.empty((len(F_ord), 3, 2), dtype=np.int32)
    pts_tri[:, :, 0] = px_all[F_ord]
    pts_tri[:, :, 1] = py_all[F_ord]

    # Rasterize shaded triangles in C++ using pre-converted color tuples
    fill_convex = cv2.fillConvexPoly
    for tri_pts, col_rgb in zip(pts_tri, cols_list):
        fill_convex(img, tri_pts, col_rgb)
    cv2.rectangle(img, (0, 0), (width - 1, height - 1), (218, 224, 232), 1)

    # Overlay numbered RED/AMBER defect callout markers projected to exact 2D screen coords
    color_rgb = {"CRITICAL": (225, 29, 72), "FAIL": (220, 38, 38), "WARN": (217, 119, 6)}
    for idx, d in enumerate(defects[:10], 1):
        xyz = d.get("xyz")
        if not xyz:
            continue
        p = np.asarray(xyz, dtype=np.float64) - center
        sx = int(round((float(np.dot(p, right)) - cx_cam) * scale + width * 0.5))
        sy = int(round(height * 0.5 - (float(np.dot(p, up)) - cy_cam) * scale))
        sx = max(14, min(width - 15, sx))
        sy = max(18, min(height - 15, sy))
        col = color_rgb.get(d["severity"], (220, 38, 38))
        cv2.circle(img, (sx, sy), 9, col, 2, cv2.LINE_AA)
        cv2.circle(img, (sx, sy), 3, col, -1, cv2.LINE_AA)
        label = f"#{idx}"
        bx, by = max(16, min(width - 28, sx - 10)), max(16, sy - 16)
        cv2.rectangle(img, (bx - 3, by - 11), (bx + 8 * len(label) + 2, by + 3), col, -1)
        cv2.rectangle(img, (bx - 3, by - 11), (bx + 8 * len(label) + 2, by + 3), (255, 255, 255), 1)
        cv2.putText(img, label, (bx, by), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (255, 255, 255), 1, cv2.LINE_AA)
    return img


def _render_3d_studio_view(
    ax: Any,
    V: np.ndarray,
    F: np.ndarray,
    *,
    elev: float,
    azim: float,
    title: str,
    defects: Sequence[Dict[str, Any]],
    base_rgb: Tuple[float, float, float] = (0.34, 0.50, 0.68),
) -> None:
    """Fast shaded isolated studio render with numbered red defect callouts."""
    # Fast 2D OpenCV studio path when given a standard 2D Axes (100x faster than mplot3d!)
    if _HAS_CV2 and not hasattr(ax, "add_collection3d"):
        ax.set_axis_off()
        img = _render_3d_studio_image(V, F, elev=elev, azim=azim, defects=defects, base_rgb=base_rgb)
        ax.imshow(img, aspect="auto", interpolation="bilinear")
        ax.set_title(title, fontsize=10, fontweight="bold", color="#1A2433", pad=6)
        return

    _, _, _, Poly3DCollection = _import_matplotlib()
    # Disable 3D axis/tick layout BEFORE adding collections so mplot3d never computes hidden ticks!
    ax.set_axis_off()

    tris_all = V[F]
    v0, v1, v2 = tris_all[:, 0], tris_all[:, 1], tris_all[:, 2]
    nrm = np.cross(v1 - v0, v2 - v0)
    nl = np.linalg.norm(nrm, axis=1)

    el_r, az_r = math.radians(elev), math.radians(azim)
    cam_dir = np.array([math.cos(el_r) * math.cos(az_r), math.cos(el_r) * math.sin(az_r), math.sin(el_r)])
    front = (nl > 1e-8) & ((nrm @ cam_dir) > -0.05)
    if np.any(front):
        tris = tris_all[front]
        nrm = nrm[front] / nl[front, None]
    else:
        tris = tris_all
        nrm = nrm / np.maximum(nl[:, None], 1e-8)

    if len(tris) > 3500:
        step = max(1, len(tris) // 3200)
        tris = tris[::step]
        nrm = nrm[::step]

    light1 = _norm(cam_dir + np.array([0.25, -0.35, 0.65]))
    light2 = _norm(-cam_dir * 0.4 + np.array([-0.5, 0.6, 0.4]))
    diff1 = np.clip(nrm @ light1, 0.0, 1.0)
    diff2 = np.clip(nrm @ light2, 0.0, 1.0)
    shade = 0.28 + 0.58 * diff1 + 0.16 * diff2
    rgb = np.clip(np.asarray(base_rgb)[None, :] * shade[:, None], 0.0, 1.0)
    rgba = np.column_stack([rgb, np.ones(len(rgb))])

    poly = Poly3DCollection(tris, facecolors=rgba, edgecolors="none", linewidths=0.0)
    ax.add_collection3d(poly)

    bmin, bmax = V.min(axis=0), V.max(axis=0)
    center = 0.5 * (bmin + bmax)
    span = float(np.max(bmax - bmin)) * 0.56
    ax.set_xlim(center[0] - span, center[0] + span)
    ax.set_ylim(center[1] - span, center[1] + span)
    ax.set_zlim(center[2] - span, center[2] + span)
    ax.set_box_aspect([1, 1, 1])
    ax.view_init(elev=elev, azim=azim)
    ax.set_facecolor("#F6F8FA")
    ax.set_title(title, fontsize=10, fontweight="bold", color="#1A2433", pad=8)

    # Batch defect scatter markers into 2 scatter calls instead of 2*N calls
    color_map = {"CRITICAL": "#E11D48", "FAIL": "#DC2626", "WARN": "#D97706"}
    pts_x: List[float] = []
    pts_y: List[float] = []
    pts_z: List[float] = []
    pts_c: List[str] = []
    for idx, d in enumerate(defects[:10], 1):
        xyz = d.get("xyz")
        if not xyz:
            continue
        col = color_map.get(d["severity"], "#DC2626")
        pts_x.append(xyz[0])
        pts_y.append(xyz[1])
        pts_z.append(xyz[2])
        pts_c.append(col)
        ax.text(
            xyz[0], xyz[1], xyz[2] + span * 0.08, f"#{idx}",
            color="white", fontsize=7.5, fontweight="bold", ha="center", va="center",
            bbox=dict(boxstyle="round,pad=0.18", facecolor=col, edgecolor="white", linewidth=0.8),
            zorder=25,
        )
    if pts_x:
        ax.scatter(pts_x, pts_y, pts_z, s=115, facecolors="none", edgecolors=pts_c, linewidths=2.2, depthshade=False, zorder=20)
        ax.scatter(pts_x, pts_y, pts_z, s=28, c=pts_c, depthshade=False, zorder=21)


def _select_balanced_defects(defects: Sequence[Dict[str, Any]], max_items: int) -> List[Dict[str, Any]]:
    """Select top defects balanced across ALL failing check categories so Check 1, 2, 3, and 4 all show visually!"""
    if len(defects) <= max_items:
        return list(defects)
    picked: List[Dict[str, Any]] = []
    seen_ids: set = set()
    # Priority order: ensure top Image-1 (HOLE_BREACHED), Image-2 (THIN_STRUCTURAL_NECK),
    # Image-3 (INCONSISTENT_PARTIAL_FILLET & UNFILLETED_INTERIOR_CORNER), and Check 4 all appear!
    quotas = [
        ("HOLE_BREACHED", 2),
        ("THIN_STRUCTURAL_NECK", 2),
        ("BUILDPLATE_FILLET", 2),
        ("CHAMFER_CHAIN_BREAK", 2),
        ("PINCHED_FILLET_JUNCTION", 2),
        ("MATING_CORNER_MISMATCH", 2),
        ("INCONSISTENT_PARTIAL_FILLET", 2),
        ("UNFILLETED_INTERIOR_CORNER", 1),
        ("THIN_HOLE_WALL", 1),
        ("UNSUPPORTED_FLAT_CEILING", 2),
        ("UNSUPPORTED_OVERHANG", 1),
        ("MISSING_BED_CHAMFER", 1),
    ]
    for code, q in quotas:
        added = 0
        for idx, d in enumerate(defects):
            if idx in seen_ids or d["code"] != code:
                continue
            picked.append(d)
            seen_ids.add(idx)
            added += 1
            if added >= q or len(picked) >= max_items:
                break
        if len(picked) >= max_items:
            break
    # Fill any remaining slots in original severity order
    for idx, d in enumerate(defects):
        if len(picked) >= max_items:
            break
        if idx not in seen_ids:
            picked.append(d)
            seen_ids.add(idx)
    return picked


@lru_cache(maxsize=64)
def _get_pil_font(kind: str, size: int) -> Any:
    """Cached TrueType font loader preferring compact fast-shaping faces for Pillow studio sheets."""
    from PIL import ImageFont

    candidates = {
        "bold": ("calibrib.ttf", "DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf"),
        "regular": ("calibri.ttf", "DejaVuSans.ttf", "segoeui.ttf", "arial.ttf"),
        "mono": ("consola.ttf", "DejaVuSansMono.ttf", "lucon.ttf", "cour.ttf"),
        "mono_bold": ("consolab.ttf", "DejaVuSansMono-Bold.ttf", "calibrib.ttf", "courbd.ttf"),
    }.get(kind, ("calibri.ttf", "DejaVuSans.ttf", "arial.ttf"))
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _render_slice_panel_rgb(
    visual_slice: Optional[Dict[str, Any]],
    *,
    width: int = 620,
    height: int = 400,
    compact: bool = False,
) -> Tuple[np.ndarray, str, Tuple[int, int, int]]:
    """Fast OpenCV + NumPy 2D cross-section wall-thickness heatmap or 3D lobe-bridge diagram."""
    canvas = np.full((height, width, 3), (243, 244, 246), dtype=np.uint8)
    if visual_slice is None or visual_slice.get("grid") is None:
        cv2.rectangle(canvas, (0, 0), (width - 1, height - 1), (203, 213, 225), 1)
        return canvas, "No slice available", (26, 36, 51)

    grid = visual_slice["grid"]
    h_g, w_g = grid.shape
    ax_labels = ["X", "Y", "Z"]
    is_lobe = bool(visual_slice.get("is_lobe_bridge"))
    is_pinch = bool(visual_slice.get("is_pinch"))

    cbar_w = 0 if (is_lobe or compact) else 48
    pad_l, pad_r, pad_t, pad_b = 18, 18 + cbar_w, 14, 24
    plot_w = max(32, width - pad_l - pad_r)
    plot_h = max(32, height - pad_t - pad_b)

    # Preserve exact 1:1 geometric aspect ratio of the cross-section
    scale = min(plot_w / max(1, w_g), plot_h / max(1, h_g))
    dw = max(1, int(round(w_g * scale)))
    dh = max(1, int(round(h_g * scale)))
    ox = pad_l + (plot_w - dw) // 2
    oy = pad_t + (plot_h - dh) // 2

    vmax = 8.0
    if is_lobe:
        rgb_src = np.full((h_g, w_g, 3), (242, 244, 246), dtype=np.uint8)
        rgb_src[visual_slice["left_face"]] = (92, 143, 199)
        rgb_src[visual_slice["right_face"]] = (148, 161, 176)
        rgb_src[visual_slice["bridge"]] = (235, 31, 56)
        title = (
            f"BRIDGE NECK {visual_slice['axis']}={visual_slice['coord']:.1f} ({visual_slice['bridge_area_mm2']:.0f} mm2, -{visual_slice['area_drop_pct']:.0f}%)"
            if compact
            else f"3D Lobe-to-Lobe Bridge Bottleneck ({visual_slice['axis']} = {visual_slice['coord']:.1f} mm | Red = Load Transfer)"
        )
        title_col = (153, 27, 27)
    else:
        edt_mm = 2.0 * visual_slice["edt"]
        vmax = max(8.0, min(16.0, float(np.max(edt_mm)) if np.any(grid) else 8.0))
        norm_u8 = np.clip((1.0 - edt_mm / max(1e-6, vmax)) * 255.0, 0, 255).astype(np.uint8)
        bgr_cm = cv2.applyColorMap(norm_u8, cv2.COLORMAP_TURBO)
        rgb_src = cv2.cvtColor(bgr_cm, cv2.COLOR_BGR2RGB)
        rgb_src[~grid] = (243, 244, 246)
        if is_pinch:
            title = (
                f"PINCH Slice {visual_slice['axis']}={visual_slice['coord']:.1f} (t={visual_slice['bridge_thick_mm']:.1f} mm)"
                if compact
                else f"Cross-Section Bottleneck ({visual_slice['axis']} = {visual_slice['coord']:.1f} mm, Area = {visual_slice['slice_area_mm2']:.0f} mm2)"
            )
            title_col = (153, 27, 27)
        else:
            title = (
                f"Slice {visual_slice['axis']}={visual_slice['coord']:.1f} (t={visual_slice['bridge_thick_mm']:.1f} mm)"
                if compact
                else f"Auto Cross-Section Thickness Map ({visual_slice['axis']} = {visual_slice['coord']:.1f} mm, Area = {visual_slice['slice_area_mm2']:.0f} mm2)"
            )
            title_col = (26, 36, 51)

    # Flip vertically (origin='lower') and scale cleanly with nearest-neighbor pixel sharpness
    rgb_flipped = rgb_src[::-1]
    resized = cv2.resize(rgb_flipped, (dw, dh), interpolation=cv2.INTER_NEAREST)
    canvas[oy : oy + dh, ox : ox + dw] = resized
    cv2.rectangle(canvas, (ox, oy), (ox + dw - 1, oy + dh - 1), (203, 213, 225), 1)

    # Colorbar for thickness heatmap in full studio sheet
    if (not is_lobe) and (not compact) and cbar_w > 0:
        bx0 = width - cbar_w + 8
        bx1 = bx0 + 14
        grad = np.linspace(0, 255, plot_h, dtype=np.uint8)[:, None]
        bar_bgr = cv2.applyColorMap(grad, cv2.COLORMAP_TURBO)
        bar_rgb = cv2.cvtColor(bar_bgr, cv2.COLOR_BGR2RGB)
        canvas[pad_t : pad_t + plot_h, bx0:bx1] = bar_rgb
        cv2.rectangle(canvas, (bx0, pad_t), (bx1 - 1, pad_t + plot_h - 1), (148, 163, 184), 1)
        cv2.putText(canvas, f"{vmax:.0f}", (bx1 + 3, pad_t + 10), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (51, 65, 85), 1, cv2.LINE_AA)
        cv2.putText(canvas, f"{vmax * 0.5:.0f}", (bx1 + 3, pad_t + plot_h // 2 + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (51, 65, 85), 1, cv2.LINE_AA)
        cv2.putText(canvas, "0mm", (bx1 + 2, pad_t + plot_h - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.32, (51, 65, 85), 1, cv2.LINE_AA)

    # Axis label footer
    u_lbl = ax_labels[visual_slice["ui"]]
    v_lbl = ax_labels[visual_slice["vi"]]
    cv2.putText(
        canvas,
        f"{u_lbl}: [{visual_slice['u_min']:.0f}..{visual_slice['u_max']:.0f}] mm  |  {v_lbl}: [{visual_slice['v_min']:.0f}..{visual_slice['v_max']:.0f}] mm",
        (pad_l, height - 7),
        cv2.FONT_HERSHEY_SIMPLEX, 0.36, (71, 85, 105), 1, cv2.LINE_AA,
    )

    # Pinch / bridge marker circle
    if is_lobe or is_pinch:
        u_span = max(1e-6, float(visual_slice["u_max"] - visual_slice["u_min"]))
        v_span = max(1e-6, float(visual_slice["v_max"] - visual_slice["v_min"]))
        px_u = float(visual_slice["xyz"][visual_slice["ui"]])
        px_v = float(visual_slice["xyz"][visual_slice["vi"]])
        cx = int(round(ox + ((px_u - visual_slice["u_min"]) / u_span) * dw))
        cy = int(round(oy + (1.0 - (px_v - visual_slice["v_min"]) / v_span) * dh))
        rad_px = max(8, int(round((7.5 if is_lobe else 5.5) * dw / u_span)))
        cv2.circle(canvas, (cx, cy), rad_px, (225, 29, 72), 2, cv2.LINE_AA)
        if not compact:
            tag = (
                f"BRIDGE: {visual_slice['bridge_area_mm2']:.0f} mm2 (t={visual_slice['bridge_thick_mm']:.1f} mm)"
                if is_lobe
                else f"THIN NECK: {visual_slice['bridge_thick_mm']:.2f} mm"
            )
            tx = max(pad_l + 4, min(width - cbar_w - 190, cx + rad_px + 6))
            ty = max(pad_t + 16, min(height - 34, cy - 6))
            cv2.rectangle(canvas, (tx - 4, ty - 12), (tx + min(185, 6 * len(tag) + 6), ty + 5), (225, 29, 72), -1)
            cv2.putText(canvas, tag, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (255, 255, 255), 1, cv2.LINE_AA)

    cv2.rectangle(canvas, (0, 0), (width - 1, height - 1), (203, 213, 225), 1)
    return canvas, title, title_col


def _write_rgb_png_fast(rgb: np.ndarray, out_png: Path) -> None:
    """Write an RGB uint8 numpy array to PNG with fast C++ OpenCV compression level 1."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if _HAS_CV2:
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        ok, enc = cv2.imencode(".png", bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if ok:
            out_png.write_bytes(enc.tobytes())
            return
    from PIL import Image
    Image.fromarray(rgb).save(str(out_png), format="PNG", compress_level=1)


def _render_studio_audit_sheet_fast(
    part_report: Dict[str, Any],
    V: np.ndarray,
    F: np.ndarray,
    visual_slice: Optional[Dict[str, Any]],
    out_png: Path,
) -> None:
    """Ultra-fast pure OpenCV + Pillow 4-panel Studio DFM Audit Sheet (~35 ms vs 3,100 ms in Matplotlib)."""
    from PIL import Image, ImageDraw

    W, H = 1480, 1020
    canvas = np.full((H, W, 3), 255, dtype=np.uint8)
    name = part_report["body"]
    defects = _select_balanced_defects(part_report["defects"], 10)
    verdict = part_report["status"]

    has_bottom_breach = any(
        d["code"] == "HOLE_BREACHED" and d["xyz"][2] < 0.5 * (V[:, 2].min() + V[:, 2].max())
        for d in part_report["defects"]
    )
    v2_elev = -28.0 if has_bottom_breach else 24.0
    v2_azim = -132.0 if has_bottom_breach else 52.0
    v2_label = "Underside Iso (Breach / Counterbore Check)" if has_bottom_breach else "Rear-Right Iso (Collar & Fillet Check)"

    pw, ph = 690, 420
    # Panel 1 & 2 (3D Studio Isos)
    img1 = _render_3d_studio_image(V, F, elev=26.0, azim=-48.0, defects=defects, width=pw, height=ph)
    img2 = _render_3d_studio_image(V, F, elev=v2_elev, azim=v2_azim, defects=defects, width=pw, height=ph)
    # Panel 3 (2D Cross-Section)
    img3, sl_title, sl_tcol = _render_slice_panel_rgb(visual_slice, width=pw, height=ph, compact=False)

    x_left, x_right = 34, 756
    y_top, y_bot = 86, 566
    canvas[y_top : y_top + ph, x_left : x_left + pw] = img1
    canvas[y_top : y_top + ph, x_right : x_right + pw] = img2
    canvas[y_bot : y_bot + ph, x_left : x_left + pw] = img3

    pil_img = Image.fromarray(canvas)
    draw = ImageDraw.Draw(pil_img)

    f_title = _get_pil_font("bold", 20)
    f_sub = _get_pil_font("bold", 14)
    f_banner = _get_pil_font("bold", 15)
    f_mono = _get_pil_font("mono", 12)
    f_mono_b = _get_pil_font("bold", 12)
    f_body = _get_pil_font("regular", 11)

    draw.text((W // 2, 26), f"SolidCraft B-Rep DFM Studio Audit  —  {name}  ({part_report['source_file']})", fill=(15, 23, 42), font=f_title, anchor="mm")
    draw.text((x_left + pw // 2, y_top - 16), "Front-Left Studio Iso (Defect Callouts)", fill=(26, 36, 51), font=f_sub, anchor="mm")
    draw.text((x_right + pw // 2, y_top - 16), v2_label, fill=(26, 36, 51), font=f_sub, anchor="mm")
    draw.text((x_left + pw // 2, y_bot - 16), sl_title, fill=sl_tcol, font=f_sub, anchor="mm")

    # Panel 4 (Bottom-Right): Structured DFM Scorecard
    c1 = part_report["check1_holes"]
    c2 = part_report["check2_thin_necks"]
    c3 = part_report["check3_fillets"]
    c4 = part_report["check4_fdm"]["best_orientation"]
    counts = part_report["counts"]

    banner_col = (220, 38, 38) if verdict == "FAIL" else ((217, 119, 6) if verdict == "WARN" else (21, 128, 61))
    draw.rounded_rectangle([x_right, y_bot, x_right + pw, y_bot + 44], radius=8, fill=banner_col)
    draw.text(
        (x_right + 16, y_bot + 22),
        f"VERDICT: {verdict}   |   CRITICAL: {counts['CRITICAL']}   FAIL: {counts['FAIL']}   WARN: {counts['WARN']}",
        fill=(255, 255, 255), font=f_banner, anchor="lm",
    )

    kpi_lines = [
        f"Check 1 (Holes/Slots): {c1['holes_checked']} holes, {c1['slots_checked']} slots | {len(c1['defects'])} issues",
        f"Check 2 (Thin Necks):  Vol={c2['volume_cm3']:.1f} cm3 | Min={c2['axis_min_area_mm2']} mm2 | {len(c2['defects'])} necks",
        f"Check 3 (Fillets):     {c3['partial_fillet_breaks_count']} pf, {c3.get('chamfer_chain_breaks_count', 0)} ch, {c3.get('pinched_fillet_junctions_count', 0)} pinch, {c3['unfilleted_interior_count']} int | Mate:{part_report.get('check5_mating', {}).get('mismatches_count', 0)}",
        f"Check 4 (FDM Print):   Bed={c4['orientation']} ({c4['bed_contact_mm2']:.0f} mm2) | Overhang={c4['unsupported_overhang_pct']:.1f}%",
    ]
    yp = y_bot + 56
    for kl in kpi_lines:
        draw.text((x_right + 8, yp), kl[:92], fill=(31, 41, 55), font=f_mono)
        yp += 19

    draw.line([(x_right, yp + 4), (x_right + pw, yp + 4)], fill=(203, 213, 225), width=1)
    yp += 12
    draw.text((x_right + 8, yp), "NUMBERED DEFECT CALLOUTS (MATCHING 3D RED MARKERS):", fill=(17, 24, 39), font=f_mono_b)
    yp += 20

    if not defects:
        draw.text((x_right + 12, yp + 6), "PASS — Zero DFM defects detected on this part!", fill=(21, 128, 61), font=f_banner)
    else:
        for idx, d in enumerate(defects[:9], 1):
            col = (225, 29, 72) if d["severity"] == "CRITICAL" else ((220, 38, 38) if d["severity"] == "FAIL" else (180, 83, 9))
            msg = d["message"]
            if len(msg) > 94:
                msg = msg[:91] + "..."
            draw.text((x_right + 8, yp), f"#{idx} [{d['severity']:8s}] {d['code']}:", fill=col, font=f_mono_b)
            draw.text((x_right + 22, yp + 14), msg, fill=(55, 65, 81), font=f_body)
            yp += 31
            if yp > y_bot + ph - 18:
                break

    out_png.parent.mkdir(parents=True, exist_ok=True)
    pil_img.save(str(out_png), format="PNG", compress_level=1)


def _render_combined_summary_sheet_fast(
    part_entries: Sequence[Tuple[Dict[str, Any], np.ndarray, np.ndarray, Optional[Dict[str, Any]]]],
    out_png: Path,
) -> None:
    """Ultra-fast pure OpenCV + Pillow multi-part summary sheet (~120 ms vs 8,900 ms in Matplotlib)."""
    from PIL import Image, ImageDraw

    n = len(part_entries)
    W = 1320
    header_h = 52
    row_h = 280
    H = header_h + n * row_h + 16
    canvas = np.full((H, W, 3), 255, dtype=np.uint8)

    col1_x, col1_w = 20, 380
    col2_x, col2_w = 418, 366
    col3_x, col3_w = 802, 498
    panel_h = 240

    def _render_row_panels(idx_entry: Tuple[int, Tuple[Dict[str, Any], np.ndarray, np.ndarray, Optional[Dict[str, Any]]]]) -> Tuple[int, int, Dict[str, Any], List[Dict[str, Any]], np.ndarray, np.ndarray, str, Tuple[int, int, int]]:
        i, (rep, V, F, vsl) = idx_entry
        y0 = header_h + i * row_h + 24
        defects = _select_balanced_defects(rep["defects"], 6)
        has_bot = any(d["code"] == "HOLE_BREACHED" and d["xyz"][2] < 0.5 * (V[:, 2].min() + V[:, 2].max()) for d in defects)
        img_3d = _render_3d_studio_image(
            V, F,
            elev=-26.0 if has_bot else 24.0,
            azim=-132.0 if has_bot else -48.0,
            defects=defects,
            width=col1_w,
            height=panel_h,
        )
        img_sl, sl_title, sl_col = _render_slice_panel_rgb(vsl, width=col2_w, height=panel_h, compact=True)
        return i, y0, rep, defects, img_3d, img_sl, sl_title, sl_col

    indexed = list(enumerate(part_entries))
    if n > 1:
        with ThreadPoolExecutor(max_workers=min(n, max(2, os.cpu_count() or 4))) as pool:
            rendered_rows = list(pool.map(_render_row_panels, indexed))
    else:
        rendered_rows = [_render_row_panels(indexed[0])]

    row_meta: List[Tuple[int, Dict[str, Any], List[Dict[str, Any]], str, Tuple[int, int, int]]] = []
    for _, y0, rep, defects, img_3d, img_sl, sl_title, sl_col in rendered_rows:
        canvas[y0 : y0 + panel_h, col1_x : col1_x + col1_w] = img_3d
        canvas[y0 : y0 + panel_h, col2_x : col2_x + col2_w] = img_sl
        row_meta.append((y0, rep, defects, sl_title, sl_col))

    pil_img = Image.fromarray(canvas)
    draw = ImageDraw.Draw(pil_img)
    f_title = _get_pil_font("bold", 19)
    f_sub = _get_pil_font("bold", 12)
    f_banner = _get_pil_font("bold", 12)
    f_mono_b = _get_pil_font("bold", 11)
    f_body = _get_pil_font("regular", 10)

    draw.text(
        (W // 2, 24),
        f"SolidCraft B-Rep DFM Audit Benchmark  —  {part_entries[0][0]['source_file']} ({n} Parts)",
        fill=(15, 23, 42), font=f_title, anchor="mm",
    )

    for y0, rep, defects, sl_title, sl_col in row_meta:
        draw.text((col1_x + col1_w // 2, y0 - 11), f"{rep['body']} ({rep['status']})", fill=(26, 36, 51), font=f_sub, anchor="mm")
        draw.text((col2_x + col2_w // 2, y0 - 11), sl_title[:52], fill=sl_col, font=f_sub, anchor="mm")

        cnt = rep["counts"]
        bcol = (220, 38, 38) if rep["status"] == "FAIL" else ((217, 119, 6) if rep["status"] == "WARN" else (21, 128, 61))
        draw.rounded_rectangle([col3_x, y0, col3_x + col3_w, y0 + 30], radius=6, fill=bcol)
        draw.text(
            (col3_x + 10, y0 + 15),
            f"{rep['body']}  |  {rep['status']}  (CRIT:{cnt['CRITICAL']} FAIL:{cnt['FAIL']} WARN:{cnt['WARN']})",
            fill=(255, 255, 255), font=f_banner, anchor="lm",
        )
        yp = y0 + 38
        if not defects:
            draw.text((col3_x + 10, yp + 4), "PASS — Zero DFM defects detected!", fill=(21, 128, 61), font=f_banner)
        else:
            for idx_d, d in enumerate(defects[:6], 1):
                col = (225, 29, 72) if d["severity"] == "CRITICAL" else ((220, 38, 38) if d["severity"] == "FAIL" else (180, 83, 9))
                msg = d["message"]
                if len(msg) > 80:
                    msg = msg[:77] + "..."
                draw.text((col3_x + 6, yp), f"#{idx_d} [{d['severity']}] {d['code']}", fill=col, font=f_mono_b)
                draw.text((col3_x + 14, yp + 13), msg, fill=(55, 65, 81), font=f_body)
                yp += 32
                if yp > y0 + panel_h - 16:
                    break

    out_png.parent.mkdir(parents=True, exist_ok=True)
    pil_img.save(str(out_png), format="PNG", compress_level=1)


def render_studio_audit_sheet(
    part_report: Dict[str, Any],
    V: np.ndarray,
    F: np.ndarray,
    visual_slice: Optional[Dict[str, Any]],
    out_png: Path,
) -> None:
    """Render an isolated 4-panel Studio DFM Audit Sheet PNG with 3D views + 2D thin-neck cross-section."""
    if _HAS_CV2:
        _render_studio_audit_sheet_fast(part_report, V, F, visual_slice, out_png)
        return
    plt, Circle, FancyBboxPatch, _ = _import_matplotlib()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    name = part_report["body"]
    defects = _select_balanced_defects(part_report["defects"], 10)
    verdict = part_report["status"]

    fig = plt.figure(figsize=(14.4, 10.0), dpi=105, facecolor="white")
    gs = fig.add_gridspec(2, 2, left=0.04, right=0.97, top=0.90, bottom=0.05, wspace=0.14, hspace=0.18)

    # Pick smart camera angles: View 1 = Front-Left Iso; View 2 = Underside/Rear Iso (exposes Image 1 & 3!)
    has_bottom_breach = any(
        d["code"] == "HOLE_BREACHED" and d["xyz"][2] < 0.5 * (V[:, 2].min() + V[:, 2].max())
        for d in part_report["defects"]
    )
    v2_elev = -28.0 if has_bottom_breach else 24.0
    v2_azim = -132.0 if has_bottom_breach else 52.0
    v2_label = "Underside Iso (Breach / Counterbore Check)" if has_bottom_breach else "Rear-Right Iso (Collar & Fillet Check)"

    proj_kw = {} if _HAS_CV2 else {"projection": "3d"}
    ax1 = fig.add_subplot(gs[0, 0], **proj_kw)
    _render_3d_studio_view(ax1, V, F, elev=26.0, azim=-48.0, title="Front-Left Studio Iso (Defect Callouts)", defects=defects)

    ax2 = fig.add_subplot(gs[0, 1], **proj_kw)
    _render_3d_studio_view(ax2, V, F, elev=v2_elev, azim=v2_azim, title=v2_label, defects=defects)

    # Panel 3 (Bottom-Left): Auto Cross-Section Wall-Thickness / 3D Lobe-Bridge Heatmap (highlights Image 2!)
    ax3 = fig.add_subplot(gs[1, 0])
    if visual_slice is not None and visual_slice.get("grid") is not None:
        ext = [visual_slice["u_min"], visual_slice["u_max"], visual_slice["v_min"], visual_slice["v_max"]]
        ax_labels = ["X", "Y", "Z"]
        if visual_slice.get("is_lobe_bridge"):
            # Vivid 3-color structural transfer diagram: Left Lobe (slate-blue), Right Lobe (amber-gray), Bridge (NEON RED!)
            h_g, w_g = visual_slice["grid"].shape
            rgb_img = np.ones((h_g, w_g, 3), dtype=np.float32) * 0.95
            lf, rf, br = visual_slice["left_face"], visual_slice["right_face"], visual_slice["bridge"]
            rgb_img[lf] = [0.36, 0.56, 0.78]
            rgb_img[rf] = [0.58, 0.63, 0.69]
            rgb_img[br] = [0.92, 0.12, 0.22]
            ax3.imshow(rgb_img, origin="lower", extent=ext, interpolation="nearest")
            ax3.set_facecolor("#F3F4F6")
            ax3.set_xlabel(f"{ax_labels[visual_slice['ui']]} (mm)", fontsize=8)
            ax3.set_ylabel(f"{ax_labels[visual_slice['vi']]} (mm)", fontsize=8)
            ax3.grid(True, alpha=0.25, linestyle="--")
            px_u = visual_slice["xyz"][visual_slice["ui"]]
            px_v = visual_slice["xyz"][visual_slice["vi"]]
            ax3.add_patch(Circle((px_u, px_v), radius=7.5, fill=False, edgecolor="#E11D48", linewidth=2.6))
            ax3.annotate(
                f"BRIDGE NECK: {visual_slice['bridge_area_mm2']:.0f} mm²\n(t={visual_slice['bridge_thick_mm']:.1f} mm, -{visual_slice['area_drop_pct']:.0f}% drop)",
                xy=(px_u, px_v), xytext=(px_u + 10, px_v - 18),
                color="white", fontsize=8.0, fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.28", facecolor="#E11D48", edgecolor="white"),
                arrowprops=dict(arrowstyle="->", color="#E11D48", lw=2.0),
            )
            ax3.set_title(
                f"3D Lobe-to-Lobe Bridge Bottleneck ({visual_slice['axis']} = {visual_slice['coord']:.1f} mm | Red = Load Transfer)",
                fontsize=9.3, fontweight="bold", color="#991B1B",
            )
        else:
            edt_mm = 2.0 * visual_slice["edt"]  # local full wall thickness in mm
            masked = np.ma.masked_where(~visual_slice["grid"], edt_mm)
            im = ax3.imshow(
                masked, origin="lower", extent=ext, cmap="turbo_r",
                vmin=0.0, vmax=max(8.0, min(16.0, float(np.max(edt_mm)) if np.any(visual_slice["grid"]) else 8.0)),
                interpolation="nearest",
            )
            cb = fig.colorbar(im, ax=ax3, fraction=0.042, pad=0.03)
            cb.set_label("Local Wall Thickness (mm)", fontsize=8)
            ax3.set_facecolor("#F3F4F6")
            ax3.set_xlabel(f"{ax_labels[visual_slice['ui']]} (mm)", fontsize=8)
            ax3.set_ylabel(f"{ax_labels[visual_slice['vi']]} (mm)", fontsize=8)
            ax3.grid(True, alpha=0.25, linestyle="--")

            if visual_slice.get("is_pinch"):
                px_u = visual_slice["xyz"][visual_slice["ui"]]
                px_v = visual_slice["xyz"][visual_slice["vi"]]
                circ = Circle((px_u, px_v), radius=5.5, fill=False, edgecolor="#E11D48", linewidth=2.5)
                ax3.add_patch(circ)
                ax3.annotate(
                    f"THIN NECK: {visual_slice['bridge_thick_mm']:.2f} mm",
                    xy=(px_u, px_v), xytext=(px_u + 8, px_v + 8),
                    color="white", fontsize=8.5, fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.25", facecolor="#E11D48", edgecolor="white"),
                    arrowprops=dict(arrowstyle="->", color="#E11D48", lw=1.8),
                )
                ax3.set_title(
                    f"Cross-Section Bottleneck ({visual_slice['axis']} = {visual_slice['coord']:.1f} mm, Area = {visual_slice['slice_area_mm2']:.0f} mm²)",
                    fontsize=9.5, fontweight="bold", color="#991B1B",
                )
            else:
                ax3.set_title(
                    f"Auto Cross-Section Thickness Map ({visual_slice['axis']} = {visual_slice['coord']:.1f} mm, Area = {visual_slice['slice_area_mm2']:.0f} mm²)",
                    fontsize=9.5, fontweight="bold", color="#1A2433",
                )
    else:
        ax3.text(0.5, 0.5, "No slice available", ha="center", va="center")
        ax3.axis("off")

    # Panel 4 (Bottom-Right): Structured DFM Scorecard & Numbered Defect Callout Table
    ax4 = fig.add_subplot(gs[1, 1])
    ax4.axis("off")
    ax4.set_xlim(0, 1)
    ax4.set_ylim(0, 1)

    c1 = part_report["check1_holes"]
    c2 = part_report["check2_thin_necks"]
    c3 = part_report["check3_fillets"]
    c4 = part_report["check4_fdm"]["best_orientation"]
    counts = part_report["counts"]

    # Summary KPI Header Cards
    banner_col = "#DC2626" if verdict == "FAIL" else ("#D97706" if verdict == "WARN" else "#15803D")
    ax4.add_patch(FancyBboxPatch((0.01, 0.87), 0.98, 0.11, boxstyle="round,pad=0.015", facecolor=banner_col, edgecolor="none"))
    ax4.text(
        0.03, 0.925,
        f"VERDICT: {verdict}   |   CRITICAL: {counts['CRITICAL']}   FAIL: {counts['FAIL']}   WARN: {counts['WARN']}",
        color="white", fontsize=10.5, fontweight="bold", va="center",
    )

    kpi_lines = [
        f"Check 1 (Holes/Slots):  {c1['holes_checked']} holes, {c1['slots_checked']} slots audited  |  {len(c1['defects'])} issues",
        f"Check 2 (Thin Necks):   Vol = {c2['volume_cm3']:.1f} cm³  |  Min X/Y/Z slice = {c2['axis_min_area_mm2']} mm²  |  {len(c2['defects'])} bottlenecks",
        f"Check 3 (Fillets):      {c3['partial_fillet_breaks_count']} pf, {c3.get('chamfer_chain_breaks_count', 0)} ch-brk, {c3.get('pinched_fillet_junctions_count', 0)} pinch, {c3['unfilleted_interior_count']} int  |  Mating: {part_report.get('check5_mating', {}).get('mismatches_count', 0)}",
        f"Check 4 (FDM Print):    Best bed = {c4['orientation']}  |  Bed = {c4['bed_contact_mm2']:.0f} mm²  |  Unsup overhang = {c4['unsupported_overhang_pct']:.1f}%",
    ]
    y_pos = 0.82
    for kl in kpi_lines:
        ax4.text(0.02, y_pos, kl, fontsize=8.3, color="#1F2937", family="monospace", va="top")
        y_pos -= 0.048

    ax4.plot([0.01, 0.99], [y_pos + 0.01, y_pos + 0.01], color="#CBD5E1", lw=1.0)
    y_pos -= 0.015
    ax4.text(0.02, y_pos, "NUMBERED DEFECT CALLOUTS (MATCHING 3D RED MARKERS):", fontsize=8.5, fontweight="bold", color="#111827", va="top")
    y_pos -= 0.042

    if not defects:
        ax4.text(0.03, y_pos, "PASS — Zero DFM defects detected on this part!", fontsize=9.5, fontweight="bold", color="#15803D", va="top")
    else:
        for idx, d in enumerate(defects[:10], 1):
            col = "#E11D48" if d["severity"] == "CRITICAL" else ("#DC2626" if d["severity"] == "FAIL" else "#B45309")
            msg = d["message"]
            if len(msg) > 98:
                msg = msg[:95] + "..."
            ax4.text(
                0.02, y_pos,
                f"#{idx} [{d['severity']:8s}] {d['code']}:",
                fontsize=7.8, fontweight="bold", color=col, va="top", family="monospace",
            )
            ax4.text(0.05, y_pos - 0.026, msg, fontsize=7.4, color="#374151", va="top")
            y_pos -= 0.060
            if y_pos < 0.03:
                break

    # Overall title bar
    fig.suptitle(
        f"SolidCraft B-Rep DFM Studio Audit  —  {name}  ({part_report['source_file']})",
        fontsize=13.5, fontweight="bold", color="#0F172A", y=0.965,
    )
    _save_fig_fast(fig, out_png, dpi=105)
    plt.close(fig)


# ==============================================================================
# CHECK 6 — Clean-Boolean Slivers, Hole-Fillet Collisions & Dead-End Concave Fillets
# ==============================================================================

def check_boolean_and_fillet_hygiene(
    faces: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    tester: WindingTester,
    *,
    face_kinds: Dict[str, str],
    edges_by_face: Dict[str, List[Dict[str, Any]]],
    interior_corners: Optional[Sequence[Dict[str, Any]]] = None,
    is_gear: bool = False,
) -> Dict[str, Any]:
    """Catch additive poke-through slivers/micro-steps, counterbores colliding with fillets,
    and concave interior fillets that stop dead at an unfilleted adjoining concave corner."""
    if is_gear:
        return {
            "skipped_gear": True,
            "sliver_count": 0,
            "hole_fillet_collision_count": 0,
            "dead_end_concave_count": 0,
            "defects": [],
        }

    face_by_name = {f["name"]: f for f in faces}
    defects: List[Dict[str, Any]] = []

    def _vkey(pt: np.ndarray) -> Tuple[int, int, int]:
        return (int(round(pt[0] * 10.0)), int(round(pt[1] * 10.0)), int(round(pt[2] * 10.0)))

    # 6A. SLIVER_STEP_ARTIFACT — tiny accidental planar poke-through ears or skinny misalignment strips
    slivers: List[Dict[str, Any]] = []
    for f in faces:
        nm = f["name"]
        if face_kinds.get(nm) != "plane":
            continue
        area = float(f.get("area", 0.0))
        if area <= 0.25 or area >= 12.0:
            continue
        f_edges = edges_by_face.get(nm, [])
        if not f_edges:
            continue
        lengths = [float(e.get("length", 0.0)) for e in f_edges]
        max_len = max(lengths)
        if max_len < 0.8:
            continue
        avg_width = area / max_len
        if avg_width < 0.06:
            continue

        # Skip clean straight side flats of slotted holes (bridging two concave cylinders of same radius)
        adj_nms = []
        adj_planes = []
        adj_cyls = []
        for e in f_edges:
            fa_nm, fb_nm = _split_edge_faces(e["name"])
            onm = fb_nm if fa_nm == nm else fa_nm
            if not onm or onm == nm:
                continue
            adj_nms.append(onm)
            ok = face_kinds.get(onm, "other")
            if ok == "plane":
                adj_planes.append(onm)
            elif ok == "cyl":
                adj_cyls.append(onm)
        if len(adj_cyls) >= 2:
            rads = [float(face_by_name[c]["cylinder"]["radius"]) for c in adj_cyls if face_by_name.get(c, {}).get("cylinder")]
            if len(rads) >= 2 and abs(rads[0] - rads[1]) < 0.05 and rads[0] <= 6.0:
                continue

        # Skip clean hexagonal nut-pocket side walls (60-deg turns to two equal-area planar neighbors)
        pn = _norm(np.asarray(f["plane_normal"], dtype=np.float64))
        hex_neighbors = 0
        for onm in set(adj_planes):
            of = face_by_name.get(onm)
            if not of or of.get("plane_normal") is None:
                continue
            on = _norm(np.asarray(of["plane_normal"], dtype=np.float64))
            ang = math.degrees(math.acos(float(np.clip(np.dot(pn, on), -1.0, 1.0))))
            if 58.0 <= ang <= 62.0 and abs(float(of.get("area", 0.0)) - area) / max(area, 1e-4) < 0.25:
                hex_neighbors += 1
        if hex_neighbors >= 2:
            continue

        # Skip narrow intentional flat land strictly between two chamfer/blend faces
        non_blend_adj = [onm for onm in set(adj_nms) if face_kinds.get(onm) not in ("blend", "chamfer")]
        if len(non_blend_adj) < 2:
            continue

        is_skinny_strip = (avg_width < 1.25 and max_len >= 4.0)
        is_poke_ear = (area < 4.5 and avg_width < 1.6 and len(set(adj_planes)) >= 2)
        if is_skinny_strip or is_poke_ear:
            c3 = [round(float(x), 2) for x in f["centroid"]]
            if not any(float(np.linalg.norm(np.asarray(c3) - np.asarray(s["xyz"]))) < 3.0 for s in slivers):
                slivers.append({
                    "xyz": c3,
                    "area_mm2": round(area, 2),
                    "max_edge_mm": round(max_len, 2),
                    "est_width_mm": round(avg_width, 2),
                    "kind": "skinny_step_strip" if is_skinny_strip else "poke_through_ear",
                })

    for sv in slivers[:8]:
        defects.append({
            "check": "Check 6: Boolean & Fillet Hygiene",
            "code": "SLIVER_STEP_ARTIFACT",
            "severity": "FAIL",
            "xyz": sv["xyz"],
            "area_mm2": sv["area_mm2"],
            "est_width_mm": sv["est_width_mm"],
            "message": (
                f"Sliver / poke-through step artifact ({sv['area_mm2']:.2f} mm², ~{sv['est_width_mm']:.2f} mm wide, "
                f"{sv['max_edge_mm']:.1f} mm long) at ({sv['xyz'][0]:.1f}, {sv['xyz'][1]:.1f}, {sv['xyz'][2]:.1f}) "
                f"— build bracing subtractively or trim flush to outer perimeter!"
            ),
        })

    # 6B. HOLE_FILLET_COLLISION — cylindrical hole/counterbore touching or crowding a concave fillet blend
    #     Batch ALL blend convexity + cylindrical hole concavity probes into ONE `tester.contains` call!
    blend_pts: List[Tuple[str, np.ndarray]] = []
    concave_blend_verts: Dict[Tuple[int, int, int], List[str]] = defaultdict(list)
    convex_blends: set = set()

    c6_blend_pts: List[np.ndarray] = []
    c6_hole_pts: List[np.ndarray] = []
    c6_blend_probe_names: List[str] = []
    c6_hole_probe_cands: List[Tuple[Dict[str, Any], float, np.ndarray]] = []

    for f in faces:
        nm = f["name"]
        fk = face_kinds.get(nm)
        cyl = f.get("cylinder")
        if not cyl:
            continue
        if fk == "blend":
            b_rad = float(cyl["radius"])
            b_ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
            b_org = np.asarray(cyl["origin"], dtype=np.float64)
            b_cent = np.asarray(f["centroid"], dtype=np.float64)
            b_sc = float(np.dot(b_cent - b_org, b_ax))
            b_ur = _norm((b_cent - b_org) - b_sc * b_ax)
            if float(np.linalg.norm(b_ur)) >= 1e-4:
                b_surf = b_org + b_sc * b_ax + b_rad * b_ur
                c6_blend_probe_names.append(nm)
                c6_blend_pts.append(b_surf - 0.25 * b_ur)
                c6_blend_pts.append(b_surf + 0.25 * b_ur)
        elif fk == "cyl":
            rad = float(cyl["radius"])
            if 0.7 <= rad <= 5.5:
                ax = _norm(np.asarray(cyl["axis"], dtype=np.float64))
                org = np.asarray(cyl["origin"], dtype=np.float64)
                cent = np.asarray(f["centroid"], dtype=np.float64)
                s_c = float(np.dot(cent - org, ax))
                u_rad = _norm((cent - org) - s_c * ax)
                if float(np.linalg.norm(u_rad)) >= 1e-4:
                    surf_pt = org + s_c * ax + rad * u_rad
                    c6_hole_probe_cands.append((f, rad, ax))
                    c6_hole_pts.append(surf_pt + 0.25 * u_rad)
                    c6_hole_pts.append(surf_pt - 0.25 * u_rad)

    concave_hole_cands: List[Tuple[Dict[str, Any], float, np.ndarray]] = []
    if c6_blend_pts or c6_hole_pts:
        c6_all = c6_blend_pts + c6_hole_pts
        c6_in = tester.contains(np.asarray(c6_all, dtype=np.float64))
        n_bp = len(c6_blend_probe_names)
        for bi, nm in enumerate(c6_blend_probe_names):
            if c6_in[2 * bi] and (not c6_in[2 * bi + 1]):
                convex_blends.add(nm)
        base_h = 2 * n_bp
        for hi, item in enumerate(c6_hole_probe_cands):
            if c6_in[base_h + 2 * hi] and (not c6_in[base_h + 2 * hi + 1]):
                concave_hole_cands.append(item)

    for f in faces:
        nm = f["name"]
        if face_kinds.get(nm) != "blend" or nm in convex_blends:
            continue
        for e in edges_by_face.get(nm, []):
            st = np.asarray(e["start"], dtype=np.float64)
            en = np.asarray(e["end"], dtype=np.float64)
            md = np.asarray(e["mid"], dtype=np.float64)
            blend_pts.append((nm, st))
            blend_pts.append((nm, en))
            blend_pts.append((nm, md))
            concave_blend_verts[_vkey(st)].append(nm)
            concave_blend_verts[_vkey(en)].append(nm)

    blend_arr = np.asarray([p for _, p in blend_pts], dtype=np.float64) if blend_pts else np.zeros((0, 3))
    blend_tree = cKDTree(blend_arr) if len(blend_arr) > 0 else None
    hole_collisions: List[Dict[str, Any]] = []
    for f, rad, ax in concave_hole_cands:
        nm = f["name"]

        # Check direct edge touch with any concave blend face OR < 0.45 mm rim proximity to a concave blend face
        hit_xyz = None
        hit_reason = ""
        for e in edges_by_face.get(nm, []):
            fa_nm, fb_nm = _split_edge_faces(e["name"])
            onm = fb_nm if fa_nm == nm else fa_nm
            if face_kinds.get(onm) == "blend" and onm not in convex_blends:
                bf = face_by_name.get(onm, {})
                bcyl = bf.get("cylinder")
                # Ignore intentional small chamfer/countersink coaxial with the hole itself
                if bcyl and abs(float(np.dot(_norm(np.asarray(bcyl["axis"], dtype=np.float64)), ax))) > 0.95:
                    continue
                hit_xyz = [round(float(x), 2) for x in e["mid"]]
                hit_reason = "direct intersection with fillet blend"
                break
        if hit_xyz is None and blend_tree is not None:
            rim_pts = []
            for e in edges_by_face.get(nm, []):
                rim_pts.append(np.asarray(e["start"], dtype=np.float64))
                rim_pts.append(np.asarray(e["mid"], dtype=np.float64))
                rim_pts.append(np.asarray(e["end"], dtype=np.float64))
            if rim_pts:
                rp = np.asarray(rim_pts, dtype=np.float64)
                min_dists, _ = blend_tree.query(rp, k=1)
                idx_r = int(np.argmin(min_dists))
                min_d = float(min_dists[idx_r])
                if min_d < 0.45:
                    hit_xyz = [round(float(x), 2) for x in rp[idx_r]]
                    hit_reason = f"within {min_d:.2f} mm of fillet blend"
        if hit_xyz is not None:
            if not any(float(np.linalg.norm(np.asarray(hit_xyz) - np.asarray(hc["xyz"]))) < 3.5 for hc in hole_collisions):
                hole_collisions.append({
                    "xyz": hit_xyz,
                    "hole_diam_mm": round(2.0 * rad, 2),
                    "reason": hit_reason,
                })

    for hc in hole_collisions[:8]:
        defects.append({
            "check": "Check 6: Boolean & Fillet Hygiene",
            "code": "HOLE_FILLET_COLLISION",
            "severity": "FAIL",
            "xyz": hc["xyz"],
            "hole_diam_mm": hc["hole_diam_mm"],
            "message": (
                f"Hole/counterbore (Ø{hc['hole_diam_mm']:.1f} mm) collides with fillet ({hc['reason']}) "
                f"at ({hc['xyz'][0]:.1f}, {hc['xyz'][1]:.1f}, {hc['xyz'][2]:.1f}) "
                f"— keep center >= R_cb + slot_half + R_fillet + 1.5 mm from adjacent walls!"
            ),
        })

    # 6C. DEAD_END_CONCAVE_FILLET — concave fillet stopping abruptly into an unfilleted concave edge
    dead_ends: List[Dict[str, Any]] = []
    for ic in (interior_corners or []):
        if float(ic.get("length", 0.0)) < 3.0:
            continue
        for end_pt in (ic["start"], ic["end"]):
            vk = _vkey(end_pt)
            touched = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        if concave_blend_verts.get((vk[0] + dx, vk[1] + dy, vk[2] + dz)):
                            touched = True
                            break
                    if touched:
                        break
                if touched:
                    break
            if touched:
                c3 = [round(float(x), 2) for x in end_pt]
                if not any(float(np.linalg.norm(np.asarray(c3) - np.asarray(de["xyz"]))) < 3.0 for de in dead_ends):
                    dead_ends.append({
                        "xyz": c3,
                        "unfilleted_len_mm": round(float(ic["length"]), 1),
                    })

    for de in dead_ends[:8]:
        defects.append({
            "check": "Check 6: Boolean & Fillet Hygiene",
            "code": "DEAD_END_CONCAVE_FILLET",
            "severity": "FAIL",
            "xyz": de["xyz"],
            "unfilleted_len_mm": de["unfilleted_len_mm"],
            "message": (
                f"Incomplete concave fillet at ({de['xyz'][0]:.1f}, {de['xyz'][1]:.1f}, {de['xyz'][2]:.1f}): "
                f"fillet terminates abruptly at an unfilleted {de['unfilleted_len_mm']:.1f} mm interior corner "
                f"— pre-round 2D bay corners and apply one continuous tangent_chain=True floor fillet!"
            ),
        })

    return {
        "skipped_gear": False,
        "sliver_count": len(slivers),
        "hole_fillet_collision_count": len(hole_collisions),
        "dead_end_concave_count": len(dead_ends),
        "defects": defects,
    }


# ==============================================================================
# Top-Level Part & Multi-Part Audit Runner + Body-Level Incremental Cache
# ==============================================================================

_AUDIT_CACHE_LOCK = threading.Lock()
_AUDIT_BODY_CACHE: Dict[str, Tuple[Dict[str, Any], Optional[Dict[str, Any]], WindingTester, Dict[str, str], Dict[str, List[Dict[str, Any]]]]] = {}
_AUDIT_CACHE_MAX = 128


def _fingerprint_body_audit(
    bdata: Dict[str, Any],
    V: np.ndarray,
    F: np.ndarray,
    *,
    bed_normal_arg: str,
    slice_step: float,
    min_neck_area_mm2: float,
    min_wall_clear: float,
    min_wall_tap: float,
    allow_sharp_bed: bool,
) -> str:
    """Fast deterministic content hash for body-level incremental DFM caching."""
    h = hashlib.blake2b(digest_size=16)
    h.update(str(bdata.get("name", "")).encode("utf-8"))
    h.update(b"\x01" if bdata.get("is_gear") else b"\x00")
    h.update(f"|{bed_normal_arg}|{slice_step:.4f}|{min_neck_area_mm2:.4f}|{min_wall_clear:.4f}|{min_wall_tap:.4f}|{int(allow_sharp_bed)}|".encode("utf-8"))
    h.update(np.ascontiguousarray(V).view(np.uint8))
    h.update(np.ascontiguousarray(F).view(np.uint8))
    # Compact B-Rep topology signature (face count/names/areas + edge count/names/lengths)
    faces = bdata.get("faces") or []
    edges = bdata.get("edges") or []
    h.update(f"F={len(faces)};E={len(edges)};".encode("utf-8"))
    for f in faces:
        h.update(str(f.get("name", "")).encode("utf-8"))
        h.update(f":{f.get('area', 0)}:".encode("utf-8"))
    for e in edges:
        h.update(str(e.get("name", "")).encode("utf-8"))
        h.update(f":{e.get('length', 0)}:".encode("utf-8"))
    return h.hexdigest()


def clear_audit_cache() -> None:
    """Clear the in-process body-level DFM audit cache."""
    with _AUDIT_CACHE_LOCK:
        _AUDIT_BODY_CACHE.clear()


def audit_body(
    bdata: Dict[str, Any],
    *,
    source_file: str,
    bed_normal_arg: str = "auto",
    slice_step: float = 2.0,
    min_neck_area_mm2: float = 60.0,
    min_wall_clear: float = 1.5,
    min_wall_tap: float = 2.2,
    allow_sharp_bed: bool = False,
    use_cache: bool = True,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Run all 6 DFM checks on a single extracted SolidCraft body."""
    t0 = time.time()
    V = np.asarray(bdata["vertices"], dtype=np.float64).reshape(-1, 3)
    F = np.asarray(bdata["triangles"], dtype=np.int32).reshape(-1, 3)
    faces = bdata["faces"]
    edges = bdata["edges"]
    is_gear = bdata["is_gear"]

    if len(V) == 0 or len(F) == 0:
        empty_def = [{
            "check": "Geometry Integrity",
            "code": "EMPTY_MESH",
            "severity": "CRITICAL",
            "xyz": [0.0, 0.0, 0.0],
            "message": f"Body `{bdata['name']}` has 0 mesh vertices/triangles — cannot audit DFM.",
        }]
        return {
            "body": bdata["name"],
            "source_file": source_file,
            "is_gear": is_gear,
            "status": "FAIL",
            "elapsed_s": round(time.time() - t0, 2),
            "bbox_mm": {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]},
            "counts": {"CRITICAL": 1, "FAIL": 0, "WARN": 0},
            "defects": empty_def,
            "check1_holes": {"holes_checked": 0, "slots_checked": 0, "defects": []},
            "check2_thin_necks": {"volume_cm3": 0.0, "defects": []},
            "check3_fillets": {"partial_fillet_breaks_count": 0, "unfilleted_interior_count": 0, "defects": []},
            "check4_fdm": {"best_orientation": {"orientation": "none", "unsupported_overhang_pct": 0.0, "bed_normal": [0.0, 0.0, -1.0]}, "defects": []},
            "check6_hygiene": {"sliver_count": 0, "hole_fillet_collision_count": 0, "dead_end_concave_count": 0, "defects": []},
        }, None

    cache_key: Optional[str] = None
    if use_cache:
        cache_key = _fingerprint_body_audit(
            bdata, V, F,
            bed_normal_arg=bed_normal_arg,
            slice_step=slice_step,
            min_neck_area_mm2=min_neck_area_mm2,
            min_wall_clear=min_wall_clear,
            min_wall_tap=min_wall_tap,
            allow_sharp_bed=allow_sharp_bed,
        )
        with _AUDIT_CACHE_LOCK:
            hit = _AUDIT_BODY_CACHE.get(cache_key)
        if hit is not None:
            rep_cached, vsl_cached, tester_cached, fk_cached, ebf_cached = hit
            bdata["_cached_tester"] = tester_cached
            bdata["_cached_fk"] = fk_cached
            bdata["_cached_ebf"] = ebf_cached
            rep_out = copy.deepcopy(rep_cached)
            rep_out["source_file"] = source_file
            rep_out["elapsed_s"] = round(time.time() - t0, 2)
            return rep_out, vsl_cached

    mesh = trimesh.Trimesh(vertices=V, faces=F, process=False)
    tester = WindingTester(V, F)
    bmin, bmax = V.min(axis=0), V.max(axis=0)

    # Run Check 4 first so Check 3 knows the exact print-bed bottom face!
    face_kinds, edges_by_face = _classify_faces_geometric(faces, edges)
    # Cache tester & face classifications on bdata so Check 5 reuses them instead of rebuilding (~2x faster)
    bdata["_cached_tester"] = tester
    bdata["_cached_fk"] = face_kinds
    bdata["_cached_ebf"] = edges_by_face
    c4 = check_fdm_printability(mesh, tester, bed_normal_arg=bed_normal_arg, faces=faces)
    bed_n = np.asarray(c4["best_orientation"]["bed_normal"], dtype=np.float64)

    c1 = check_holes_and_slots(
        faces, edges, tester,
        face_kinds=face_kinds, edges_by_face=edges_by_face,
        min_wall_clear=min_wall_clear, min_wall_tap=min_wall_tap, is_gear=is_gear,
    )
    c2 = check_structural_thin_necks(
        mesh, slice_step=slice_step, min_neck_area_mm2=min_neck_area_mm2,
    )
    c3 = check_fillets_and_edges(
        faces, edges, tester,
        bed_normal=bed_n, bbox_min=bmin, bbox_max=bmax,
        face_kinds=face_kinds, is_gear=is_gear,
        allow_sharp_bed=allow_sharp_bed,
        mesh=mesh,
    )
    c6 = check_boolean_and_fillet_hygiene(
        faces, edges, tester,
        face_kinds=face_kinds, edges_by_face=edges_by_face,
        interior_corners=c3.get("interior_corners"),
        is_gear=is_gear,
    )

    visual_slice = c2.pop("visual_slice", None)
    c3.pop("interior_corners", None)
    all_defects = c1["defects"] + c2["defects"] + c3["defects"] + c4["defects"] + c6["defects"]
    all_defects.sort(key=lambda d: SEVERITY_RANK.get(d["severity"], 0), reverse=True)

    counts = {
        "CRITICAL": sum(1 for d in all_defects if d["severity"] == "CRITICAL"),
        "FAIL": sum(1 for d in all_defects if d["severity"] == "FAIL"),
        "WARN": sum(1 for d in all_defects if d["severity"] == "WARN"),
    }
    status = "FAIL" if (counts["CRITICAL"] > 0 or counts["FAIL"] > 0) else ("WARN" if counts["WARN"] > 0 else "PASS")

    report = {
        "body": bdata["name"],
        "source_file": source_file,
        "is_gear": is_gear,
        "status": status,
        "elapsed_s": round(time.time() - t0, 2),
        "bbox_mm": {"min": [round(float(x), 2) for x in bmin], "max": [round(float(x), 2) for x in bmax]},
        "counts": counts,
        "defects": all_defects,
        "check1_holes": c1,
        "check2_thin_necks": c2,
        "check3_fillets": c3,
        "check4_fdm": c4,
        "check6_hygiene": c6,
    }
    if use_cache and cache_key is not None:
        with _AUDIT_CACHE_LOCK:
            if len(_AUDIT_BODY_CACHE) >= _AUDIT_CACHE_MAX:
                _AUDIT_BODY_CACHE.pop(next(iter(_AUDIT_BODY_CACHE)))
            _AUDIT_BODY_CACHE[cache_key] = (copy.deepcopy(report), visual_slice, tester, face_kinds, edges_by_face)
    return report, visual_slice


def render_combined_summary_sheet(
    part_entries: Sequence[Tuple[Dict[str, Any], np.ndarray, np.ndarray, Optional[Dict[str, Any]]]],
    out_png: Path,
) -> None:
    """When auditing multiple parts to one `--out-png`, render a multi-part studio comparison sheet."""
    if len(part_entries) == 1:
        rep, V, F, vsl = part_entries[0]
        render_studio_audit_sheet(rep, V, F, vsl, out_png)
        return

    if _HAS_CV2:
        _render_combined_summary_sheet_fast(part_entries, out_png)
        return

    out_png.parent.mkdir(parents=True, exist_ok=True)
    plt, Circle, FancyBboxPatch, _ = _import_matplotlib()
    n = len(part_entries)
    # Top row(s): 1 isolated studio iso per part + bottom-right summary table, or 2 columns per part
    rows = n
    fig = plt.figure(figsize=(15.0, max(8.0, 4.2 * rows)), dpi=100, facecolor="white")
    gs = fig.add_gridspec(rows, 3, left=0.03, right=0.97, top=0.92, bottom=0.04, wspace=0.14, hspace=0.22, width_ratios=[1.1, 1.0, 1.25])

    proj_kw = {} if _HAS_CV2 else {"projection": "3d"}
    for i, (rep, V, F, vsl) in enumerate(part_entries):
        defects = _select_balanced_defects(rep["defects"], 6)
        has_bot = any(d["code"] == "HOLE_BREACHED" and d["xyz"][2] < 0.5 * (V[:, 2].min() + V[:, 2].max()) for d in defects)
        ax_3d = fig.add_subplot(gs[i, 0], **proj_kw)
        _render_3d_studio_view(
            ax_3d, V, F,
            elev=-26.0 if has_bot else 24.0,
            azim=-132.0 if has_bot else -48.0,
            title=f"{rep['body']} ({rep['status']})",
            defects=defects,
        )

        ax_sl = fig.add_subplot(gs[i, 1])
        if vsl is not None and vsl.get("grid") is not None:
            ext = [vsl["u_min"], vsl["u_max"], vsl["v_min"], vsl["v_max"]]
            if vsl.get("is_lobe_bridge"):
                h_g, w_g = vsl["grid"].shape
                rgb_img = np.ones((h_g, w_g, 3), dtype=np.float32) * 0.95
                rgb_img[vsl["left_face"]] = [0.36, 0.56, 0.78]
                rgb_img[vsl["right_face"]] = [0.58, 0.63, 0.69]
                rgb_img[vsl["bridge"]] = [0.92, 0.12, 0.22]
                ax_sl.imshow(rgb_img, origin="lower", extent=ext, interpolation="nearest")
                px_u, px_v = vsl["xyz"][vsl["ui"]], vsl["xyz"][vsl["vi"]]
                ax_sl.add_patch(Circle((px_u, px_v), radius=7.0, fill=False, edgecolor="#E11D48", linewidth=2.4))
                ax_sl.set_title(
                    f"BRIDGE NECK {vsl['axis']}={vsl['coord']:.1f} ({vsl['bridge_area_mm2']:.0f} mm², -{vsl['area_drop_pct']:.0f}%)",
                    fontsize=8.6, fontweight="bold", color="#991B1B",
                )
            else:
                edt_mm = 2.0 * vsl["edt"]
                masked = np.ma.masked_where(~vsl["grid"], edt_mm)
                ax_sl.imshow(masked, origin="lower", extent=ext, cmap="turbo_r", vmin=0.0, vmax=max(8.0, min(16.0, float(np.max(edt_mm)) if np.any(vsl["grid"]) else 8.0)), interpolation="nearest")
                if vsl.get("is_pinch"):
                    px_u, px_v = vsl["xyz"][vsl["ui"]], vsl["xyz"][vsl["vi"]]
                    ax_sl.add_patch(Circle((px_u, px_v), radius=5.5, fill=False, edgecolor="#E11D48", linewidth=2.2))
                ax_sl.set_title(
                    f"{'PINCH ' if vsl.get('is_pinch') else ''}Slice {vsl['axis']}={vsl['coord']:.1f} (t={vsl['bridge_thick_mm']:.1f} mm)",
                    fontsize=8.8, fontweight="bold", color="#991B1B" if vsl.get("is_pinch") else "#1A2433",
                )
            ax_sl.set_facecolor("#F3F4F6")
            ax_sl.tick_params(labelsize=7)
        else:
            ax_sl.axis("off")

        ax_tx = fig.add_subplot(gs[i, 2])
        ax_tx.axis("off")
        ax_tx.set_xlim(0, 1)
        ax_tx.set_ylim(0, 1)
        cnt = rep["counts"]
        bcol = "#DC2626" if rep["status"] == "FAIL" else ("#D97706" if rep["status"] == "WARN" else "#15803D")
        ax_tx.add_patch(FancyBboxPatch((0.0, 0.84), 0.99, 0.14, boxstyle="round,pad=0.015", facecolor=bcol, edgecolor="none"))
        ax_tx.text(
            0.02, 0.91,
            f"{rep['body']}  |  {rep['status']}  (CRIT:{cnt['CRITICAL']} FAIL:{cnt['FAIL']} WARN:{cnt['WARN']})",
            color="white", fontsize=8.8, fontweight="bold", va="center",
        )
        y = 0.79
        for idx_d, d in enumerate(defects[:6], 1):
            col = "#E11D48" if d["severity"] == "CRITICAL" else ("#DC2626" if d["severity"] == "FAIL" else "#B45309")
            msg = d["message"]
            if len(msg) > 84:
                msg = msg[:81] + "..."
            ax_tx.text(0.01, y, f"#{idx_d} [{d['severity']}] {d['code']}", fontsize=7.6, fontweight="bold", color=col, va="top", family="monospace")
            ax_tx.text(0.03, y - 0.042, msg, fontsize=7.2, color="#374151", va="top")
            y -= 0.125
            if y < 0.05:
                break

    fig.suptitle(
        f"SolidCraft B-Rep DFM Audit Benchmark  —  {part_entries[0][0]['source_file']} ({n} Parts)",
        fontsize=14, fontweight="bold", color="#0F172A", y=0.975,
    )
    _save_fig_fast(fig, out_png, dpi=100)
    plt.close(fig)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="SolidCraft B-Rep DFM, Hole-Ligament, Thin-Neck & Fillet Linter")
    ap.add_argument("target", type=Path, help="Path to SolidCraft `.sc` part or assembly file")
    ap.add_argument("--bodies", type=str, default="", help="Comma-separated body names (or substrings) to audit")
    ap.add_argument("--exclude-bodies", type=str, default="", help="Comma-separated reference/COTS body names to skip")
    ap.add_argument("--include-gears", action="store_true", help="Also audit gear/pinion bodies (skipped by default)")
    ap.add_argument("--bed-normal", type=str, default="auto", help="Print bed down normal (`auto` or `nx,ny,nz`)")
    ap.add_argument("--slice-step", type=float, default=2.0, help="Thin-neck cross-section slice step in mm (default 2.0)")
    ap.add_argument("--min-neck-area", type=float, default=60.0, help="Min structural bridge area mm² (default 60.0)")
    ap.add_argument("--min-wall-clear", type=float, default=1.5, help="Min clearance-hole wall mm (default 1.5)")
    ap.add_argument("--min-wall-tap", type=float, default=2.2, help="Min direct-tap M3 hole wall mm (default 2.2)")
    ap.add_argument("--allow-sharp-bed", action="store_true", help="Suppress MISSING_BED_CHAMFER warning (e.g. face-down ChArUco optical targets)")
    ap.add_argument("--out-json", type=Path, default=None, help="Output JSON report path")
    ap.add_argument("--out-png", type=Path, default=None, help="Output combined/single Studio Audit Sheet PNG path")
    ap.add_argument("--out-dir", type=Path, default=None, help="Directory to write individual per-part Studio Sheet PNGs")
    ap.add_argument("--no-png", action="store_true", help="Skip PNG studio sheet rendering for faster headless audits")
    ap.add_argument("--fast", action="store_true", help="Fast headless mode (skips PNG rendering while running all 6 DFM checks)")
    ap.add_argument("--no-fail-exit", action="store_true", help="Always return exit code 0 (report-only mode)")
    args = ap.parse_args(argv)

    target = args.target.resolve()
    if not target.exists():
        print(f"ERROR: Target file not found: {target}", file=sys.stderr)
        return 2

    skip_png = bool(args.no_png or args.fast)
    req_bodies = [b.strip() for b in args.bodies.split(",") if b.strip()] if args.bodies else None
    excl_bodies = [b.strip() for b in args.exclude_bodies.split(",") if b.strip()] if args.exclude_bodies else None
    t_all = time.time()
    print("=" * 74)
    print(f"SOLIDCRAFT B-REP DFM LINTER: {target.name}")
    print("=" * 74)

    brep_map = extract_brep_data(
        target,
        requested_bodies=req_bodies,
        exclude_bodies=excl_bodies,
        include_gears=args.include_gears,
    )
    print(f"Extracted B-Rep topology for {len(brep_map)} body(s): {list(brep_map.keys())}\n")

    part_reports: List[Dict[str, Any]] = []
    visual_entries: List[Tuple[Dict[str, Any], np.ndarray, np.ndarray, Optional[Dict[str, Any]]]] = []
    any_fail = False

    def _run_one(item: Tuple[str, Dict[str, Any]]) -> Tuple[str, Dict[str, Any], Optional[Dict[str, Any]]]:
        bn, bdata = item
        rep, vsl = audit_body(
            bdata,
            source_file=target.name,
            bed_normal_arg=args.bed_normal,
            slice_step=args.slice_step,
            min_neck_area_mm2=args.min_neck_area,
            min_wall_clear=args.min_wall_clear,
            min_wall_tap=args.min_wall_tap,
            allow_sharp_bed=args.allow_sharp_bed,
        )
        return bn, rep, vsl

    items = list(brep_map.items())
    if len(items) > 1:
        max_workers = min(len(items), max(2, os.cpu_count() or 4))
        prev_cv_threads = cv2.getNumThreads() if _HAS_CV2 else None
        if _HAS_CV2:
            # Avoid N_workers x N_cores OpenCV internal thread oversubscription during parallel body audits
            cv2.setNumThreads(1)
        try:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                ordered_results = list(pool.map(_run_one, items))
        finally:
            if _HAS_CV2 and prev_cv_threads is not None:
                cv2.setNumThreads(prev_cv_threads)
    else:
        ordered_results = [_run_one(it) for it in items]

    for bn, rep, vsl in ordered_results:
        bdata = brep_map[bn]
        part_reports.append(rep)
        visual_entries.append((rep, bdata["vertices"], bdata["triangles"], vsl))

    # Multi-body assembly Check 5: Mating Corner Radius Mismatch
    mating_map = check_mating_corner_mismatches(brep_map, exclude_bodies=excl_bodies)
    for rep, V, F, vsl in visual_entries:
        bn = rep["body"]
        m_defs = mating_map.get(bn, [])
        if m_defs:
            rep["check5_mating"] = {"mismatches_count": len(m_defs), "defects": m_defs}
            rep["defects"].extend(m_defs)
            rep["defects"].sort(key=lambda d: -SEVERITY_RANK.get(d["severity"], 0))
            rep["counts"] = {
                "CRITICAL": sum(1 for d in rep["defects"] if d["severity"] == "CRITICAL"),
                "FAIL": sum(1 for d in rep["defects"] if d["severity"] == "FAIL"),
                "WARN": sum(1 for d in rep["defects"] if d["severity"] == "WARN"),
            }
            if rep["counts"]["CRITICAL"] > 0 or rep["counts"]["FAIL"] > 0:
                rep["status"] = "FAIL"
        else:
            rep["check5_mating"] = {"mismatches_count": 0, "defects": []}

        if rep["status"] == "FAIL":
            any_fail = True

        cnt = rep["counts"]
        c1, c2, c3, c4, c6 = rep["check1_holes"], rep["check2_thin_necks"], rep["check3_fillets"], rep["check4_fdm"]["best_orientation"], rep.get("check6_hygiene", {})
        print(f"[{rep['status']:4s}] {bn:28s} ({rep['elapsed_s']:.2f}s) | CRIT={cnt['CRITICAL']} FAIL={cnt['FAIL']} WARN={cnt['WARN']}")
        print(
            f"       C1 Holes/Slots: {c1['holes_checked']}h/{c1['slots_checked']}s ({len(c1['defects'])} issues) | "
            f"C2 Necks: vol={c2['volume_cm3']}cm³ ({len(c2['defects'])} issues) | "
            f"C3 Fillets: {c3['partial_fillet_breaks_count']} pf, {c3.get('chamfer_chain_breaks_count', 0)} ch-brk, "
            f"{c3.get('pinched_fillet_junctions_count', 0)} pinch, {c3.get('buildplate_fillets_count', 0)} bed-fil, "
            f"{c3['unfilleted_interior_count']} int | "
            f"C4 FDM: {c4['orientation']} ov={c4['unsupported_overhang_pct']}% | "
            f"C5 Mating: {rep['check5_mating']['mismatches_count']} | "
            f"C6 Hygiene: {c6.get('sliver_count', 0)} sliv, {c6.get('hole_fillet_collision_count', 0)} h-fil, {c6.get('dead_end_concave_count', 0)} dead-fil"
        )
        for d in rep["defects"][:15]:
            print(f"         ! [{d['severity']:8s}] {d['code']:28s} {d['message']}")

        if (not skip_png) and args.out_dir is not None and not _HAS_CV2:
            # Keep Matplotlib fallback rendering strictly on the main thread
            sheet_png = args.out_dir / f"dfm_{SC.sanitize_filename(bn)}.png"
            render_studio_audit_sheet(rep, V, F, vsl, sheet_png)
            print(f"       [PNG] {sheet_png}")

    # Fast thread-safe OpenCV+Pillow per-part studio sheets can render in parallel across cores!
    if (not skip_png) and args.out_dir is not None and _HAS_CV2 and visual_entries:
        sheet_jobs = [
            (rep, V, F, vsl, args.out_dir / f"dfm_{SC.sanitize_filename(rep['body'])}.png")
            for rep, V, F, vsl in visual_entries
        ]
        if len(sheet_jobs) > 1:
            with ThreadPoolExecutor(max_workers=min(len(sheet_jobs), max(2, os.cpu_count() or 4))) as pool:
                list(pool.map(lambda job: render_studio_audit_sheet(*job), sheet_jobs))
        else:
            render_studio_audit_sheet(*sheet_jobs[0])
        for _, _, _, _, sheet_png in sheet_jobs:
            print(f"       [PNG] {sheet_png}")

    if (not skip_png) and args.out_png is not None and visual_entries:
        render_combined_summary_sheet(visual_entries, args.out_png)
        print(f"\nSaved Studio Audit Sheet PNG -> {args.out_png}")

    summary = {
        "target": str(target),
        "elapsed_s": round(time.time() - t_all, 2),
        "overall_status": "FAIL" if any_fail else "PASS",
        "total_parts": len(part_reports),
        "parts": part_reports,
    }
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"Saved JSON DFM report        -> {args.out_json}")

    print("-" * 74)
    print(f"OVERALL DFM VERDICT: {summary['overall_status']} ({summary['elapsed_s']:.2f}s)")
    print("=" * 74)
    return 0 if (not any_fail or args.no_fail_exit) else 1


if __name__ == "__main__":
    raise SystemExit(main())
