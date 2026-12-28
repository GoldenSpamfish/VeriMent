"""Fastener Mate Continuity & Actuator Orientation Checker for SolidCraft (.sc) assemblies.

Detects two classes of assembly defects that B-rep interference checks and per-part
DFM checks cannot catch:

  1. FLOATING_FASTENER_GAP:
     A bolted mounting face (with M2-M6 fastener holes) faces an opposing planar face
     on a mating body across an unintended air gap (> max_gap, default 0.25 mm).
     Example: a servo pinion sitting 1.6-2.0 mm above a servo horn instead of seating
     flush against it.

  2. BLIND_MATING_FACE_NO_HOLES:
     A bolted mounting face mates against a solid/blind face on the adjacent body that
     has NO coaxial (or matching bolt-circle) tapped/clearance holes behind it.
     Example: an imported servo (e.g. Dynamixel XL430) mounted 180 degrees backwards
     so the pinion bolts point at the smooth rear passive idler instead of the powered
     output horn.

Pure Python stdlib + `antigravity_cad.sc_client` (zero numpy/matplotlib/trimesh deps).

Usage:
    python -m antigravity_cad.mate_check path/to/design.sc
    python -m antigravity_cad.mate_check path/to/design.sc --bodies P2_XY_PinionX P2_XY_PinionY
    python -m antigravity_cad.mate_check path/to/design.sc --max-gap 0.25 --json-out report.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .sc_client import cmd, eval_design, run_script

Vec3 = Tuple[float, float, float]


# ---------------------------------------------------------------------------
# Pure-Python 3D vector math
# ---------------------------------------------------------------------------

def _vsub(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vadd(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _vmul(a: Sequence[float], s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _vdot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vcross(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vlen(a: Sequence[float]) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def _vdist(a: Sequence[float], b: Sequence[float]) -> float:
    return _vlen(_vsub(a, b))


def _vnorm(a: Sequence[float]) -> Vec3:
    l = _vlen(a)
    if l < 1e-12:
        return (0.0, 0.0, 0.0)
    return (a[0] / l, a[1] / l, a[2] / l)


def _plane_basis(n: Vec3) -> Tuple[Vec3, Vec3]:
    """Return two orthonormal basis vectors (u, v) perpendicular to unit normal n."""
    ref = (1.0, 0.0, 0.0) if abs(n[0]) < 0.8 else (0.0, 1.0, 0.0)
    u = _vnorm(_vcross(n, ref))
    v = _vnorm(_vcross(n, u))
    return u, v


def _bbox_expand(bb: Dict[str, Any], pad: float) -> Tuple[Vec3, Vec3]:
    mn = bb["min"]
    mx = bb["max"]
    return (
        (mn[0] - pad, mn[1] - pad, mn[2] - pad),
        (mx[0] + pad, mx[1] + pad, mx[2] + pad),
    )


def _bboxes_overlap(a_min: Vec3, a_max: Vec3, b_min: Vec3, b_max: Vec3) -> bool:
    return (
        a_min[0] <= b_max[0] and a_max[0] >= b_min[0]
        and a_min[1] <= b_max[1] and a_max[1] >= b_min[1]
        and a_min[2] <= b_max[2] and a_max[2] >= b_min[2]
    )


def _point_in_bbox(pt: Vec3, b_min: Vec3, b_max: Vec3) -> bool:
    return (
        b_min[0] <= pt[0] <= b_max[0]
        and b_min[1] <= pt[1] <= b_max[1]
        and b_min[2] <= pt[2] <= b_max[2]
    )


# ---------------------------------------------------------------------------
# B-rep Fastener Hole & Mating Face Extraction
# ---------------------------------------------------------------------------

def _index_body_geometry(
    faces: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build fast lookup tables for a single body's faces, planar face UV bounds, and hole features."""
    face_by_name: Dict[str, Dict[str, Any]] = {}
    planar_faces: List[Dict[str, Any]] = []
    edges_by_face: Dict[str, List[Dict[str, Any]]] = {}

    for f in faces:
        fname = f["name"]
        face_by_name[fname] = f
        if f.get("plane_normal") is not None:
            planar_faces.append(f)

    for e in edges:
        parts = e["name"].split("|")
        for p in parts:
            edges_by_face.setdefault(p, []).append(e)

    # Compute 2D UV bounding box + interior circular cutouts for every planar face
    planar_bounds: Dict[str, Tuple[Vec3, Vec3, Vec3, float, float, float, float]] = {}
    planar_cutouts: Dict[str, List[Tuple[float, float, float]]] = {}
    for f in planar_faces:
        fname = f["name"]
        n = _vnorm(f["plane_normal"])
        origin = tuple(f["point"])
        u, v = _plane_basis(n)
        f_edges = edges_by_face.get(fname, [])
        us: List[float] = []
        vs: List[float] = []
        for e in f_edges:
            for key in ("start", "mid", "end"):
                pt = e.get(key)
                if pt is not None:
                    d = _vsub(pt, origin)
                    us.append(_vdot(d, u))
                    vs.append(_vdot(d, v))
        if us and vs:
            umin, umax, vmin, vmax = min(us), max(us), min(vs), max(vs)
            planar_bounds[fname] = (origin, u, v, umin, umax, vmin, vmax)
        else:
            r = math.sqrt(max(f.get("area", 1.0), 1.0) / math.pi)
            c = _vsub(f["centroid"], origin)
            cu, cv = _vdot(c, u), _vdot(c, v)
            umin, umax, vmin, vmax = cu - r, cu + r, cv - r, cv + r
            planar_bounds[fname] = (origin, u, v, umin, umax, vmin, vmax)

        # Detect LARGE interior circular cutouts (diam > 8.0 mm, e.g. servo-horn / shaft
        # clearance bores) so rays passing through them do not falsely hit the surrounding
        # plate — while M2-M6 fastener holes on a flush mating face remain solid hits!
        span = max(umax - umin, vmax - vmin)
        cutouts: List[Tuple[float, float, float]] = []
        for e in f_edges:
            s, m, en = e["start"], e["mid"], e["end"]
            length = float(e.get("length", 0.0))
            if _vdist(s, en) < 0.02 and length > 1.0:
                diam = _vdist(s, m)
                expected = math.pi * diam
                if diam > 8.0 and abs(length - expected) / max(expected, 1e-6) < 0.12:
                    # Interior hole if the face's outer span is strictly larger than this circle
                    if span > diam + 0.8:
                        center = ((s[0] + m[0]) * 0.5, (s[1] + m[1]) * 0.5, (s[2] + m[2]) * 0.5)
                        d = _vsub(center, origin)
                        cutouts.append((_vdot(d, u), _vdot(d, v), diam * 0.5))
        planar_cutouts[fname] = cutouts

    # Extract ALL circular features (both closed circles and 2-arc split circles)
    # Used for detecting mating holes on target/neighbor bodies (including STEP imports)
    all_hole_features: List[Dict[str, Any]] = []
    seen_centers: List[Tuple[Vec3, float]] = []

    def _add_feature(center: Vec3, diam: float, kind: str) -> None:
        for sc, sd in seen_centers:
            if _vdist(center, sc) < 0.35 and abs(diam - sd) < 0.6:
                return
        seen_centers.append((center, diam))
        all_hole_features.append({"center": center, "diameter": diam, "kind": kind})

    # 1. Closed circular edges (M1.6 - M6.5: diameter 1.4 .. 7.0 mm)
    half_arcs: List[Dict[str, Any]] = []
    for e in edges:
        s = e["start"]
        m = e["mid"]
        en = e["end"]
        length = float(e.get("length", 0.0))
        d_se = _vdist(s, en)
        if d_se < 0.02 and length > 0.5:
            diam = _vdist(s, m)
            if 1.4 <= diam <= 7.2:
                expected = math.pi * diam
                if abs(length - expected) / max(expected, 1e-6) < 0.12:
                    center = ((s[0] + m[0]) * 0.5, (s[1] + m[1]) * 0.5, (s[2] + m[2]) * 0.5)
                    _add_feature(center, diam, "closed_circle_edge")
        elif 1.4 <= d_se <= 7.2 and length > 1.0:
            # Candidate semicircular arc (common in STEP/Parasolid/OCCT imports)
            expected_half = 0.5 * math.pi * d_se
            if abs(length - expected_half) / max(expected_half, 1e-6) < 0.15:
                half_arcs.append(e)

    # Pair semicircular arcs sharing endpoints (split-circle holes) OR opposing arcs on
    # the same planar face (obround adjustment slots)
    slot_segments: List[Tuple[Vec3, Vec3, float]] = []
    used_arcs: Set[int] = set()
    for i, ea in enumerate(half_arcs):
        if i in used_arcs:
            continue
        sa, ena = ea["start"], ea["end"]
        for j in range(i + 1, len(half_arcs)):
            if j in used_arcs:
                continue
            eb = half_arcs[j]
            sb, enb = eb["start"], eb["end"]
            same_pair = (
                (_vdist(sa, sb) < 0.05 and _vdist(ena, enb) < 0.05)
                or (_vdist(sa, enb) < 0.05 and _vdist(ena, sb) < 0.05)
            )
            if same_pair:
                used_arcs.add(i)
                used_arcs.add(j)
                diam = _vdist(sa, ena)
                center = ((sa[0] + ena[0]) * 0.5, (sa[1] + ena[1]) * 0.5, (sa[2] + ena[2]) * 0.5)
                _add_feature(center, diam, "split_circle_edge")
                break

    # Remaining unpaired semicircular arcs: pair arcs of matching diameter on the same
    # planar face (within 0.5..16 mm) as obround adjustment slots
    rem_arcs = [half_arcs[i] for i in range(len(half_arcs)) if i not in used_arcs]
    used_slot_arcs: Set[int] = set()
    for i, ea in enumerate(rem_arcs):
        if i in used_slot_arcs:
            continue
        da = _vdist(ea["start"], ea["end"])
        ca = ((ea["start"][0] + ea["end"][0]) * 0.5, (ea["start"][1] + ea["end"][1]) * 0.5, (ea["start"][2] + ea["end"][2]) * 0.5)
        faces_a = set(ea["name"].split("|"))
        best_j = None
        best_dist = 1e9
        for j in range(i + 1, len(rem_arcs)):
            if j in used_slot_arcs:
                continue
            eb = rem_arcs[j]
            if not (faces_a & set(eb["name"].split("|"))):
                continue
            db = _vdist(eb["start"], eb["end"])
            if abs(da - db) > 0.3:
                continue
            cb = ((eb["start"][0] + eb["end"][0]) * 0.5, (eb["start"][1] + eb["end"][1]) * 0.5, (eb["start"][2] + eb["end"][2]) * 0.5)
            dist_c = _vdist(ca, cb)
            if 0.4 <= dist_c <= 16.0 and dist_c < best_dist:
                best_dist = dist_c
                best_j = j
        if best_j is not None:
            used_slot_arcs.add(i)
            used_slot_arcs.add(best_j)
            eb = rem_arcs[best_j]
            cb = ((eb["start"][0] + eb["end"][0]) * 0.5, (eb["start"][1] + eb["end"][1]) * 0.5, (eb["start"][2] + eb["end"][2]) * 0.5)
            slot_segments.append((ca, cb, da))

    # Small curved cylindrical bore walls (e.g. C-shaped / 270-deg open-sided mounting
    # holes on imported STEP actuators like Dynamixel XL430 corner flanges). Tagged as
    # `curved_bore_face` so we only match them very close to the mating plane (<= 2.5 mm).
    for f in faces:
        if f.get("plane_normal") is None:
            area = float(f.get("area", 0.0))
            if 5.0 <= area <= 45.0:
                _add_feature(tuple(f["centroid"]), 2.5, "curved_bore_face")

    return {
        "faces": faces,
        "edges": edges,
        "face_by_name": face_by_name,
        "planar_faces": planar_faces,
        "edges_by_face": edges_by_face,
        "planar_bounds": planar_bounds,
        "planar_cutouts": planar_cutouts,
        "hole_features": all_hole_features,
        "slot_segments": slot_segments,
    }


