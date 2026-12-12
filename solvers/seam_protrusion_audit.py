"""Gate-1 CAD Seam-Protrusion, Void-Intrusion & Macro Contact-Sheet Auditor (`mech.seam_protrusion_and_macro_audit`).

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

  Layer 2 — Automated 6-Tile Macro Seam Contact Sheet (Minimal Dark Engineering Style):
    Renders a crisp 2x3 close-up sheet (`distance ≈ 3 × feature size`) aimed directly at
    every flagged protrusion, void intrusion, FEA hotspot, and configured boolean seam for
    1-call visual review.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np
import trimesh

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier

_BG_CANVAS = "#121212"
_BG_AXES = "#1a1a1a"
_BORDER = "#333333"
_TEXT = "#e5e5e5"
_MUTED = "#a3a3a3"
_ACCENT_ORANGE = "#f26c1d"
_DANGER_RED = "#ef4444"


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
    """Inspect FEA von Mises nodal stress fields (.npz or .json) for non-BC seam notch spikes (`vm_max / vm_p99 > limit`)."""
    raw_p = spec.get("fea_fields_path")
    if not raw_p:
        return None
    fp = Path(raw_p)
    if not fp.is_absolute() and base_dir is not None:
        fp = (base_dir / fp).resolve()
    if not fp.exists():
        return {"found": False, "path": str(fp), "passed": True, "detail": f"FEA field archive not found ({fp.name})"}

    limit = float(spec.get("fea_notch_ratio_limit", 2.5))
    exclude_r_mm = float(spec.get("fea_bc_exclude_radius_mm", 0.0))
    coords: Optional[np.ndarray] = None
    vm: Optional[np.ndarray] = None
    bc_idx: Optional[np.ndarray] = None
    vm_key_used = ""

    if fp.suffix.lower() == ".npz":
        data = np.load(str(fp), allow_pickle=False)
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

    if vm is None or len(vm) < 20:
        return {"found": True, "path": str(fp), "passed": True, "detail": "FEA file contained <20 stress nodes"}

    valid_mask = np.ones(len(vm), dtype=bool)
    if bc_idx is not None and len(bc_idx) > 0:
        in_range = bc_idx[(bc_idx >= 0) & (bc_idx < len(vm))]
        valid_mask[in_range] = False
        if coords is not None and exclude_r_mm > 0.0 and len(in_range) > 0:
            from scipy.spatial import cKDTree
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
        valid_mask[:] = True

    vm_non_bc = vm[valid_mask]
    idx_non_bc = np.where(valid_mask)[0]
    vm_p99 = float(np.percentile(vm_non_bc, 99.0))
    peak_local = int(np.argmax(vm_non_bc))
    peak_node = int(idx_non_bc[peak_local])
    vm_max = float(vm_non_bc[peak_local])
    ratio = vm_max / max(vm_p99, 1e-6)
    hotspot_pt = coords[peak_node].tolist() if (coords is not None and peak_node < len(coords)) else None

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


def audit_mesh_seams(
    mesh: trimesh.Trimesh,
    spec: Optional[Dict[str, Any]] = None,
    *,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run deterministic 3D seam-protrusion, void-intrusion, envelope, and FEA notch-spike invariants on `mesh`."""
    cfg = dict(spec or {})
    name = str(cfg.get("name", "Part"))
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
    if fea_check and fea_check.get("found") and not fea_check.get("passed"):
        hpt = fea_check.get("hotspot_mm") or [float(np.mean(verts[:, 0])), float(np.mean(verts[:, 1])), float(np.mean(verts[:, 2]))]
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
        "defects": defects,
        "passed": len([d for d in defects if d["severity"] == "FAIL"]) == 0,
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
    e_ax, e_u, e_v = _axis_frame(cfg.get("axis", "X"))
    origin = np.asarray(cfg.get("axis_origin_mm", [0.0, 0.0, 0.0]), dtype=np.float64)

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    cents = np.asarray(mesh.triangles_center, dtype=np.float64)
    norms = np.asarray(mesh.face_normals, dtype=np.float64)
    bbox_min, bbox_max = mesh.bounds
    bbox_ctr = 0.5 * (bbox_min + bbox_max)
    diag = float(np.linalg.norm(bbox_max - bbox_min))

    # Gather flagged triangle sets for red/orange highlight overlay
    flagged_map: Dict[str, np.ndarray] = audit_res.get("_flagged_faces") or {}
    all_flag_set = set()
    for arr in flagged_map.values():
        all_flag_set.update(int(i) for i in arr)

    # Assemble up to 6 macro camera targets (flagged defects FIRST!)
    targets: List[Dict[str, Any]] = []
    for d in audit_res.get("defects", []):
        pt = np.asarray(d.get("point_mm", bbox_ctr), dtype=np.float64)
        fsize = max(3.5, float(d.get("feature_size_mm", 6.0)))
        targets.append({
            "label": f"[DEFECT] {d['code']}",
            "point": pt,
            "half_box": max(5.0, 1.5 * fsize),  # 3x feature size full view width!
            "elev": 22.0,
            "azim": 38.0 + 35.0 * len(targets),
            "is_defect": True,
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
    verdict_txt = "PASS — 0 SEAM DEFECTS" if audit_res["passed"] else f"FAIL — {len(audit_res['defects'])} SEAM DEFECT(S)"
    verdict_col = "#22c55e" if audit_res["passed"] else _DANGER_RED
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
        flag_local = np.array([i for i in local_idx if int(i) in all_flag_set], dtype=np.int64)
        bg_local = np.array([i for i in local_idx if int(i) not in all_flag_set], dtype=np.int64)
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
        t_col = _DANGER_RED if tgt["is_defect"] else _TEXT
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
        total_defects += n_def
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
            metrics.append(
                Metric(
                    f"{name} Exposed Root-Cap Area",
                    res["exposed_root_cap_area_mm2"],
                    "mm²",
                    "< 0.40 mm²",
                    None,
                    Status.PASS if res["exposed_root_cap_area_mm2"] < float(spec.get("root_cap_min_area_mm2", 0.40)) else Status.FAIL,
                )
            )

    rep_path = out_dir / "seam_protrusion_audit.json"
    rep_path.write_text(json.dumps({"targets": summaries, "total_defects": total_defects}, indent=2), encoding="utf-8")
    artifacts.append(ArtifactRef("Seam Protrusion Audit JSON", str(rep_path), "json"))

    status = Status.PASS if total_defects == 0 else Status.FAIL
    return [
        GradeCard(
            check_id="mech.seam_protrusion_and_macro_audit",
            title="3D Seam-Protrusion, Void-Intrusion & Macro Contact-Sheet Audit",
            discipline="dfm",
            tier=Tier.T1_LIVE_GEOM,
            status=status,
            summary=(
                f"Audited {len(summaries)} part(s): {total_defects} seam/protrusion/notch defect(s) detected; "
                f"generated 6-tile macro close-up contact sheet(s) for visual review."
            ),
            solver="env.seam_protrusion_audit",
            margin=1.0 if total_defects == 0 else -float(total_defects),
            confidence_note="Deterministic 3D inward-normal, keepout-void, envelope & FEA notch-ratio invariants + 3x-feature macro views.",
            metrics=metrics,
            culprits=culprits,
            artifacts=artifacts,
            raw={"targets": summaries, "total_defects": total_defects},
        )
    ]
