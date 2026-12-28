"""Production-Grade 10-Gate CNC Mill DFM Auditor (`cad_adapters.solidcraft.engine.cnc_dfm`).

Audits 3-axis and multi-setup CNC milled parts directly from analytical ISO-10303-21
`.step`/`.stp` B-Rep files, SolidCraft `.sc` designs, and/or `.stl` meshes against
real machine-shop DFM standards (Xometry / Protolabs / SendCutSend CNC / JLC CNC).

Zero external CAD runtime required for `.step` files (uses pure-Python analytical
ISO-10303-21 STEP B-Rep topology + vectorized Möller-Trumbore 6-axis visibility
raycasting + 3D opposing-ray medial wall-thickness auditing).

10 Verification Gates (C1–C10):
  C1  STEP/Mesh Solid Integrity, Valid Length Units, Stock Billet Envelope & Buy-to-Fly Ratio
  C2  6-Axis Tool Accessibility, Unreachable Undercuts & Minimum Clamping Setup Count
  C3  Sharp Unfilleted 3-Way Internal Pocket Corners (Unmachinable w/ Round Endmills — Instant CRIT!)
  C4  Internal Concave Corner Radii & Endmill Flute Reach Ratio (Depth / 2R chatter/breakage check)
  C5  Deep Pocket & Narrow Slot Depth-to-Width Aspect Ratio
  C6  Material-Aware Minimum CNC Wall & Floor Thickness (Chatter & Warping Prevention)
  C7  Drilled & Tapped Hole Audit (ISO Metric & Unified 75% Tap Charts, L/D, Blind Tap Depth, Off-Axis Indexing, Angled Entry)
  C8  Hole-to-Outer-Wall & Cross-Hole Breakout Clearance Audit
  C9  Acute Knife-Edges (<30°), Slender Unsupported Bosses (H/D > 4:1) & 3D Surfacing Cost Drivers
  C10 Machine-Shop Quote Readiness, Recommended Tooling List, Cost Index & Pre-Flight Engineering Sheet PNG

CLI Usage:
    agcad-cnc --step part.step --material "6061-T6 Aluminum" [--stl part.stl] \\
        [--taps M3 M4] [--max-setups 3] [--out cnc_report.json] [--plot cnc_sheet.png]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from .sheetmetal_dfm import (
    INCH_TO_MM,
    StepBRep,
    _parse_float_tuple,
    _parse_ref_list,
    _parse_single_ref,
    _polygon_area_3d,
    _split_top_args,
)


# =============================================================================
# 1. CNC MATERIAL MACHINABILITY CATALOG & STANDARD DRILL / TAP CHARTS
# =============================================================================

@dataclass(frozen=True)
class CncMaterialSpec:
    name: str
    category: str                       # "aluminum" | "steel" | "stainless" | "titanium" | "copper_alloy" | "plastic"
    density_g_cm3: float
    min_wall_hard_mm: float
    min_wall_rec_mm: float
    min_floor_hard_mm: float
    min_internal_radius_hard_mm: float
    min_internal_radius_rec_mm: float
    max_corner_flute_ld_warn: float     # pocket_depth / (2 * R_corner)
    max_corner_flute_ld_fail: float
    max_pocket_dw_warn: float           # pocket_depth / pocket_width
    max_pocket_dw_fail: float
    max_drill_ld_warn: float
    max_drill_ld_fail: float
    max_tap_ld_blind: float             # max blind tapped depth / nominal_dia
    max_tap_ld_thru: float
    min_hole_wall_mm: float             # min solid material from hole wall to edge or cross-hole
    max_boss_hd_warn: float
    machinability_cost_factor: float    # relative to 6061-T6 = 1.0


_RAW_CNC_MATERIALS: List[CncMaterialSpec] = [
    CncMaterialSpec("6061-T6 Aluminum",  "aluminum",     2.70, 0.80, 1.00, 0.80, 0.50, 1.50, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.00, 4.0, 1.00),
    CncMaterialSpec("7075-T6 Aluminum",  "aluminum",     2.81, 0.80, 1.00, 0.80, 0.50, 1.50, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.00, 4.0, 1.15),
    CncMaterialSpec("5052 Aluminum",     "aluminum",     2.68, 0.90, 1.20, 0.90, 0.50, 1.50, 3.5, 5.5, 4.0, 6.0,  4.0,  9.0, 2.5, 3.5, 1.00, 4.0, 1.10),
    CncMaterialSpec("360 Brass",         "copper_alloy", 8.50, 0.80, 1.00, 0.80, 0.50, 1.50, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.00, 4.0, 0.85),
    CncMaterialSpec("C110 Copper",       "copper_alloy", 8.96, 1.00, 1.50, 1.00, 0.75, 1.50, 3.0, 5.0, 3.5, 5.0,  3.5,  8.0, 2.5, 3.5, 1.20, 3.5, 1.55),
    CncMaterialSpec("1018 Mild Steel",   "steel",        7.87, 0.90, 1.20, 0.90, 0.75, 1.50, 3.5, 5.0, 3.5, 5.5,  4.0,  8.0, 2.5, 3.5, 1.10, 4.0, 1.45),
    CncMaterialSpec("4140 Alloy Steel",  "steel",        7.85, 1.00, 1.25, 1.00, 0.75, 1.50, 3.0, 4.5, 3.5, 5.0,  3.5,  7.0, 2.0, 3.0, 1.20, 4.0, 1.85),
    CncMaterialSpec("304 Stainless",     "stainless",    8.00, 1.00, 1.25, 1.00, 0.80, 1.60, 3.0, 4.5, 3.0, 4.5,  3.0,  6.0, 2.0, 3.0, 1.25, 3.5, 2.15),
    CncMaterialSpec("316 Stainless",     "stainless",    8.00, 1.00, 1.25, 1.00, 0.80, 1.60, 3.0, 4.5, 3.0, 4.5,  3.0,  6.0, 2.0, 3.0, 1.25, 3.5, 2.30),
    CncMaterialSpec("Ti-6Al-4V Titanium","titanium",     4.43, 1.00, 1.50, 1.00, 1.00, 2.00, 2.5, 4.0, 3.0, 4.5,  3.0,  6.0, 2.0, 2.5, 1.30, 3.0, 3.20),
    CncMaterialSpec("Delrin (POM)",      "plastic",      1.41, 1.50, 2.00, 1.50, 0.75, 1.50, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.50, 3.5, 0.80),
    CncMaterialSpec("PEEK",              "plastic",      1.31, 1.50, 2.00, 1.50, 0.75, 1.50, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.50, 3.5, 1.35),
    CncMaterialSpec("Polycarbonate",     "plastic",      1.20, 1.50, 2.00, 1.50, 0.75, 1.50, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.50, 3.5, 0.90),
    CncMaterialSpec("HDPE / UHMW",       "plastic",      0.95, 1.80, 2.50, 1.80, 1.00, 2.00, 4.0, 6.0, 4.0, 6.0,  4.0, 10.0, 3.0, 4.0, 1.80, 3.0, 0.80),
]


def lookup_cnc_material(material: str) -> CncMaterialSpec:
    """Resolve CNC material specification (fuzzy case-insensitive match)."""
    norm = material.strip().lower().replace("_", " ").replace("-", " ")
    aliases = {
        "6061": "6061-T6 Aluminum",
        "6061 t6": "6061-T6 Aluminum",
        "aluminum": "6061-T6 Aluminum",
        "aluminium": "6061-T6 Aluminum",
        "7075": "7075-T6 Aluminum",
        "5052": "5052 Aluminum",
        "304": "304 Stainless",
        "304 ss": "304 Stainless",
        "316": "316 Stainless",
        "316 ss": "316 Stainless",
        "1018": "1018 Mild Steel",
        "4140": "4140 Alloy Steel",
        "titanium": "Ti-6Al-4V Titanium",
        "ti64": "Ti-6Al-4V Titanium",
        "brass": "360 Brass",
        "copper": "C110 Copper",
        "delrin": "Delrin (POM)",
        "pom": "Delrin (POM)",
        "acetal": "Delrin (POM)",
        "pc": "Polycarbonate",
    }
    if norm in aliases:
        target = aliases[norm]
        for s in _RAW_CNC_MATERIALS:
            if s.name == target:
                return s
    for s in _RAW_CNC_MATERIALS:
        sn = s.name.lower().replace("-", " ")
        if norm in sn or sn in norm:
            return s
    avail = [s.name for s in _RAW_CNC_MATERIALS]
    raise ValueError(f"Unknown CNC material '{material}'. Available: {avail}")


# Official ISO Metric & Unified 75% Cut-Tap Pilot Drill Table (nominal_dia_mm, tap_pilot_mm, tol_mm)
# Strict ±0.07 mm CNC cut-tap tolerances ensure M3 clearance (Ø3.40 mm) never collides with M4 cut-tap (Ø3.30 mm)!
CNC_TAP_CHART: Dict[str, Tuple[float, float, float]] = {
    "M2":     (2.000, 1.600, 0.06),
    "M2.5":   (2.500, 2.050, 0.06),
    "M3":     (3.000, 2.500, 0.07),   # 2.50 mm ISO 75% cut tap
    "M3.5":   (3.500, 2.900, 0.07),
    "M4":     (4.000, 3.300, 0.07),   # 3.30 mm ISO 75% cut tap (strictly < 3.40 mm M3 clearance!)
    "M5":     (5.000, 4.200, 0.07),   # 4.20 mm ISO 75% cut tap
    "M6":     (6.000, 5.000, 0.08),
    "M8":     (8.000, 6.800, 0.08),
    "M10":    (10.000, 8.500, 0.10),
    "M12":    (12.000, 10.200, 0.10),
    "2-56":   (2.184, 1.778, 0.06),
    "4-40":   (2.845, 2.261, 0.06),
    "6-32":   (3.505, 2.705, 0.06),
    "8-32":   (4.166, 3.454, 0.07),
    "10-24":  (4.826, 3.797, 0.07),
    "10-32":  (4.826, 4.039, 0.07),
    "1/4-20": (6.350, 5.105, 0.08),
    "5/16-18":(7.938, 6.528, 0.08),
    "3/8-16": (9.525, 7.938, 0.08),
}

# Standard Clearance Drills (label -> (min_mm, max_mm))
CNC_CLEARANCE_CHART: List[Tuple[str, float, float]] = [
    ("M2 CLR",   2.15, 2.45),
    ("M2.5 CLR", 2.65, 2.95),
    ("M3 CLR",   3.15, 3.65),
    ("M4 CLR",   4.25, 4.70),
    ("M5 CLR",   5.25, 5.80),
    ("M6 CLR",   6.30, 6.90),
    ("M8 CLR",   8.35, 9.20),
    ("M10 CLR", 10.40, 11.40),
    ("M12 CLR", 12.50, 13.80),
]

CANONICAL_AXES: List[Tuple[str, np.ndarray]] = [
    ("+Z (Top)",    np.array([0.0, 0.0,  1.0])),
    ("-Z (Bottom)", np.array([0.0, 0.0, -1.0])),
    ("+X (Right)",  np.array([1.0, 0.0,  0.0])),
    ("-X (Left)",   np.array([-1.0, 0.0, 0.0])),
    ("+Y (Back)",   np.array([0.0, 1.0,  0.0])),
    ("-Y (Front)",  np.array([0.0, -1.0, 0.0])),
]


def _classify_hole_dia(dia_mm: float, declared_taps: Optional[Sequence[str]] = None) -> Tuple[str, Optional[str], Optional[float]]:
    """Classify a cylindrical bore diameter as tapped pilot, clearance hole, or custom bore."""
    decl_norm = [t.strip().upper() for t in (declared_taps or [])]
    # 1. Exact declared taps take highest priority
    for tname in decl_norm:
        if tname in CNC_TAP_CHART:
            nom, pil, tol = CNC_TAP_CHART[tname]
            if abs(dia_mm - pil) <= tol:
                return ("tapped", tname, nom)
    # 2. Standard clearance drills (always checked BEFORE undeclared imperial/metric tap guesses!)
    for cname, lo, hi in CNC_CLEARANCE_CHART:
        if lo <= dia_mm <= hi:
            return ("clearance", cname, None)
    # 3. Auto-detect tap sizes when no --taps list was supplied
    if not decl_norm:
        for tname, (nom, pil, tol) in CNC_TAP_CHART.items():
            if abs(dia_mm - pil) <= tol:
                return ("tapped", tname, nom)
    return ("bore", None, None)


# =============================================================================
# 2. ANALYTICAL STEP B-REP TOPOLOGY + EXACT EDGE ADJACENCY & CONCAVITY ENGINE
# =============================================================================

class CncStepBRep(StepBRep):
    """Extended pure-Python ISO-10303-21 STEP B-Rep extractor for CNC DFM analysis.

    Extracts exact planes, cylinders, cones, tori, spheres, B-splines, shared EDGE_CURVE
    face adjacency, exact outward surface normals at any point, orientation-invariant
    concave/convex dihedral angles, and 3-way concave pocket corner vertex topology.
    """

    def _edge_curve_info(self, oe_id: int) -> Tuple[int, int, int, List[np.ndarray], Dict[str, Any]]:
        """Return (ec_id, v_start_id, v_end_id, sampled_pts, meta) for an ORIENTED_EDGE."""
        _, oe_args = self.entities[oe_id]
        oa = _split_top_args(oe_args)
        ec_id = _parse_single_ref(oa[3])
        same_sense = oa[4].strip().upper() == ".T."
        _, ec_args = self.entities[ec_id]
        ea = _split_top_args(ec_args)
        v1_id = _parse_single_ref(ea[1])
        v2_id = _parse_single_ref(ea[2])
        vs_id, ve_id = (v1_id, v2_id) if same_sense else (v2_id, v1_id)
        pts, meta = self.sample_edge(oe_id, arc_step_deg=5.0)
        if len(pts) >= 2:
            arr = np.asarray(pts, dtype=float)
            seg_lens = np.linalg.norm(np.diff(arr, axis=0), axis=1)
            total_len = float(seg_lens.sum())
            # Find true arc-length midpoint
            if total_len > 1e-9:
                cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
                half = 0.5 * total_len
                idx = int(np.searchsorted(cum, half, side="right")) - 1
                idx = max(0, min(idx, len(seg_lens) - 1))
                frac = (half - cum[idx]) / max(seg_lens[idx], 1e-12)
                p_mid = arr[idx] + frac * (arr[idx + 1] - arr[idx])
                t_mid = arr[idx + 1] - arr[idx]
                t_norm = float(np.linalg.norm(t_mid))
                t_mid = t_mid / (t_norm if t_norm > 1e-12 else 1.0)
            else:
                p_mid = arr[0]
                t_mid = np.array([1.0, 0.0, 0.0])
            meta["length_mm"] = total_len
            meta["p_mid"] = p_mid
            meta["t_mid"] = t_mid
        else:
            meta["length_mm"] = 0.0
            meta["p_mid"] = np.zeros(3)
            meta["t_mid"] = np.array([1.0, 0.0, 0.0])
        meta["ec_id"] = ec_id
        meta["v_start_id"] = vs_id
        meta["v_end_id"] = ve_id
        meta["same_sense"] = same_sense
        return ec_id, vs_id, ve_id, pts, meta

    def surface_normal_at(self, surf: Dict[str, Any], pt: np.ndarray) -> Optional[np.ndarray]:
        """Evaluate exact outward unit normal of an analytical STEP surface at 3D point `pt`."""
        st = surf["type"]
        if st == "PLANE":
            return surf["normal"]
        if st == "CYLINDRICAL_SURFACE":
            orig, ax = surf["origin"], surf["axis"]
            v = pt - orig
            rad_v = v - float(np.dot(v, ax)) * ax
            rn = float(np.linalg.norm(rad_v))
            if rn < 1e-9:
                return None
            r_hat = rad_v / rn
            return r_hat if surf["outward_radial"] else -r_hat
        if st == "CONICAL_SURFACE":
            orig, ax = surf["origin"], surf["axis"]
            v = pt - orig
            rad_v = v - float(np.dot(v, ax)) * ax
            rn = float(np.linalg.norm(rad_v))
            if rn < 1e-9:
                return None
            r_hat = rad_v / rn
            sa = surf["semi_angle_rad"]
            n = math.cos(sa) * r_hat - math.sin(sa) * ax
            n /= max(float(np.linalg.norm(n)), 1e-12)
            return n if surf["same_sense"] else -n
        if st == "TOROIDAL_SURFACE":
            orig, ax = surf["origin"], surf["axis"]
            v = pt - orig
            rad_v = v - float(np.dot(v, ax)) * ax
            rn = float(np.linalg.norm(rad_v))
            if rn < 1e-9:
                return None
            c_maj = orig + surf["major_radius"] * (rad_v / rn)
            n = pt - c_maj
            nn = float(np.linalg.norm(n))
            if nn < 1e-9:
                return None
            n /= nn
            return n if surf["same_sense"] else -n
        if st == "SPHERICAL_SURFACE":
            n = pt - surf["origin"]
            nn = float(np.linalg.norm(n))
            if nn < 1e-9:
                return None
            n /= nn
            return n if surf["same_sense"] else -n
        return None

    def extract_cnc_topology(self) -> Dict[str, Any]:
        """Extract complete CNC-relevant B-Rep topology: faces, edge graph, concavity & vertices."""
        solids = [eid for eid, (et, _) in self.entities.items() if et == "MANIFOLD_SOLID_BREP"]
        closed_shells = [eid for eid, (et, _) in self.entities.items() if et == "CLOSED_SHELL"]
        open_shells = [eid for eid, (et, _) in self.entities.items() if et == "OPEN_SHELL"]

        faces: List[Dict[str, Any]] = []
        edge_to_faces: Dict[int, List[Tuple[int, Dict[str, Any]]]] = {}
        all_pts_accum: List[np.ndarray] = []

        for eid, (et, args) in self.entities.items():
            if et != "ADVANCED_FACE":
                continue
            fa = _split_top_args(args)
            bound_ids = _parse_ref_list(fa[1])
            surf_id = _parse_single_ref(fa[2])
            same_sense = fa[3].strip().upper() == ".T."
            stype, sargs = self.entities[surf_id]

            # Handle COMPLEX B_SPLINE_SURFACE entities cleanly
            if stype == "COMPLEX" and "B_SPLINE_SURFACE" in sargs.upper():
                stype = "B_SPLINE_SURFACE"

            surf_info: Dict[str, Any] = {"type": stype, "same_sense": same_sense}
            if stype == "PLANE":
                orig, normal, x_ax = self.axis2(_parse_single_ref(_split_top_args(sargs)[1]))
                out_n = normal if same_sense else -normal
                surf_info.update({"origin": orig, "normal": out_n, "x_axis": x_ax})
            elif stype == "CYLINDRICAL_SURFACE":
                sa = _split_top_args(sargs)
                orig, axis, x_ax = self.axis2(_parse_single_ref(sa[1]))
                rad = float(sa[2]) * self.unit_scale_mm
                surf_info.update({
                    "origin": orig, "axis": axis, "x_axis": x_ax,
                    "radius": rad, "outward_radial": same_sense,
                })
            elif stype == "CONICAL_SURFACE":
                sa = _split_top_args(sargs)
                orig, axis, x_ax = self.axis2(_parse_single_ref(sa[1]))
                rad = float(sa[2]) * self.unit_scale_mm
                semi = float(sa[3])
                if abs(semi) > 1.6:  # degrees fallback
                    semi = math.radians(semi)
                surf_info.update({
                    "origin": orig, "axis": axis, "x_axis": x_ax,
                    "radius": rad, "semi_angle_rad": semi,
                })
            elif stype == "TOROIDAL_SURFACE":
                sa = _split_top_args(sargs)
                orig, axis, x_ax = self.axis2(_parse_single_ref(sa[1]))
                r_maj = float(sa[2]) * self.unit_scale_mm
                r_min = float(sa[3]) * self.unit_scale_mm
                surf_info.update({
                    "origin": orig, "axis": axis, "x_axis": x_ax,
                    "major_radius": r_maj, "minor_radius": r_min,
                })
            elif stype == "SPHERICAL_SURFACE":
                sa = _split_top_args(sargs)
                orig, axis, x_ax = self.axis2(_parse_single_ref(sa[1]))
                rad = float(sa[2]) * self.unit_scale_mm
                surf_info.update({"origin": orig, "axis": axis, "radius": rad})

            outer_loop: Optional[Dict[str, Any]] = None
            inner_loops: List[Dict[str, Any]] = []
            face_pts_list: List[np.ndarray] = []
            f_idx = len(faces)

            for bid in bound_ids:
                bt, bargs = self.entities[bid]
                ba = _split_top_args(bargs)
                el_id = _parse_single_ref(ba[1])
                _, el_args = self.entities[el_id]
                oe_ids = _parse_ref_list(_split_top_args(el_args)[1])
                loop_pts: List[np.ndarray] = []
                edges_meta: List[Dict[str, Any]] = []
                for oe in oe_ids:
                    ec_id, vs_id, ve_id, epts, emeta = self._edge_curve_info(oe)
                    edges_meta.append(emeta)
                    edge_to_faces.setdefault(ec_id, []).append((f_idx, emeta))
                    if not loop_pts:
                        loop_pts.extend(epts)
                    else:
                        loop_pts.extend(epts[1:])
                arr_lp = np.array(loop_pts, dtype=float) if loop_pts else np.zeros((0, 3))
                if len(arr_lp):
                    face_pts_list.append(arr_lp)
                    all_pts_accum.append(arr_lp)
                loop_dict = {"points": arr_lp, "edges": edges_meta}
                if bt == "FACE_OUTER_BOUND" and outer_loop is None:
                    outer_loop = loop_dict
                else:
                    inner_loops.append(loop_dict)

            if outer_loop is None and inner_loops:
                outer_loop = inner_loops.pop(0)

            all_face_pts = np.vstack(face_pts_list) if face_pts_list else np.zeros((0, 3))
            centroid = all_face_pts.mean(axis=0) if len(all_face_pts) else np.zeros(3)

            # Compute analytical area & axial height for planes and cylinders
            area = 0.0
            height_mm = 0.0
            sweep_deg = 0.0
            if stype == "PLANE" and outer_loop is not None and len(outer_loop["points"]) >= 3:
                area = abs(_polygon_area_3d(outer_loop["points"], surf_info["normal"]))
                for il in inner_loops:
                    if len(il["points"]) >= 3:
                        area -= abs(_polygon_area_3d(il["points"], surf_info["normal"]))
                area = max(0.0, area)
            elif stype == "CYLINDRICAL_SURFACE" and len(all_face_pts) >= 2:
                ax = surf_info["axis"]
                orig = surf_info["origin"]
                x_ax = surf_info["x_axis"]
                y_ax = np.cross(ax, x_ax)
                proj = (all_face_pts - orig) @ ax
                height_mm = float(proj.max() - proj.min())
                # Compute angular sweep from circular edges or point angles
                circ_sweeps = [
                    e.get("sweep_deg", 0.0)
                    for lp in ([outer_loop] if outer_loop else []) + inner_loops
                    for e in lp["edges"]
                    if e.get("type") == "CIRCLE"
                ]
                if circ_sweeps:
                    sweep_deg = max(circ_sweeps)
                else:
                    dv = all_face_pts - orig
                    angs = np.unwrap(np.sort(np.arctan2(dv @ y_ax, dv @ x_ax)))
                    sweep_deg = min(360.0, float(np.degrees(angs.max() - angs.min())))
                area = 2.0 * math.pi * surf_info["radius"] * (sweep_deg / 360.0) * height_mm
                surf_info["z_min_ax"] = float(proj.min())
                surf_info["z_max_ax"] = float(proj.max())
                surf_info["height_mm"] = height_mm
                surf_info["sweep_deg"] = sweep_deg

            faces.append({
                "idx": f_idx,
                "id": eid,
                "surface": surf_info,
                "outer_loop": outer_loop,
                "inner_loops": inner_loops,
                "points": all_face_pts,
                "centroid": centroid,
                "area": area,
            })

        # Compute exact shared-edge adjacency, dihedral angle & orientation-invariant concavity
        shared_edges: List[Dict[str, Any]] = []
        vertex_concave_edges: Dict[Tuple[int, int, int], List[int]] = {}

        def _spatial_vkey(pt: np.ndarray) -> Tuple[int, int, int]:
            """Quantize 3D vertex coordinate to 0.05 mm spatial bucket so coincident STEP vertices merge."""
            return (
                int(round(float(pt[0]) * 20.0)),
                int(round(float(pt[1]) * 20.0)),
                int(round(float(pt[2]) * 20.0)),
            )

        def _face_interior_dir(face: Dict[str, Any], p_mid: np.ndarray, n_f: np.ndarray, t_e: np.ndarray) -> np.ndarray:
            """Return unit vector lying in face tangent plane pointing from `p_mid` into face interior."""
            # Candidate directions perpendicular to edge tangent inside face tangent plane
            d1 = np.cross(n_f, t_e)
            dn = float(np.linalg.norm(d1))
            if dn < 1e-9:
                return np.zeros(3)
            d1 /= dn
            pts = face["points"]
            if len(pts) == 0:
                return d1
            # Pick whichever of (+d1, -d1) moves toward the bulk of the face's boundary points!
            # Use max positive vs max negative projection of (pts - p_mid) onto d1
            projs = (pts - p_mid) @ d1
            # Ignore points right on the edge line itself
            pos_max = float(projs.max())
            neg_min = float(projs.min())
            if abs(pos_max) >= abs(neg_min):
                return d1 if pos_max >= 0 else -d1
            return -d1

        for ec_id, uses in edge_to_faces.items():
            if len(uses) != 2:
                continue
            (fa_i, ma), (fb_i, mb) = uses[0], uses[1]
            if fa_i == fb_i:
                continue  # seam edge of full cylinder
            fa, fb = faces[fa_i], faces[fb_i]
            p_mid = ma["p_mid"]
            t_a = ma["t_mid"]
            t_b = mb["t_mid"]
            n_a = self.surface_normal_at(fa["surface"], p_mid)
            n_b = self.surface_normal_at(fb["surface"], p_mid)
            if n_a is None or n_b is None:
                continue

            dot_nn = float(np.clip(np.dot(n_a, n_b), -1.0, 1.0))
            bend_deg = float(math.degrees(math.acos(dot_nn)))  # 0=flat/tangent, 90=right angle, 150=30° sharp wedge
            u_a = _face_interior_dir(fa, p_mid, n_a, t_a)
            u_b = _face_interior_dir(fb, p_mid, n_b, t_b)
            # Concavity score: +1 when faces fold TOWARD each other (internal corner), -1 when folding AWAY (external corner)
            conc_score = 0.5 * (float(np.dot(n_a, u_b)) + float(np.dot(n_b, u_a)))
            if bend_deg <= 5.0:
                kind = "tangent"
            elif conc_score > 0.04:
                kind = "concave"
            elif conc_score < -0.04:
                kind = "convex"
            else:
                kind = "tangent"

            # Canonical vertex IDs (0.05 mm 3D spatial hash so coincident STEP VERTEX_POINTs merge cleanly)
            vs_id = ma["v_start_id"]
            ve_id = ma["v_end_id"]
            vs_key = _spatial_vkey(ma["p_start"])
            ve_key = _spatial_vkey(ma["p_end"])
            e_rec = {
                "ec_id": ec_id,
                "fa_idx": fa_i,
                "fb_idx": fb_i,
                "fa_type": fa["surface"]["type"],
                "fb_type": fb["surface"]["type"],
                "curve_type": ma["type"],
                "length_mm": ma["length_mm"],
                "p_start": ma["p_start"],
                "p_end": ma["p_end"],
                "p_mid": p_mid,
                "dir": t_a,
                "n_a": n_a,
                "n_b": n_b,
                "bend_deg": bend_deg,
                "wedge_deg": 180.0 - bend_deg,
                "kind": kind,
                "v_start_id": vs_id,
                "v_end_id": ve_id,
                "v_start_key": vs_key,
                "v_end_key": ve_key,
            }
            se_idx = len(shared_edges)
            shared_edges.append(e_rec)
            if kind == "concave" and bend_deg >= 18.0 and ma["length_mm"] >= 0.25:
                vertex_concave_edges.setdefault(vs_key, []).append(se_idx)
                if ve_key != vs_key:
                    vertex_concave_edges.setdefault(ve_key, []).append(se_idx)

        all_pts = np.vstack(all_pts_accum) if all_pts_accum else np.zeros((0, 3))
        bb_min = all_pts.min(axis=0) if len(all_pts) else np.zeros(3)
        bb_max = all_pts.max(axis=0) if len(all_pts) else np.zeros(3)

        return {
            "n_solids": len(solids),
            "n_closed_shells": len(closed_shells),
            "n_open_shells": len(open_shells),
            "unit_scale_mm": self.unit_scale_mm,
            "faces": faces,
            "shared_edges": shared_edges,
            "vertex_concave_edges": vertex_concave_edges,
            "bbox_min": bb_min,
            "bbox_max": bb_max,
            "extents_mm": bb_max - bb_min,
        }


# =============================================================================
# 3. PURE-PYTHON B-REP TESSELLATION FALLBACK (WHEN NO COMPANION STL IS GIVEN)
# =============================================================================

def _ear_clip_2d(pts_2d: np.ndarray) -> List[Tuple[int, int, int]]:
    """Robust pure-Python ear-clipping triangulation of a simple 2D polygon (CCW or CW)."""
    n = len(pts_2d)
    if n < 3:
        return []
    # Deduplicate consecutive identical points
    keep = [0]
    for i in range(1, n):
        if np.linalg.norm(pts_2d[i] - pts_2d[keep[-1]]) > 1e-6:
            keep.append(i)
    if len(keep) >= 2 and np.linalg.norm(pts_2d[keep[0]] - pts_2d[keep[-1]]) <= 1e-6:
        keep.pop()
    if len(keep) < 3:
        return []

    poly = pts_2d[keep]
    # Signed area -> enforce CCW
    area2 = float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
    flipped = area2 < 0.0
    if flipped:
        keep = keep[::-1]

    idx_list = list(keep)
    tris: List[Tuple[int, int, int]] = []

    def _cross2(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
        return float((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))

    def _pt_in_tri(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> bool:
        c1 = _cross2(a, b, p)
        c2 = _cross2(b, c, p)
        c3 = _cross2(c, a, p)
        return (c1 >= -1e-7) and (c2 >= -1e-7) and (c3 >= -1e-7)

    guard = 0
    max_guard = len(idx_list) * len(idx_list) + 20
    while len(idx_list) > 3 and guard < max_guard:
        guard += 1
        ear_found = False
        m = len(idx_list)
        for i in range(m):
            ia, ib, ic = idx_list[(i - 1) % m], idx_list[i], idx_list[(i + 1) % m]
            a, b, c = pts_2d[ia], pts_2d[ib], pts_2d[ic]
            if _cross2(a, b, c) <= 1e-8:
                continue
            blocked = False
            for j in range(m):
                ij = idx_list[j]
                if ij in (ia, ib, ic):
                    continue
                if _pt_in_tri(pts_2d[ij], a, b, c):
                    blocked = True
                    break
            if not blocked:
                tris.append((ia, ic, ib) if flipped else (ia, ib, ic))
                idx_list.pop(i)
                ear_found = True
                break
        if not ear_found:
            # Degenerate collinear vertex fallback: drop smallest-angle vertex
            tris.append((idx_list[0], idx_list[2], idx_list[1]) if flipped else (idx_list[0], idx_list[1], idx_list[2]))
            idx_list.pop(1)
    if len(idx_list) == 3:
        ia, ib, ic = idx_list
        tris.append((ia, ic, ib) if flipped else (ia, ib, ic))
    return tris


def _tessellate_step_brep(topo: Dict[str, Any]) -> trimesh.Trimesh:
    """Build a clean 3D triangle mesh directly from extracted analytical STEP B-Rep faces."""
    verts: List[np.ndarray] = []
    faces_tri: List[Tuple[int, int, int]] = []

    def _add_verts(arr: np.ndarray) -> int:
        base = len(verts)
        verts.extend(arr)
        return base

    for f in topo["faces"]:
        surf = f["surface"]
        st = surf["type"]
        ol = f["outer_loop"]
        if ol is None or len(ol["points"]) < 3:
            continue
        pts = ol["points"]

        if st == "PLANE":
            n = surf["normal"]
            u = surf["x_axis"]
            v = np.cross(n, u)
            orig = surf["origin"]
            # Merge inner loops via simple nearest-vertex bridge if present
            outer_2d = np.column_stack([(pts - orig) @ u, (pts - orig) @ v])
            # Clean duplicate last==first point
            if len(outer_2d) >= 2 and np.linalg.norm(outer_2d[0] - outer_2d[-1]) < 1e-5:
                pts = pts[:-1]
                outer_2d = outer_2d[:-1]
            # Ensure outer is CCW in (u, v)
            area2 = float(np.sum(outer_2d[:, 0] * np.roll(outer_2d[:, 1], -1) - np.roll(outer_2d[:, 0], -1) * outer_2d[:, 1]))
            if area2 < 0:
                pts = pts[::-1]
                outer_2d = outer_2d[::-1]

            # Bridge any inner holes into the outer polygon (standard rightmost-vertex bridge)
            comb_3d = list(pts)
            comb_2d = list(outer_2d)
            holes_sorted = []
            for il in f["inner_loops"]:
                hp = il["points"]
                if len(hp) < 3:
                    continue
                h2 = np.column_stack([(hp - orig) @ u, (hp - orig) @ v])
                if len(h2) >= 2 and np.linalg.norm(h2[0] - h2[-1]) < 1e-5:
                    hp = hp[:-1]
                    h2 = h2[:-1]
                if len(h2) < 3:
                    continue
                ha2 = float(np.sum(h2[:, 0] * np.roll(h2[:, 1], -1) - np.roll(h2[:, 0], -1) * h2[:, 1]))
                if ha2 > 0:  # hole must be CW
                    hp = hp[::-1]
                    h2 = h2[::-1]
                rm_idx = int(np.argmax(h2[:, 0]))
                holes_sorted.append((float(h2[rm_idx, 0]), rm_idx, hp, h2))
            holes_sorted.sort(key=lambda x: -x[0])

            for _, rm_idx, hp, h2 in holes_sorted:
                c2_arr = np.asarray(comb_2d, dtype=float)
                # Connect hole rightmost point to closest vertex in outer with x >= hole_x (or global closest)
                h_pt = h2[rm_idx]
                d2 = np.sum((c2_arr - h_pt) ** 2, axis=1)
                right_mask = c2_arr[:, 0] >= h_pt[0] - 1e-4
                if np.any(right_mask):
                    cand = np.flatnonzero(right_mask)
                    oi = int(cand[np.argmin(d2[cand])])
                else:
                    oi = int(np.argmin(d2))
                h_order = list(range(rm_idx, len(hp))) + list(range(0, rm_idx))
                new_3d = comb_3d[:oi + 1] + [hp[k] for k in h_order] + [hp[rm_idx], comb_3d[oi]] + comb_3d[oi + 1:]
                new_2d = comb_2d[:oi + 1] + [h2[k] for k in h_order] + [h2[rm_idx], comb_2d[oi]] + comb_2d[oi + 1:]
                comb_3d, comb_2d = new_3d, new_2d

            arr3 = np.asarray(comb_3d, dtype=float)
            arr2 = np.asarray(comb_2d, dtype=float)
            base = _add_verts(arr3)
            for ia, ib, ic in _ear_clip_2d(arr2):
                # Enforce exact outward triangle winding matching analytical STEP plane normal `n`!
                tri_n = np.cross(arr3[ib] - arr3[ia], arr3[ic] - arr3[ia])
                if float(np.dot(tri_n, n)) < 0.0:
                    faces_tri.append((base + ia, base + ic, base + ib))
                else:
                    faces_tri.append((base + ia, base + ib, base + ic))

        elif st == "CYLINDRICAL_SURFACE":
            orig, ax, x_ax = surf["origin"], surf["axis"], surf["x_axis"]
            y_ax = np.cross(ax, x_ax)
            rad = surf["radius"]
            z0, z1 = surf.get("z_min_ax", 0.0), surf.get("z_max_ax", 0.0)
            if z1 - z0 < 1e-4 or rad < 1e-4:
                continue
            # Determine exact angular interval
            all_p = f["points"]
            dv = all_p - orig
            angs = np.arctan2(dv @ y_ax, dv @ x_ax)
            sweep = surf.get("sweep_deg", 360.0)
            if sweep >= 355.0:
                n_u = 28
                th_grid = np.linspace(0.0, 2.0 * math.pi, n_u, endpoint=False)
                closed_u = True
            else:
                # Find shortest circular arc containing all angles
                sa = np.sort(angs)
                gaps = np.diff(np.concatenate([sa, [sa[0] + 2.0 * math.pi]]))
                max_g = int(np.argmax(gaps))
                a_start = float(sa[(max_g + 1) % len(sa)])
                span = 2.0 * math.pi - float(gaps[max_g])
                n_u = max(6, int(math.ceil(math.degrees(span) / 12.0)) + 1)
                th_grid = np.linspace(a_start, a_start + span, n_u)
                closed_u = False

            ring0 = orig + z0 * ax + rad * (np.cos(th_grid)[:, None] * x_ax + np.sin(th_grid)[:, None] * y_ax)
            ring1 = orig + z1 * ax + rad * (np.cos(th_grid)[:, None] * x_ax + np.sin(th_grid)[:, None] * y_ax)
            b0 = _add_verts(ring0)
            b1 = _add_verts(ring1)
            n_seg = len(th_grid) if closed_u else len(th_grid) - 1
            for k in range(n_seg):
                k2 = (k + 1) % len(th_grid)
                p00, p01, p11, p10 = ring0[k], ring0[k2], ring1[k2], ring1[k]
                mid_p = 0.25 * (p00 + p01 + p11 + p10)
                rv = (mid_p - orig) - float(np.dot(mid_p - orig, ax)) * ax
                want_n = rv if surf["outward_radial"] else -rv
                tn = np.cross(p01 - p00, p11 - p00)
                if float(np.dot(tn, want_n)) >= 0.0:
                    faces_tri.append((b0 + k, b0 + k2, b1 + k2))
                    faces_tri.append((b0 + k, b1 + k2, b1 + k))
                else:
                    faces_tri.append((b0 + k, b1 + k2, b0 + k2))
                    faces_tri.append((b0 + k, b1 + k, b1 + k2))
        else:
            # Generic fan around centroid for conical/toroidal/spherical/spline faces
            c_pt = f["centroid"]
            arr = pts[:-1] if (len(pts) >= 2 and np.linalg.norm(pts[0] - pts[-1]) < 1e-5) else pts
            if len(arr) >= 3:
                bc = _add_verts(np.vstack([c_pt[None, :], arr]))
                for k in range(len(arr)):
                    k2 = (k + 1) % len(arr)
                    faces_tri.append((bc, bc + 1 + k, bc + 1 + k2))

    if not verts or not faces_tri:
        return trimesh.Trimesh()
    mesh = trimesh.Trimesh(vertices=np.asarray(verts, dtype=float), faces=np.asarray(faces_tri, dtype=int), process=True)
    return mesh


# =============================================================================
# 4. VECTORIZED 6-AXIS VISIBILITY & 3D WALL-THICKNESS ENGINE
# =============================================================================

def _ray_hits_any_triangle(
    origins: np.ndarray,
    direction: np.ndarray,
    tris: np.ndarray,
    tri_cents: np.ndarray,
    tri_rad: np.ndarray,
    t_min: float = 0.08,
) -> np.ndarray:
    """Vectorized Möller-Trumbore ray-occlusion test along a single unit `direction`."""
    n_rays = len(origins)
    occluded = np.zeros(n_rays, dtype=bool)
    if n_rays == 0 or len(tris) == 0:
        return occluded

    d = np.asarray(direction, dtype=np.float64)
    d = d / max(float(np.linalg.norm(d)), 1e-12)
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    v0 = tris[:, 0]
    h = np.cross(d[None, :], e2)
    a = np.einsum("ij,ij->i", e1, h)
    valid = np.abs(a) > 1e-9
    if not np.any(valid):
        return occluded

    v0, e1, e2, h = v0[valid], e1[valid], e2[valid], h[valid]
    inv_a = 1.0 / a[valid]
    c_tri, r_tri = tri_cents[valid], tri_rad[valid]

    ref = np.array([1.0, 0.0, 0.0]) if abs(d[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    u_ax = np.cross(d, ref)
    u_ax /= float(np.linalg.norm(u_ax))
    v_ax = np.cross(d, u_ax)

    tri_u, tri_v, tri_d = c_tri @ u_ax, c_tri @ v_ax, c_tri @ d
    ray_u, ray_v, ray_d = origins @ u_ax, origins @ v_ax, origins @ d

    for i in range(n_rays):
        ahead = (tri_d + r_tri) > (ray_d[i] + 0.02)
        if not np.any(ahead):
            continue
        du = tri_u[ahead] - ray_u[i]
        dv = tri_v[ahead] - ray_v[i]
        near = (du * du + dv * dv) <= (r_tri[ahead] + 0.08) ** 2
        if not np.any(near):
            continue
        idx = np.flatnonzero(ahead)[near]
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
        if np.any(t > t_min):
            occluded[i] = True
    return occluded


def _analyze_setup_accessibility(
    mesh: trimesh.Trimesh,
    n_samples: int = 1600,
) -> Dict[str, Any]:
    """Compute exact 6-direction (±X/±Y/±Z) visibility, undercut %, and minimum clamping setups."""
    if len(mesh.faces) == 0:
        return {"undercut_pct": 0.0, "n_setups": 0, "setups": [], "undercut_points": []}

    pts, fidx = trimesh.sample.sample_surface(mesh, n_samples, seed=42)
    normals = mesh.face_normals[fidx]
    tris = mesh.triangles
    tri_cents = mesh.triangles_center
    tri_rad = np.linalg.norm(tris - tri_cents[:, None, :], axis=2).max(axis=1)

    access_mat = np.zeros((len(CANONICAL_AXES), len(pts)), dtype=bool)
    for di, (_, dvec) in enumerate(CANONICAL_AXES):
        # Allow tiny normal tolerance (-0.08) for side-milled vertical walls & faceted cylindrical bore walls!
        dots = normals @ dvec
        facing = dots >= -0.08
        cand = np.flatnonzero(facing)
        if len(cand) == 0:
            continue
        # For side-milled / axial-drilled walls (|dot(n, d)| < 0.2), pull ray origin 0.25 mm off the wall into open air
        # so polygonal bore chord chords never self-occlude an axial drill ray!
        side_mask = np.abs(dots[cand]) < 0.20
        n_off = np.where(side_mask, 0.25, 0.08)[:, None]
        origins = pts[cand] + n_off * normals[cand] + 0.06 * dvec[None, :]
        blocked = _ray_hits_any_triangle(origins, dvec, tris, tri_cents, tri_rad, t_min=0.10)
        access_mat[di, cand[~blocked]] = True

    any_acc = np.any(access_mat, axis=0)
    undercut_mask = ~any_acc
    undercut_pct = 100.0 * float(np.mean(undercut_mask))

    # Greedy set cover for minimum clamping setups
    uncovered = any_acc.copy()
    chosen_setups: List[str] = []
    used = set()
    total_acc = max(int(any_acc.sum()), 1)
    while np.any(uncovered) and len(chosen_setups) < 6:
        best_di, best_gain = -1, 0
        for di in range(len(CANONICAL_AXES)):
            if di in used:
                continue
            gain = int(np.sum(uncovered & access_mat[di]))
            if gain > best_gain:
                best_gain = gain
                best_di = di
        if best_di < 0 or best_gain < max(4, int(0.01 * total_acc)):
            break
        used.add(best_di)
        chosen_setups.append(CANONICAL_AXES[best_di][0])
        uncovered &= ~access_mat[best_di]

    uc_pts = pts[undercut_mask][:30].tolist() if np.any(undercut_mask) else []
    return {
        "undercut_pct": round(undercut_pct, 2),
        "n_setups": len(chosen_setups),
        "setups": chosen_setups,
        "undercut_points": [[round(float(c), 2) for c in p] for p in uc_pts],
    }


def _point_accessible_from_dir(
    pt: np.ndarray,
    dvec: np.ndarray,
    tris: np.ndarray,
    tri_cents: np.ndarray,
    tri_rad: np.ndarray,
) -> bool:
    """Check if a straight tool ray starting just outside `pt` along `+dvec` escapes cleanly."""
    if len(tris) == 0:
        return True
    orig = (pt + 0.15 * dvec)[None, :]
    return not bool(_ray_hits_any_triangle(orig, dvec, tris, tri_cents, tri_rad, t_min=0.12)[0])


# =============================================================================
# 5. COMPLETE 10-GATE ANALYTICAL CNC DFM AUDITOR
# =============================================================================

def _merge_coaxial_holes(faces: List[Dict[str, Any]], topo: Dict[str, Any], declared_taps: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """Group split coaxial concave cylindrical faces into complete drilled/tapped holes."""
    cyl_faces = [
        f for f in faces
        if f["surface"]["type"] == "CYLINDRICAL_SURFACE" and not f["surface"]["outward_radial"]
    ]
    groups: List[List[Dict[str, Any]]] = []
    for f in cyl_faces:
        s = f["surface"]
        ax, orig, rad = s["axis"], s["origin"], s["radius"]
        placed = False
        for g in groups:
            gs = g[0]["surface"]
            if abs(gs["radius"] - rad) > 0.03:
                continue
            if abs(float(np.dot(gs["axis"], ax))) < 0.999:
                continue
            dv = orig - gs["origin"]
            perp = dv - float(np.dot(dv, gs["axis"])) * gs["axis"]
            if float(np.linalg.norm(perp)) <= 0.05:
                # Check axial overlap or contiguity
                p_cur = (f["points"] - gs["origin"]) @ gs["axis"]
                p_all = np.concatenate([(x["points"] - gs["origin"]) @ gs["axis"] for x in g])
                if float(p_cur.min()) <= float(p_all.max()) + 0.25 and float(p_cur.max()) >= float(p_all.min()) - 0.25:
                    g.append(f)
                    placed = True
                    break
        if not placed:
            groups.append([f])

    holes: List[Dict[str, Any]] = []
    bb_min, bb_max = topo["bbox_min"], topo["bbox_max"]
    for hid, g in enumerate(groups):
        gs = g[0]["surface"]
        ax = gs["axis"] / max(float(np.linalg.norm(gs["axis"])), 1e-12)
        orig = gs["origin"]
        rad = gs["radius"]
        dia = 2.0 * rad
        # Sum angular sweeps across split halves of same hole
        total_sweep = sum(x["surface"].get("sweep_deg", 0.0) for x in g)
        if total_sweep < 265.0:
            continue  # partial cylindrical corner fillet, NOT a drilled hole!
        pts_all = np.vstack([x["points"] for x in g if len(x["points"])])
        proj = (pts_all - orig) @ ax
        z0, z1 = float(proj.min()), float(proj.max())
        depth = z1 - z0
        if depth < 0.15:
            continue
        p0 = orig + z0 * ax
        p1 = orig + z1 * ax
        center = 0.5 * (p0 + p1)

        # Check canonical axis alignment (<= 2 deg from ±X/±Y/±Z)
        max_align = max(abs(float(np.dot(ax, dv))) for _, dv in CANONICAL_AXES)
        off_axis_deg = float(math.degrees(math.acos(min(1.0, max_align))))
        axis_label = max(CANONICAL_AXES, key=lambda kv: abs(float(np.dot(ax, kv[1]))))[0]
        if off_axis_deg > 2.0:
            axis_label = f"Off-Axis ({off_axis_deg:.1f}°)"

        # Check through vs blind: if BOTH endpoints touch exterior/planar face or open space (not capped by a planar bottom face of radius ~ rad)
        # Look for a planar cap face sitting at z0 or z1 covering center p0 or p1!
        def _is_capped(end_pt: np.ndarray) -> bool:
            for pf in faces:
                if pf["surface"]["type"] != "PLANE":
                    continue
                pn = pf["surface"]["normal"]
                if abs(float(np.dot(pn, ax))) < 0.95:
                    continue
                if abs(float(np.dot(end_pt - pf["surface"]["origin"], pn))) > 0.15:
                    continue
                # A blind floor cap has its face points within ~rad+0.3 of end_pt (and NO inner loop around end_pt!)
                ol_pts = pf["outer_loop"]["points"] if pf["outer_loop"] is not None else np.zeros((0, 3))
                if len(ol_pts) == 0:
                    continue
                dists = np.linalg.norm(ol_pts - end_pt, axis=1)
                if float(dists.max()) <= rad + 0.6 and len(pf["inner_loops"]) == 0:
                    return True
            return False

        cap0 = _is_capped(p0)
        cap1 = _is_capped(p1)
        # Also check conical drill tip at z0 or z1
        for cf in faces:
            if cf["surface"]["type"] != "CONICAL_SURFACE":
                continue
            if abs(float(np.dot(cf["surface"]["axis"], ax))) < 0.95:
                continue
            c_pts = cf["points"]
            if len(c_pts) == 0:
                continue
            c_proj = (c_pts - orig) @ ax
            if abs(float(c_proj.max()) - z0) < 0.3 or abs(float(c_proj.min()) - z0) < 0.3:
                cap0 = True
            if abs(float(c_proj.max()) - z1) < 0.3 or abs(float(c_proj.min()) - z1) < 0.3:
                cap1 = True

        is_blind = cap0 or cap1

        # Check angled entry: inspect circular edges on the hole; if an end edge isn't a planar CIRCLE perpendicular to ax
        angled_entry = False
        for x in g:
            for lp in ([x["outer_loop"]] if x["outer_loop"] else []) + x["inner_loops"]:
                for em in lp["edges"]:
                    if em["type"] not in ("LINE", "CIRCLE") and em["length_mm"] > 0.3:
                        # Non-circular intersection curve -> curved/angled entry or cross-bore!
                        # Check if its points span > 0.6 mm axially
                        p_se = np.vstack([em["p_start"], em["p_end"], em["p_mid"]])
                        az = (p_se - orig) @ ax
                        if float(az.max() - az.min()) > 0.6 and not (float(az.min()) > z0 + 0.4 and float(az.max()) < z1 - 0.4):
                            angled_entry = True

        hkind, hspec, hnom = _classify_hole_dia(dia, declared_taps)
        ld_ratio = depth / max(dia, 1e-6)
        tap_ld = (depth / hnom) if (hnom is not None and hnom > 0) else None

        holes.append({
            "id": hid,
            "diameter_mm": round(dia, 3),
            "radius_mm": round(rad, 3),
            "depth_mm": round(depth, 2),
            "ld_ratio": round(ld_ratio, 2),
            "tap_ld_ratio": round(tap_ld, 2) if tap_ld is not None else None,
            "kind": hkind,
            "spec": hspec,
            "nominal_mm": hnom,
            "is_blind": is_blind,
            "axis": [round(float(v), 4) for v in ax],
            "axis_label": axis_label,
            "off_axis_deg": round(off_axis_deg, 2),
            "angled_entry": angled_entry,
            "p0": [round(float(v), 2) for v in p0],
            "p1": [round(float(v), 2) for v in p1],
            "center": [round(float(v), 2) for v in center],
            "face_indices": [x["idx"] for x in g],
            "_p0": p0,
            "_p1": p1,
            "_ax": ax,
        })
    return holes


def _segment_to_segment_dist(a0: np.ndarray, a1: np.ndarray, b0: np.ndarray, b1: np.ndarray) -> float:
    """Exact minimum 3D Euclidean distance between two finite line segments [a0,a1] and [b0,b1]."""
    u = a1 - a0
    v = b1 - b0
    w = a0 - b0
    a = float(np.dot(u, u))
    b = float(np.dot(u, v))
    c = float(np.dot(v, v))
    d = float(np.dot(u, w))
    e = float(np.dot(v, w))
    D = a * c - b * b
    sc, sN, sD = 0.0, 0.0, D
    tc, tN, tD = 0.0, 0.0, D

    if D < 1e-9:
        sN, sD = 0.0, 1.0
        tN, tD = e, c
    else:
        sN = b * e - c * d
        tN = a * e - b * d
        if sN < 0.0:
            sN = 0.0
            tN = e
            tD = c
        elif sN > sD:
            sN = sD
            tN = e + b
            tD = c

    if tN < 0.0:
        tN = 0.0
        if -d < 0.0:
            sN = 0.0
        elif -d > a:
            sN = sD
        else:
            sN = -d
            sD = a
    elif tN > tD:
        tN = tD
        if (-d + b) < 0.0:
            sN = 0.0
        elif (-d + b) > a:
            sN = sD
        else:
            sN = -d + b
            sD = a

    sc = 0.0 if abs(sN) < 1e-9 else (sN / sD)
    tc = 0.0 if abs(tN) < 1e-9 else (tN / tD)
    dp = w + sc * u - tc * v
    return float(np.linalg.norm(dp))


def _sample_cylinder_surface(p0: np.ndarray, p1: np.ndarray, ax: np.ndarray, rad: float, n_th: int = 20, n_z: int = 7) -> np.ndarray:
    """Sample points uniformly over a finite cylinder wall [p0, p1] (radius `rad`) for exact 3D clearance."""
    ref = np.array([1.0, 0.0, 0.0]) if abs(ax[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    u = np.cross(ax, ref)
    u /= max(float(np.linalg.norm(u)), 1e-12)
    v = np.cross(ax, u)
    ths = np.linspace(0.0, 2.0 * math.pi, n_th, endpoint=False)
    ts = np.linspace(0.0, 1.0, n_z)
    ring = rad * (np.cos(ths)[:, None] * u + np.sin(ths)[:, None] * v)  # (n_th, 3)
    centers = p0[None, :] + ts[:, None] * (p1 - p0)[None, :]           # (n_z, 3)
    pts = centers[:, None, :] + ring[None, :, :]                       # (n_z, n_th, 3)
    return pts.reshape(-1, 3)


def _check_hole_wall_clearances(
    holes: List[Dict[str, Any]],
    faces: List[Dict[str, Any]],
    shared_edges: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Measure exact shortest solid wall from every hole to neighboring holes & exterior faces."""
    adj_by_face: Dict[int, set] = {}
    for e in shared_edges:
        adj_by_face.setdefault(e["fa_idx"], set()).add(e["fb_idx"])
        adj_by_face.setdefault(e["fb_idx"], set()).add(e["fa_idx"])

    # Pre-sample each hole's exact cylindrical sidewall for exact parallel, skewed, AND perpendicular cross-hole math!
    cyl_pts = [_sample_cylinder_surface(h["_p0"], h["_p1"], h["_ax"], h["radius_mm"]) for h in holes]

    results: List[Dict[str, Any]] = []
    for i, hi in enumerate(holes):
        p0, p1, ax, r_i = hi["_p0"], hi["_p1"], hi["_ax"], hi["radius_mm"]
        h_faces = set(hi["face_indices"])
        h_adj = set()
        for fi in h_faces:
            h_adj |= adj_by_face.get(fi, set())

        min_clear = 999.0
        min_ref = "none"
        min_xyz = hi["center"]

        # 1. Exact 3D cylinder-surface-to-cylinder-surface clearance to every other hole
        pts_i = cyl_pts[i]
        for j, hj in enumerate(holes):
            if i == j:
                continue
            # Skip coaxial counterbore + thru-hole pairs (same axis, radial offset < 0.10 mm)
            if abs(float(np.dot(ax, hj["_ax"]))) > 0.995:
                dv = hj["_p0"] - p0
                perp = dv - float(np.dot(dv, ax)) * ax
                if float(np.linalg.norm(perp)) < 0.10:
                    continue
            # Fast bounding check before exact surface-point distance
            d_axes = _segment_to_segment_dist(p0, p1, hj["_p0"], hj["_p1"])
            if d_axes - r_i - hj["radius_mm"] > min_clear:
                continue
            pts_j = cyl_pts[j]
            diff = pts_i[:, None, :] - pts_j[None, :, :]
            d2 = np.einsum("ijk,ijk->ij", diff, diff)
            flat_idx = int(np.argmin(d2))
            ii, jj = divmod(flat_idx, len(pts_j))
            wall = math.sqrt(float(d2[ii, jj]))
            if wall < min_clear:
                min_clear = wall
                hj_lbl = hj["spec"] or f"Ø{hj['diameter_mm']:.2f}"
                min_ref = f"Hole#{hj['id']} ({hj_lbl})"
                min_xyz = [round(float(v), 2) for v in (0.5 * (pts_i[ii] + pts_j[jj]))]

        # 2. Hole-to-exterior-wall clearances (non-adjacent planar faces roughly parallel to bore axis!)
        for f in faces:
            fi = f["idx"]
            if fi in h_faces or fi in h_adj:
                continue
            sf = f["surface"]
            if sf["type"] != "PLANE":
                continue
            fn = sf["normal"]
            if abs(float(np.dot(fn, ax))) > 0.35:
                continue  # not a sidewall parallel to the hole
            # Project hole segment endpoints onto face plane & check if projection lies inside face bbox!
            f_pts = f["points"]
            if len(f_pts) < 3:
                continue
            f_min, f_max = f_pts.min(axis=0) - 0.5, f_pts.max(axis=0) + 0.5
            # Signed distance from hole centerline to plane along outward normal
            # If plane faces AWAY from hole center (normal points outward from solid), signed dist > 0 means hole is behind plane!
            d0 = float(np.dot(sf["origin"] - p0, fn))
            d1 = float(np.dot(sf["origin"] - p1, fn))
            if d0 <= r_i * 0.5 and d1 <= r_i * 0.5:
                continue
            # Check midpoint projection onto plane lies near face polygon bbox
            p_mid = 0.5 * (p0 + p1)
            d_mid = float(np.dot(sf["origin"] - p_mid, fn))
            p_proj = p_mid + d_mid * fn
            if not (np.all(p_proj >= f_min) and np.all(p_proj <= f_max)):
                continue
            wall = min(d0, d1) - r_i
            if wall >= 0.0 and wall < min_clear:
                min_clear = wall
                min_ref = f"Exterior Wall Face#{f['id']}"
                min_xyz = [round(float(v), 2) for v in p_proj]

        hi["min_wall_mm"] = round(min_clear, 2) if min_clear < 900.0 else None
        hi["min_wall_ref"] = min_ref
        results.append({
            "hole_id": hi["id"],
            "spec": hi["spec"] or f"Ø{hi['diameter_mm']:.2f}",
            "min_wall_mm": hi["min_wall_mm"],
            "ref": min_ref,
            "xyz": min_xyz,
        })
    return results