def _extract_mounting_holes(
    body_name: str,
    geom: Dict[str, Any],
    min_diam: float = 1.8,
    max_diam: float = 6.8,
) -> List[Dict[str, Any]]:
    """Extract fastener holes (M2-M6) punched into planar faces of `body_name`."""
    face_by_name = geom["face_by_name"]
    holes: List[Dict[str, Any]] = []
    seen: List[Tuple[str, Vec3]] = []

    for e in geom["edges"]:
        s = e["start"]
        m = e["mid"]
        en = e["end"]
        length = float(e.get("length", 0.0))
        if _vdist(s, en) > 0.02 or length < 1.0:
            continue
        diam = _vdist(s, m)
        if not (min_diam <= diam <= max_diam):
            continue
        expected = math.pi * diam
        if abs(length - expected) / max(expected, 1e-6) > 0.12:
            continue

        parts = e["name"].split("|")
        if len(parts) != 2:
            continue
        fa = face_by_name.get(parts[0])
        fb = face_by_name.get(parts[1])
        if fa is None or fb is None:
            continue

        # Identify which face is planar (mounting face) and which is the bore wall
        if fa.get("plane_normal") is not None and fb.get("plane_normal") is None:
            pface, cface = fa, fb
        elif fb.get("plane_normal") is not None and fa.get("plane_normal") is None:
            pface, cface = fb, fa
        else:
            continue

        # Exclude outer boundaries of small circular pins/caps
        circle_area = math.pi * (diam * 0.5) ** 2
        if float(pface.get("area", 0.0)) <= 1.25 * circle_area:
            continue

        center: Vec3 = ((s[0] + m[0]) * 0.5, (s[1] + m[1]) * 0.5, (s[2] + m[2]) * 0.5)
        normal = _vnorm(pface["plane_normal"])

        # Bore wall centroid must lie BEHIND the planar face (concave hole, not protruding boss)
        c_cent = tuple(cface["centroid"])
        axial = _vdot(_vsub(c_cent, center), normal)
        if axial >= -0.05:
            continue

        # Skip recessed counterbore/pocket floors (small annular faces whose outer wall
        # rises IN FRONT OF the face along +normal)
        fname = pface["name"]
        if float(pface.get("area", 0.0)) < 120.0:
            is_recessed_floor = False
            for fe in geom["edges_by_face"].get(fname, []):
                fparts = fe["name"].split("|")
                if len(fparts) != 2:
                    continue
                other_name = fparts[1] if fparts[0] == fname else fparts[0]
                if other_name == cface["name"]:
                    continue
                other_f = face_by_name.get(other_name)
                if other_f is not None:
                    oc = tuple(other_f["centroid"])
                    if _vdot(_vsub(oc, center), normal) > 0.15:
                        is_recessed_floor = True
                        break
            if is_recessed_floor:
                continue

        # Deduplicate on the same planar face
        dup = False
        for sf, sc in seen:
            if sf == fname and _vdist(center, sc) < 0.25:
                dup = True
                break
        if dup:
            continue
        seen.append((fname, center))

        holes.append({
            "body": body_name,
            "face": fname,
            "face_area": float(pface["area"]),
            "center": center,
            "normal": normal,
            "diameter": diam,
            "bore_face": cface["name"],
        })

    return holes


