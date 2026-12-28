"""Gate-1 CAD Seam-Protrusion, Geometry-Transition, Void-Intrusion & Macro Contact-Sheet Auditor (`mech.seam_protrusion_and_macro_audit`).

Catches geometric defects that pass watertightness and solid-interference checks yet hide at
10–15 pixels in wide hero renders:
  Layer 1 — Deterministic 3D Mesh & FEA Invariants (zero vision dependency):
    1. Exposed Inward-Normal Underside Shelves (`EXPOSED_ROOT_CAP`): flags buried-loft root
       caps or floating underside ledges (`n · e_r < -0.78`) sitting outside the parent
       cylinder/frustum envelope `r > r_parent(s) + tol`.
    2. Hollow-Pocket Stub Intrusion (`POCKET_STUB_INTRUSION`): checks configurable keepout
       void zones (`box`, `cylinder`, `annular_sector`) for unintended boolean loft overhangs
       protruding into drive-pin pockets, fastener channels, or wire bores.
    3. Radial, Duct-Clearance & Axial Envelope Violations (`RADIAL_ENVELOPE_VIOLATION`,
       `TIP_CLEARANCE_VIOLATION`, `AXIAL_ENVELOPE_VIOLATION`).
    4. FEA Non-BC Stress-Notch Spike Auto-Flagging (`FEA_NOTCH_SPIKE`): ingests `.npz` or
       `.json` nodal von Mises stress fields and flags sharp re-entrant seam singularities
       where `vm_max / vm_p99 > 2.5x` outside declared boundary-condition nodes.
    5. Blind Geometry-Transition & Seam-Continuity Audit (`audit_mesh_transitions`, zero
       hardcoded coordinates, `cKDTree` + `csgraph` accelerated):
       - `MISALIGNED_STEP_CRESCENT`: parallel concave crease (`< -25°`) paired within
         `0.12–2.2 mm` of a convex cliff (`> +48°`) — catches exposed loft end-cap shelves
         and offset boolean steps.
       - `ACUTE_GRAZING_PINCH`: deep concave V-groove (`< -105°`, valley `< 75°`) where a
         loft emerges obliquely at a grazing angle through a curved wall.
       - `CHOPPY_SLIVER_PATCH`: high-aspect-ratio thin planar remnant strip (compactness
         `< 0.14`, avg width `< 1.8 mm`, span `>= 4.0 mm`) touching both a concave crease
         and a convex cliff.
       - `SHARP_UNFILLETED_ROOT`: long continuous sharp concave junction (`>= 10 mm`,
         `< -65°`) missing a structural fillet, optionally exempting declared datum lips
         or counterbores (always transparently recorded in `exempted_sharp_roots`).

  Layer 2 — Automated 6-Tile Macro Seam Contact Sheet (Minimal Dark Engineering Style):
    Renders a crisp 2x3 close-up sheet (`distance ≈ 3 × feature size`) aimed directly at
    every flagged protrusion, void intrusion, FEA hotspot, transition defect, and configured
    boolean seam for 1-call visual review.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
import trimesh

from env_core.plot_style import get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier

_PAL_DARK = get_palette("dark")
_BG_CANVAS = _PAL_DARK["fig_bg"]
_BG_AXES = _PAL_DARK["ax_bg"]
_BORDER = _PAL_DARK["spine"]
_TEXT = _PAL_DARK["fg"]
_MUTED = _PAL_DARK["muted"]
_ACCENT_ORANGE = _PAL_DARK["primary"]
_DANGER_RED = "#ef4444"


def _sanitize_json_obj(obj: Any) -> Any:
    """Recursively replace NaN/Inf floats with None so JSON output is strictly RFC-8259 compliant."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return _sanitize_json_obj(obj.tolist())
    if isinstance(obj, dict):
        return {str(k): _sanitize_json_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json_obj(v) for v in obj]
    return obj

DEFAULT_TRANSITION_POLICY: Dict[str, Any] = {
    # 1. MISALIGNED_STEP_CRESCENT
    "step_conc_deg": -25.0,
    "step_conv_deg": 48.0,
    "step_min_mm": 0.12,
    "step_max_mm": 2.20,
    "step_min_edge_mm": 0.12,
    "step_parallel_cos": 0.78,
    "step_perp_cos_max": 0.65,
    "step_cluster_radius_mm": 6.5,
    "step_min_cluster_len_mm": 3.0,
    # 2. ACUTE_GRAZING_PINCH
    "pinch_conc_deg": -105.0,
    "pinch_min_edge_mm": 0.10,
    "pinch_cluster_radius_mm": 6.0,
    "pinch_min_cluster_len_mm": 1.5,
    # 3. CHOPPY_SLIVER_PATCH
    "sliver_flat_tol_deg": 2.0,
    "sliver_conc_deg": -25.0,
    "sliver_conv_deg": 50.0,
    "sliver_min_area_mm2": 0.8,
    "sliver_max_area_mm2": 45.0,
    "sliver_max_compactness": 0.14,
    "sliver_max_avg_width_mm": 1.8,
    "sliver_min_span_mm": 4.0,
    # 4. SHARP_UNFILLETED_ROOT
    "sharp_root_deg": -65.0,
    "sharp_root_min_edge_mm": 0.10,
    "sharp_root_min_len_mm": 10.0,
    "sharp_root_min_span_mm": 9.5,
    # Reporting / hard-gate controls
    "max_reported_per_class": 10,
    "strict_transitions": False,
    "max_step_crescents": None,
    "max_grazing_pinches": None,
    "max_sliver_patches": None,
    "max_sharp_roots": None,
}