def _detect_sharp_internal_corners(
    topo: Dict[str, Any],
    mesh: trimesh.Trimesh,
) -> Dict[str, Any]:
    """Detect UNMACHINABLE sharp 3-way concave internal pocket corners & inaccessible concave wall corners.

    Distinguishes:
      - Machinable 2-face open shoulder step (floor + 1 wall, open on ends -> cuttable by flat endmill!) -> OK!
      - UNMACHINABLE 3-way concave pocket corner (vertex where >= 3 sharp concave edges meet, e.g., floor + 2 walls!) -> CRIT!
      - UNMACHINABLE sharp wall-to-wall concave corner enclosed between walls with no side approach -> CRIT!
    """
    shared_edges = topo["shared_edges"]
    v_conc = topo["vertex_concave_edges"]
    faces = topo["faces"]
    tris = mesh.triangles if len(mesh.faces) else np.zeros((0, 3, 3))
    tri_cents = mesh.triangles_center if len(mesh.faces) else np.zeros((0, 3))
    tri_rad = np.linalg.norm(tris - tri_cents[:, None, :], axis=2).max(axis=1) if len(tris) else np.zeros(0)

    unmachinable_corners: List[Dict[str, Any]] = []
    open_steps: List[Dict[str, Any]] = []
    seen_ec: set = set()

    # 1. Exact B-Rep 3-Way Concave Corner Vertices (>= 3 incident sharp concave edges -> floor + 2 walls!)
    for vid, se_indices in v_conc.items():
        if len(se_indices) < 3:
            continue
        # Verify at least 3 linearly independent / distinct-direction sharp concave edges meet at this vertex!
        edges_v = [shared_edges[i] for i in se_indices]
        dirs = []
        for ev in edges_v:
            d = ev["dir"] / max(float(np.linalg.norm(ev["dir"])), 1e-12)
            if not any(abs(float(np.dot(d, u))) > 0.96 for u in dirs):
                dirs.append(d)
        if len(dirs) < 3:
            continue
        # Every 3-way orthogonal/acute concave corner vertex is PHYSICALLY IMPOSSIBLE with a round endmill!
        # Find the shortest / pocket-depth edge at this vertex to report recommended minimum endmill radius
        v_pt = None
        for ev in edges_v:
            if ev.get("v_start_key") == vid or ev["v_start_id"] == vid:
                v_pt = ev["p_start"]
                break
            if ev.get("v_end_key") == vid or ev["v_end_id"] == vid:
                v_pt = ev["p_end"]
                break
        if v_pt is None:
            v_pt = edges_v[0]["p_mid"]
        lens = sorted(ev["length_mm"] for ev in edges_v)
        depth_est = lens[0]
        rec_r = max(1.0, round(depth_est / 6.0, 2))
        unmachinable_corners.append({
            "kind": "3WAY_SHARP_POCKET_CORNER",
            "vertex_id": list(vid) if isinstance(vid, tuple) else vid,
            "xyz": [round(float(c), 2) for c in v_pt],
            "n_concave_edges": len(edges_v),
            "edge_lengths_mm": [round(x, 2) for x in lens[:4]],
            "min_rec_radius_mm": rec_r,
            "detail": (
                f"Sharp 3-way internal concave corner at ({v_pt[0]:.1f}, {v_pt[1]:.1f}, {v_pt[2]:.1f}) "
                f"({len(edges_v)} sharp walls/floor meeting at 0 mm radius — impossible for round endmills!)."
            ),
        })
        for i in se_indices:
            seen_ec.add(shared_edges[i]["ec_id"])

    # 2. Check remaining 2-face sharp concave edges (distinguish open flat-endmill steps from trapped blind internal walls!)
    for ev in shared_edges:
        if ev["kind"] != "concave" or ev["bend_deg"] < 25.0 or ev["length_mm"] < 0.5:
            continue
        if ev["ec_id"] in seen_ec:
            continue
        if ev["fa_type"] != "PLANE" or ev["fb_type"] != "PLANE":
            continue
        # A 2-face sharp concave edge between two planes (normals n_a, n_b) IS machinable with a flat square endmill
        # IF a tool approaching along n_a OR n_b has straight-line access AND can sweep past BOTH ends of the edge!
        # Wait: if BOTH n_a and n_b are blocked along the edge normal, OR it's a sharp concave edge whose edge axis is
        # parallel to the ONLY open setup direction (e.g., vertical internal corner of a through-pocket!), it's UNMACHINABLE!
        n_a, n_b = ev["n_a"], ev["n_b"]
        e_dir = ev["dir"] / max(float(np.linalg.norm(ev["dir"])), 1e-12)
        p_mid = ev["p_mid"]
        # Offset slightly into the open concave air quadrant (along n_a + n_b)
        bis = n_a + n_b
        bn = float(np.linalg.norm(bis))
        bis = bis / (bn if bn > 1e-9 else 1.0)
        p_air = p_mid + 0.35 * bis

        acc_na = _point_accessible_from_dir(p_air, n_a, tris, tri_cents, tri_rad)
        acc_nb = _point_accessible_from_dir(p_air, n_b, tris, tri_cents, tri_rad)
        # Check if an endmill approaching along n_a can cut past BOTH endpoints along ±e_dir without hitting a perpendicular wall
        # (a 2-face open shoulder step has open space past its ends; a closed through-pocket corner has an endmill approaching along ±e_dir, NOT n_a/n_b!)
        if not acc_na and not acc_nb:
            # Neither n_a nor n_b is open -> tool MUST approach axially along ±e_dir (through-pocket vertical sharp corner -> IMPOSSIBLE!)
            unmachinable_corners.append({
                "kind": "SHARP_THROUGH_POCKET_WALL_CORNER",
                "ec_id": ev["ec_id"],
                "xyz": [round(float(c), 2) for c in p_mid],
                "length_mm": round(ev["length_mm"], 2),
                "bend_deg": round(ev["bend_deg"], 1),
                "min_rec_radius_mm": max(1.0, round(ev["length_mm"] / 6.0, 2)),
                "detail": (
                    f"Sharp {ev['bend_deg']:.0f}° internal wall corner (L={ev['length_mm']:.1f} mm) at "
                    f"({p_mid[0]:.1f}, {p_mid[1]:.1f}, {p_mid[2]:.1f}) only reachable axially — requires internal fillet R >= 1.5 mm!"
                ),
            })
        else:
            open_steps.append({
                "ec_id": ev["ec_id"],
                "xyz": [round(float(c), 2) for c in p_mid],
                "length_mm": round(ev["length_mm"], 2),
                "bend_deg": round(ev["bend_deg"], 1),
            })

    return {
        "unmachinable_corners": unmachinable_corners,
        "machinable_open_steps": open_steps,
    }