def _point_overlaps_planar_face(
    pt: Vec3,
    fname: str,
    target_geom: Dict[str, Any],
    margin: float = 0.5,
) -> bool:
    """Check whether `pt` projected onto planar face `fname` falls on solid material (inside UV bounds and outside cutouts)."""
    bounds = target_geom["planar_bounds"].get(fname)
    if bounds is None:
        return False
    origin, u, v, umin, umax, vmin, vmax = bounds
    d = _vsub(pt, origin)
    pu = _vdot(d, u)
    pv = _vdot(d, v)
    if not ((umin - margin) <= pu <= (umax + margin) and (vmin - margin) <= pv <= (vmax + margin)):
        return False
    for cu, cv, cr in target_geom.get("planar_cutouts", {}).get(fname, []):
        if math.hypot(pu - cu, pv - cv) < cr - 0.15:
            return False
    return True


def _detect_bolt_circle(
    holes: List[Dict[str, Any]],
    normal: Vec3,
) -> Optional[Tuple[Vec3, float]]:
    """If >= 3 holes on a planar face lie on a common bolt circle (R in 3.5..25 mm), return (center, R).

    Handles both pure bolt circles (e.g. 4x M2.5 on R=8 mm) and bolt circles with a
    single concentric center screw bore (e.g. 4x M2.5 + 1x center horn screw).
    """
    if len(holes) < 3:
        return None
    u, v = _plane_basis(normal)
    ref = holes[0]["center"]
    pts_2d = [(_vdot(_vsub(h["center"], ref), u), _vdot(_vsub(h["center"], ref), v)) for h in holes]

    cx = sum(p[0] for p in pts_2d) / len(pts_2d)
    cy = sum(p[1] for p in pts_2d) / len(pts_2d)
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in pts_2d]

    # Separate any single center hole (r < 1.0 mm) from outer bolt-circle holes
    outer_pts = [p for p, r in zip(pts_2d, radii) if r >= 1.0]
    if len(outer_pts) < 3:
        return None
    ocx = sum(p[0] for p in outer_pts) / len(outer_pts)
    ocy = sum(p[1] for p in outer_pts) / len(outer_pts)
    o_radii = [math.hypot(p[0] - ocx, p[1] - ocy) for p in outer_pts]
    r_mean = sum(o_radii) / len(o_radii)
    if 3.5 <= r_mean <= 25.0 and all(abs(r - r_mean) <= 0.35 for r in o_radii):
        center_3d = _vadd(ref, _vadd(_vmul(u, ocx), _vmul(v, ocy)))
        return center_3d, r_mean
    return None