def _axis_frame(axis_spec: Any) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return orthonormal right-handed basis (e_ax, e_u, e_v) for axis 'X'/'Y'/'Z' or 3-vector."""
    if isinstance(axis_spec, str):
        s = axis_spec.strip().upper().lstrip("+")
        if s == "Y":
            return np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0])
        if s == "Z":
            return np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
        return np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])
    if isinstance(axis_spec, (list, tuple)) and len(axis_spec) == 3:
        e_ax = np.asarray(axis_spec, dtype=np.float64)
        n = float(np.linalg.norm(e_ax))
        if n > 1e-9:
            e_ax = e_ax / n
            ref = np.array([0.0, 1.0, 0.0]) if abs(e_ax[1]) < 0.85 else np.array([1.0, 0.0, 0.0])
            e_u = np.cross(ref, e_ax)
            e_u /= max(float(np.linalg.norm(e_u)), 1e-12)
            e_v = np.cross(e_ax, e_u)
            return e_ax, e_u, e_v
    return np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])


def _eval_parent_radius(s: np.ndarray, spec: Dict[str, Any]) -> Optional[np.ndarray]:
    """Evaluate piecewise-linear parent cylinder/frustum radius r_parent(s) along axis coordinate s."""
    prof = spec.get("parent_profile")
    if isinstance(prof, list) and len(prof) >= 2:
        pts = sorted([(float(p[0]), float(p[1])) for p in prof if isinstance(p, (list, tuple)) and len(p) >= 2])
        if len(pts) >= 2:
            xp = np.array([p[0] for p in pts], dtype=np.float64)
            rp = np.array([p[1] for p in pts], dtype=np.float64)
            return np.interp(s, xp, rp)
    if spec.get("parent_radius_mm") is not None:
        return np.full_like(s, float(spec["parent_radius_mm"]), dtype=np.float64)
    return None


def _check_fea_notch_spike(spec: Dict[str, Any], base_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Inspect FEA von Mises nodal stress fields (.npz or .json) for non-BC seam notch spikes (`vm_max / vm_p99 > limit`).

    Fails closed when `fea_fields_path` is explicitly configured but missing, corrupt, has `< 20` finite nodes,
    contains non-finite stresses, or has 0 nodes remaining after BC exclusion.
    """
    raw_p = spec.get("fea_fields_path")
    if not raw_p:
        return None
    fp = Path(raw_p)
    if not fp.is_absolute() and base_dir is not None:
        fp = (base_dir / fp).resolve()
    if not fp.exists():
        return {
            "found": False,
            "path": str(fp),
            "passed": False,
            "unverified": True,
            "code": "UNVERIFIED_FEA_NOTCH",
            "detail": f"Configured FEA field archive not found ({fp.name})",
        }

    limit = float(spec.get("fea_notch_ratio_limit", 2.5))
    exclude_r_mm = float(spec.get("fea_bc_exclude_radius_mm", 0.0))
    coords: Optional[np.ndarray] = None
    vm: Optional[np.ndarray] = None
    bc_idx: Optional[np.ndarray] = None
    vm_key_used = ""

    try:
        if fp.suffix.lower() == ".npz":
            with np.load(str(fp), allow_pickle=False) as data:
                coords = np.asarray(data["coords"], dtype=np.float64) if "coords" in data else None
                req_key = spec.get("fea_vm_key")
                if req_key and req_key in data:
                    vm = np.asarray(data[req_key], dtype=np.float64).ravel()
                    vm_key_used = str(req_key)
                else:
                    for k in data.files:
                        if k.startswith("vm_") or k == "vm":
                            vm = np.asarray(data[k], dtype=np.float64).ravel()
                            vm_key_used = k
                            break
                for bk in ("bc_idx", "pin_idx", "fixed_idx"):
                    if bk in data:
                        bc_idx = np.asarray(data[bk], dtype=np.int64).ravel()
                        break
        elif fp.suffix.lower() == ".json":
            doc = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(doc.get("vm_MPa"), list):
                vm = np.asarray(doc["vm_MPa"], dtype=np.float64).ravel()
                vm_key_used = "vm_MPa"
            elif isinstance(doc.get("vm"), list):
                vm = np.asarray(doc["vm"], dtype=np.float64).ravel()
                vm_key_used = "vm"
            if isinstance(doc.get("coords"), list):
                coords = np.asarray(doc["coords"], dtype=np.float64)
            if isinstance(doc.get("bc_idx"), list):
                bc_idx = np.asarray(doc["bc_idx"], dtype=np.int64).ravel()
        else:
            return {
                "found": True,
                "path": str(fp),
                "passed": False,
                "unverified": True,
                "code": "UNVERIFIED_FEA_NOTCH",
                "detail": f"Unsupported FEA field archive format: {fp.suffix}",
            }
    except Exception as exc:
        return {
            "found": True,
            "path": str(fp),
            "passed": False,
            "unverified": True,
            "code": "UNVERIFIED_FEA_NOTCH",
            "detail": f"Corrupt or unreadable FEA archive ({fp.name}): {exc}",
        }

    if vm is None or len(vm) < 20:
        return {
            "found": True,
            "path": str(fp),
            "passed": False,
            "unverified": True,
            "code": "UNVERIFIED_FEA_NOTCH",
            "detail": f"FEA file contained {0 if vm is None else len(vm)} stress nodes (< 20 required)",
        }

    finite_mask = np.isfinite(vm)
    n_non_finite = int(np.sum(~finite_mask))
    if n_non_finite > 0:
        return {
            "found": True,
            "path": str(fp),
            "vm_key": vm_key_used,
            "non_finite_nodes": n_non_finite,
            "passed": False,
            "unverified": True,
            "code": "UNVERIFIED_FEA_NOTCH",
            "detail": f"FEA stress field `{vm_key_used}` contains {n_non_finite} NaN/Inf nodal value(s)",
        }

    valid_mask = finite_mask.copy()
    if bc_idx is not None and len(bc_idx) > 0:
        in_range = bc_idx[(bc_idx >= 0) & (bc_idx < len(vm))]
        valid_mask[in_range] = False
        if coords is not None and exclude_r_mm > 0.0 and len(in_range) > 0:
            tree = cKDTree(coords[in_range])
            dists, _ = tree.query(coords, k=1)
            valid_mask &= dists > exclude_r_mm

    # Optional explicit non-BC radial filter (e.g. blade-root region r >= fea_min_r_mm)
    if coords is not None and spec.get("fea_min_r_mm") is not None:
        e_ax, e_u, e_v = _axis_frame(spec.get("axis", "X"))
        orig = np.asarray(spec.get("axis_origin_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
        rel = coords - orig
        r_c = np.hypot(rel @ e_u, rel @ e_v)
        valid_mask &= r_c >= float(spec["fea_min_r_mm"])

    if not np.any(valid_mask):
        return {
            "found": True,
            "path": str(fp),
            "vm_key": vm_key_used,
            "passed": False,
            "unverified": True,
            "code": "UNVERIFIED_FEA_NOTCH",
            "detail": "All FEA nodes were excluded by BC/radial filters; refusing to evaluate excluded BC singularity nodes",
        }

    vm_non_bc = vm[valid_mask]
    idx_non_bc = np.where(valid_mask)[0]
    vm_p99 = float(np.percentile(vm_non_bc, 99.0))
    peak_local = int(np.argmax(vm_non_bc))
    peak_node = int(idx_non_bc[peak_local])
    vm_max = float(vm_non_bc[peak_local])
    ratio = vm_max / max(vm_p99, 1e-6)
    hotspot_pt = coords[peak_node].tolist() if (coords is not None and peak_node < len(coords)) else None
    if hotspot_pt is not None and not all(math.isfinite(float(x)) for x in hotspot_pt):
        hotspot_pt = None

    return {
        "found": True,
        "path": str(fp),
        "vm_key": vm_key_used,
        "vm_max_MPa": round(vm_max, 2),
        "vm_p99_MPa": round(vm_p99, 2),
        "ratio": round(ratio, 2),
        "limit": limit,
        "hotspot_mm": [round(float(x), 2) for x in hotspot_pt] if hotspot_pt is not None else None,
        "passed": ratio <= limit,
        "detail": f"non-BC peak/p99 = {ratio:.2f}x ({vm_max:.1f} / {vm_p99:.1f} MPa, limit {limit:.1f}x)",
    }


def _cluster_edge_hits(
    hits: List[Tuple[np.ndarray, float, float, float, float, int, int]],
    radius_mm: float = 6.5,
) -> List[Dict[str, Any]]:
    """Greedy spatial clustering of edge hits using O(1) running centroid updates."""
    clusters: List[Dict[str, Any]] = []
    r2 = radius_mm * radius_mm
    for pt, w, ca, va, el, f0, f1 in hits:
        placed = False
        for cl in clusters:
            d = pt - cl["ctr"]
            if float(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]) < r2:
                cl["count"] += 1
                cl["sum_pt"] = cl["sum_pt"] + pt
                cl["ctr"] = cl["sum_pt"] / cl["count"]
                cl["w_min"] = min(cl["w_min"], w)
                cl["w_max"] = max(cl["w_max"], w)
                cl["ca_min"] = min(cl["ca_min"], ca)
                cl["va_max"] = max(cl["va_max"], va)
                cl["len"] += el
                cl["faces"].add(f0)
                cl["faces"].add(f1)
                placed = True
                break
        if not placed:
            clusters.append(
                {
                    "count": 1,
                    "sum_pt": pt.copy(),
                    "ctr": pt.copy(),
                    "w_min": w,
                    "w_max": w,
                    "ca_min": ca,
                    "va_max": va,
                    "len": el,
                    "faces": {f0, f1},
                }
            )
    clusters.sort(key=lambda x: x["len"], reverse=True)
    return clusters


def _filter_exempt_root_zones(
    zones: Sequence[Dict[str, Any]],
    mesh_bounds: Optional[np.ndarray],
    max_box_vol_frac: float = 0.35,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Reject overly broad box exemptions (> 35% of mesh bbox volume) to prevent blanket root waivers."""
    kept: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    mesh_vol = 0.0
    if mesh_bounds is not None and len(mesh_bounds) == 2:
        ext = np.maximum(np.asarray(mesh_bounds[1], dtype=np.float64) - np.asarray(mesh_bounds[0], dtype=np.float64), 0.0)
        mesh_vol = float(ext[0] * ext[1] * ext[2])
    for idx, z in enumerate(zones):
        if not isinstance(z, dict):
            continue
        kind = str(z.get("kind") or ("plane" if "coord_mm" in z else "box")).strip().lower()
        if kind == "box" and mesh_vol > 1e-6:
            bmin = np.asarray(z.get("min_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            bmax = np.asarray(z.get("max_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            zext = np.maximum(bmax - bmin, 0.0)
            zvol = float(zext[0] * zext[1] * zext[2])
            if zvol / mesh_vol > max_box_vol_frac:
                rejected.append({
                    "name": str(z.get("name") or f"ExemptZone_{idx + 1}"),
                    "reason": f"Box exempt zone covers {100.0 * zvol / mesh_vol:.0f}% of mesh bbox volume (> {100.0 * max_box_vol_frac:.0f}% anti-waiver cap)",
                })
                continue
        kept.append(z)
    return kept, rejected


def _match_exempt_root_zone(pts: np.ndarray, zones: Sequence[Dict[str, Any]]) -> Optional[str]:
    """Return zone name if >= 80% of chain edge midpoints lie inside a declared exempt datum zone."""
    if not zones or len(pts) == 0:
        return None
    for idx, z in enumerate(zones):
        if not isinstance(z, dict):
            continue
        zname = str(z.get("name") or f"ExemptZone_{idx + 1}")
        kind = str(z.get("kind") or ("plane" if "coord_mm" in z else "box")).strip().lower()
        if kind == "plane":
            axis = str(z.get("axis", "Z")).strip().upper().lstrip("+-")
            ax_i = {"X": 0, "Y": 1, "Z": 2}.get(axis, 2)
            coord = float(z.get("coord_mm", 0.0))
            tol = float(z.get("tol_mm", 1.0))
            inside = np.abs(pts[:, ax_i] - coord) <= tol
        elif kind == "cylinder":
            e_ax, e_u, e_v = _axis_frame(z.get("axis", "Z"))
            orig = np.asarray(z.get("axis_origin_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            rel = pts - orig
            s_p = rel @ e_ax
            r_p = np.hypot(rel @ e_u, rel @ e_v)
            s0, s1 = [float(x) for x in z.get("axis_range_mm", [-1e9, 1e9])]
            r_lim = float(z.get("radius_mm", 5.0))
            inside = (s_p >= s0) & (s_p <= s1) & (r_p <= r_lim)
        else:
            bmin = np.asarray(z.get("min_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            bmax = np.asarray(z.get("max_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            inside = np.all((pts >= bmin) & (pts <= bmax), axis=1)
        if float(np.mean(inside)) >= 0.80:
            return zname
    return None


def audit_mesh_transitions(
    mesh: trimesh.Trimesh,
    policy: Optional[Dict[str, Any]] = None,
    *,
    exempt_root_zones: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Blind, zero-coordinate 3D mesh seam-continuity & boolean/loft transition auditor.

    Pure `numpy` + `scipy` (`cKDTree` + `csgraph`) + `trimesh` with zero optional C-extension
    geometry dependencies (`rtree`, `pyembree`, `shapely`). Detects four transition defect classes:
      1. `MISALIGNED_STEP_CRESCENT`
      2. `ACUTE_GRAZING_PINCH`
      3. `CHOPPY_SLIVER_PATCH`
      4. `SHARP_UNFILLETED_ROOT` (with optional transparent `exempt_root_zones` filtering)
    """
    t0 = time.perf_counter()
    pol: Dict[str, Any] = {**DEFAULT_TRANSITION_POLICY, **(policy or {})}
    raw_zones: List[Dict[str, Any]] = list(exempt_root_zones or [])
    zones, rejected_zones = _filter_exempt_root_zones(
        raw_zones,
        mesh.bounds if (mesh is not None and len(getattr(mesh, "faces", ())) > 0) else None,
    )

    if mesh is None or len(getattr(mesh, "faces", ())) == 0:
        return {
            "elapsed_s": round(time.perf_counter() - t0, 3),
            "edges_scanned": 0,
            "counts": {
                "misaligned_step_crescents": 0,
                "acute_grazing_pinches": 0,
                "choppy_sliver_patches": 0,
                "sharp_unfilleted_roots": 0,
                "exempted_sharp_roots": 0,
            },
            "misaligned_step_crescents": [],
            "acute_grazing_pinches": [],
            "choppy_sliver_patches": [],
            "sharp_unfilleted_roots": [],
            "exempted_sharp_roots": [],
            "rejected_exempt_zones": rejected_zones,
            "_flagged_faces": {},
        }

    adj = np.asarray(mesh.face_adjacency, dtype=np.int64)
    edges = np.asarray(mesh.face_adjacency_edges, dtype=np.int64)
    n_f = int(len(mesh.faces))
    if len(adj) == 0 or n_f == 0:
        return {
            "elapsed_s": round(time.perf_counter() - t0, 3),
            "edges_scanned": 0,
            "counts": {
                "misaligned_step_crescents": 0,
                "acute_grazing_pinches": 0,
                "choppy_sliver_patches": 0,
                "sharp_unfilleted_roots": 0,
                "exempted_sharp_roots": 0,
            },
            "misaligned_step_crescents": [],
            "acute_grazing_pinches": [],
            "choppy_sliver_patches": [],
            "sharp_unfilleted_roots": [],
            "exempted_sharp_roots": [],
            "rejected_exempt_zones": rejected_zones,
            "_flagged_faces": {},
        }

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    norms = np.asarray(mesh.face_normals, dtype=np.float64)
    cents = np.asarray(mesh.triangles_center, dtype=np.float64)
    f_areas = np.asarray(mesh.area_faces, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)

    n0 = norms[adj[:, 0]]
    n1 = norms[adj[:, 1]]
    v0 = verts[edges[:, 0]]
    v1 = verts[edges[:, 1]]
    evec = v1 - v0
    elen = np.linalg.norm(evec, axis=1)
    ehat = evec / np.maximum(elen[:, None], 1e-12)
    mid = 0.5 * (v0 + v1)

    # Exact opposite-vertex convexity (`mesh.face_adjacency_convex`) avoids centroid-offset sign flips on skewed triangles
    adj_convex = np.asarray(mesh.face_adjacency_convex, dtype=bool)
    sign = np.where(adj_convex, 1.0, -1.0)
    cos_a = np.clip(np.einsum("ij,ij->i", n0, n1), -1.0, 1.0)
    ang_deg = sign * np.degrees(np.arccos(cos_a))

    flagged_faces: Dict[str, np.ndarray] = {}

    # --- 1. MISALIGNED_STEP_CRESCENT (cKDTree-accelerated concave crease + parallel convex cliff) ---
    step_conc_deg = float(pol["step_conc_deg"])
    step_conv_deg = float(pol["step_conv_deg"])
    step_min_mm = float(pol["step_min_mm"])
    step_max_mm = float(pol["step_max_mm"])
    step_min_edge = float(pol["step_min_edge_mm"])
    step_par_cos = float(pol["step_parallel_cos"])
    step_perp_max = float(pol["step_perp_cos_max"])

    conc_idx = np.where((ang_deg < step_conc_deg) & (elen > step_min_edge))[0]
    conv_idx = np.where((ang_deg > step_conv_deg) & (elen > step_min_edge))[0]

    step_hits: List[Tuple[np.ndarray, float, float, float, float, int, int]] = []
    if len(conc_idx) > 0 and len(conv_idx) > 0:
        conc_mid = mid[conc_idx]
        conc_dir = ehat[conc_idx]
        conc_ang = ang_deg[conc_idx]
        conc_len = elen[conc_idx]
        conv_mid = mid[conv_idx]
        conv_dir = ehat[conv_idx]
        conv_ang = ang_deg[conv_idx]

        tree = cKDTree(conv_mid)
        nbrs_all = tree.query_ball_point(conc_mid, r=step_max_mm)
        for i, nbrs in enumerate(nbrs_all):
            if not nbrs:
                continue
            nb = np.asarray(nbrs, dtype=np.int64)
            dv = conv_mid[nb] - conc_mid[i]
            d = np.linalg.norm(dv, axis=1)
            par = np.abs(conv_dir[nb] @ conc_dir[i])
            dhat = dv / np.maximum(d[:, None], 1e-12)
            perp = np.abs(dhat @ conc_dir[i])
            mask = (d >= step_min_mm) & (d <= step_max_mm) & (par >= step_par_cos) & (perp <= step_perp_max)
            if np.any(mask):
                valid_pos = np.where(mask)[0]
                best_k = int(valid_pos[int(np.argmin(d[valid_pos]))])
                j_conv = int(nb[best_k])
                ei = int(conc_idx[i])
                step_hits.append(
                    (
                        conc_mid[i],
                        float(d[best_k]),
                        float(conc_ang[i]),
                        float(conv_ang[j_conv]),
                        float(conc_len[i]),
                        int(adj[ei, 0]),
                        int(adj[ei, 1]),
                    )
                )

    step_clusters = [
        c
        for c in _cluster_edge_hits(step_hits, radius_mm=float(pol["step_cluster_radius_mm"]))
        if c["len"] >= float(pol["step_min_cluster_len_mm"])
    ]
    if step_clusters:
        s_faces = sorted({f for c in step_clusters for f in c["faces"]})
        flagged_faces["MISALIGNED_STEP_CRESCENT"] = np.asarray(s_faces, dtype=np.int64)

    # --- 2. ACUTE_GRAZING_PINCH (Deep concave V-groove < -105 deg, valley < 75 deg) ---
    pinch_idx = np.where(
        (ang_deg < float(pol["pinch_conc_deg"])) & (elen > float(pol["pinch_min_edge_mm"]))
    )[0]
    pinch_hits = [
        (mid[i], 0.0, float(ang_deg[i]), 0.0, float(elen[i]), int(adj[i, 0]), int(adj[i, 1]))
        for i in pinch_idx
    ]
    pinch_clusters = [
        c
        for c in _cluster_edge_hits(pinch_hits, radius_mm=float(pol["pinch_cluster_radius_mm"]))
        if c["len"] >= float(pol["pinch_min_cluster_len_mm"])
    ]
    if pinch_clusters:
        p_faces = sorted({f for c in pinch_clusters for f in c["faces"]})
        flagged_faces["ACUTE_GRAZING_PINCH"] = np.asarray(p_faces, dtype=np.int64)

    # --- 3. SHARP_UNFILLETED_ROOT (Connected sharp concave edge chains < -65 deg, len >= 10 mm) ---
    sharp_idx = np.where(
        (ang_deg < float(pol["sharp_root_deg"])) & (elen > float(pol["sharp_root_min_edge_mm"]))
    )[0]
    sharp_chains: List[Dict[str, Any]] = []
    exempt_chains: List[Dict[str, Any]] = []
    sharp_face_set: set[int] = set()
    if len(sharp_idx) > 0:
        se = edges[sharp_idx]
        # Map unique vertices appearing in sharp edges to 0..K-1 and run csgraph connected_components
        uniq_v, inv_v = np.unique(se, return_inverse=True)
        inv_pairs = inv_v.reshape(-1, 2)
        n_v_sub = len(uniq_v)
        r_s = np.concatenate([inv_pairs[:, 0], inv_pairs[:, 1]])
        c_s = np.concatenate([inv_pairs[:, 1], inv_pairs[:, 0]])
        v_graph = csr_matrix((np.ones(len(r_s), dtype=np.int8), (r_s, c_s)), shape=(n_v_sub, n_v_sub))
        n_scomp, v_labels = connected_components(v_graph, directed=False)
        edge_comp = v_labels[inv_pairs[:, 0]]

        order = np.argsort(edge_comp)
        sorted_comp = edge_comp[order]
        splits = np.flatnonzero(np.diff(sorted_comp)) + 1
        groups = np.split(order, splits)

        min_root_len = float(pol["sharp_root_min_len_mm"])
        min_root_span = float(pol["sharp_root_min_span_mm"])
        for grp in groups:
            eis = sharp_idx[grp]
            tot_len = float(np.sum(elen[eis]))
            if tot_len < min_root_len:
                continue
            pts = mid[eis]
            end_pts = verts[edges[eis].ravel()]
            bbox = np.ptp(end_pts, axis=0)
            # Filter tiny circular bolt counterbores (all dims < 9.5 mm); use endpoints so coarse 1-edge roots aren't missed
            if float(np.max(bbox)) < min_root_span:
                continue
            item = {
                "len_mm": round(tot_len, 1),
                "min_ang_deg": round(float(np.min(ang_deg[eis])), 1),
                "span_mm": [round(float(x), 1) for x in bbox],
                "ctr": [round(float(x), 1) for x in np.mean(pts, axis=0)],
                "n_edges": int(len(eis)),
            }
            matched_zone = _match_exempt_root_zone(pts, zones)
            if matched_zone is not None:
                item["exempt_zone"] = matched_zone
                exempt_chains.append(item)
            else:
                sharp_chains.append(item)
                for f0, f1 in adj[eis]:
                    sharp_face_set.add(int(f0))
                    sharp_face_set.add(int(f1))

    sharp_chains.sort(key=lambda x: x["len_mm"], reverse=True)
    exempt_chains.sort(key=lambda x: x["len_mm"], reverse=True)
    if sharp_face_set:
        flagged_faces["SHARP_UNFILLETED_ROOT"] = np.asarray(sorted(sharp_face_set), dtype=np.int64)

    # --- 4. CHOPPY_SLIVER_PATCH (csgraph-accelerated coplanar thin strip touching concave + convex creases) ---
    flat_mask = np.abs(ang_deg) < float(pol["sliver_flat_tol_deg"])
    conc_f_mask = ang_deg < float(pol["sliver_conc_deg"])
    conv_f_mask = ang_deg > float(pol["sliver_conv_deg"])

    conc_faces = np.zeros(n_f, dtype=bool)
    if np.any(conc_f_mask):
        conc_faces[adj[conc_f_mask, 0]] = True
        conc_faces[adj[conc_f_mask, 1]] = True
    conv_faces = np.zeros(n_f, dtype=bool)
    if np.any(conv_f_mask):
        conv_faces[adj[conv_f_mask, 0]] = True
        conv_faces[adj[conv_f_mask, 1]] = True

    flat_pairs = adj[flat_mask]
    if len(flat_pairs) > 0:
        rf = np.concatenate([flat_pairs[:, 0], flat_pairs[:, 1]])
        cf = np.concatenate([flat_pairs[:, 1], flat_pairs[:, 0]])
        f_graph = csr_matrix((np.ones(len(rf), dtype=np.int8), (rf, cf)), shape=(n_f, n_f))
        n_fcomp, f_labels = connected_components(f_graph, directed=False)
    else:
        n_fcomp = n_f
        f_labels = np.arange(n_f, dtype=np.int32)

    comp_conc = np.bincount(f_labels, weights=conc_faces.astype(np.int32), minlength=n_fcomp) > 0
    comp_conv = np.bincount(f_labels, weights=conv_faces.astype(np.int32), minlength=n_fcomp) > 0
    comp_area = np.bincount(f_labels, weights=f_areas, minlength=n_fcomp)

    sliver_min_a = float(pol["sliver_min_area_mm2"])
    sliver_max_a = float(pol["sliver_max_area_mm2"])
    sliver_max_comp = float(pol["sliver_max_compactness"])
    sliver_max_w = float(pol["sliver_max_avg_width_mm"])
    sliver_min_span = float(pol["sliver_min_span_mm"])

    cand_comps = np.where(
        comp_conc & comp_conv & (comp_area >= sliver_min_a) & (comp_area <= sliver_max_a)
    )[0]

    sliver_patches: List[Dict[str, Any]] = []
    sliver_face_chunks: List[np.ndarray] = []
    if len(cand_comps) > 0:
        cand_set = np.isin(f_labels, cand_comps)
        cand_f_idx = np.where(cand_set)[0]
        cand_f_lbl = f_labels[cand_f_idx]
        ord_c = np.argsort(cand_f_lbl)
        cand_f_idx = cand_f_idx[ord_c]
        cand_f_lbl = cand_f_lbl[ord_c]
        c_splits = np.flatnonzero(np.diff(cand_f_lbl)) + 1
        c_groups = np.split(cand_f_idx, c_splits)

        for comp_f in c_groups:
            area = float(np.sum(f_areas[comp_f]))
            tris_c = faces[comp_f]
            e_all = np.vstack([tris_c[:, [0, 1]], tris_c[:, [1, 2]], tris_c[:, [2, 0]]])
            e_sorted = np.sort(e_all, axis=1)
            # Vectorized boundary edge extraction (edges appearing exactly once in component)
            uniq_e, cnts_e = np.unique(e_sorted, axis=0, return_counts=True)
            bnd_e = uniq_e[cnts_e == 1]
            if len(bnd_e) == 0:
                continue
            perim = float(np.sum(np.linalg.norm(verts[bnd_e[:, 1]] - verts[bnd_e[:, 0]], axis=1)))
            if perim <= 1e-6:
                continue
            compactness = 4.0 * math.pi * area / (perim * perim)
            avg_w = 2.0 * area / perim
            pts = cents[comp_f]
            patch_verts = verts[np.unique(tris_c)]
            span = float(np.linalg.norm(np.ptp(patch_verts, axis=0)))
            if compactness < sliver_max_comp and avg_w < sliver_max_w and span >= sliver_min_span:
                sliver_face_chunks.append(comp_f)
                sliver_patches.append(
                    {
                        "area_mm2": round(area, 2),
                        "perim_mm": round(perim, 1),
                        "avg_width_mm": round(avg_w, 2),
                        "compactness": round(compactness, 3),
                        "span_mm": round(span, 1),
                        "ctr": [round(float(x), 1) for x in np.mean(pts, axis=0)],
                        "n_faces": int(len(comp_f)),
                    }
                )
    sliver_patches.sort(key=lambda x: x["span_mm"], reverse=True)
    if sliver_face_chunks:
        flagged_faces["CHOPPY_SLIVER_PATCH"] = np.unique(np.concatenate(sliver_face_chunks))

    dt = time.perf_counter() - t0
    step_out = [
        {
            "len_mm": round(cl["len"], 1),
            "step_w_mm": [round(cl["w_min"], 2), round(cl["w_max"], 2)],
            "min_conc_deg": round(cl["ca_min"], 1),
            "max_conv_deg": round(cl["va_max"], 1),
            "ctr": [round(float(x), 1) for x in cl["ctr"]],
            "n_edges": int(cl["count"]),
        }
        for cl in step_clusters
    ]
    pinch_out = [
        {
            "len_mm": round(cl["len"], 1),
            "min_conc_deg": round(cl["ca_min"], 1),
            "ctr": [round(float(x), 1) for x in cl["ctr"]],
            "n_edges": int(cl["count"]),
        }
        for cl in pinch_clusters
    ]

    return {
        "elapsed_s": round(dt, 3),
        "edges_scanned": int(len(edges)),
        "counts": {
            "misaligned_step_crescents": len(step_out),
            "acute_grazing_pinches": len(pinch_out),
            "choppy_sliver_patches": len(sliver_patches),
            "sharp_unfilleted_roots": len(sharp_chains),
            "exempted_sharp_roots": len(exempt_chains),
        },
        "misaligned_step_crescents": step_out,
        "acute_grazing_pinches": pinch_out,
        "choppy_sliver_patches": sliver_patches,
        "sharp_unfilleted_roots": sharp_chains,
        "exempted_sharp_roots": exempt_chains,
        "rejected_exempt_zones": rejected_zones,
        "_flagged_faces": flagged_faces,
    }


def audit_transitions_file(
    mesh_path: Path,
    policy: Optional[Dict[str, Any]] = None,
    *,
    exempt_root_zones: Optional[Sequence[Dict[str, Any]]] = None,
) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Load an STL/3MF/OBJ mesh from disk and run `audit_mesh_transitions`."""
    loaded = trimesh.load(str(mesh_path), force="mesh")
    if isinstance(loaded, trimesh.Scene):
        loaded = trimesh.util.concatenate(list(loaded.geometry.values()))
    res = audit_mesh_transitions(loaded, policy=policy, exempt_root_zones=exempt_root_zones)
    res["file"] = Path(mesh_path).name
    return loaded, res


def audit_mesh_seams(
    mesh: trimesh.Trimesh,
    spec: Optional[Dict[str, Any]] = None,
    *,
    base_dir: Optional[Path] = None,
    precomputed_transitions: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run deterministic 3D seam-protrusion, void-intrusion, envelope, and FEA notch-spike invariants on `mesh`."""
    cfg = dict(spec or {})
    name = str(cfg.get("name", "Part"))

    if mesh is None or len(getattr(mesh, "faces", ())) == 0 or len(getattr(mesh, "vertices", ())) == 0:
        return {
            "name": name,
            "watertight": False,
            "n_faces": 0,
            "max_radius_mm": 0.0,
            "axial_span_mm": [0.0, 0.0],
            "tip_clearance_mm": None,
            "exposed_root_cap_area_mm2": 0.0,
            "exposed_root_cap_faces": 0,
            "pocket_checks": [],
            "fea_notch_check": _check_fea_notch_spike(cfg, base_dir=base_dir),
            "transitions": None,
            "defects": [
                {
                    "code": "EMPTY_MESH",
                    "severity": "FAIL",
                    "point_mm": [0.0, 0.0, 0.0],
                    "feature_size_mm": 5.0,
                    "message": f"Target mesh `{name}` contains 0 faces; cannot verify seams.",
                    "suggested_fix": "Verify CAD export produces a non-empty watertight solid mesh.",
                }
            ],
            "fail_count": 1,
            "warn_count": 0,
            "passed": False,
            "_flagged_faces": {},
        }

    e_ax, e_u, e_v = _axis_frame(cfg.get("axis", "X"))
    origin = np.asarray(cfg.get("axis_origin_mm", [0.0, 0.0, 0.0]), dtype=np.float64)

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    cents = np.asarray(mesh.triangles_center, dtype=np.float64)
    norms = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)

    rel_v = verts - origin
    s_v = rel_v @ e_ax
    r_v = np.hypot(rel_v @ e_u, rel_v @ e_v)

    rel_c = cents - origin
    s_c = rel_c @ e_ax
    u_c = rel_c @ e_u
    v_c = rel_c @ e_v
    r_c = np.hypot(u_c, v_c)
    ang_c_deg = np.degrees(np.arctan2(v_c, u_c))

    # Unit outward radial vector at each face centroid
    e_r_mat = (np.outer(u_c, e_u) + np.outer(v_c, e_v)) / np.maximum(r_c[:, None], 1e-9)
    n_dot_er = np.einsum("ij,ij->i", norms, e_r_mat)

    defects: List[Dict[str, Any]] = []
    flagged_faces: Dict[str, np.ndarray] = {}

    # ------------------------------------------------------------------
    # 1. Exposed Inward-Normal Underside Shelves / Buried-Loft Root Caps
    # ------------------------------------------------------------------
    r_parent = _eval_parent_radius(s_c, cfg)
    root_cap_area = 0.0
    root_cap_idx = np.zeros(0, dtype=np.int64)
    if r_parent is not None:
        tol_r = float(cfg.get("root_cap_tol_mm", 0.25))
        n_thresh = float(cfg.get("root_cap_normal_thresh", -0.78))
        min_area = float(cfg.get("root_cap_min_area_mm2", 0.40))
        # Optional axial restriction where parent envelope applies
        ax_range = cfg.get("parent_axis_range_mm")
        in_ax = np.ones(len(s_c), dtype=bool)
        if isinstance(ax_range, (list, tuple)) and len(ax_range) == 2:
            in_ax = (s_c >= float(ax_range[0])) & (s_c <= float(ax_range[1]))
        mask_cap = in_ax & (r_c > r_parent + tol_r) & (n_dot_er < n_thresh)
        root_cap_idx = np.where(mask_cap)[0]
        root_cap_area = float(np.sum(areas[root_cap_idx]))
        if root_cap_area >= min_area and len(root_cap_idx) > 0:
            worst_i = int(root_cap_idx[int(np.argmax(areas[root_cap_idx]))])
            w_pt = cents[worst_i]
            flagged_faces["EXPOSED_ROOT_CAP"] = root_cap_idx
            defects.append({
                "code": "EXPOSED_ROOT_CAP",
                "severity": "FAIL",
                "area_mm2": round(root_cap_area, 2),
                "n_faces": int(len(root_cap_idx)),
                "point_mm": [round(float(x), 2) for x in w_pt],
                "feature_size_mm": round(max(4.0, math.sqrt(root_cap_area) * 2.5), 1),
                "message": (
                    f"{len(root_cap_idx)} inward-facing underside shelf face(s) ({root_cap_area:.2f} mm², n·e_r < {n_thresh:.2f}) "
                    f"protruding outside parent envelope near ({w_pt[0]:.1f}, {w_pt[1]:.1f}, {w_pt[2]:.1f}) mm — buried-loft root cap / overhang!"
                ),
                "suggested_fix": "Extend loft root section inward inside parent body by >= 1.5–2.0 mm (or fillet/blend root smoothly into parent cylinder/frustum) before boolean union.",
            })

    # ------------------------------------------------------------------
    # 2. Hollow-Pocket / Void Keepout Stub Intrusion Checks
    # ------------------------------------------------------------------
    pocket_results: List[Dict[str, Any]] = []
    all_pocket_faces: List[np.ndarray] = []
    for idx_v, pv in enumerate(cfg.get("pocket_voids") or []):
        if not isinstance(pv, dict):
            continue
        pname = str(pv.get("name", f"Pocket_{idx_v + 1}"))
        kind = str(pv.get("kind", "annular_sector")).strip().lower()
        max_area = float(pv.get("max_intrusion_area_mm2", 0.25))

        if kind == "box":
            bmin = np.asarray(pv.get("min_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            bmax = np.asarray(pv.get("max_mm", [0.0, 0.0, 0.0]), dtype=np.float64)
            pmask = np.all((cents >= bmin) & (cents <= bmax), axis=1)
        elif kind == "cylinder":
            s0, s1 = [float(x) for x in pv.get("axis_range_mm", [-1e9, 1e9])]
            r_lim = float(pv.get("radius_mm", 5.0))
            pmask = (s_c >= s0) & (s_c <= s1) & (r_c <= r_lim)
        else:
            # annular_sector (axis_range_mm + r_range_mm + optional angle_deg_ranges)
            s0, s1 = [float(x) for x in pv.get("axis_range_mm", [-1e9, 1e9])]
            r0, r1 = [float(x) for x in pv.get("r_range_mm", [0.0, 1e9])]
            pmask = (s_c >= s0) & (s_c <= s1) & (r_c >= r0) & (r_c <= r1)
            ang_ranges = pv.get("angle_deg_ranges")
            if isinstance(ang_ranges, list) and ang_ranges:
                ang_ok = np.zeros(len(ang_c_deg), dtype=bool)
                for ar in ang_ranges:
                    if isinstance(ar, (list, tuple)) and len(ar) == 2:
                        a0, a1 = float(ar[0]), float(ar[1])
                        if a0 <= a1:
                            ang_ok |= (ang_c_deg >= a0) & (ang_c_deg <= a1)
                        else:
                            # Wrap-around across +/-180 deg
                            ang_ok |= (ang_c_deg >= a0) | (ang_c_deg <= a1)
                pmask &= ang_ok

        p_idx = np.where(pmask)[0]
        p_area = float(np.sum(areas[p_idx]))
        intruded = p_area > max_area and len(p_idx) > 0
        pt_p = cents[int(p_idx[int(np.argmax(areas[p_idx]))])].tolist() if len(p_idx) > 0 else None
        pocket_results.append({
            "name": pname,
            "kind": kind,
            "intrusion_area_mm2": round(p_area, 3),
            "n_faces": int(len(p_idx)),
            "passed": not intruded,
            "point_mm": [round(float(x), 2) for x in pt_p] if pt_p else None,
        })
        if intruded:
            all_pocket_faces.append(p_idx)
            defects.append({
                "code": "POCKET_STUB_INTRUSION",
                "severity": "FAIL",
                "area_mm2": round(p_area, 2),
                "n_faces": int(len(p_idx)),
                "point_mm": [round(float(x), 2) for x in pt_p] if pt_p else [0.0, 0.0, 0.0],
                "feature_size_mm": round(max(4.0, math.sqrt(p_area) * 3.0), 1),
                "message": (
                    f"Boolean stub intrusion inside hollow keepout `{pname}`: {len(p_idx)} face(s) "
                    f"({p_area:.2f} mm² > {max_area:.2f} mm²) near ({pt_p[0]:.1f}, {pt_p[1]:.1f}, {pt_p[2]:.1f}) mm!"
                ),
                "suggested_fix": f"Trim/subtract `{pname}` keepout volume AFTER final blade/rib boolean union so buried loft roots cannot poke into the pocket.",
            })
    if all_pocket_faces:
        flagged_faces["POCKET_STUB_INTRUSION"] = np.unique(np.concatenate(all_pocket_faces))

    # ------------------------------------------------------------------
    # 3. Radial, Duct Tip-Clearance & Axial Envelope Checks
    # ------------------------------------------------------------------
    max_r_meas = float(np.max(r_v)) if len(r_v) else 0.0
    s_min_meas = float(np.min(s_v)) if len(s_v) else 0.0
    s_max_meas = float(np.max(s_v)) if len(s_v) else 0.0
    tip_clear_mm: Optional[float] = None

    if cfg.get("max_radius_mm") is not None:
        r_lim = float(cfg["max_radius_mm"])
        tol = float(cfg.get("envelope_tol_mm", 0.15))
        if max_r_meas > r_lim + tol:
            wi = int(np.argmax(r_v))
            wpt = verts[wi]
            defects.append({
                "code": "RADIAL_ENVELOPE_VIOLATION",
                "severity": "FAIL",
                "point_mm": [round(float(x), 2) for x in wpt],
                "feature_size_mm": 6.0,
                "message": f"Radial envelope exceeded: max R = {max_r_meas:.2f} mm > {r_lim:.2f} mm limit at ({wpt[0]:.1f}, {wpt[1]:.1f}, {wpt[2]:.1f}) mm!",
                "suggested_fix": f"Trim outer diameter/tips to stay within R <= {r_lim:.2f} mm.",
            })

    if cfg.get("duct_id_mm") is not None:
        duct_r = 0.5 * float(cfg["duct_id_mm"])
        min_tip = float(cfg.get("min_tip_clearance_mm", 1.0))
        tip_clear_mm = duct_r - max_r_meas
        if tip_clear_mm < min_tip:
            wi = int(np.argmax(r_v))
            wpt = verts[wi]
            defects.append({
                "code": "TIP_CLEARANCE_VIOLATION",
                "severity": "FAIL",
                "point_mm": [round(float(x), 2) for x in wpt],
                "feature_size_mm": 6.0,
                "message": f"Duct tip clearance {tip_clear_mm:.2f} mm < {min_tip:.2f} mm minimum (max R={max_r_meas:.2f} vs duct R={duct_r:.2f} mm)!",
                "suggested_fix": "Reduce tip radius or enlarge shroud bore ID to preserve concentric clearance under dynamic deflection.",
            })

    ax_b = cfg.get("axial_bounds_mm")
    if isinstance(ax_b, (list, tuple)) and len(ax_b) == 2:
        b_lo, b_hi = float(ax_b[0]), float(ax_b[1])
        tol = float(cfg.get("envelope_tol_mm", 0.15))
        if s_min_meas < b_lo - tol or s_max_meas > b_hi + tol:
            wi = int(np.argmin(s_v)) if (b_lo - s_min_meas) >= (s_max_meas - b_hi) else int(np.argmax(s_v))
            wpt = verts[wi]
            defects.append({
                "code": "AXIAL_ENVELOPE_VIOLATION",
                "severity": "FAIL",
                "point_mm": [round(float(x), 2) for x in wpt],
                "feature_size_mm": 6.0,
                "message": f"Axial overhang outside [{b_lo:.1f}, {b_hi:.1f}] mm: measured [{s_min_meas:.2f}, {s_max_meas:.2f}] mm!",
                "suggested_fix": "Clip axial overhang/root protrusion flush to the allowed axial envelope.",
            })

    # ------------------------------------------------------------------
    # 4. FEA Non-BC Notch Spike Auto-Flagging (`vm_max / vm_p99 > 2.5x`)
    # ------------------------------------------------------------------
    fea_check = _check_fea_notch_spike(cfg, base_dir=base_dir)
    if fea_check and not fea_check.get("passed"):
        hpt = fea_check.get("hotspot_mm") or [float(np.mean(verts[:, 0])), float(np.mean(verts[:, 1])), float(np.mean(verts[:, 2]))]
        if fea_check.get("unverified"):
            defects.append({
                "code": str(fea_check.get("code") or "UNVERIFIED_FEA_NOTCH"),
                "severity": "FAIL",
                "point_mm": hpt,
                "feature_size_mm": 5.0,
                "message": f"FEA notch check failed closed: {fea_check.get('detail', 'missing or corrupt FEA archive')}",
                "suggested_fix": "Regenerate a valid finite nodal stress .npz/.json archive and verify BC exclusion masks leave non-BC nodes.",
            })
        else:
            defects.append({
                "code": "FEA_NOTCH_SPIKE",
                "severity": "FAIL",
                "point_mm": hpt,
                "feature_size_mm": 5.0,
                "message": (
                    f"FEA non-BC notch stress spike ({fea_check['vm_key']}): vm_max/vm_p99 = {fea_check['ratio']:.2f}x > {fea_check['limit']:.1f}x "
                    f"({fea_check['vm_max_MPa']:.1f} vs {fea_check['vm_p99_MPa']:.1f} MPa) at ({hpt[0]:.1f}, {hpt[1]:.1f}, {hpt[2]:.1f}) mm!"
                ),
                "suggested_fix": "Inspect the macro contact sheet at this seam coordinate and add a generous root fillet / smooth loft transition to remove the sharp re-entrant notch.",
            })

    # ------------------------------------------------------------------
    # 5. Blind Geometry-Transition & Seam-Continuity Audit (4 classes)
    # ------------------------------------------------------------------
    transitions_clean: Optional[Dict[str, Any]] = None
    if bool(cfg.get("check_transitions", True)):
        t_pol = {**DEFAULT_TRANSITION_POLICY, **(cfg.get("transition_policy") or {})}
        if "strict_transitions" in cfg:
            t_pol["strict_transitions"] = bool(cfg["strict_transitions"])
        for k_lim in ("max_step_crescents", "max_grazing_pinches", "max_sliver_patches", "max_sharp_roots"):
            if k_lim in cfg and cfg[k_lim] is not None:
                t_pol[k_lim] = int(cfg[k_lim])

        exempt_zones: List[Dict[str, Any]] = []
        if isinstance(cfg.get("exempt_root_zones"), list):
            exempt_zones.extend(z for z in cfg["exempt_root_zones"] if isinstance(z, dict))
        if isinstance(cfg.get("exempt_planes"), list):
            for ep in cfg["exempt_planes"]:
                if isinstance(ep, dict):
                    exempt_zones.append({"kind": "plane", **ep})

        t_res = precomputed_transitions if precomputed_transitions is not None else audit_mesh_transitions(mesh, policy=t_pol, exempt_root_zones=exempt_zones)
        for fk, farr in (t_res.get("_flagged_faces") or {}).items():
            if len(farr) > 0:
                flagged_faces[fk] = farr

        strict_t = bool(t_pol.get("strict_transitions", False))
        max_rep = max(1, int(t_pol.get("max_reported_per_class", 10)))

        def _class_sev(count: int, lim_key: str) -> str:
            lim = t_pol.get(lim_key)
            if strict_t and count > 0:
                return "FAIL"
            if lim is not None and count > int(lim):
                return "FAIL"
            return "WARN"

        sliver_list = t_res["choppy_sliver_patches"]
        if sliver_list:
            sev = _class_sev(len(sliver_list), "max_sliver_patches")
            for p in sliver_list[:max_rep]:
                defects.append({
                    "code": "CHOPPY_SLIVER_PATCH",
                    "severity": sev,
                    "area_mm2": p["area_mm2"],
                    "point_mm": p["ctr"],
                    "feature_size_mm": round(max(4.5, min(14.0, p["span_mm"] * 0.85)), 1),
                    "message": (
                        f"Choppy thin sliver patch ({p['span_mm']:.1f} mm span, avg width {p['avg_width_mm']:.2f} mm, "
                        f"area {p['area_mm2']:.2f} mm², compactness {p['compactness']:.3f}) at {p['ctr']} mm."
                    ),
                    "suggested_fix": "Re-align intersecting loft/boolean cross-sections so the joining wall blends cleanly without a planar step sliver.",
                })

        pinch_list = t_res["acute_grazing_pinches"]
        if pinch_list:
            sev = _class_sev(len(pinch_list), "max_grazing_pinches")
            for c in pinch_list[:max_rep]:
                defects.append({
                    "code": "ACUTE_GRAZING_PINCH",
                    "severity": sev,
                    "point_mm": c["ctr"],
                    "feature_size_mm": round(max(4.5, min(14.0, c["len_mm"] * 1.1)), 1),
                    "message": (
                        f"Acute grazing V-pinch groove (min dihedral {c['min_conc_deg']:.1f}°, len {c['len_mm']:.1f} mm) "
                        f"at {c['ctr']} mm — oblique loft emergence crease."
                    ),
                    "suggested_fix": "Increase entry angle into the curved wall or seat the loft smoothly into a blended collar/fillet.",
                })

        step_list = t_res["misaligned_step_crescents"]
        if step_list:
            sev = _class_sev(len(step_list), "max_step_crescents")
            for c in step_list[:max_rep]:
                defects.append({
                    "code": "MISALIGNED_STEP_CRESCENT",
                    "severity": sev,
                    "point_mm": c["ctr"],
                    "feature_size_mm": round(max(5.0, min(16.0, c["len_mm"] * 0.65)), 1),
                    "message": (
                        f"Parallel concave+convex step shelf (len {c['len_mm']:.1f} mm, width {c['step_w_mm'][0]:.2f}..{c['step_w_mm'][1]:.2f} mm, "
                        f"conc {c['min_conc_deg']:.1f}° / conv {c['max_conv_deg']:+.1f}°) at {c['ctr']} mm."
                    ),
                    "suggested_fix": "Match loft/extrude cross-section profiles flush at the boolean boundary or bridge with a smooth fillet/chamfer.",
                })

        root_list = t_res["sharp_unfilleted_roots"]
        if root_list:
            sev = _class_sev(len(root_list), "max_sharp_roots")
            for ch in root_list[:max_rep]:
                defects.append({
                    "code": "SHARP_UNFILLETED_ROOT",
                    "severity": sev,
                    "point_mm": ch["ctr"],
                    "feature_size_mm": round(max(6.0, min(18.0, ch["len_mm"] * 0.45)), 1),
                    "message": (
                        f"Long sharp unfilleted concave root (len {ch['len_mm']:.1f} mm, min angle {ch['min_ang_deg']:.1f}°, "
                        f"span {ch['span_mm']} mm) at {ch['ctr']} mm."
                    ),
                    "suggested_fix": "Add a structural root fillet (e.g., R1.5–R3.0 mm) along the concave junction, or declare intentional datum lips in `exempt_root_zones`.",
                })

        transitions_clean = {k: v for k, v in t_res.items() if not k.startswith("_")}

    fail_defects = [d for d in defects if d["severity"] == "FAIL"]
    warn_defects = [d for d in defects if d["severity"] != "FAIL"]

    return {
        "name": name,
        "watertight": bool(mesh.is_watertight),
        "n_faces": int(len(faces)),
        "max_radius_mm": round(max_r_meas, 2),
        "axial_span_mm": [round(s_min_meas, 2), round(s_max_meas, 2)],
        "tip_clearance_mm": round(tip_clear_mm, 2) if tip_clear_mm is not None else None,
        "exposed_root_cap_area_mm2": round(root_cap_area, 3),
        "exposed_root_cap_faces": int(len(root_cap_idx)),
        "pocket_checks": pocket_results,
        "fea_notch_check": fea_check,
        "transitions": transitions_clean,
        "defects": defects,
        "fail_count": len(fail_defects),
        "warn_count": len(warn_defects),
        "passed": len(fail_defects) == 0,
        "_flagged_faces": flagged_faces,
    }


def render_macro_seam_contact_sheet(
    mesh: trimesh.Trimesh,
    audit_res: Dict[str, Any],
    out_path: Path,
    *,
    spec: Optional[Dict[str, Any]] = None,
) -> Path:
    """Render an automated 6-tile Macro Seam Contact Sheet (distance ~ 3x feature size) in minimal dark-orange style.

    Automatically aims tiles at flagged defects (protrusions, pocket stubs, FEA notch spikes),
    user-declared `macro_targets`, and standard seam close-ups along the parent envelope.
    """
    cfg = dict(spec or {})
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if mesh is None or len(getattr(mesh, "faces", ())) == 0 or mesh.bounds is None:
        fig, ax = plt.subplots(figsize=(6.4, 4.0), dpi=120)
        fig.patch.set_facecolor(_BG_CANVAS)
        ax.set_facecolor(_BG_AXES)
        ax.text(0.5, 0.5, f"Empty mesh: {audit_res.get('name', 'Part')}", ha="center", va="center", color=_DANGER_RED, fontsize=12)
        ax.set_axis_off()
        fig.savefig(out_path, facecolor=_BG_CANVAS)
        plt.close(fig)
        return out_path

    e_ax, e_u, e_v = _axis_frame(cfg.get("axis", "X"))
    origin = np.asarray(cfg.get("axis_origin_mm", [0.0, 0.0, 0.0]), dtype=np.float64)

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    cents = np.asarray(mesh.triangles_center, dtype=np.float64)
    norms = np.asarray(mesh.face_normals, dtype=np.float64)
    bbox_min, bbox_max = mesh.bounds
    bbox_ctr = 0.5 * (bbox_min + bbox_max)
    diag = float(np.linalg.norm(bbox_max - bbox_min))

    # Vectorized boolean mask of flagged defect faces (replaces Python set membership loops across 6 tiles)
    flagged_map: Dict[str, np.ndarray] = audit_res.get("_flagged_faces") or {}
    is_flagged = np.zeros(len(tris), dtype=bool)
    for arr in flagged_map.values():
        idx_arr = np.asarray(arr, dtype=np.int64)
        idx_arr = idx_arr[(idx_arr >= 0) & (idx_arr < len(tris))]
        if len(idx_arr) > 0:
            is_flagged[idx_arr] = True

    # Assemble up to 6 macro camera targets (FAIL defects first, then WARN transition defects!)
    targets: List[Dict[str, Any]] = []
    ordered_defects = sorted(
        audit_res.get("defects", []),
        key=lambda d: (0 if d.get("severity") == "FAIL" else 1),
    )
    for d in ordered_defects:
        if len(targets) >= 6:
            break
        pt = np.asarray(d.get("point_mm", bbox_ctr), dtype=np.float64)
        fsize = max(3.5, float(d.get("feature_size_mm", 6.0)))
        is_fail = d.get("severity") == "FAIL"
        tag = "[DEFECT]" if is_fail else "[WARN]"
        targets.append({
            "label": f"{tag} {d['code']}",
            "point": pt,
            "half_box": max(5.0, 1.5 * fsize),  # 3x feature size full view width!
            "elev": 22.0,
            "azim": 38.0 + 35.0 * len(targets),
            "is_defect": is_fail,
            "is_warn": not is_fail,
        })

    for mt in (cfg.get("macro_targets") or []):
        if isinstance(mt, dict) and mt.get("point_mm"):
            fsize = max(3.5, float(mt.get("feature_size_mm", 6.0)))
            targets.append({
                "label": str(mt.get("label", "Seam Target")),
                "point": np.asarray(mt["point_mm"], dtype=np.float64),
                "half_box": max(5.0, 1.5 * fsize),
                "elev": float(mt.get("elev", 24.0)),
                "azim": float(mt.get("azim", 45.0)),
                "is_defect": False,
            })

    # Fill remaining slots up to 6 tiles with deterministic close-ups on parent seam & overview
    r_parent_nom = float(cfg.get("parent_radius_mm", 0.0))
    if r_parent_nom <= 0.0 and isinstance(cfg.get("parent_profile"), list) and cfg["parent_profile"]:
        r_parent_nom = float(np.mean([float(p[1]) for p in cfg["parent_profile"]]))
    if r_parent_nom <= 0.0:
        r_parent_nom = max(6.0, 0.22 * diag)
    s_lo, s_hi = audit_res.get("axial_span_mm", [float(bbox_min[0]), float(bbox_max[0])])
    s_mid = 0.5 * (s_lo + s_hi)
    seam_box = max(6.0, min(0.45 * diag, 1.3 * r_parent_nom))

    default_views = [
        ("Fore Seam Macro (+U)", origin + (s_hi - 0.15 * (s_hi - s_lo)) * e_ax + r_parent_nom * e_u, seam_box, 20.0, 30.0),
        ("Mid Seam Macro (+V)", origin + s_mid * e_ax + r_parent_nom * e_v, seam_box, 25.0, 120.0),
        ("Aft Seam Macro (-U)", origin + (s_lo + 0.15 * (s_hi - s_lo)) * e_ax - r_parent_nom * e_u, seam_box, 20.0, 210.0),
        ("Underside / Bore Seam", origin + s_mid * e_ax, seam_box * 1.15, -25.0, 45.0),
        ("Isometric Seam Overview", bbox_ctr, 0.58 * diag, 26.0, 40.0),
        ("Rear Oblique Overview", bbox_ctr, 0.58 * diag, 20.0, 220.0),
    ]
    for lbl, pt, hbox, el, az in default_views:
        if len(targets) >= 6:
            break
        targets.append({
            "label": lbl,
            "point": pt,
            "half_box": hbox,
            "elev": el,
            "azim": az,
            "is_defect": False,
        })
    targets = targets[:6]

    fig = plt.figure(figsize=(13.5, 8.6), dpi=140)
    fig.patch.set_facecolor(_BG_CANVAS)
    n_fail_sheet = len([d for d in audit_res.get("defects", []) if d.get("severity") == "FAIL"])
    n_warn_sheet = len([d for d in audit_res.get("defects", []) if d.get("severity") != "FAIL"])
    if n_fail_sheet > 0:
        verdict_txt = f"FAIL — {n_fail_sheet} SEAM DEFECT(S)" + (f" | {n_warn_sheet} WARN(S)" if n_warn_sheet else "")
        verdict_col = _DANGER_RED
    elif n_warn_sheet > 0:
        verdict_txt = f"WARN — 0 HARD FAIL(S) | {n_warn_sheet} TRANSITION FLAG(S)"
        verdict_col = _ACCENT_ORANGE
    else:
        verdict_txt = "PASS — 0 SEAM / TRANSITION DEFECTS"
        verdict_col = "#22c55e"
    fig.suptitle(
        f"MACRO SEAM CONTACT SHEET: {audit_res['name']}  |  {verdict_txt}",
        color=verdict_col,
        fontsize=11.5,
        fontweight="bold",
        y=0.975,
    )

    light_dir = np.array([0.45, 0.55, 0.70], dtype=np.float64)
    light_dir /= np.linalg.norm(light_dir)

    for idx, tgt in enumerate(targets, start=1):
        ax = fig.add_subplot(2, 3, idx, projection="3d")
        ax.set_facecolor(_BG_AXES)
        pt = tgt["point"]
        hb = float(tgt["half_box"])

        # Crop triangles intersecting the macro inspection cube (keeps rendering ultra-fast even on 100k-face meshes!)
        dist_inf = np.max(np.abs(cents - pt), axis=1)
        local_idx = np.where(dist_inf <= hb * 1.25)[0]
        if len(local_idx) == 0:
            local_idx = np.arange(min(len(tris), 2500))

        # Decimate background faces if huge while ALWAYS keeping 100% of flagged defect faces!
        local_flag_mask = is_flagged[local_idx]
        flag_local = local_idx[local_flag_mask]
        bg_local = local_idx[~local_flag_mask]
        if len(bg_local) > 3200:
            stride = max(1, len(bg_local) // 3200)
            bg_local = bg_local[::stride]

        if len(bg_local) > 0:
            shade = np.clip(0.32 + 0.62 * np.abs(norms[bg_local] @ light_dir), 0.25, 0.95)
            fcols = np.column_stack([
                0.52 * shade,
                0.55 * shade,
                0.60 * shade,
                np.full(len(bg_local), 0.92),
            ])
            poly_bg = Poly3DCollection(tris[bg_local], facecolors=fcols, edgecolors="#262626", linewidths=0.12)
            ax.add_collection3d(poly_bg)

        if len(flag_local) > 0:
            poly_fg = Poly3DCollection(
                tris[flag_local],
                facecolors=_DANGER_RED if tgt["is_defect"] else _ACCENT_ORANGE,
                edgecolors="#ffedd5",
                linewidths=0.25,
                alpha=0.95,
            )
            ax.add_collection3d(poly_fg)

        # Target coordinate reticle marker
        ax.scatter([pt[0]], [pt[1]], [pt[2]], color=_ACCENT_ORANGE, s=36, marker="+", linewidths=1.5, depthshade=False)

        ax.set_xlim(pt[0] - hb, pt[0] + hb)
        ax.set_ylim(pt[1] - hb, pt[1] + hb)
        ax.set_zlim(pt[2] - hb, pt[2] + hb)
        try:
            ax.set_box_aspect([1.0, 1.0, 1.0])
        except Exception:
            pass
        ax.view_init(elev=tgt["elev"], azim=tgt["azim"])
        ax.xaxis.pane.fill = False
        ax.yaxis.pane.fill = False
        ax.zaxis.pane.fill = False
        ax.xaxis.pane.set_edgecolor(_BORDER)
        ax.yaxis.pane.set_edgecolor(_BORDER)
        ax.zaxis.pane.set_edgecolor(_BORDER)
        ax.tick_params(colors=_MUTED, labelsize=6.8, pad=1)
        ax.grid(True, color=_BORDER, alpha=0.35)
        t_col = _DANGER_RED if tgt["is_defect"] else (_ACCENT_ORANGE if tgt.get("is_warn") else _TEXT)
        ax.set_title(
            f"{tgt['label']}\n@ ({pt[0]:.1f}, {pt[1]:.1f}, {pt[2]:.1f}) mm | FOV {2*hb:.0f} mm",
            color=t_col,
            fontsize=8.2,
            fontweight="bold",
            pad=4,
        )

    fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.94])
    fig.savefig(out_path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out_path


def _load_target_mesh(design: DesignIR, spec: Dict[str, Any]) -> Optional[trimesh.Trimesh]:
    if spec.get("mesh"):
        mp = design.resolve_path(spec["mesh"])
        if mp.exists():
            m = trimesh.load(str(mp), force="mesh")
            if isinstance(m, trimesh.Scene):
                m = trimesh.util.concatenate(list(m.geometry.values()))
            return m
    if spec.get("body"):
        sc_rel = spec.get("sc_file") or (design.mechanical or {}).get("assembly_sc")
        if sc_rel:
            sc_path = design.resolve_path(sc_rel)
            if sc_path.exists():
                from env_core.stl_cache import load_cached_sc_meshes
                loaded = load_cached_sc_meshes(sc_path, [str(spec["body"])], design.project_root / ".stl_cache", quality="fine")
                return loaded.get(str(spec["body"]))
    return None


@REGISTRY.register(
    solver_id="seam_protrusion_audit",
    check_ids=["mech.seam_protrusion_and_macro_audit"],
    tier=Tier.T1_LIVE_GEOM,
    description="Detects buried-loft root caps, pocket boolean stubs, envelope overhangs, and FEA seam notch spikes, and renders a 6-tile macro seam contact sheet.",
)
def run_seam_protrusion_audit(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    raw_cfg = (design.mechanical or {}).get("seam_audit")
    if not raw_cfg:
        return []
    targets = raw_cfg if isinstance(raw_cfg, list) else [raw_cfg]
    targets = [t for t in targets if isinstance(t, dict)]
    if not targets:
        return []

    out_dir.mkdir(parents=True, exist_ok=True)
    culprits: List[Culprit] = []
    artifacts: List[ArtifactRef] = []
    metrics: List[Metric] = []
    summaries: List[Dict[str, Any]] = []
    total_defects = 0
    total_warnings = 0

    for idx, spec in enumerate(targets):
        name = str(spec.get("name") or spec.get("body") or f"SeamTarget_{idx + 1}")
        mesh = _load_target_mesh(design, spec)
        if mesh is None:
            culprits.append(
                Culprit(
                    entity=name,
                    message=f"Seam audit target `{name}` mesh/body could not be loaded.",
                    severity=Status.FAIL,
                    suggested_fix="Provide an existing `mesh` STL path or valid `sc_file` + `body` name under `mechanical.seam_audit`.",
                )
            )
            total_defects += 1
            continue

        res = audit_mesh_seams(mesh, spec, base_dir=design.project_root)
        safe_slug = "".join(c if c.isalnum() or c in "_-" else "_" for c in name).strip("_") or f"part_{idx+1}"
        sheet_path = out_dir / f"seam_macro_sheet_{safe_slug}.png"
        render_macro_seam_contact_sheet(mesh, res, sheet_path, spec=spec)
        artifacts.append(ArtifactRef(f"6-Tile Macro Seam Sheet ({name})", str(sheet_path), "image"))

        res_clean = {k: v for k, v in res.items() if not k.startswith("_")}
        res_clean["contact_sheet"] = str(sheet_path)
        summaries.append(res_clean)

        n_def = len([d for d in res["defects"] if d["severity"] == "FAIL"])
        n_warn = len([d for d in res["defects"] if d["severity"] != "FAIL"])
        total_defects += n_def
        total_warnings += n_warn
        for d in res["defects"]:
            culprits.append(
                Culprit(
                    entity=f"{name}:{d['code']}",
                    message=d["message"],
                    severity=Status.FAIL if d["severity"] == "FAIL" else Status.WARN,
                    suggested_fix=d.get("suggested_fix", ""),
                )
            )
        metrics.append(
            Metric(
                f"{name} Seam Defects",
                n_def,
                "defects",
                "0 defects",
                1.0 if n_def == 0 else -float(n_def),
                Status.PASS if n_def == 0 else Status.FAIL,
            )
        )
        if res["exposed_root_cap_area_mm2"] > 0.0:
            rc_lim = float(spec.get("root_cap_min_area_mm2", 0.40))
            metrics.append(
                Metric(
                    f"{name} Exposed Root-Cap Area",
                    res["exposed_root_cap_area_mm2"],
                    "mm²",
                    f"< {rc_lim:.2f} mm²",
                    None,
                    Status.PASS if res["exposed_root_cap_area_mm2"] < rc_lim else Status.FAIL,
                )
            )
        tr = res.get("transitions")
        if isinstance(tr, dict):
            tc = tr.get("counts") or {}
            tr_tot = (
                int(tc.get("misaligned_step_crescents", 0))
                + int(tc.get("acute_grazing_pinches", 0))
                + int(tc.get("choppy_sliver_patches", 0))
                + int(tc.get("sharp_unfilleted_roots", 0))
            )
            tr_fail = any(
                d["severity"] == "FAIL"
                and d["code"] in (
                    "MISALIGNED_STEP_CRESCENT",
                    "ACUTE_GRAZING_PINCH",
                    "CHOPPY_SLIVER_PATCH",
                    "SHARP_UNFILLETED_ROOT",
                )
                for d in res["defects"]
            )
            metrics.append(
                Metric(
                    f"{name} Transition Flags",
                    tr_tot,
                    "flags",
                    f"step={tc.get('misaligned_step_crescents', 0)}, pinch={tc.get('acute_grazing_pinches', 0)}, sliver={tc.get('choppy_sliver_patches', 0)}, root={tc.get('sharp_unfilleted_roots', 0)}",
                    None,
                    Status.FAIL if tr_fail else (Status.WARN if tr_tot > 0 else Status.PASS),
                )
            )

    rep_path = out_dir / "seam_protrusion_audit.json"
    rep_path.write_text(
        json.dumps(
            _sanitize_json_obj({"targets": summaries, "total_defects": total_defects, "total_warnings": total_warnings}),
            indent=2,
            allow_nan=False,
        ),
        encoding="utf-8",
    )
    artifacts.append(ArtifactRef("Seam Protrusion Audit JSON", str(rep_path), "json"))

    status = Status.FAIL if total_defects > 0 else (Status.WARN if total_warnings > 0 else Status.PASS)
    return [
        GradeCard(
            check_id="mech.seam_protrusion_and_macro_audit",
            title="3D Seam-Protrusion, Geometry-Transition & Macro Contact-Sheet Audit",
            discipline="dfm",
            tier=Tier.T1_LIVE_GEOM,
            status=status,
            summary=(
                f"Audited {len(summaries)} part(s): {total_defects} hard defect(s), {total_warnings} transition flag(s); "
                f"generated 6-tile macro close-up contact sheet(s) for visual review."
            ),
            solver="env.seam_protrusion_audit",
            margin=1.0 if total_defects == 0 else -float(total_defects),
            confidence_note="Deterministic 3D inward-normal, keepout-void, envelope, FEA notch-ratio & blind 4-class geometry-transition invariants + 3x-feature macro views.",
            metrics=metrics,
            culprits=culprits,
            artifacts=artifacts,
            raw={"targets": summaries, "total_defects": total_defects, "total_warnings": total_warnings},
        )
    ]


def format_transition_report(res: Dict[str, Any], top_n: int = 10) -> str:
    """Format a concise human-readable terminal summary of `audit_mesh_transitions` results."""
    fname = res.get("file", "mesh")
    lines = [
        f"=== Transition & Seam Continuity Audit: {fname} ({res['edges_scanned']} edges in {res['elapsed_s']:.2f}s) ===",
        f"\n[1] MISALIGNED_STEP_CRESCENT ({len(res['misaligned_step_crescents'])} clusters):",
    ]
    for i, c in enumerate(res["misaligned_step_crescents"][:top_n], 1):
        lines.append(
            f"  #{i:2d}: len={c['len_mm']:5.1f}mm | step_w={c['step_w_mm'][0]:.2f}..{c['step_w_mm'][1]:.2f}mm "
            f"| conc={c['min_conc_deg']:6.1f}deg conv={c['max_conv_deg']:+5.1f}deg | W={c['ctr']}"
        )
    lines.append(f"\n[2] ACUTE_GRAZING_PINCH ({len(res['acute_grazing_pinches'])} clusters):")
    for i, c in enumerate(res["acute_grazing_pinches"][:top_n], 1):
        lines.append(f"  #{i:2d}: len={c['len_mm']:5.1f}mm | min_ang={c['min_conc_deg']:6.1f}deg | W={c['ctr']}")
    lines.append(f"\n[3] CHOPPY_SLIVER_PATCH ({len(res['choppy_sliver_patches'])} patches):")
    for i, p in enumerate(res["choppy_sliver_patches"][:top_n], 1):
        lines.append(
            f"  #{i:2d}: span={p['span_mm']:5.1f}mm | avg_w={p['avg_width_mm']:.2f}mm "
            f"| area={p['area_mm2']:5.2f}mm² | compact={p['compactness']:.3f} | W={p['ctr']}"
        )
    lines.append(f"\n[4] SHARP_UNFILLETED_ROOT ({len(res['sharp_unfilleted_roots'])} chains):")
    for i, ch in enumerate(res["sharp_unfilleted_roots"][:top_n], 1):
        lines.append(
            f"  #{i:2d}: len={ch['len_mm']:5.1f}mm | min_ang={ch['min_ang_deg']:6.1f}deg "
            f"| span={ch['span_mm']} | W={ch['ctr']}"
        )
    if res.get("exempted_sharp_roots"):
        lines.append(f"\n[EXEMPT] Declared datum-lip sharp roots ({len(res['exempted_sharp_roots'])} chains):")
        for i, ch in enumerate(res["exempted_sharp_roots"][:top_n], 1):
            lines.append(
                f"  #{i:2d}: zone={ch.get('exempt_zone')} | len={ch['len_mm']:5.1f}mm | W={ch['ctr']}"
            )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Blind 3D mesh geometry-transition & seam-continuity auditor (4 defect classes + optional 6-tile macro sheet)."
    )
    ap.add_argument("mesh", type=Path, help="Path to .stl / .3mf / .obj mesh file")
    ap.add_argument("--json", type=Path, default=None, help="Optional path to save JSON report")
    ap.add_argument("--sheet", type=Path, default=None, help="Optional path to render 6-tile dark-orange macro close-up PNG")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero if any transition defect is found")
    ap.add_argument("--max-steps", type=int, default=None, help="Fail threshold for MISALIGNED_STEP_CRESCENT clusters")
    ap.add_argument("--max-pinches", type=int, default=None, help="Fail threshold for ACUTE_GRAZING_PINCH clusters")
    ap.add_argument("--max-slivers", type=int, default=None, help="Fail threshold for CHOPPY_SLIVER_PATCH patches")
    ap.add_argument("--max-roots", type=int, default=None, help="Fail threshold for SHARP_UNFILLETED_ROOT chains")
    ap.add_argument("--top", type=int, default=10, help="Max findings printed per class")
    args = ap.parse_args(list(argv) if argv is not None else None)

    mesh, res = audit_transitions_file(args.mesh)
    print(format_transition_report(res, top_n=args.top))

    clean = {k: v for k, v in res.items() if not k.startswith("_")}
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(clean, indent=2), encoding="utf-8")
        print(f"\nJSON  -> {args.json}")

    spec_sheet: Dict[str, Any] = {
        "name": args.mesh.stem,
        "check_transitions": True,
        "strict_transitions": bool(args.strict),
    }
    if args.max_steps is not None:
        spec_sheet["max_step_crescents"] = args.max_steps
    if args.max_pinches is not None:
        spec_sheet["max_grazing_pinches"] = args.max_pinches
    if args.max_slivers is not None:
        spec_sheet["max_sliver_patches"] = args.max_slivers
    if args.max_roots is not None:
        spec_sheet["max_sharp_roots"] = args.max_roots

    if args.sheet is not None:
        seam_res = audit_mesh_seams(mesh, spec_sheet, precomputed_transitions=res)
        render_macro_seam_contact_sheet(mesh, seam_res, args.sheet, spec=spec_sheet)
        print(f"Sheet -> {args.sheet}")

    counts = res["counts"]
    failed = False
    if args.strict and (
        counts["misaligned_step_crescents"]
        + counts["acute_grazing_pinches"]
        + counts["choppy_sliver_patches"]
        + counts["sharp_unfilleted_roots"]
        > 0
    ):
        failed = True
    if args.max_steps is not None and counts["misaligned_step_crescents"] > args.max_steps:
        failed = True
    if args.max_pinches is not None and counts["acute_grazing_pinches"] > args.max_pinches:
        failed = True
    if args.max_slivers is not None and counts["choppy_sliver_patches"] > args.max_slivers:
        failed = True
    if args.max_roots is not None and counts["sharp_unfilleted_roots"] > args.max_roots:
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