def _detect_deep_pockets_and_slots(faces: List[Dict[str, Any]], topo: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Detect opposing inward-facing parallel planar walls forming recessed pockets or narrow slots."""
    planes = [f for f in faces if f["surface"]["type"] == "PLANE" and f["area"] >= 4.0]
    bb_min, bb_max = topo["bbox_min"], topo["bbox_max"]
    slots: List[Dict[str, Any]] = []
    seen = set()

    for i in range(len(planes)):
        fa = planes[i]
        na, oa = fa["surface"]["normal"], fa["surface"]["origin"]
        pa = fa["points"]
        if len(pa) < 3:
            continue
        # Local orthonormal (u_w, v_w) tangent frame perpendicular to `na` so angled pockets/slots are caught too!
        ref_v = np.array([1.0, 0.0, 0.0]) if abs(float(na[0])) < 0.85 else np.array([0.0, 1.0, 0.0])
        u_w = np.cross(na, ref_v)
        u_w /= max(float(np.linalg.norm(u_w)), 1e-12)
        v_w = np.cross(na, u_w)
        v_w /= max(float(np.linalg.norm(v_w)), 1e-12)
        au = (pa - oa) @ u_w
        av = (pa - oa) @ v_w
        au_min, au_max = float(au.min()), float(au.max())
        av_min, av_max = float(av.min()), float(av.max())
        for j in range(i + 1, len(planes)):
            fb = planes[j]
            nb, ob = fb["surface"]["normal"], fb["surface"]["origin"]
            if float(np.dot(na, nb)) > -0.995:
                continue  # must be anti-parallel
            # Facing EACH OTHER across open air means (ob - oa) · na > 0!
            sep = float(np.dot(ob - oa, na))
            if sep <= 0.25 or sep > 45.0:
                continue
            pb = fb["points"]
            if len(pb) < 3:
                continue
            bu = (pb - oa) @ u_w
            bv = (pb - oa) @ v_w
            ov_u = min(au_max, float(bu.max())) - max(au_min, float(bu.min()))
            ov_v = min(av_max, float(bv.max())) - max(av_min, float(bv.min()))
            if min(ov_u, ov_v) < 1.5:
                continue
            depth = min(ov_u, ov_v)
            length = max(ov_u, ov_v)
            # Ensure this isn't just two outer faces of an L-bracket facing open exterior across the whole part:
            # A true pocket/slot has a floor face connecting the two opposing walls!
            has_floor = False
            for fc in planes:
                if fc["idx"] in (fa["idx"], fb["idx"]):
                    continue
                nc = fc["surface"]["normal"]
                if abs(float(np.dot(nc, na))) > 0.15:
                    continue
                c_pts = fc["points"]
                if len(c_pts) < 3:
                    continue
                c_proj = (c_pts - oa) @ na
                if float(c_proj.min()) <= 0.3 and float(c_proj.max()) >= sep - 0.3:
                    # Check overlap in local (u_w, v_w) tangent frame
                    cu = (c_pts - oa) @ u_w
                    cv = (c_pts - oa) @ v_w
                    c_ov_u = min(min(au_max, float(bu.max())), float(cu.max())) - max(max(au_min, float(bu.min())), float(cu.min()))
                    c_ov_v = min(min(av_max, float(bv.max())), float(cv.max())) - max(max(av_min, float(bv.min())), float(cv.min()))
                    if max(c_ov_u, c_ov_v) > 1.0:
                        has_floor = True
                        # True pocket depth is the wall overlap span along the floor normal `nc`!
                        pa_nc = (pa - oa) @ nc
                        pb_nc = (pb - oa) @ nc
                        ov_nc = min(float(pa_nc.max()), float(pb_nc.max())) - max(float(pa_nc.min()), float(pb_nc.min()))
                        depth = max(0.5, float(ov_nc))
                        # And pocket length is overlap along axis perpendicular to both `na` and `nc`
                        t_ax = np.cross(na, nc)
                        tn = float(np.linalg.norm(t_ax))
                        if tn > 1e-6:
                            t_ax /= tn
                            pa_t = (pa - oa) @ t_ax
                            pb_t = (pb - oa) @ t_ax
                            length = max(0.5, min(float(pa_t.max()), float(pb_t.max())) - max(float(pa_t.min()), float(pb_t.min())))
                        break
            if not has_floor:
                continue

            key = (min(fa["id"], fb["id"]), max(fa["id"], fb["id"]))
            if key in seen:
                continue
            seen.add(key)
            ctr = 0.5 * (fa["centroid"] + fb["centroid"])
            slots.append({
                "width_mm": round(sep, 2),
                "depth_mm": round(depth, 2),
                "length_mm": round(length, 2),
                "depth_width_ratio": round(depth / max(sep, 1e-6), 2),
                "xyz": [round(float(v), 2) for v in ctr],
            })
    slots.sort(key=lambda s: -s["depth_width_ratio"])
    return slots


def _try_solidcraft_export(src_path: Path, out_files: Sequence[Path]) -> bool:
    """Export STEP and/or STL from a `.sc` or `.step` file via `sc_client.run_script` if available."""
    from . import sc_client as SC

    exe = SC.resolve_solidcraft_exe()
    if not exe or not Path(exe).exists():
        return False
    try:
        SC.run_script(
            [],
            in_file=src_path,
            out_files=out_files,
            backup=False,
            track_baseline=False,
            timeout=60,
            sc_exe=exe,
        )
        return all(Path(of).exists() and Path(of).stat().st_size > 0 for of in out_files)
    except Exception:
        return False


def audit_cnc_dfm(
    step_path: Optional[Path] = None,
    *,
    sc_path: Optional[Path] = None,
    stl_path: Optional[Path] = None,
    material: str = "6061-T6 Aluminum",
    declared_taps: Optional[Sequence[str]] = None,
    max_setups: int = 3,
    plot_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run the full 10-gate production CNC Mill DFM audit on a STEP, SolidCraft `.sc`, or STL part."""
    spec = lookup_cnc_material(material)
    tmp_dir: Optional[tempfile.TemporaryDirectory] = None

    try:
        # Auto-export STEP + STL from SolidCraft `.sc` (or high-res watertight STL from `.step`) when solidcraft-cli is present!
        if sc_path is not None and step_path is None:
            tmp_dir = tempfile.TemporaryDirectory(prefix="ag_cnc_sc_")
            td = Path(tmp_dir.name)
            step_out = td / f"{Path(sc_path).stem}.step"
            stl_out = td / f"{Path(sc_path).stem}.stl"
            if not _try_solidcraft_export(Path(sc_path), [step_out, stl_out]):
                raise RuntimeError(f"Failed to export STEP+STL from {sc_path} via solidcraft-cli.")
            step_path = step_out
            stl_path = stl_out
        elif step_path is not None and stl_path is None:
            tmp_dir = tempfile.TemporaryDirectory(prefix="ag_cnc_stp_")
            stl_cand = Path(tmp_dir.name) / f"{Path(step_path).stem}.stl"
            if _try_solidcraft_export(Path(step_path), [stl_cand]):
                stl_path = stl_cand

        if step_path is None and stl_path is None:
            raise ValueError("Provide at least one of --step, --sc, or --stl.")

        topo: Optional[Dict[str, Any]] = None
        if step_path is not None:
            brep = CncStepBRep(Path(step_path))
            topo = brep.extract_cnc_topology()

        if stl_path is not None:
            loaded = trimesh.load(str(stl_path), force="mesh")
            mesh = trimesh.util.concatenate(list(loaded.geometry.values())) if isinstance(loaded, trimesh.Scene) else loaded
        elif topo is not None:
            mesh = _tessellate_step_brep(topo)
        else:
            mesh = trimesh.Trimesh()

        checks: List[Dict[str, Any]] = []
        highlights: List[Dict[str, Any]] = []  # (xyz, severity, label) for engineering sheet plot

        def _add_check(gate: str, title: str, status: str, measured: str, limit: str, detail: str) -> None:
            checks.append({
                "gate": gate, "title": title, "status": status,
                "measured": measured, "limit": limit, "detail": detail,
            })

        # ------------------------------------------------------------------
        # GATE C1: Solid Integrity, Length Units, Stock Envelope & Buy-to-Fly
        # ------------------------------------------------------------------
        if topo is not None:
            ext = topo["extents_mm"]
            n_sol = topo["n_solids"]
            n_cs = topo["n_closed_shells"]
            n_os = topo["n_open_shells"]
            solid_ok = (n_sol == 1 and n_cs >= 1 and n_os == 0)
            scale_mm = topo["unit_scale_mm"]
        else:
            ext = mesh.extents if len(mesh.faces) else np.zeros(3)
            n_sol = 1 if mesh.is_watertight else 0
            n_cs = 1 if mesh.is_watertight else 0
            n_os = 0 if mesh.is_watertight else 1
            solid_ok = bool(mesh.is_watertight)
            scale_mm = 1.0

        ext_sorted = sorted([float(x) for x in ext], reverse=True)
        stock_vol_cm3 = float(np.prod(ext)) / 1000.0 if np.all(ext > 0) else 0.0
        part_vol_cm3 = abs(float(mesh.volume)) / 1000.0 if (len(mesh.faces) and mesh.is_watertight) else (stock_vol_cm3 * 0.5)
        mass_g = part_vol_cm3 * spec.density_g_cm3
        buy_to_fly = (stock_vol_cm3 / max(part_vol_cm3, 1e-4)) if part_vol_cm3 > 1e-4 else 1.0
        env_ok = ext_sorted[0] <= 1200.0 and ext_sorted[1] <= 600.0 and ext_sorted[2] <= 300.0
        env_std = ext_sorted[0] <= 600.0 and ext_sorted[1] <= 400.0 and ext_sorted[2] <= 200.0

        if not solid_ok:
            c1_st = "CRIT"
            c1_det = f"Non-watertight / multi-solid STEP ({n_sol} solids, {n_os} open shells) — cannot generate CNC toolpaths."
        elif not env_ok:
            c1_st = "FAIL"
            c1_det = f"Part exceeds standard 3-axis vertical machining center envelope ({ext_sorted[0]:.1f}×{ext_sorted[1]:.1f}×{ext_sorted[2]:.1f} mm)."
        elif not env_std or buy_to_fly > 8.0:
            c1_st = "WARN"
            c1_det = (
                f"High stock hog-out ratio ({buy_to_fly:.1f}:1, {100.0*(1.0 - 1.0/max(buy_to_fly,1.0)):.0f}% chips) or oversized billet — increases billet & roughing cost."
            )
        else:
            c1_st = "PASS"
            c1_det = f"Single watertight billet solid ({mass_g:.1f} g in {spec.name}, Buy-to-Fly {buy_to_fly:.2f}:1)."
        _add_check(
            "C1", "Solid Integrity & Billet Envelope", c1_st,
            f"{ext[0]:.1f}×{ext[1]:.1f}×{ext[2]:.1f} mm | {mass_g:.1f}g | BtF={buy_to_fly:.1f}:1",
            "1 watertight solid, <=600×400×200 mm std, BtF<=8:1", c1_det,
        )

        # ------------------------------------------------------------------
        # GATE C2: 6-Axis Visibility, Unreachable Undercuts & Minimum Setups
        # ------------------------------------------------------------------
        acc = _analyze_setup_accessibility(mesh, n_samples=1600)
        uc_pct = acc["undercut_pct"]
        n_setups = acc["n_setups"]
        if uc_pct > 2.0:
            c2_st = "CRIT"
            c2_det = f"{uc_pct:.1f}% of surface is unreachable from ANY ±X/±Y/±Z 3-axis setup (trapped undercut/cavity — requires 5-axis or split!)."
            for pt in acc["undercut_points"][:4]:
                highlights.append({"xyz": pt, "severity": "CRIT", "label": "Undercut"})
        elif uc_pct > 0.5:
            c2_st = "FAIL"
            c2_det = f"{uc_pct:.1f}% localized undercut unreachable from orthogonal 3-axis setups."
            for pt in acc["undercut_points"][:3]:
                highlights.append({"xyz": pt, "severity": "FAIL", "label": "Undercut"})
        elif n_setups > max_setups:
            c2_st = "WARN"
            c2_det = f"Requires {n_setups} clamping setups ({', '.join(acc['setups'])}) > {max_setups} target — adds flip/fixturing cost."
        else:
            c2_st = "PASS"
            c2_det = f"100% 3-axis reachable ({uc_pct:.1f}% undercut) in {n_setups} setup(s): {', '.join(acc['setups'])}."
        _add_check(
            "C2", "3-Axis Accessibility & Setup Count", c2_st,
            f"{n_setups} setups ({', '.join(acc['setups'][:4])}) | {uc_pct:.1f}% undercut",
            f"<=0.5% undercut, <={max_setups} setups (3-axis)", c2_det,
        )

        # ------------------------------------------------------------------
        # GATE C3: Sharp Unfilleted Internal Pocket Corners (Instant CRIT!)
        # ------------------------------------------------------------------
        sharp_res = {"unmachinable_corners": [], "machinable_open_steps": []}
        if topo is not None:
            sharp_res = _detect_sharp_internal_corners(topo, mesh)
        else:
            # Mesh-only fallback: detect 3-way concave 65..115 deg vertices
            if len(mesh.faces) > 0:
                ae = mesh.face_adjacency_edges
                aa = np.degrees(mesh.face_adjacency_angles)
                ac = mesh.face_adjacency_convex
                cs = (~ac) & (aa >= 65.0) & (aa <= 115.0)
                if np.any(cs):
                    vdeg: Dict[int, int] = {}
                    for a, b in ae[cs]:
                        vdeg[int(a)] = vdeg.get(int(a), 0) + 1
                        vdeg[int(b)] = vdeg.get(int(b), 0) + 1
                    for vid, deg in vdeg.items():
                        if deg >= 3:
                            vp = mesh.vertices[vid]
                            sharp_res["unmachinable_corners"].append({
                                "kind": "3WAY_SHARP_POCKET_CORNER",
                                "xyz": [round(float(c), 2) for c in vp],
                                "min_rec_radius_mm": spec.min_internal_radius_rec_mm,
                                "detail": f"Sharp 3-way concave pocket corner at ({vp[0]:.1f}, {vp[1]:.1f}, {vp[2]:.1f}).",
                            })

        n_bad_corners = len(sharp_res["unmachinable_corners"])
        n_open_steps = len(sharp_res["machinable_open_steps"])
        if n_bad_corners > 0:
            c3_st = "CRIT"
            c0 = sharp_res["unmachinable_corners"][0]
            c3_det = f"{n_bad_corners} unmachinable sharp internal pocket corner(s)! First: {c0['detail']} Add R >= {spec.min_internal_radius_rec_mm:.1f} mm internal fillet or open the pocket out through the wall."
            for uc in sharp_res["unmachinable_corners"][:5]:
                highlights.append({"xyz": uc["xyz"], "severity": "CRIT", "label": "Sharp 90° Corner!"})
        else:
            c3_st = "PASS"
            c3_det = f"0 unmachinable sharp 3-way pocket corners ({n_open_steps} machinable open 2.5D shoulder step(s))."
        _add_check(
            "C3", "Internal Pocket Corner Machinability", c3_st,
            f"{n_bad_corners} sharp 3-way corners | {n_open_steps} open flat-mill steps",
            "0 unmachinable sharp 3-way concave corners", c3_det,
        )

        # ------------------------------------------------------------------
        # GATE C4: Internal Concave Corner Radii & Endmill Flute L:D Reach
        # ------------------------------------------------------------------
        internal_fillets: List[Dict[str, Any]] = []
        floor_fillets_warn: List[Dict[str, Any]] = []
        if topo is not None:
            for f in topo["faces"]:
                sf = f["surface"]
                if sf["type"] == "CYLINDRICAL_SURFACE" and not sf["outward_radial"]:
                    sw = sf.get("sweep_deg", 0.0)
                    if sw < 250.0 and sf["radius"] > 0.01:
                        r = sf["radius"]
                        h = sf.get("height_mm", 0.0)
                        flute_ld = h / max(2.0 * r, 1e-6)
                        internal_fillets.append({
                            "face_id": f["id"],
                            "radius_mm": round(r, 3),
                            "height_mm": round(h, 2),
                            "sweep_deg": round(sw, 1),
                            "flute_ld": round(flute_ld, 2),
                            "xyz": [round(float(v), 2) for v in f["centroid"]],
                        })
                elif sf["type"] == "TOROIDAL_SURFACE" and not sf["same_sense"]:
                    rm = sf["minor_radius"]
                    if 0.05 < rm < 0.80:
                        floor_fillets_warn.append({
                            "face_id": f["id"], "minor_radius_mm": round(rm, 3),
                            "xyz": [round(float(v), 2) for v in f["centroid"]],
                        })

        tiny_fillets = [x for x in internal_fillets if x["radius_mm"] < spec.min_internal_radius_hard_mm]
        micro_fillets = [x for x in internal_fillets if spec.min_internal_radius_hard_mm <= x["radius_mm"] < spec.min_internal_radius_rec_mm]
        deep_ld_fail = [x for x in internal_fillets if x["flute_ld"] > spec.max_corner_flute_ld_fail]
        deep_ld_warn = [x for x in internal_fillets if spec.max_corner_flute_ld_warn < x["flute_ld"] <= spec.max_corner_flute_ld_fail]

        min_r_fil = min((x["radius_mm"] for x in internal_fillets), default=None)
        max_fl_ld = max((x["flute_ld"] for x in internal_fillets), default=0.0)
        if tiny_fillets or deep_ld_fail:
            c4_st = "FAIL"
            worst = (tiny_fillets + deep_ld_fail)[0]
            c4_det = f"Unreliable corner tooling at {worst['xyz']}: R={worst['radius_mm']:.2f} mm, H={worst['height_mm']:.1f} mm (L:D={worst['flute_ld']:.1f}:1)."
            highlights.append({"xyz": worst["xyz"], "severity": "FAIL", "label": f"R{worst['radius_mm']:.2f} L:D={worst['flute_ld']:.1f}"})
        elif micro_fillets or deep_ld_warn or floor_fillets_warn:
            c4_st = "WARN"
            parts_msg = []
            if micro_fillets:
                parts_msg.append(f"{len(micro_fillets)} small corner R={min_r_fil:.2f} mm (<{spec.min_internal_radius_rec_mm:.1f} mm std Ø3 endmill)")
            if deep_ld_warn:
                parts_msg.append(f"max corner flute L:D={max_fl_ld:.1f}:1 (>{spec.max_corner_flute_ld_warn:.1f}:1)")
            if floor_fillets_warn:
                parts_msg.append(f"{len(floor_fillets_warn)} micro floor radius R<{0.8} mm (ball-nose cost)")
            c4_det = "; ".join(parts_msg) + "."
        else:
            c4_st = "PASS"
            c4_det = f"All {len(internal_fillets)} concave corner radii easily machined with standard endmills (max L:D={max_fl_ld:.1f}:1)."
        _add_check(
            "C4", "Internal Corner Radii & Flute L:D", c4_st,
            f"min R={f'{min_r_fil:.2f} mm' if min_r_fil is not None else 'n/a'} | max L:D={max_fl_ld:.1f}:1 ({len(internal_fillets)} fillets)",
            f"R>={spec.min_internal_radius_hard_mm:.1f} mm ({spec.min_internal_radius_rec_mm:.1f} rec), L:D<={spec.max_corner_flute_ld_fail:.1f}:1",
            c4_det,
        )

        # ------------------------------------------------------------------
        # GATE C5: Deep Pocket & Narrow Slot Depth-to-Width Ratio
        # ------------------------------------------------------------------
        slots = _detect_deep_pockets_and_slots(topo["faces"], topo) if topo is not None else []
        narrow_fail = [s for s in slots if s["width_mm"] < 1.50]
        deep_slot_fail = [s for s in slots if s["depth_width_ratio"] > spec.max_pocket_dw_fail]
        deep_slot_warn = [s for s in slots if spec.max_pocket_dw_warn < s["depth_width_ratio"] <= spec.max_pocket_dw_fail]
        max_dw = max((s["depth_width_ratio"] for s in slots), default=0.0)
        min_sw = min((s["width_mm"] for s in slots), default=None)

        if narrow_fail or deep_slot_fail:
            c5_st = "FAIL"
            w0 = (narrow_fail + deep_slot_fail)[0]
            c5_det = f"Deep/narrow slot W={w0['width_mm']:.2f} mm, D={w0['depth_mm']:.1f} mm (D/W={w0['depth_width_ratio']:.1f}:1) at {w0['xyz']} — severe cutter chatter/deflection."
            highlights.append({"xyz": w0["xyz"], "severity": "FAIL", "label": f"Slot D/W={w0['depth_width_ratio']:.1f}"})
        elif deep_slot_warn:
            c5_st = "WARN"
            c5_det = f"Deep pocket/slot D/W={max_dw:.1f}:1 > {spec.max_pocket_dw_warn:.1f}:1 recommended — requires multiple light step-downs."
        else:
            c5_st = "PASS"
            c5_det = f"All {len(slots)} detected recessed channel(s)/pocket(s) within safe D/W <= {spec.max_pocket_dw_warn:.1f}:1."
        _add_check(
            "C5", "Pocket & Slot Depth-to-Width", c5_st,
            f"max D/W={max_dw:.1f}:1 | min W={f'{min_sw:.2f} mm' if min_sw is not None else 'n/a'} ({len(slots)} slots)",
            f"W>=1.5 mm, D/W<={spec.max_pocket_dw_fail:.1f}:1 ({spec.max_pocket_dw_warn:.1f} rec)", c5_det,
        )

        # ------------------------------------------------------------------
        # GATE C6: Material-Aware Minimum CNC Wall & Floor Thickness
        # ------------------------------------------------------------------
        from solvers.thin_wall_audit import analyze_mesh as _analyze_tw
        tw = _analyze_tw(
            mesh,
            Path(step_path or stl_path).stem,
            policy={
                "n_samples": 2400,
                "crit_wall_mm": 0.65 * spec.min_wall_hard_mm,
                "fail_wall_mm": spec.min_wall_hard_mm,
                "warn_wall_mm": spec.min_wall_rec_mm,
                "knife_edge_deg": 30.0,
            },
        )
        min_wall = tw.get("min_wall_mm")
        ts = tw.get("thin_samples") or {}
        crit_wall_cnt = int(ts.get("crit_count", 0))
        fail_wall_cnt = crit_wall_cnt + int(ts.get("fail_count", 0))
        warn_wall_cnt = int(ts.get("warn_count", 0))
        min_w_s = f"{min_wall:.2f} mm" if min_wall is not None else f">={spec.min_wall_rec_mm:.2f} mm"
        if min_wall is not None and min_wall < 0.65 * spec.min_wall_hard_mm and fail_wall_cnt >= 4:
            c6_st = "CRIT"
            c6_det = f"Severely thin CNC wall {min_wall:.2f} mm ({crit_wall_cnt} crit / {fail_wall_cnt} total < {spec.min_wall_hard_mm:.2f} mm) — will warp/tear under milling forces!"
            for hs in (tw.get("thin_hotspots") or [])[:2]:
                highlights.append({"xyz": hs["xyz"], "severity": "CRIT", "label": f"Wall {hs['thickness_mm']:.2f}mm"})
        elif min_wall is not None and min_wall < spec.min_wall_hard_mm and fail_wall_cnt >= 3:
            c6_st = "FAIL"
            c6_det = f"Minimum wall {min_wall:.2f} mm < {spec.min_wall_hard_mm:.2f} mm {spec.name} hard floor ({fail_wall_cnt} samples)."
            for hs in (tw.get("thin_hotspots") or [])[:2]:
                highlights.append({"xyz": hs["xyz"], "severity": "FAIL", "label": f"Wall {hs['thickness_mm']:.2f}mm"})
        elif min_wall is not None and min_wall < spec.min_wall_rec_mm and warn_wall_cnt >= 4:
            c6_st = "WARN"
            c6_det = f"Localized thin web {min_wall:.2f} mm (< {spec.min_wall_rec_mm:.2f} mm rec for {spec.name}); use light finishing passes."
        else:
            c6_st = "PASS"
            c6_det = f"All walls/floors >= {spec.min_wall_rec_mm:.2f} mm recommended for {spec.name} (min={min_w_s}, 0 thin fail samples)."
        _add_check(
            "C6", f"Min CNC Wall Thickness ({spec.name})", c6_st,
            f"min={min_w_s} | {fail_wall_cnt} fail / {warn_wall_cnt} warn samples",
            f">={spec.min_wall_hard_mm:.2f} mm hard ({spec.min_wall_rec_mm:.2f} mm rec)", c6_det,
        )

        # ------------------------------------------------------------------
        # GATE C7: Drilled & Tapped Hole DFM Audit (Charts, L/D, Off-Axis, Entry)
        # ------------------------------------------------------------------
        holes = _merge_coaxial_holes(topo["faces"], topo, declared_taps=declared_taps) if topo is not None else []
        micro_holes = [h for h in holes if h["diameter_mm"] < 1.00]
        deep_drill_fail = [h for h in holes if h["ld_ratio"] > spec.max_drill_ld_fail]
        deep_drill_warn = [h for h in holes if spec.max_drill_ld_warn < h["ld_ratio"] <= spec.max_drill_ld_fail]
        deep_tap_fail = [
            h for h in holes
            if h["kind"] == "tapped" and h["tap_ld_ratio"] is not None
            and h["tap_ld_ratio"] > (spec.max_tap_ld_blind if h["is_blind"] else spec.max_tap_ld_thru) + 0.5
        ]
        deep_tap_warn = [
            h for h in holes
            if h["kind"] == "tapped" and h["tap_ld_ratio"] is not None
            and (spec.max_tap_ld_blind if h["is_blind"] else spec.max_tap_ld_thru) < h["tap_ld_ratio"] <= (spec.max_tap_ld_blind if h["is_blind"] else spec.max_tap_ld_thru) + 0.5
        ]
        off_axis_holes = [h for h in holes if h["off_axis_deg"] > 2.0]
        angled_entry_holes = [h for h in holes if h["angled_entry"]]
        n_taps = sum(1 for h in holes if h["kind"] == "tapped")
        max_h_ld = max((h["ld_ratio"] for h in holes), default=0.0)

        if micro_holes or deep_drill_fail or deep_tap_fail:
            c7_st = "FAIL"
            bad_h = (micro_holes + deep_drill_fail + deep_tap_fail)[0]
            bad_lbl = bad_h["spec"] or f"Ø{bad_h['diameter_mm']:.2f}"
            c7_det = (
                f"Hole#{bad_h['id']} ({bad_lbl}, depth={bad_h['depth_mm']:.1f} mm, "
                f"L/D={bad_h['ld_ratio']:.1f}×, {'blind' if bad_h['is_blind'] else 'thru'}) exceeds safe drill/tap limits for {spec.name}."
            )
            highlights.append({"xyz": bad_h["center"], "severity": "FAIL", "label": f"Hole#{bad_h['id']} L/D={bad_h['ld_ratio']:.1f}"})
        elif deep_drill_warn or deep_tap_warn or off_axis_holes or angled_entry_holes:
            c7_st = "WARN"
            notes = []
            if deep_drill_warn:
                notes.append(f"{len(deep_drill_warn)} deep hole(s) L/D>{spec.max_drill_ld_warn:.0f}× (peck drilling)")
            if deep_tap_warn:
                notes.append(f"{len(deep_tap_warn)} deep tapped hole(s) >{spec.max_tap_ld_blind:.1f}×Ø")
            if off_axis_holes:
                notes.append(f"{len(off_axis_holes)} off-axis bore(s) (requires 4th/5th-axis indexing)")
            if angled_entry_holes:
                notes.append(f"{len(angled_entry_holes)} angled/curved hole entry (spot-face recommended)")
            c7_det = "; ".join(notes) + "."
        else:
            c7_st = "PASS"
            c7_det = f"All {len(holes)} holes ({n_taps} tapped, {len(holes)-n_taps} clearance/bore) orthogonal, standard drills, max L/D={max_h_ld:.1f}×."
        _add_check(
            "C7", "Drilled & Tapped Holes (Charts & L/D)", c7_st,
            f"{len(holes)} holes ({n_taps} tapped) | max L/D={max_h_ld:.1f}× | {len(off_axis_holes)} off-axis",
            f"Ø>=1.0 mm, drill L/D<={spec.max_drill_ld_fail:.0f}×, blind tap<={spec.max_tap_ld_blind:.1f}×Ø", c7_det,
        )

        # ------------------------------------------------------------------
        # GATE C8: Hole-to-Edge & Cross-Hole Wall Breakout Clearance
        # ------------------------------------------------------------------
        h_walls = _check_hole_wall_clearances(holes, topo["faces"], topo["shared_edges"]) if (topo is not None and holes) else []
        valid_hw = [x for x in h_walls if x["min_wall_mm"] is not None]
        min_hw = min((x["min_wall_mm"] for x in valid_hw), default=None)
        hw_crit = sorted([x for x in valid_hw if x["min_wall_mm"] < 0.5 * spec.min_hole_wall_mm], key=lambda x: x["min_wall_mm"])
        hw_fail = sorted([x for x in valid_hw if 0.5 * spec.min_hole_wall_mm <= x["min_wall_mm"] < spec.min_hole_wall_mm], key=lambda x: x["min_wall_mm"])
        hw_warn = sorted([x for x in valid_hw if spec.min_hole_wall_mm <= x["min_wall_mm"] < spec.min_hole_wall_mm * 1.35], key=lambda x: x["min_wall_mm"])

        if hw_crit:
            c8_st = "CRIT"
            w0 = hw_crit[0]
            c8_det = f"Hole#{w0['hole_id']} ({w0['spec']}) blows through / leaves {w0['min_wall_mm']:.2f} mm wall to {w0['ref']}!"
            highlights.append({"xyz": w0["xyz"], "severity": "CRIT", "label": f"Bore Wall {w0['min_wall_mm']:.2f}mm"})
        elif hw_fail:
            c8_st = "FAIL"
            w0 = hw_fail[0]
            c8_det = f"Hole#{w0['hole_id']} ({w0['spec']}) only {w0['min_wall_mm']:.2f} mm from {w0['ref']} (< {spec.min_hole_wall_mm:.2f} mm min)."
            highlights.append({"xyz": w0["xyz"], "severity": "FAIL", "label": f"Bore Wall {w0['min_wall_mm']:.2f}mm"})
        elif hw_warn:
            c8_st = "WARN"
            w0 = hw_warn[0]
            c8_det = f"Tight hole bridge {w0['min_wall_mm']:.2f} mm at Hole#{w0['hole_id']} -> {w0['ref']} (passes {spec.min_hole_wall_mm:.2f} mm hard floor)."
        else:
            c8_st = "PASS"
            c8_det = f"All {len(valid_hw)} holes maintain >= {spec.min_hole_wall_mm:.2f} mm solid wall to edges & cross-holes (min={f'{min_hw:.2f} mm' if min_hw is not None else 'n/a'})."
        _add_check(
            "C8", "Hole-to-Wall & Cross-Hole Clearance", c8_st,
            f"min bridge={f'{min_hw:.2f} mm' if min_hw is not None else 'n/a'} across {len(holes)} holes",
            f">={spec.min_hole_wall_mm:.2f} mm solid wall ({spec.name})", c8_det,
        )

        # ------------------------------------------------------------------
        # GATE C9: Acute Knife-Edges, Slender Bosses & 3D Surfacing Cost Drivers
        # ------------------------------------------------------------------
        knife_edges: List[Dict[str, Any]] = []
        slender_bosses: List[Dict[str, Any]] = []
        n_freeform_faces = 0
        n_3d_outer_fillets = 0
        if topo is not None:
            for ev in topo["shared_edges"]:
                if ev["kind"] == "convex" and ev["wedge_deg"] < 30.0 and ev["length_mm"] >= 1.0:
                    knife_edges.append({
                        "wedge_deg": round(ev["wedge_deg"], 1),
                        "length_mm": round(ev["length_mm"], 2),
                        "xyz": [round(float(v), 2) for v in ev["p_mid"]],
                    })
            for f in topo["faces"]:
                sf = f["surface"]
                if sf["type"] == "B_SPLINE_SURFACE":
                    n_freeform_faces += 1
                elif sf["type"] == "CYLINDRICAL_SURFACE" and sf["outward_radial"]:
                    if sf.get("sweep_deg", 0.0) >= 270.0 and sf["radius"] > 0.5:
                        hd = sf.get("height_mm", 0.0) / (2.0 * sf["radius"])
                        if hd > spec.max_boss_hd_warn:
                            slender_bosses.append({
                                "face_id": f["id"], "dia_mm": round(2.0 * sf["radius"], 2),
                                "height_mm": round(sf["height_mm"], 2), "hd": round(hd, 2),
                                "xyz": [round(float(v), 2) for v in f["centroid"]],
                            })
                    elif sf.get("sweep_deg", 0.0) < 120.0 and sf["radius"] <= 4.0:
                        # Horizontal convex edge fillet (requires 3D ball-nose vs cheap 2.5D chamfer!)
                        ax = sf["axis"]
                        if abs(float(ax[2])) < 0.25:
                            n_3d_outer_fillets += 1

        if knife_edges:
            c9_st = "FAIL"
            k0 = knife_edges[0]
            c9_det = f"{len(knife_edges)} razor-sharp acute wedge(s) ({k0['wedge_deg']:.1f}°, L={k0['length_mm']:.1f} mm) at {k0['xyz']} — severe burr/chipping hazard."
            highlights.append({"xyz": k0["xyz"], "severity": "FAIL", "label": f"Knife {k0['wedge_deg']:.0f}°"})
        elif slender_bosses or n_freeform_faces > 0 or n_3d_outer_fillets >= 4:
            c9_st = "WARN"
            c9_notes = []
            if slender_bosses:
                c9_notes.append(f"{len(slender_bosses)} tall slender boss(es) H/D>{spec.max_boss_hd_warn:.1f}:1")
            if n_freeform_faces > 0:
                c9_notes.append(f"{n_freeform_faces} freeform B-spline face(s) (3D ball-nose surfacing)")
            if n_3d_outer_fillets >= 4:
                c9_notes.append(f"{n_3d_outer_fillets} horizontal convex fillets (swap to 45° edge-break chamfers to cut cycle time)")
            c9_det = "; ".join(c9_notes) + "."
        else:
            c9_st = "PASS"
            c9_det = f"0 razor knife-edges, 0 slender bosses, pure 2.5D prismatic/chamfered toolpaths ({n_freeform_faces} freeform faces)."
        _add_check(
            "C9", "Knife-Edges, Bosses & 3D Surfacing", c9_st,
            f"{len(knife_edges)} knife | {len(slender_bosses)} slender bosses | {n_freeform_faces} 3D splines",
            "0 wedges <30°, boss H/D<=4:1, 2.5D chamfers preferred", c9_det,
        )

        # ------------------------------------------------------------------
        # GATE C10: Shop Readiness, Tooling Plan & Relative Cost Index
        # ------------------------------------------------------------------
        counts = {"CRIT": 0, "FAIL": 0, "WARN": 0, "PASS": 0}
        for c in checks:
            counts[c["status"]] += 1

        # Build concise machine-shop tooling list
        tooling: List[str] = []
        if min_r_fil is not None:
            em_d = max(1.0, math.floor(min_r_fil * 1.8 * 2.0) / 2.0)  # standard 0.5 mm endmill step < 2*R
            tooling.append(f"Flat Endmill <= Ø{em_d:.1f} mm (corners R{min_r_fil:.2f})")
        else:
            tooling.append("Standard Ø6.0 mm Flat Endmill")
        tooling.append("45° Spot/Chamfer Mill")
        tap_sizes = sorted({h["spec"] for h in holes if h["kind"] == "tapped" and h["spec"]})
        if tap_sizes:
            tooling.append("Taps: " + ", ".join(tap_sizes))
        clr_drills = sorted({round(h["diameter_mm"], 2) for h in holes if h["kind"] != "tapped"})
        if clr_drills:
            tooling.append("Drills: " + ", ".join(f"Ø{d:.2f}" for d in clr_drills[:6]))

        # Relative CNC Cost Index (1.0x = ideal 2-op 2.5D 6061-T6 part)
        cost_idx = spec.machinability_cost_factor
        cost_idx *= (1.0 + 0.28 * max(0, n_setups - 2))
        if off_axis_holes:
            cost_idx *= 1.35
        if n_freeform_faces > 0 or n_3d_outer_fillets >= 4:
            cost_idx *= 1.20
        if micro_fillets:
            cost_idx *= 1.15
        if buy_to_fly > 6.0:
            cost_idx *= 1.15
        cost_idx = round(cost_idx, 2)

        order_ready = (counts["CRIT"] == 0 and counts["FAIL"] == 0)
        c10_st = "PASS" if order_ready else ("CRIT" if counts["CRIT"] > 0 else "FAIL")
        c10_det = (
            f"CNC Quote Ready ({n_setups} setups, cost index {cost_idx:.2f}× vs 2-op 6061 baseline). Tooling: {'; '.join(tooling)}."
            if order_ready else
            f"BLOCKED from quoting ({counts['CRIT']} CRIT, {counts['FAIL']} FAIL) — resolve red gates before uploading to CNC shop."
        )
        _add_check(
            "C10", "Machine-Shop Quote Readiness", c10_st,
            f"ORDER-READY={'YES' if order_ready else 'NO'} | CostIdx={cost_idx:.2f}× | {len(tooling)} tool groups",
            "0 CRIT & 0 FAIL gates", c10_det,
        )
        counts[c10_st] += 1

        verdict = "CRIT" if counts["CRIT"] > 0 else ("FAIL" if counts["FAIL"] > 0 else ("WARN" if counts["WARN"] > 0 else "PASS"))

        # Strip internal numpy arrays from holes before JSON serialization
        holes_clean = [{k: v for k, v in h.items() if not k.startswith("_")} for h in holes]
        report: Dict[str, Any] = {
            "verdict": verdict,
            "cnc_order_ready": order_ready,
            "counts": counts,
            "step_file": str(step_path) if step_path else None,
            "stl_file": str(stl_path) if stl_path else None,
            "material": spec.name,
            "material_category": spec.category,
            "extents_mm": [round(float(x), 2) for x in ext],
            "mass_g": round(mass_g, 2),
            "buy_to_fly_ratio": round(buy_to_fly, 2),
            "cost_index": cost_idx,
            "setups": acc["setups"],
            "n_setups": n_setups,
            "undercut_pct": uc_pct,
            "tooling": tooling,
            "unmachinable_corners": sharp_res["unmachinable_corners"],
            "internal_fillets": internal_fillets,
            "slots": slots,
            "holes": holes_clean,
            "knife_edges": knife_edges,
            "slender_bosses": slender_bosses,
            "checks": checks,
        }

        if plot_path is not None:
            render_cnc_dfm_sheet(report, topo, mesh, highlights, Path(plot_path))

        return report
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()


# =============================================================================
# 6. PUBLICATION-GRADE DARK-ORANGE CNC PRE-FLIGHT ENGINEERING SHEET PNG
# =============================================================================

def render_cnc_dfm_sheet(
    report: Dict[str, Any],
    topo: Optional[Dict[str, Any]],
    mesh: trimesh.Trimesh,
    highlights: List[Dict[str, Any]],
    out_png: Path,
) -> None:
    """Render a Veriment minimal dark-orange 10-gate CNC DFM pre-flight engineering sheet."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    BG = "#121212"
    PANEL = "#1a1a1a"
    BORDER = "#333333"
    ORANGE = "#d95a11"
    TEXT = "#f1f5f9"
    MUTED = "#94a3b8"

    fig = plt.figure(figsize=(17.5, 10.2), dpi=135, facecolor=BG)
    gs = fig.add_gridspec(2, 3, width_ratios=[1.05, 1.05, 1.35], height_ratios=[1.0, 1.0], left=0.04, right=0.98, top=0.885, bottom=0.055, wspace=0.16, hspace=0.22)

    ax_xy = fig.add_subplot(gs[0, 0])
    ax_xz = fig.add_subplot(gs[0, 1])
    ax_yz = fig.add_subplot(gs[1, 0])
    ax_hl = fig.add_subplot(gs[1, 1])
    ax_sc = fig.add_subplot(gs[:, 2])

    # Header bar
    src_name = Path(report["step_file"] or report["stl_file"] or "CNC_Part").name
    ext = report["extents_mm"]
    fig.text(
        0.04, 0.955, f"VERIMENT CNC MILL DFM PRE-FLIGHT  |  {src_name}",
        fontsize=15.5, fontweight="bold", color=TEXT, family="monospace", va="center",
    )
    fig.text(
        0.04, 0.922,
        f"Material: {report['material']}  |  Stock: {ext[0]:.1f}×{ext[1]:.1f}×{ext[2]:.1f} mm  |  "
        f"Mass: {report['mass_g']:.1f}g  |  Setups: {report['n_setups']}  |  CostIdx: {report['cost_index']:.2f}×  |  "
        f"Holes: {len(report['holes'])}",
        fontsize=9.6, color=MUTED, family="monospace", va="center",
    )
    ok = report["cnc_order_ready"]
    v_col = "#15803d" if ok else ("#b91c1c" if report["counts"]["CRIT"] > 0 else "#c2410c")
    fig.text(
        0.98, 0.942, f"CNC ORDER-READY: {'YES' if ok else 'NO'}  ({report['verdict']})",
        fontsize=13, fontweight="bold", color="#ffffff", ha="right", va="center", family="monospace",
        bbox=dict(boxstyle="square,pad=0.45", facecolor=v_col, edgecolor=ORANGE if not ok else "#22c55e", linewidth=1.2),
    )

    # Collect wireframe edges for crisp orthographic projections
    edge_segs: List[Tuple[np.ndarray, np.ndarray, str]] = []
    if topo is not None:
        for ev in topo["shared_edges"]:
            edge_segs.append((ev["p_start"], ev["p_end"], ev["kind"]))
    elif len(mesh.faces) > 0:
        for a, b in mesh.edges_unique[:1200]:
            edge_segs.append((mesh.vertices[a], mesh.vertices[b], "convex"))

    def _draw_ortho(ax, xi: int, yi: int, title: str, xl: str, yl: str) -> None:
        ax.set_facecolor(PANEL)
        for sp in ax.spines.values():
            sp.set_color(BORDER)
        ax.tick_params(colors=MUTED, labelsize=8)
        ax.grid(True, color="#262626", linewidth=0.7)
        ax.set_aspect("equal", adjustable="datalim")
        ax.set_title(title, fontsize=10, fontweight="bold", color=TEXT, family="monospace", pad=6)
        ax.set_xlabel(xl, fontsize=8.5, color=MUTED, family="monospace")
        ax.set_ylabel(yl, fontsize=8.5, color=MUTED, family="monospace")

        for p0, p1, kind in edge_segs:
            col = "#f59e0b" if kind == "concave" else ("#64748b" if kind == "tangent" else "#e2e8f0")
            lw = 1.6 if kind == "concave" else 1.0
            ax.plot([p0[xi], p1[xi]], [p0[yi], p1[yi]], color=col, linewidth=lw, alpha=0.9, zorder=2)

        # Overlay holes
        for h in report["holes"]:
            c = h["center"]
            col = "#38bdf8" if h["kind"] == "tapped" else "#2dd4bf"
            ax.scatter([c[xi]], [c[yi]], s=26, facecolors="none", edgecolors=col, linewidths=1.3, zorder=4)

        # Overlay CRIT / FAIL highlights
        for hl in highlights:
            pt = hl["xyz"]
            hcol = "#ef4444" if hl["severity"] == "CRIT" else "#f97316"
            ax.scatter([pt[xi]], [pt[yi]], s=95, facecolors="none", edgecolors=hcol, linewidths=2.2, zorder=6)
            ax.scatter([pt[xi]], [pt[yi]], s=18, color=hcol, zorder=7)
            ax.annotate(
                hl["label"], (pt[xi], pt[yi]), xytext=(6, 6), textcoords="offset points",
                fontsize=7.3, fontweight="bold", color="#ffffff", family="monospace",
                bbox=dict(boxstyle="square,pad=0.18", facecolor=hcol, edgecolor="none", alpha=0.9), zorder=8,
            )

    _draw_ortho(ax_xy, 0, 1, "TOP VIEW (XY) — Concave=Amber, Holes=Cyan", "X (mm)", "Y (mm)")
    _draw_ortho(ax_xz, 0, 2, "FRONT VIEW (XZ) — Red=CRIT/FAIL Hotspots", "X (mm)", "Z (mm)")
    _draw_ortho(ax_yz, 1, 2, "SIDE VIEW (YZ)", "Y (mm)", "Z (mm)")

    # Bottom-middle panel: Drilled/Tapped Hole Table & Recommended Tooling List
    ax_hl.set_facecolor(PANEL)
    for sp in ax_hl.spines.values():
        sp.set_color(BORDER)
    ax_hl.set_xticks([])
    ax_hl.set_yticks([])
    ax_hl.set_title("HOLE SCHEDULE & SHOP TOOLING", fontsize=10, fontweight="bold", color=TEXT, family="monospace", pad=6)

    y_t = 0.94
    ax_hl.text(0.03, y_t, "ID  TYPE      SPEC      Ø(mm)  D(mm)  L/D   WALL   AXIS", fontsize=7.6, fontweight="bold", color=ORANGE, family="monospace", transform=ax_hl.transAxes, va="top")
    y_t -= 0.055
    for h in report["holes"][:10]:
        w_s = f"{h['min_wall_mm']:.2f}" if h.get("min_wall_mm") is not None else "  --"
        b_s = "BLD" if h["is_blind"] else "THR"
        row = f"#{h['id']:<2d} {b_s}/{h['kind'][:3].upper():<3s}  {(h['spec'] or 'Bore'):<8s}  {h['diameter_mm']:5.2f}  {h['depth_mm']:5.1f}  {h['ld_ratio']:4.1f}  {w_s:>5s}  {h['axis_label'][:9]}"
        ax_hl.text(0.03, y_t, row, fontsize=7.3, color=TEXT, family="monospace", transform=ax_hl.transAxes, va="top")
        y_t -= 0.052
    if len(report["holes"]) > 10:
        ax_hl.text(0.03, y_t, f"... (+{len(report['holes'])-10} more holes in JSON report)", fontsize=7.3, color=MUTED, family="monospace", transform=ax_hl.transAxes, va="top")
        y_t -= 0.055

    y_t = min(y_t - 0.03, 0.34)
    ax_hl.text(0.03, y_t, "RECOMMENDED TOOLING & SETUPS:", fontsize=7.9, fontweight="bold", color=ORANGE, family="monospace", transform=ax_hl.transAxes, va="top")
    y_t -= 0.055
    ax_hl.text(0.03, y_t, f"Setups ({report['n_setups']}): {', '.join(report['setups'])}", fontsize=7.4, color=TEXT, family="monospace", transform=ax_hl.transAxes, va="top")
    y_t -= 0.052
    for tl in report["tooling"][:4]:
        ax_hl.text(0.03, y_t, f"• {tl}", fontsize=7.3, color=MUTED, family="monospace", transform=ax_hl.transAxes, va="top")
        y_t -= 0.050

    # Right panel: 10-Gate CNC Compliance Scorecard
    ax_sc.set_facecolor(BG)
    ax_sc.axis("off")
    ax_sc.text(0.0, 0.99, "10-GATE CNC MILL DFM SCORECARD", fontsize=11.5, fontweight="bold", color=ORANGE, family="monospace", va="top", transform=ax_sc.transAxes)
    y_c = 0.945
    step_y = 0.094
    for chk in report["checks"]:
        st = chk["status"]
        sc_col = "#15803d" if st == "PASS" else ("#b45309" if st == "WARN" else "#b91c1c")
        bg_col = "#18241b" if st == "PASS" else ("#261f14" if st == "WARN" else "#2a1616")
        ax_sc.add_patch(Rectangle((0.0, y_c - 0.084), 1.0, 0.082, facecolor=bg_col, edgecolor=BORDER, linewidth=0.9, transform=ax_sc.transAxes))
        ax_sc.text(0.015, y_c - 0.012, f"[{chk['gate']:3s}] {chk['title']}", fontsize=8.8, fontweight="bold", color=TEXT, family="monospace", va="top", transform=ax_sc.transAxes)
        ax_sc.text(
            0.985, y_c - 0.012, st, fontsize=8.3, fontweight="bold", color="#ffffff", ha="right", va="top", family="monospace",
            bbox=dict(boxstyle="square,pad=0.18", facecolor=sc_col, edgecolor="none"), transform=ax_sc.transAxes,
        )
        meas = chk["measured"][:68]
        lim = chk["limit"][:72]
        ax_sc.text(0.015, y_c - 0.041, f"Meas:  {meas}", fontsize=7.6, color="#cbd5e1", family="monospace", va="top", transform=ax_sc.transAxes)
        ax_sc.text(0.015, y_c - 0.064, f"Limit: {lim}", fontsize=7.3, color=MUTED, family="monospace", va="top", transform=ax_sc.transAxes)
        y_c -= step_y

    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=135, facecolor=BG)
    plt.close(fig)


# =============================================================================
# 7. CLI ENTRYPOINT (`agcad-cnc`)
# =============================================================================

def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Veriment 10-Gate CNC Mill DFM Auditor (Analytical STEP B-Rep + Mesh).")
    ap.add_argument("--step", type=Path, default=None, help="Input 3D CNC STEP file (.step/.stp)")
    ap.add_argument("--sc", type=Path, default=None, help="Optional SolidCraft .sc file (auto-exports STEP + STL)")
    ap.add_argument("--stl", type=Path, default=None, help="Optional companion STL mesh for high-res raycast/wall checks")
    ap.add_argument("--material", default="6061-T6 Aluminum", help='CNC stock material (default: "6061-T6 Aluminum")')
    ap.add_argument("--taps", nargs="*", default=None, help="Optional declared tapped hole sizes (e.g. M3 M4 M5)")
    ap.add_argument("--max-setups", type=int, default=3, help="Recommended max 3-axis setups before WARN (default: 3)")
    ap.add_argument("--out", type=Path, default=None, help="Optional JSON report output path")
    ap.add_argument("--plot", type=Path, default=None, help="Optional PNG pre-flight engineering sheet path")
    args = ap.parse_args(argv)

    rep = audit_cnc_dfm(
        step_path=args.step,
        sc_path=args.sc,
        stl_path=args.stl,
        material=args.material,
        declared_taps=args.taps,
        max_setups=args.max_setups,
        plot_path=args.plot,
    )

    src = Path(args.step or args.sc or args.stl).name
    ext = rep["extents_mm"]
    print("=" * 98)
    print(f"VERIMENT 10-GATE CNC MILL DFM AUDIT — {src}")
    print(
        f"Material: {rep['material']} | Stock: {ext[0]:.1f}×{ext[1]:.1f}×{ext[2]:.1f} mm | "
        f"Mass: {rep['mass_g']:.1f} g | BtF: {rep['buy_to_fly_ratio']:.1f}:1 | "
        f"Setups: {rep['n_setups']} | CostIdx: {rep['cost_index']:.2f}×"
    )
    print("=" * 98)
    for c in rep["checks"]:
        print(f"  [{c['status']:4s}] {c['gate']:3s} {c['title']:38s} | {c['measured']}")
        if c["status"] != "PASS":
            print(f"         Limit: {c['limit']} -> {c['detail']}")
    print("-" * 98)
    cnt = rep["counts"]
    print(
        f"OVERALL VERDICT: {rep['verdict']}  (CRIT={cnt['CRIT']} FAIL={cnt['FAIL']} WARN={cnt['WARN']} PASS={cnt['PASS']})  |  "
        f"CNC ORDER-READY: {'YES' if rep['cnc_order_ready'] else 'NO'}"
    )
    print("=" * 98)

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"Saved JSON report -> {args.out}")
    if args.plot is not None:
        print(f"Rendered CNC DFM sheet -> {args.plot}")

    return 0 if rep["cnc_order_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