def _point_to_segment_radial_dist(
    pt: Vec3,
    seg_a: Vec3,
    seg_b: Vec3,
    normal: Vec3,
) -> float:
    """2D radial distance (in the plane perpendicular to `normal`) from `pt` to segment (seg_a, seg_b)."""
    u, v = _plane_basis(normal)
    da = _vsub(seg_a, pt)
    db = _vsub(seg_b, pt)
    ax, ay = _vdot(da, u), _vdot(da, v)
    bx, by = _vdot(db, u), _vdot(db, v)
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / l2))
    px, py = ax + t * dx, ay + t * dy
    return math.hypot(px, py)


def _face_seating_gap(
    src_fname: str,
    src_normal: Vec3,
    src_geom: Dict[str, Any],
    target_geom: Dict[str, Any],
    search_dist: float,
) -> Optional[float]:
    """Minimum axial gap between planar face `src_fname` and any opposing planar face on `target_geom`
    whose 2D UV footprint overlaps `src_fname` (handles flush housing faces with recessed bolt ears)."""
    src_bounds = src_geom["planar_bounds"].get(src_fname)
    if src_bounds is None:
        return None
    s_orig, u, v, s_umin, s_umax, s_vmin, s_vmax = src_bounds
    best: Optional[float] = None

    for gface in target_geom["planar_faces"]:
        # Require a substantial structural housing faceplate (>= 150 mm^2), never a tiny
        # center stud/boss (e.g. a Ø7.4 mm / 43 mm^2 servo idler stud)
        if float(gface.get("area", 0.0)) < 150.0:
            continue
        gn = _vnorm(gface["plane_normal"])
        if _vdot(gn, src_normal) > -0.97:
            continue
        gap = _vdot(_vsub(gface["point"], s_orig), src_normal)
        if gap < -0.15 or gap > search_dist:
            continue
        # Project target face's edge points into src_face's (u, v) frame and check 2D overlap
        g_edges = target_geom["edges_by_face"].get(gface["name"], [])
        if not g_edges:
            continue
        gus: List[float] = []
        gvs: List[float] = []
        for e in g_edges:
            for key in ("start", "mid", "end"):
                pt = e.get(key)
                if pt is not None:
                    d = _vsub(pt, s_orig)
                    gus.append(_vdot(d, u))
                    gvs.append(_vdot(d, v))
        if not gus:
            continue
        if max(gus) >= s_umin + 0.5 and min(gus) <= s_umax - 0.5 and max(gvs) >= s_vmin + 0.5 and min(gvs) <= s_vmax - 0.5:
            eff = max(0.0, gap)
            if best is None or eff < best:
                best = eff
    return best


_NATIVE_FACE_RE = re.compile(r"(?:^|:)F\d+:")


def _extract_step_imported_bodies(sc_path: Path, eval_body_infos: Sequence[Dict[str, Any]]) -> Set[str]:
    """Identify bodies created by `file.insert_step` (STEP COTS imports) rather than native/linked `.sc` designs."""
    step_bodies: Set[str] = set()
    try:
        with zipfile.ZipFile(sc_path, "r") as zf:
            if "document.json" not in zf.namelist():
                return step_bodies
            doc = json.loads(zf.read("document.json").decode("utf-8"))
    except Exception:
        return step_bodies

    step_comp_ids: Set[Any] = set()
    step_feat_names: Set[str] = set()
    for feat in doc.get("features", []):
        ftype = str(feat.get("type", "")).lower()
        src = str(feat.get("source", feat.get("path", feat.get("file", "")))).lower()
        if "step" in ftype or src.endswith((".step", ".stp")):
            if feat.get("component") is not None:
                step_comp_ids.add(feat.get("component"))
            if feat.get("name"):
                step_feat_names.add(str(feat["name"]))
            if feat.get("body_name"):
                step_bodies.add(str(feat["body_name"]))
    comp_names = {c.get("id"): str(c.get("name", "")) for c in doc.get("components", [])}
    step_comp_names = {comp_names[cid] for cid in step_comp_ids if cid in comp_names}
    for b in eval_body_infos:
        bname = str(b.get("name", ""))
        bcomp = str(b.get("component", ""))
        if bcomp and bcomp in step_comp_names:
            step_bodies.add(bname)
        elif b.get("component_id") in step_comp_ids:
            step_bodies.add(bname)
    return step_bodies


def _is_likely_imported_body(
    body_name: str,
    geom: Dict[str, Any],
    *,
    step_imported_bodies: Optional[Set[str]] = None,
) -> bool:
    """Distinguish imported STEP COTS bodies from native and bottom-up linked (`:link:`) `.sc` parts.

    Linked native `.sc` parts (`component.insert_design`) carry `:link:` AND native `F<id>:`
    face tokens — they MUST NOT be skipped as imported STEP bodies!
    """
    if step_imported_bodies and body_name in step_imported_bodies:
        return True
    faces = geom.get("faces", [])
    if not faces:
        return False
    sample = faces[:25]
    # Native SolidCraft bodies — including bottom-up linked `.sc` components (`...:link:F12:top`) —
    # contain `F<digits>:` feature face tokens.
    native_count = sum(1 for f in sample if _NATIVE_FACE_RE.search(str(f.get("name", ""))))
    if native_count > 0:
        return False
    # Linked `.sc` components whose face names contain `:link:` without STEP markers:
    # check if face names look like STEP/hash imports vs SolidCraft named faces.
    if any(":link:" in str(f.get("name", "")) for f in sample):
        # If linked from a `.sc` file without step_imported_bodies match, do not blindly skip unless
        # it looks like an imported STEP hash (e.g. step_ or purely hex/numeric after :link:).
        return False
    return True


# ---------------------------------------------------------------------------
# Core Assembly Mate Audit
# ---------------------------------------------------------------------------

def audit_mates(
    sc_path: Path,
    *,
    bodies: Optional[Sequence[str]] = None,
    exclude_bodies: Optional[Sequence[str]] = None,
    max_gap: float = 0.25,
    search_dist: float = 5.0,
    hole_depth_search: float = 4.0,
    allow_split_clamp_gap: bool = True,
) -> Dict[str, Any]:
    """Audit fastener mate continuity across all target bodies in a `.sc` file."""
    ev = eval_design(sc_path)
    all_body_infos = ev.get("bodies", [])
    step_imported_bodies = _extract_step_imported_bodies(sc_path, all_body_infos)
    bbox_by_name: Dict[str, Dict[str, Any]] = {}
    all_names: List[str] = []
    for b in all_body_infos:
        name = b["name"]
        if name in bbox_by_name:
            continue
        bbox_by_name[name] = b["bbox"]
        all_names.append(name)

    exclude_set = set(exclude_bodies or [])
    if bodies:
        target_bodies = [b for b in bodies if b in bbox_by_name and b not in exclude_set]
    else:
        target_bodies = [b for b in all_names if b not in exclude_set]

    # Identify all neighbor bodies whose bbox is within `search_dist` of any target body
    bodies_to_query: Set[str] = set(target_bodies)
    neighbors_by_target: Dict[str, List[str]] = {}
    for tb in target_bodies:
        t_min, t_max = _bbox_expand(bbox_by_name[tb], search_dist)
        nbrs: List[str] = []
        for nb in all_names:
            if nb == tb:
                continue
            n_min, n_max = _bbox_expand(bbox_by_name[nb], 0.0)
            if _bboxes_overlap(t_min, t_max, n_min, n_max):
                nbrs.append(nb)
                bodies_to_query.add(nb)
        neighbors_by_target[tb] = nbrs

    # Single batched SolidCraft call to fetch faces + edges for all relevant bodies
    query_list = sorted(bodies_to_query)
    cmds: List[Dict[str, Any]] = []
    for bn in query_list:
        cmds.append(cmd("model.faces", body=bn))
        cmds.append(cmd("model.edges", body=bn))

    geom_by_body: Dict[str, Dict[str, Any]] = {}
    if cmds:
        results = run_script(cmds, in_file=sc_path, results=True)
        for idx, bn in enumerate(query_list):
            f_res = results[2 * idx]
            e_res = results[2 * idx + 1]
            geom_by_body[bn] = _index_body_geometry(
                f_res.get("faces", []),
                e_res.get("edges", []),
            )

    # Extract mounting holes per target body and pair against neighboring bodies
    interfaces: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []

    for tb in target_bodies:
        t_geom = geom_by_body.get(tb)
        if not t_geom:
            continue
        # Skip auditing imported STEP bodies as sources (they are checked as mating targets).
        # Never skip bottom-up linked native `.sc` parts (`:link:`)!
        if not bodies and _is_likely_imported_body(tb, t_geom, step_imported_bodies=step_imported_bodies):
            continue

        holes = _extract_mounting_holes(tb, t_geom)
        if not holes:
            continue

        # For each hole opening, find the closest opposing planar face on any neighbor
        # within `search_dist`. Because a through-hole has TWO opposite openings (mating
        # side vs. bolt-head entry side) sharing the same `bore_face`, keep ONLY the true
        # mating side when both openings see a neighbor!
        raw_hits: List[Dict[str, Any]] = []
        for h in holes:
            c = h["center"]
            n = h["normal"]
            best_hit: Optional[Tuple[float, str, Dict[str, Any]]] = None

            for nb in neighbors_by_target.get(tb, []):
                n_geom = geom_by_body.get(nb)
                if not n_geom:
                    continue
                # Quick bbox ray check
                ray_end = _vadd(c, _vmul(n, search_dist))
                r_min = (min(c[0], ray_end[0]) - 0.5, min(c[1], ray_end[1]) - 0.5, min(c[2], ray_end[2]) - 0.5)
                r_max = (max(c[0], ray_end[0]) + 0.5, max(c[1], ray_end[1]) + 0.5, max(c[2], ray_end[2]) + 0.5)
                nb_min, nb_max = _bbox_expand(bbox_by_name[nb], 0.5)
                if not _bboxes_overlap(r_min, r_max, nb_min, nb_max):
                    continue

                for gface in n_geom["planar_faces"]:
                    gn = _vnorm(gface["plane_normal"])
                    if _vdot(gn, n) > -0.97:
                        continue
                    gap = _vdot(_vsub(gface["point"], c), n)
                    if gap < -0.15 or gap > search_dist:
                        continue
                    if not _point_overlaps_planar_face(c, gface["name"], n_geom, margin=0.5):
                        continue
                    eff_gap = max(0.0, gap)
                    if best_hit is None or eff_gap < best_hit[0]:
                        best_hit = (eff_gap, nb, gface)

            if best_hit is not None:
                eff_gap, nb, gface = best_hit
                raw_hits.append({
                    "hole": h,
                    "gap": eff_gap,
                    "mating_body": nb,
                    "target_face": gface,
                })

        # Deduplicate opposite openings of the SAME through-hole (including counterbored
        # holes where the two openings have different `bore_face` names but share the same
        # 3D bolt axis!). Keep the seated mating side, not the bolt-head entry side.
        clusters: List[List[Dict[str, Any]]] = []
        for item in raw_hits:
            hc = item["hole"]["center"]
            hn = item["hole"]["normal"]
            placed = False
            for cl in clusters:
                ref = cl[0]["hole"]
                # Opposite normals on the same bolt axis (radial <= 0.5 mm, axial <= 20 mm)
                if _vdot(hn, ref["normal"]) < -0.97:
                    diff = _vsub(hc, ref["center"])
                    ax = abs(_vdot(diff, hn))
                    rad = _vlen(_vsub(diff, _vmul(hn, _vdot(diff, hn))))
                    if rad <= 0.5 and ax <= 20.0:
                        cl.append(item)
                        placed = True
                        break
            if not placed:
                clusters.append([item])

        def _hit_has_coaxial_hole(item: Dict[str, Any]) -> bool:
            n_geom = geom_by_body[item["mating_body"]]
            hc = item["hole"]["center"]
            hn = item["hole"]["normal"]
            t_pt = item["target_face"]["point"]
            for feat in n_geom["hole_features"]:
                fc = feat["center"]
                depth = _vdot(_vsub(fc, t_pt), hn)
                if -0.4 <= depth <= hole_depth_search:
                    diff = _vsub(fc, hc)
                    axial_d = _vdot(diff, hn)
                    rad_vec = _vsub(diff, _vmul(hn, axial_d))
                    if _vlen(rad_vec) <= 0.85:
                        return True
            for sa, sb, _sdiam in n_geom.get("slot_segments", []):
                mid_s = ((sa[0] + sb[0]) * 0.5, (sa[1] + sb[1]) * 0.5, (sa[2] + sb[2]) * 0.5)
                depth = _vdot(_vsub(mid_s, t_pt), hn)
                if -0.4 <= depth <= hole_depth_search:
                    if _point_to_segment_radial_dist(hc, sa, sb, hn) <= 0.85:
                        return True
            return False

        grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for cl in clusters:
            if len(cl) > 1:
                # Prefer the side that actually has a mating hole on the neighbor (not a
                # bolt-head entry face hovering near an unrelated spinning gear), then smallest gap.
                cl.sort(
                    key=lambda x: (
                        0 if _hit_has_coaxial_hole(x) else 1,
                        round(x["gap"], 2),
                        0 if _is_likely_imported_body(x["mating_body"], geom_by_body[x["mating_body"]], step_imported_bodies=step_imported_bodies) else 1,
                    )
                )
                chosen = [cl[0]]
            else:
                chosen = cl
            for item in chosen:
                key = (item["hole"]["face"], item["mating_body"])
                grouped.setdefault(key, []).append(item)

        # Evaluate each (source_face -> mating_body) fastener interface
        for (src_face, nb), hits in sorted(grouped.items()):
            n_geom = geom_by_body[nb]
            nb_is_imported = _is_likely_imported_body(nb, n_geom, step_imported_bodies=step_imported_bodies)
            src_holes = [item["hole"] for item in hits]
            normal = src_holes[0]["normal"]
            gaps = [item["gap"] for item in hits]
            min_gap = min(gaps)
            max_if_gap = max(gaps)
            avg_gap = sum(gaps) / len(gaps)
            plane_pt = hits[0]["target_face"]["point"]

            # Detect bolt-circle pattern (rotatable servo horn / flange coupling)
            bcd = _detect_bolt_circle(src_holes, normal)

            # Check for mating holes (circles, obround slots, or C-bore walls) on `nb`
            exact_coaxial_matches = sum(1 for item in hits if _hit_has_coaxial_hole(item))

            bcd_matches = 0
            if bcd is not None:
                bcd_center, bcd_r = bcd
                for feat in n_geom["hole_features"]:
                    # For rotary bolt-circle verification (servo horn vs. rear idler), require
                    # real circular hole edges (NOT decorative ribs/splines) within 0..3.5 mm!
                    if feat["kind"] == "curved_bore_face":
                        continue
                    fc = feat["center"]
                    depth = _vdot(_vsub(fc, plane_pt), normal)
                    if -0.4 <= depth <= 3.5:
                        diff = _vsub(fc, bcd_center)
                        axial_d = _vdot(diff, normal)
                        rad_vec = _vsub(diff, _vmul(normal, axial_d))
                        r_feat = _vlen(rad_vec)
                        if abs(r_feat - bcd_r) <= 1.0:
                            bcd_matches += 1

            # Determine hole continuity verdict
            if bcd is not None:
                has_mating_holes = (exact_coaxial_matches >= len(src_holes) // 2 + 1) or (bcd_matches >= 3)
            else:
                has_mating_holes = exact_coaxial_matches >= max(1, (len(src_holes) + 1) // 2)

            # Check overall face-to-face seating gap for stationary housing mounts with recessed
            # bolt ears (e.g. Dynamixel XL430 corner flanges where the main housing face seats at
            # 0.0-0.1 mm). Never apply to small rotary horn bolt circles (R <= 12 mm), where the
            # bolt ring itself must sit flush on the horn face!
            effective_gap = avg_gap
            if has_mating_holes and avg_gap > max_gap and (bcd is None or bcd[1] > 12.0):
                fgap = _face_seating_gap(src_face, normal, t_geom, n_geom, search_dist)
                if fgap is not None and fgap < effective_gap:
                    effective_gap = fgap

            # Determine gap verdict (distinguish deliberate split-clamp preload gaps)
            is_split_clamp_gap = (
                allow_split_clamp_gap
                and (not nb_is_imported)
                and (bcd is None)
                and (1.5 <= effective_gap <= 3.5)
                and (exact_coaxial_matches == len(src_holes))
            )

            issues: List[str] = []
            notes: List[str] = []
            if effective_gap > max_gap:
                if is_split_clamp_gap:
                    notes.append(f"SPLIT_CLAMP_PRELOAD_GAP ({effective_gap:.2f} mm, {exact_coaxial_matches}/{len(src_holes)} coaxial)")
                else:
                    issues.append(f"FLOATING_FASTENER_GAP (gap={effective_gap:.2f} mm > {max_gap:.2f} mm)")
            if not has_mating_holes:
                if bcd is not None:
                    issues.append(
                        f"BLIND_MATING_FACE_NO_HOLES (0/{len(src_holes)} coaxial, "
                        f"{bcd_matches} features near BCD R={bcd[1]:.1f} mm on {nb})"
                    )
                else:
                    issues.append(
                        f"BLIND_MATING_FACE_NO_HOLES ({exact_coaxial_matches}/{len(src_holes)} coaxial holes on {nb})"
                    )

            record = {
                "source_body": tb,
                "source_face": src_face,
                "mating_body": nb,
                "mating_body_imported": nb_is_imported,
                "hole_count": len(src_holes),
                "hole_diam_mm": round(sum(h["diameter"] for h in src_holes) / len(src_holes), 2),
                "bolt_circle_r_mm": round(bcd[1], 2) if bcd is not None else None,
                "gap_mm": round(effective_gap, 3),
                "min_gap_mm": round(min_gap, 3),
                "max_gap_mm": round(max_if_gap, 3),
                "coaxial_matches": exact_coaxial_matches,
                "bcd_matches": bcd_matches,
                "status": "FAIL" if issues else "PASS",
                "issues": issues,
                "notes": notes,
            }
            interfaces.append(record)
            if issues:
                failures.append(record)

    if failures:
        overall_status = "FAIL"
    elif len(interfaces) == 0 and len(target_bodies) > 0:
        overall_status = "UNVERIFIED"
    else:
        overall_status = "PASS"

    return {
        "file": str(sc_path),
        "target_bodies": target_bodies,
        "interfaces_checked": len(interfaces),
        "failures_count": len(failures),
        "status": overall_status,
        "interfaces": interfaces,
        "failures": failures,
    }


def _print_report(report: Dict[str, Any]) -> None:
    print(f"=== Fastener Mate Continuity Audit: {Path(report['file']).name} ===")
    print(f"Bodies audited: {len(report['target_bodies'])} | Interfaces checked: {report['interfaces_checked']} | Failures: {report['failures_count']}")
    print()
    for itf in report["interfaces"]:
        tag = "[PASS]" if itf["status"] == "PASS" else "[FAIL]"
        bcd_str = f" BCD=R{itf['bolt_circle_r_mm']:.1f}mm" if itf["bolt_circle_r_mm"] is not None else ""
        print(
            f"  {tag} {itf['source_body']} -> {itf['mating_body']} "
            f"({itf['hole_count']}x Ø{itf['hole_diam_mm']:.1f}mm{bcd_str}, "
            f"gap={itf['gap_mm']:.2f}mm, coaxial={itf['coaxial_matches']}/{itf['hole_count']}, "
            f"bcd_hits={itf['bcd_matches']})"
        )
        for note in itf["notes"]:
            print(f"         NOTE: {note}")
        for iss in itf["issues"]:
            print(f"         ISSUE: {iss}")
    print()
    print(f"OVERALL: {report['status']}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify fastener mate continuity (flush seating + mating holes) in a SolidCraft .sc assembly."
    )
    parser.add_argument("sc_file", type=Path, help="Path to the .sc design file")
    parser.add_argument("--bodies", nargs="+", default=None, help="Specific body names to audit (default: all native bodies)")
    parser.add_argument("--exclude-bodies", nargs="+", default=None, help="Body names to exclude from auditing")
    parser.add_argument("--max-gap", type=float, default=0.25, help="Maximum allowed fastener mate gap in mm (default: 0.25)")
    parser.add_argument("--search-dist", type=float, default=5.0, help="Axial ray search distance in mm (default: 5.0)")
    parser.add_argument("--strict-split-clamps", action="store_true", help="Do not exempt 1.5-3.5 mm coaxial split-clamp gaps")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON report output path")
    args = parser.parse_args(argv)

    report = audit_mates(
        args.sc_file,
        bodies=args.bodies,
        exclude_bodies=args.exclude_bodies,
        max_gap=args.max_gap,
        search_dist=args.search_dist,
        allow_split_clamp_gap=not args.strict_split_clamps,
    )
    _print_report(report)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
