"""Autonomous CAD Geometry Pathology Scanner & Vulkan Auto-Macro Contact-Sheet Engine (`visual_geometry_qa.py`).

Designed to catch EVERY class of geometric, aesthetic, and printability defect discovered by human visual
inspection across real hardware builds — and run completely unsupervised across any Veriment hardware project.

11-Class Unified Deterministic Pathology Engine (Zero Hardcoded Coordinates):
  [Existing Veriment Engines Integrated]
    1. agcad-dfm B-Rep Topology Linter (holes/slots, thin necks, partial fillets, chain breaks, slivers, FDM overhangs)
    2. solvers.thin_wall_audit (opposing-normal wall thickness, knife-edge blades, flat horizontal ceilings)
    3. solvers.seam_protrusion_audit.audit_mesh_transitions (MISALIGNED_STEP_CRESCENT, ACUTE_GRAZING_PINCH,
       CHOPPY_SLIVER_PATCH, SHARP_UNFILLETED_ROOT)

  [4 New High-Signal Detectors Closing User-Discovered Blind Spots]
    4. BUILDPLATE_FILLET_OVERHANG: Detects curved/steep overhang strips (fillets) directly adjacent to the
       part's declared/best FDM buildplate face instead of a crisp 0.4-0.6 mm 45-deg chamfer.
    5. BORE_SIDEWALL_BLOWTHROUGH (CRITICAL): Escalates cylindrical fastener/insert bores (Ø2.2-12 mm) whose
       end rim intersects a curved fillet or loft sidewall (non-planar broken 360-deg exit loop / HOLE_FILLET_COLLISION).
    6. FLOATING_OR_GAPPED_RIB_NUB: Multi-plane 2D slicing across X/Y/Z detecting gapped/floating thin ribs
       (0.05-2.5 mm air gap to parent wall) and tiny sharp cantilevered box nubs protruding off smooth lofts.
    7. EXPOSED_SHARP_EDGE_DENSITY: Quantifies unfilleted 80-100 deg convex exterior edges (excluding the
       buildplate chamfer band & sheet-metal laser cut edges) to flag raw blocky unfilleted FDM CAD.

  [Automated Visibility-Probed Vulkan GPU Macro Contact Sheets]
    For every scanned part, computes outward surface normals at the worst pathology XYZ hotspots, probes a
    13-ray hemisphere to pick an UNOCCLUDED high-contrast camera angle, renders native SolidCraft Vulkan PNGs
    (3 full-part angles + up to 6 zoomed close-up pathology macros), and stitches them into a Minimal Dark
    Engineering contact sheet ready for Multimodal Vision Critic inspection.

Usage:
    env-visual-qa --project /path/to/my_project --out-dir reports/visual_qa
    env-visual-qa --project /path/to/my_project --out-dir reports/visual_qa --skip-dfm-if-missing
    env-visual-qa --project /path/to/my_project --parts 01_frame_base,01_gantry_box --out-dir reports/visual_qa
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
import trimesh

VERIMENT_ROOT = Path(__file__).resolve().parent.parent
if str(VERIMENT_ROOT) not in sys.path:
    sys.path.insert(0, str(VERIMENT_ROOT))

from antigravity_cad import sc_client as SC  # noqa: E402
from solvers import thin_wall_audit as TWA  # noqa: E402
from solvers import seam_protrusion_audit as SPA  # noqa: E402


def _resolve_agcad_dfm_exe() -> Path:
    found = shutil.which("agcad-dfm")
    if found:
        return Path(found)
    suffix = ".exe" if sys.platform == "win32" else ""
    cand = Path(sys.executable).resolve().parent / f"agcad-dfm{suffix}"
    if cand.exists():
        return cand
    return VERIMENT_ROOT / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / f"agcad-dfm{suffix}"


AGCAD_DFM_EXE = _resolve_agcad_dfm_exe()

# Minimal Dark Engineering Palette (Veriment Standard)
C_BG = (18, 18, 18)
C_PANEL = (26, 26, 26)
C_HDR = (34, 34, 34)
C_BORDER = (58, 58, 58)
C_TEXT = (232, 232, 232)
C_MUTED = (165, 165, 165)
C_ORANGE = (242, 108, 29)
C_RED = (239, 68, 68)
C_AMBER = (245, 158, 11)
C_GREEN = (34, 197, 94)

SEV_RANK = {"CRITICAL": 0, "FAIL": 1, "MAJOR": 1, "WARN": 2, "INFO": 3}
SEV_COLOR = {"CRITICAL": C_RED, "FAIL": C_ORANGE, "MAJOR": C_ORANGE, "WARN": C_AMBER, "INFO": C_MUTED}


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    cands = (
        ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/segoeui.ttf"]
    )
    for fp in cands:
        if Path(fp).exists():
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


# ==============================================================================
# DETECTOR 1: BUILDPLATE_FILLET_OVERHANG (Fillets touching the FDM buildplate!)
# ==============================================================================

def _bed_axis_vector(bed_face_str: str) -> Tuple[np.ndarray, str]:
    """Map agcad-dfm best-orientation string (e.g. '+Z (inverted)', '-Z (upright)', '+X') to bed-down unit vector."""
    s = (bed_face_str or "-Z").strip()
    m = re.match(r"([+-][XYZ])", s)
    tok = m.group(1) if m else "-Z"
    lut = {
        "-Z": np.array([0.0, 0.0, -1.0]),
        "+Z": np.array([0.0, 0.0, +1.0]),
        "-X": np.array([-1.0, 0.0, 0.0]),
        "+X": np.array([+1.0, 0.0, 0.0]),
        "-Y": np.array([0.0, -1.0, 0.0]),
        "+Y": np.array([0.0, +1.0, 0.0]),
    }
    return lut.get(tok, np.array([0.0, 0.0, -1.0])), tok


def detect_buildplate_fillet_overhangs(
    mesh: trimesh.Trimesh,
    bed_face_str: str = "-Z",
    is_sheetmetal: bool = False,
) -> List[Dict[str, Any]]:
    """Detect curved fillets directly touching the FDM buildplate instead of a crisp 0.4-0.6 mm 45-deg chamfer.

    How it works:
      1. Project all face centroids onto `up = -bed_down`; `h = 0` is the buildplate contact plane.
      2. Find all triangles sitting in the first-layer band `0.03 <= h <= 2.20 mm` whose outward normal
         points downward toward the bed (`-0.965 < dot(n, up) < -0.18`, i.e., overhang angle 15..79 deg
         from vertical — strictly excluding flat horizontal faces and vertical walls!).
      3. Cluster adjacent overhang triangles via face-adjacency graph (`csgraph`).
      4. A clean 45-deg chamfer has nearly CONSTANT normal slope (`std(theta_deg) < 4.5 deg` and
         `max_overhang_from_horiz_deg <= 52 deg`).
         A buildplate FILLET curves continuously down toward horizontal (`std(theta_deg) >= 6.0 deg` AND
         steep first-layer overhang reaching `> 56 deg` from vertical — i.e., `n_up < -0.83`, near-horizontal lip!)
         with total area >= 8 mm² and perimeter span >= 6 mm!
    """
    if is_sheetmetal or len(mesh.faces) == 0:
        return []
    bed_down, tok = _bed_axis_vector(bed_face_str)
    up = -bed_down
    v_h = mesh.vertices @ up
    h_min = float(v_h.min())
    fc = mesh.triangles_center
    fh = (fc @ up) - h_min
    fn = mesh.face_normals
    n_up = fn @ up
    areas = mesh.area_faces

    # Candidate sloped downward-facing triangles right above the buildplate
    cand = (fh >= 0.02) & (fh <= 2.40) & (n_up > -0.975) & (n_up < -0.15)
    cand_idx = np.flatnonzero(cand)
    if cand_idx.size < 6:
        return []

    # Check which candidate triangles sit near a true bed-contact perimeter using:
    #   (1) direct 1-hop/2-hop face adjacency to `bed_flat` faces, AND
    #   (2) cKDTree over densely sampled boundary edges & vertices of `bed_flat` (never just face centroids,
    #       which lie 35+ mm inward from the perimeter on large flat bases!)
    bed_flat = (fh <= 0.15) & (n_up <= -0.95)
    if not np.any(bed_flat):
        return []
    bed_fids = np.flatnonzero(bed_flat)
    adj_all = mesh.face_adjacency
    bed_adj_mask = np.zeros(len(mesh.faces), dtype=bool)
    bed_adj_mask[bed_fids] = True
    if len(adj_all) > 0:
        for _ in range(2):
            hit_a = bed_adj_mask[adj_all[:, 0]]
            hit_b = bed_adj_mask[adj_all[:, 1]]
            bed_adj_mask[adj_all[hit_a, 1]] = True
            bed_adj_mask[adj_all[hit_b, 0]] = True

    # Sample all vertices + boundary edges of bed_flat triangles every ~1.0 mm
    bed_tris = mesh.faces[bed_fids]
    bed_edges = np.vstack([bed_tris[:, [0, 1]], bed_tris[:, [1, 2]], bed_tris[:, [2, 0]]])
    bed_edges_s = np.sort(bed_edges, axis=1)
    uniq_be, cnt_be = np.unique(bed_edges_s, axis=0, return_counts=True)
    bnd_be = uniq_be[cnt_be == 1]
    sample_chunks: List[np.ndarray] = [mesh.vertices[np.unique(bed_tris)]]
    if len(bnd_be) > 0:
        p0_e = mesh.vertices[bnd_be[:, 0]]
        p1_e = mesh.vertices[bnd_be[:, 1]]
        elens = np.linalg.norm(p1_e - p0_e, axis=1)
        for idx_e in range(len(bnd_be)):
            n_seg = max(1, min(200, int(math.ceil(float(elens[idx_e]) / 1.0))))
            if n_seg > 1:
                ts = np.linspace(0.0, 1.0, n_seg + 1)[1:-1, None]
                sample_chunks.append(p0_e[idx_e] + ts * (p1_e[idx_e] - p0_e[idx_e]))
    bed_pts = np.vstack(sample_chunks)
    bed_tree = cKDTree(bed_pts)
    d_bed, _ = bed_tree.query(fc[cand_idx], k=1)
    near_bed_mask = (d_bed <= 4.5) | bed_adj_mask[cand_idx]
    cand_idx = cand_idx[near_bed_mask]
    if cand_idx.size < 6:
        return []

    # Connected components in face-adjacency subgraph of candidate triangles
    inv_map = np.full(len(mesh.faces), -1, dtype=np.int32)
    inv_map[cand_idx] = np.arange(cand_idx.size, dtype=np.int32)
    adj = mesh.face_adjacency
    u_m = inv_map[adj[:, 0]]
    v_m = inv_map[adj[:, 1]]
    keep = (u_m >= 0) & (v_m >= 0)
    if not np.any(keep):
        return []
    g = csr_matrix((np.ones(int(np.sum(keep)), dtype=np.int8), (u_m[keep], v_m[keep])), shape=(cand_idx.size, cand_idx.size))
    n_cc, labels = connected_components(g, directed=False)

    findings: List[Dict[str, Any]] = []
    for cid in range(n_cc):
        loc = np.flatnonzero(labels == cid)
        fids = cand_idx[loc]
        tot_area = float(areas[fids].sum())
        if tot_area < 8.0:
            continue
        pts = fc[fids]
        span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
        if span < 6.0:
            continue
        # Overhang angle from vertical (0 deg = vertical wall, 45 deg = 45-deg chamfer, 90 deg = flat overhang)
        ang_from_vert = np.degrees(np.arcsin(np.clip(-n_up[fids], 0.0, 1.0)))
        ang_std = float(np.std(ang_from_vert))
        ang_p90 = float(np.percentile(ang_from_vert, 90))
        ang_p10 = float(np.percentile(ang_from_vert, 10))
        h_low = float(fh[fids].min())
        h_high = float(fh[fids].max())
        # Fillet signature: touches near bed (h_low < 0.45 mm), curves across >= 16 deg of slope, and exceeds 58 deg overhang!
        if h_low <= 0.45 and (ang_p90 - ang_p10) >= 16.0 and ang_p90 >= 58.0 and ang_std >= 5.5:
            # Pick representative point on steepest part of fillet strip
            steep_i = fids[int(np.argmax(ang_from_vert))]
            pt = fc[steep_i]
            n_out = fn[steep_i]
            findings.append({
                "code": "BUILDPLATE_FILLET_OVERHANG",
                "severity": "FAIL",
                "xyz_mm": [round(float(x), 2) for x in pt],
                "normal": [round(float(x), 3) for x in n_out],
                "feature_size_mm": round(min(max(h_high * 2.5, 4.0), 14.0), 1),
                "summary": (
                    f"Buildplate-touching fillet on {tok} bed face (h={h_low:.2f}..{h_high:.2f} mm, "
                    f"overhang sweeps {ang_p10:.0f}-{ang_p90:.0f} deg, area={tot_area:.1f} mm2) — "
                    f"replace with crisp 0.50 mm 45-deg chamfer!"
                ),
            })
    findings.sort(key=lambda x: -x["feature_size_mm"])
    return findings[:3]


# ==============================================================================
# DETECTOR 2: BORE_SIDEWALL_BLOWTHROUGH (Heat-set / bolt bore blowing out a fillet/wall!)
# ==============================================================================

def _nearest_face_normal(mesh: trimesh.Trimesh, pt: np.ndarray, fc_tree: Optional[cKDTree] = None) -> np.ndarray:
    """Fast zero-dependency nearest-face outward normal lookup using scipy cKDTree."""
    if len(mesh.faces) == 0:
        return np.array([0.5, -0.5, 0.7])
    tree = fc_tree if fc_tree is not None else cKDTree(mesh.triangles_center)
    _, idx = tree.query(np.asarray(pt, dtype=float), k=1)
    return mesh.face_normals[int(idx)]


def _measure_local_bore_arc_sweep(
    mesh: trimesh.Trimesh,
    pt: np.ndarray,
    dia_mm: float = 6.0,
) -> Tuple[float, float, int]:
    """Measure angular arc sweep (deg) of concave cylindrical wall faces near `pt`.

    Separates intentional pocket-corner fillets (e.g. Warren-truss triangle corners, arc_sweep ~ 90-175 deg)
    from true breached circular bores/counterbores (arc_sweep >= 195 deg, e.g. 240-360 deg).
    Returns (arc_sweep_deg, ortho_pct, n_cyl_faces).
    """
    if len(mesh.faces) == 0:
        return 360.0, 100.0, 0
    r = max(0.5 * float(dia_mm), 1.5)
    fc = mesh.triangles_center
    fn = mesh.face_normals
    d = np.linalg.norm(fc - np.asarray(pt, dtype=float), axis=1)
    near = np.flatnonzero(d <= max(r * 2.4, 7.5))
    if near.size < 6:
        return 360.0, 0.0, 0
    adj_f = mesh.face_adjacency
    adj_ang = np.degrees(mesh.face_adjacency_angles)
    adj_conv = mesh.face_adjacency_convex
    conc_sm = (~adj_conv) & (adj_ang >= 1.5) & (adj_ang <= 32.0)
    cs_f = adj_f[conc_sm]
    if cs_f.size == 0:
        return 360.0, 0.0, 0
    f_cnt = np.bincount(cs_f.ravel(), minlength=len(mesh.faces))
    cyl_near = near[f_cnt[near] >= 2]
    if cyl_near.size < 6:
        return 360.0, 0.0, int(cyl_near.size)
    N = fn[cyl_near]
    _, _, vh = np.linalg.svd(N, full_matrices=False)
    axis = vh[-1]
    axis /= max(float(np.linalg.norm(axis)), 1e-9)
    ref = np.array([0.0, 0.0, 1.0]) if abs(axis[2]) < 0.85 else np.array([1.0, 0.0, 0.0])
    u = np.cross(ref, axis)
    u /= max(float(np.linalg.norm(u)), 1e-9)
    v = np.cross(axis, u)
    ang = np.degrees(np.arctan2(N @ v, N @ u))
    ang_s = np.sort(ang)
    gaps = np.diff(np.concatenate([ang_s, [ang_s[0] + 360.0]]))
    arc_sweep = float(360.0 - float(gaps.max()))
    ortho_pct = 100.0 * float(np.mean(np.abs(N @ axis) < 0.25))
    return arc_sweep, ortho_pct, int(cyl_near.size)


def _parse_diameter_from_msg(msg: str) -> Optional[float]:
    m = re.search(r"[ØO]\s*([0-9]+(?:\.[0-9]+)?)\s*mm", msg)
    if m:
        return float(m.group(1))
    return None


def detect_bore_sidewall_blowthrough(
    mesh: trimesh.Trimesh,
    dfm_findings: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Detect cylindrical fastener/heat-set bores whose end loop blows through a curved fillet or loft wall.

    Returns (real_findings, suppressed_false_positives).
    Combines:
      (A) Precision-filtered escalation of B-Rep agcad-dfm `HOLE_FILLET_COLLISION`, `HOLE_BREACHED`, `THIN_HOLE_WALL`.
          - Filters `HOLE_BREACHED` false positives on open pocket-corner fillets (arc_sweep < 190 deg, e.g. Warren-truss corners).
          - Filters `THIN_HOLE_WALL` false positives on large non-fastener wire-chase T-junctions (Ø >= 7.5 mm).
      (B) Pure-mesh concave cylindrical rim check: finds sharp edge loops bordering small concave cylinders
          (Ø2.2-12.5 mm) intersecting curved fillets non-planarly (`nonplanarity >= 0.22 mm`).
    """
    out: List[Dict[str, Any]] = []
    suppressed: List[Dict[str, Any]] = []
    seen_pts: List[np.ndarray] = []
    fc_tree = cKDTree(mesh.triangles_center) if len(mesh.faces) else None

    # (A) Precision-filtered B-Rep agcad-dfm escalation
    for f in dfm_findings:
        if f.get("code") in ("HOLE_FILLET_COLLISION", "HOLE_BREACHED", "THIN_HOLE_WALL"):
            pt = np.array(f["xyz_mm"], dtype=float)
            dia_mm = _parse_diameter_from_msg(f.get("message", "")) or 6.0
            if f["code"] == "HOLE_BREACHED":
                arc_sweep, ortho_pct, n_cf = _measure_local_bore_arc_sweep(mesh, pt, dia_mm)
                # Intentional pocket-corner fillet (arc < 190 deg, tangent to flat pocket walls), NOT a breached bore!
                if n_cf >= 6 and arc_sweep < 190.0:
                    suppressed.append({
                        "code": "POCKET_CORNER_FILLET_FP",
                        "original_code": f["code"],
                        "xyz_mm": [round(float(x), 2) for x in pt],
                        "reason": (
                            f"Filtered agcad-dfm pocket-corner fillet false positive (Ø{dia_mm:.1f} mm, "
                            f"local concave arc_sweep={arc_sweep:.1f} deg < 190 deg, ortho={ortho_pct:.0f}%)."
                        ),
                    })
                    continue
            if f["code"] == "THIN_HOLE_WALL" and dia_mm >= 7.5:
                # Only suppress verified multi-axis wire-chase T-intersections (open arc < 210 deg AND low ortho < 55%),
                # never near-360° M8/M10 structural fastener bores adjacent to pockets or curved walls!
                arc_sweep, ortho_pct, n_cf = _measure_local_bore_arc_sweep(mesh, pt, dia_mm)
                if n_cf >= 12 and ortho_pct < 55.0 and arc_sweep < 210.0:
                    suppressed.append({
                        "code": "WIRE_CHASE_TEE_FP",
                        "original_code": f["code"],
                        "xyz_mm": [round(float(x), 2) for x in pt],
                        "reason": (
                            f"Filtered large multi-axis channel T-junction (Ø{dia_mm:.1f} mm >= 7.5 mm, "
                            f"arc_sweep={arc_sweep:.0f} deg < 210 deg, multi-axis ortho={ortho_pct:.0f}% < 55%)."
                        ),
                    })
                    continue
            n_out = _nearest_face_normal(mesh, pt, fc_tree)
            sev = "CRITICAL" if f["code"] in ("HOLE_FILLET_COLLISION", "HOLE_BREACHED") else "FAIL"
            seen_pts.append(pt)
            out.append({
                "code": "BORE_SIDEWALL_BLOWTHROUGH" if f["code"] == "HOLE_FILLET_COLLISION" else f["code"],
                "severity": sev,
                "xyz_mm": [round(float(x), 2) for x in pt],
                "normal": [round(float(x), 3) for x in n_out],
                "feature_size_mm": 6.0,
                "summary": f"{f['code']}: {f['message']}",
                "fix_hint": "Shift bore/insert >= 1.6 mm inward from outer fillet/pocket, or shorten blind insert depth.",
            })

    # (B) Pure-mesh crescent-rim blowthrough check on sharp convex edges around small cylindrical openings
    try:
        adj_edges = mesh.face_adjacency_edges
        adj_faces = mesh.face_adjacency
        adj_ang = np.degrees(mesh.face_adjacency_angles)
        adj_conv = mesh.face_adjacency_convex
        # Find concave-cylinder walls: smooth concave edges (dihedral 1..25 deg, NOT convex)
        # Adjacent faces meeting at a sharp convex rim (40..115 deg) where one face belongs to a concave cylinder
        # and the other is a curved fillet (non-planar neighbor normals!)
        rim_mask = adj_conv & (adj_ang >= 38.0) & (adj_ang <= 125.0)
        rim_idx = np.flatnonzero(rim_mask)
        if rim_idx.size > 0:
            # Identify faces that belong to small cylindrical bores via local curvature (adjacent smooth concave faces)
            conc_smooth = (~adj_conv) & (adj_ang >= 2.0) & (adj_ang <= 26.0)
            cs_f = adj_faces[conc_smooth]
            if cs_f.size > 0:
                # Count how many smooth-concave edges each face touches
                f_counts = np.bincount(cs_f.ravel(), minlength=len(mesh.faces))
                bore_face = f_counts >= 2
                # Identify fillet faces (smooth convex faces, 2..28 deg)
                conv_smooth = adj_conv & (adj_ang >= 2.0) & (adj_ang <= 28.0)
                cv_f = adj_faces[conv_smooth]
                fillet_face = np.bincount(cv_f.ravel(), minlength=len(mesh.faces)) >= 2 if cv_f.size > 0 else np.zeros(len(mesh.faces), dtype=bool)
                # Blowthrough = sharp rim directly between a bore_face and a fillet_face!
                f0 = adj_faces[rim_idx, 0]
                f1 = adj_faces[rim_idx, 1]
                blow_mask = (bore_face[f0] & fillet_face[f1]) | (bore_face[f1] & fillet_face[f0])
                blow_e = adj_edges[rim_idx[blow_mask]]
                if len(blow_e) >= 4:
                    mids = 0.5 * (mesh.vertices[blow_e[:, 0]] + mesh.vertices[blow_e[:, 1]])
                    lens = np.linalg.norm(mesh.vertices[blow_e[:, 1]] - mesh.vertices[blow_e[:, 0]], axis=1)
                    # Cluster spatial blowthrough arcs
                    tree = cKDTree(mids)
                    pairs = tree.query_pairs(r=5.5, output_type="ndarray")
                    n_e = len(mids)
                    if len(pairs):
                        g = csr_matrix((np.ones(len(pairs), dtype=np.int8), (pairs[:, 0], pairs[:, 1])), shape=(n_e, n_e))
                    else:
                        g = csr_matrix((n_e, n_e), dtype=np.int8)
                    n_cc, labels = connected_components(g, directed=False)
                    for cid in range(n_cc):
                        loc = np.flatnonzero(labels == cid)
                        tot_l = float(lens[loc].sum())
                        if tot_l < 3.5:
                            continue
                        pts_c = mids[loc]
                        # Measure mesh-density-invariant 3D non-planarity (max orthogonal distance to best-fit plane)
                        ctr = pts_c.mean(axis=0)
                        centered = pts_c - ctr
                        _, svals, vh = np.linalg.svd(centered, full_matrices=False)
                        ext_c = pts_c.max(axis=0) - pts_c.min(axis=0)
                        diam_est = float(np.max(ext_c))
                        plane_n = vh[-1] if vh.shape[0] >= 3 else np.array([0.0, 0.0, 1.0])
                        orth_dev = np.abs(centered @ plane_n)
                        nonplanarity = float(np.max(orth_dev)) if len(orth_dev) > 0 else 0.0
                        # Small fastener/heat-set bore (2.2..12.5 mm) intersecting a curved fillet non-planarly!
                        if 2.2 <= diam_est <= 12.5 and nonplanarity >= 0.22:
                            if any(np.linalg.norm(ctr - sp) < 7.0 for sp in seen_pts):
                                continue
                            seen_pts.append(ctr)
                            # Always select the outward fillet_face normal (not bore interior face) for camera aiming
                            blow_rids = rim_idx[blow_mask][loc]
                            bf0 = adj_faces[blow_rids, 0]
                            bf1 = adj_faces[blow_rids, 1]
                            out_fids = np.where(fillet_face[bf1], bf1, bf0)
                            n_avg = mesh.face_normals[out_fids].mean(axis=0)
                            n_norm = float(np.linalg.norm(n_avg))
                            n_out = n_avg / n_norm if n_norm > 1e-6 else np.array([0.0, 0.0, -1.0])
                            out.append({
                                "code": "BORE_SIDEWALL_BLOWTHROUGH",
                                "severity": "CRITICAL",
                                "xyz_mm": [round(float(x), 2) for x in ctr],
                                "normal": [round(float(x), 3) for x in n_out],
                                "feature_size_mm": round(max(diam_est * 1.4, 5.0), 1),
                                "summary": (
                                    f"Mesh bore-to-fillet blowthrough (~Ø{diam_est:.1f} mm, arc={tot_l:.1f} mm, "
                                    f"non-planarity={nonplanarity:.2f} mm) — bore breaks through curved fillet/wall!"
                                ),
                                "fix_hint": "Move bore away from curved fillet/loft wall or reduce local fillet radius.",
                            })
    except Exception:
        pass
    return out[:6], suppressed


# ==============================================================================
# DETECTOR 3: FLOATING_OR_GAPPED_RIB_NUB (Floating fins, gapped ribs, tiny nubs!)
# ==============================================================================

def detect_floating_or_gapped_ribs(
    mesh: trimesh.Trimesh,
    is_sheetmetal: bool = False,
    expected_bodies: int = 1,
) -> List[Dict[str, Any]]:
    """Detect gapped ribs (thin wall floating 0.05-2.0 mm parallel to main body) and detached solid shells.

    Only flags DETACHED_FLOATING_BODY when disconnected mesh shells exceed `expected_bodies` (the intentional
    named body count in the .sc file), preventing false alarms on multi-part assembly/module files like Squid!
    """
    findings: List[Dict[str, Any]] = []

    # (A) True unintended disconnected shells inside a single body
    try:
        parts = mesh.split(only_watertight=False)
        real_parts = [p for p in parts if abs(float(p.volume)) > 0.5]
        if len(real_parts) > max(1, expected_bodies):
            real_parts.sort(key=lambda p: -abs(float(p.volume)))
            for idx, p in enumerate(real_parts[expected_bodies:expected_bodies + 3], 1):
                ctr = p.centroid
                findings.append({
                    "code": "DETACHED_FLOATING_BODY",
                    "severity": "CRITICAL",
                    "xyz_mm": [round(float(x), 2) for x in ctr],
                    "normal": [0.0, -0.7, 0.7],
                    "feature_size_mm": round(max(float(np.linalg.norm(p.extents)) * 0.6, 8.0), 1),
                    "summary": f"Detached floating sub-body #{idx} (vol={abs(p.volume):.1f} mm3, extents={np.round(p.extents,1).tolist()})!",
                })
    except Exception:
        pass

    if is_sheetmetal or len(mesh.faces) > 150000:
        return findings

    # (B) Multi-slice narrow air-gap detector: finds 2D cross-section islands separated by a tiny 0.08..1.8 mm gap
    # from the main solid body (classic gapped rib / floating gusset fin like user screenshot media_1797357549389!)
    try:
        bmin, bmax = mesh.bounds
        ext = bmax - bmin
        gap_hits: List[Tuple[float, np.ndarray, str]] = []
        for ax_idx, ax_name in ((2, "Z"), (0, "X"), (1, "Y")):
            if ext[ax_idx] < 12.0:
                continue
            normal = np.zeros(3)
            normal[ax_idx] = 1.0
            heights = np.linspace(bmin[ax_idx] + 0.08 * ext[ax_idx], bmax[ax_idx] - 0.08 * ext[ax_idx], 10)
            for h in heights:
                orig = np.zeros(3)
                orig[ax_idx] = float(h)
                sec = mesh.section(plane_origin=orig, plane_normal=normal)
                if sec is None:
                    continue
                p2d, to3d = sec.to_2D()
                polys = [p for p in p2d.polygons_full if p.area >= 1.5]
                if len(polys) < 2:
                    continue
                polys.sort(key=lambda p: -p.area)
                main_poly = polys[0]
                for sub in polys[1:]:
                    # Small thin rib/fin island (area 2..120 mm²) sitting perilously close (0.04..1.45 mm) to main body!
                    if not (2.0 <= sub.area <= 140.0):
                        continue
                    d_gap = float(main_poly.distance(sub))
                    if 0.04 <= d_gap <= 1.45:
                        # Check aspect ratio / narrowness of sub-island
                        mrr = sub.minimum_rotated_rectangle
                        coords = list(mrr.exterior.coords)
                        e1 = math.hypot(coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
                        e2 = math.hypot(coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
                        w_min, w_max = min(e1, e2), max(e1, e2)
                        if w_min <= 6.5 and (w_max / max(w_min, 0.1)) >= 1.6:
                            # Closest point on sub to main_poly -> 3D world coords
                            c2 = sub.centroid
                            p3 = (to3d @ np.array([c2.x, c2.y, 0.0, 1.0]))[:3]
                            gap_hits.append((d_gap, p3, f"{ax_name}={h:.1f} gap={d_gap:.2f}mm fin={w_min:.1f}x{w_max:.1f}mm"))
        # Cluster 3D gap hits so each real floating/gapped rib is reported once
        if gap_hits:
            gap_hits.sort(key=lambda t: t[0])
            clustered: List[Tuple[float, np.ndarray, str]] = []
            for g_d, p3, desc in gap_hits:
                if all(np.linalg.norm(p3 - c_p) > 10.0 for _, c_p, _ in clustered):
                    clustered.append((g_d, p3, desc))
            fc_tree_r = cKDTree(mesh.triangles_center)
            for g_d, p3, desc in clustered[:3]:
                n_out = _nearest_face_normal(mesh, p3, fc_tree_r)
                findings.append({
                    "code": "FLOATING_OR_GAPPED_RIB_NUB",
                    "severity": "FAIL" if g_d < 0.85 else "WARN",
                    "xyz_mm": [round(float(x), 2) for x in p3],
                    "normal": [round(float(x), 3) for x in n_out],
                    "feature_size_mm": 8.0,
                    "summary": f"Narrow rib/fin separated by {g_d:.2f} mm air gap from parent wall ({desc}) — check for unattached rib or clipping clearance!",
                })
    except ImportError as exc:
        print(f"  [WARN] 2D rib-gap slice check skipped (missing dependency): {exc}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"  [WARN] 2D rib-gap slice check error: {exc}", file=sys.stderr, flush=True)
    return findings


# ==============================================================================
# DETECTOR 4: UNFILLETED SHARP EDGE RATIO (Blocky raw-90-deg FDM CAD!)
# ==============================================================================

def detect_unfilleted_sharp_edges(
    mesh: trimesh.Trimesh,
    bed_face_str: str = "-Z",
    is_sheetmetal: bool = False,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Quantify unfilleted 80-100 deg sharp exposed exterior edges (excluding buildplate chamfer band)."""
    if is_sheetmetal or len(mesh.faces) == 0:
        return {"sharp_90_len_mm": 0.0, "total_feat_len_mm": 0.0, "sharp_ratio_pct": 0.0}, []
    bed_down, _ = _bed_axis_vector(bed_face_str)
    up = -bed_down
    h_min = float((mesh.vertices @ up).min())

    adj_edges = mesh.face_adjacency_edges
    adj_ang = np.degrees(mesh.face_adjacency_angles)
    adj_conv = mesh.face_adjacency_convex
    v0 = mesh.vertices[adj_edges[:, 0]]
    v1 = mesh.vertices[adj_edges[:, 1]]
    mids = 0.5 * (v0 + v1)
    lens = np.linalg.norm(v1 - v0, axis=1)
    mh = (mids @ up) - h_min

    # Exclude edges right on the buildplate perimeter (h <= 0.8 mm, where 0.5 mm chamfer lives)
    above_bed = mh > 0.85
    # Feature edges: convex edges >= 18 deg
    feat_mask = above_bed & adj_conv & (adj_ang >= 18.0)
    # Sharp 90-deg exterior edges: convex 78..105 deg with edge segment >= 0.8 mm
    sharp_mask = above_bed & adj_conv & (adj_ang >= 78.0) & (adj_ang <= 105.0) & (lens >= 0.8)

    tot_feat = float(lens[feat_mask].sum()) if np.any(feat_mask) else 0.0
    tot_sharp = float(lens[sharp_mask].sum()) if np.any(sharp_mask) else 0.0
    ratio = (100.0 * tot_sharp / tot_feat) if tot_feat > 1.0 else 0.0

    findings: List[Dict[str, Any]] = []
    if tot_sharp >= 160.0 and ratio >= 30.0:
        # Cluster sharpest long chains to find the ugliest unfilleted exterior corner
        s_idx = np.flatnonzero(sharp_mask)
        best_i = s_idx[int(np.argmax(lens[s_idx]))]
        pt = mids[best_i]
        f0, f1 = mesh.face_adjacency[best_i]
        n_out = mesh.face_normals[f0] + mesh.face_normals[f1]
        n_norm = float(np.linalg.norm(n_out))
        n_out = n_out / n_norm if n_norm > 1e-6 else np.array([0.5, -0.5, 0.7])
        findings.append({
            "code": "EXCESSIVE_SHARP_UNFILLETED_EDGES",
            "severity": "FAIL" if (tot_sharp >= 450.0 and ratio >= 50.0) else "WARN",
            "xyz_mm": [round(float(x), 2) for x in pt],
            "normal": [round(float(x), 3) for x in n_out],
            "feature_size_mm": 12.0,
            "summary": (
                f"Blocky raw FDM edges: {tot_sharp:.0f} mm of sharp 90-deg exterior edges "
                f"({ratio:.0f}% of feature edges above bed) — add rolling fillets!"
            ),
        })
    return {
        "sharp_90_len_mm": round(tot_sharp, 1),
        "total_feat_len_mm": round(tot_feat, 1),
        "sharp_ratio_pct": round(ratio, 1),
    }, findings


# ==============================================================================
# DETECTOR 5: SILLY_NOTCH_OR_CANTILEVER_NUB (Awkward step cut-ins & tiny box nubs)
# ==============================================================================

def detect_silly_notches_and_nubs(
    mesh: trimesh.Trimesh,
    is_sheetmetal: bool = False,
) -> List[Dict[str, Any]]:
    """Detect small boxy cantilevered nubs protruding from smooth/flat parent bodies (e.g. useless rib stubs)."""
    if is_sheetmetal or len(mesh.faces) == 0 or len(mesh.faces) > 180000:
        return []
    findings: List[Dict[str, Any]] = []
    try:
        # Look for tiny concave-rooted sharp-cornered box tabs/nubs (3+ orthogonal sharp convex edges
        # clustered within a 10 mm sphere around a short concave root edge on a smooth/planar parent).
        adj_edges = mesh.face_adjacency_edges
        adj_ang = np.degrees(mesh.face_adjacency_angles)
        adj_conv = mesh.face_adjacency_convex
        v0 = mesh.vertices[adj_edges[:, 0]]
        v1 = mesh.vertices[adj_edges[:, 1]]
        mids = 0.5 * (v0 + v1)
        lens = np.linalg.norm(v1 - v0, axis=1)

        # Short sharp concave root edges (length 1.5..14 mm, angle 72..125 deg)
        root_mask = (~adj_conv) & (adj_ang >= 72.0) & (adj_ang <= 125.0) & (lens >= 1.5) & (lens <= 14.0)
        # Short sharp convex tip edges (length 1.2..11 mm, angle 78..105 deg)
        tip_mask = adj_conv & (adj_ang >= 78.0) & (adj_ang <= 105.0) & (lens >= 1.2) & (lens <= 11.0)
        r_idx = np.flatnonzero(root_mask)
        t_idx = np.flatnonzero(tip_mask)
        if r_idx.size < 2 or t_idx.size < 3:
            return []

        tip_tree = cKDTree(mids[t_idx])
        fc_tree = cKDTree(mesh.triangles_center)
        seen: List[np.ndarray] = []
        for ri in r_idx:
            pt = mids[ri]
            near_tips = tip_tree.query_ball_point(pt, r=7.5)
            if len(near_tips) < 4:
                continue
            tip_pts = mids[t_idx[near_tips]]
            span = float(np.linalg.norm(tip_pts.max(axis=0) - tip_pts.min(axis=0)))
            # Compact small protruding nub / boxy step notch (span 2.5..12 mm with dense unfilleted 90-deg edges)
            if 2.5 <= span <= 12.0:
                if any(np.linalg.norm(pt - s) < 12.0 for s in seen):
                    continue
                seen.append(pt)
                n_out = _nearest_face_normal(mesh, pt, fc_tree)
                findings.append({
                    "code": "SILLY_NOTCH_OR_CANTILEVER_NUB",
                    "severity": "WARN",
                    "xyz_mm": [round(float(x), 2) for x in pt],
                    "normal": [round(float(x), 3) for x in n_out],
                    "feature_size_mm": round(max(span * 1.2, 6.0), 1),
                    "summary": (
                        f"Compact sharp-edged nub or stepped cut-in (span={span:.1f} mm, {len(near_tips)} unfilleted 90-deg edges) — "
                        f"inspect macro for useless rib stub or awkward notch!"
                    ),
                    "fix_hint": "Delete unnecessary box nub/step cut-in or blend smoothly into parent loft with rolling fillets.",
                })
                if len(findings) >= 2:
                    break
    except ImportError as exc:
        print(f"  [WARN] 2D rib-gap slice check skipped (missing dependency): {exc}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"  [WARN] 2D rib-gap slice check error: {exc}", file=sys.stderr, flush=True)
    return findings


def render_aesthetic_ortho_sheet(
    sc_path: Path,
    mesh: trimesh.Trimesh,
    part_report: Dict[str, Any],
    out_png: Path,
    *,
    tile_w: int = 640,
    tile_h: int = 480,
    body_names: Optional[Sequence[str]] = None,
) -> Path:
    """Render a 2x2 studio-clay orthographic silhouette sheet (Front, Side, Top, Underside) for Vision Critic aesthetics."""
    bmin, bmax = mesh.bounds
    ctr = (0.5 * (bmin + bmax)).tolist()
    diag = float(np.linalg.norm(bmax - bmin))
    dist = max(65.0, diag * 1.48)
    views = [
        ("ORTHO FRONT (-Y)",      {"target": ctr, "yaw": -math.pi / 2.0, "pitch": 0.04,  "distance": dist}),
        ("ORTHO RIGHT SIDE (+X)", {"target": ctr, "yaw": 0.0,            "pitch": 0.04,  "distance": dist}),
        ("ORTHO TOP (+Z)",        {"target": ctr, "yaw": -math.pi / 2.0, "pitch": 1.48,  "distance": dist}),
        ("ORTHO UNDERSIDE (-Z)",  {"target": ctr, "yaw": -math.pi / 2.0, "pitch": -1.48, "distance": dist}),
    ]
    clay_cmds: List[SC.Cmd] = []
    if body_names:
        clay_cmds.append(SC.assign_appearance(color=[156, 166, 178], bodies=list(body_names)))
    else:
        try:
            ev_c = SC.eval_design(sc_path)
            bnames = [b["name"] for b in ev_c.get("bodies", [])]
            if bnames:
                clay_cmds.append(SC.assign_appearance(color=[156, 166, 178], bodies=bnames))
        except Exception:
            pass
    tiles: List[Image.Image] = []
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        for idx, (lbl, cam) in enumerate(views):
            tp = td_p / f"o_{idx}.png"
            try:
                SC.snapshot_cad(sc_path, tp, commands=clay_cmds or None, camera=cam, width=tile_w, height=tile_h, quality="fine", no_grid=True, no_axes=True, timeout=90)
                im = Image.open(tp).convert("RGB")
            except Exception as e:
                im = Image.new("RGB", (tile_w, tile_h), C_PANEL)
                ImageDraw.Draw(im).text((16, tile_h // 2), f"Render err: {str(e)[:60]}", fill=C_RED, font=_load_font(13))
            d = ImageDraw.Draw(im)
            d.rectangle([(0, 0), (tile_w, 26)], fill=(18, 18, 18))
            d.rectangle([(0, 0), (5, 26)], fill=C_ORANGE)
            d.text((12, 5), lbl, fill=C_TEXT, font=_load_font(13, bold=True))
            tiles.append(im)

    pad, hdr = 8, 52
    sheet = Image.new("RGB", (2 * tile_w + 3 * pad, hdr + 2 * tile_h + 3 * pad), C_BG)
    sd = ImageDraw.Draw(sheet)
    sd.rectangle([(0, 0), (sheet.width, hdr)], fill=C_HDR)
    sd.rectangle([(0, hdr - 2), (sheet.width, hdr)], fill=C_ORANGE)
    sd.text((14, 8), f"AESTHETIC SILHOUETTE ORTHO SHEET: {sc_path.name}", fill=C_TEXT, font=_load_font(16, bold=True))
    m = part_report["metrics"]
    sd.text((14, 30), f"Process={part_report.get('process','fdm').upper()} | Extents={m['extents_mm']} mm | Vol={m['volume_cm3']} cm3 | Check silhouette taper, silly cut-ins, bulky flanges & transitions", fill=C_MUTED, font=_load_font(12))
    for idx, im in enumerate(tiles):
        r_i, c_i = divmod(idx, 2)
        x0 = pad + c_i * (tile_w + pad)
        y0 = hdr + pad + r_i * (tile_h + pad)
        sd.rectangle([(x0 - 1, y0 - 1), (x0 + tile_w, y0 + tile_h)], outline=C_BORDER, width=1)
        sheet.paste(im, (x0, y0))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_png, optimize=True)
    return out_png


# ==============================================================================
# EXISTING VERIMENT INTEGRATIONS (agcad-dfm + thin_wall_audit + seam_protrusion)
# ==============================================================================

def run_agcad_dfm_parse(
    sc_path: Path,
    *,
    fallback_xyz: Optional[Sequence[float]] = None,
) -> Tuple[str, Dict[str, int], List[Dict[str, Any]]]:
    """Run agcad-dfm and parse best FDM orientation, counts, and structured findings (preserving non-XYZ findings)."""
    fb_xyz = [round(float(x), 2) for x in (fallback_xyz if fallback_xyz is not None else (0.0, 0.0, 0.0))]
    if not AGCAD_DFM_EXE.exists():
        return (
            "-Z",
            {"CRIT": 0, "FAIL": 0, "WARN": 1, "unverified": True},
            [{"severity": "WARN", "code": "UNVERIFIED_DFM", "xyz_mm": fb_xyz, "message": f"agcad-dfm binary not found at {AGCAD_DFM_EXE}; B-Rep DFM lint unverified"}],
        )
    try:
        r = subprocess.run([str(AGCAD_DFM_EXE), str(sc_path), "--no-fail-exit"], capture_output=True, text=True, timeout=75)
        out = r.stdout + "\n" + r.stderr
    except subprocess.TimeoutExpired:
        return (
            "-Z",
            {"CRIT": 0, "FAIL": 0, "WARN": 1, "unverified": True},
            [{"severity": "WARN", "code": "UNVERIFIED_DFM", "xyz_mm": fb_xyz, "message": f"agcad-dfm timed out after 75s on {sc_path.name}; B-Rep DFM lint unverified"}],
        )
    except OSError as exc:
        return (
            "-Z",
            {"CRIT": 0, "FAIL": 0, "WARN": 1, "unverified": True},
            [{"severity": "WARN", "code": "UNVERIFIED_DFM", "xyz_mm": fb_xyz, "message": f"agcad-dfm launch error: {exc}"}],
        )
    bed_face = "-Z"
    m_bed = re.search(r"C4 FDM:\s*([+-][XYZ][^|]*)", out)
    if m_bed:
        bed_face = m_bed.group(1).strip()
    counts: Dict[str, Any] = {"CRIT": 0, "FAIL": 0, "WARN": 0}
    m_cnt = re.search(r"CRIT=(\d+)\s+FAIL=(\d+)\s+WARN=(\d+)", out)
    if m_cnt:
        counts = {"CRIT": int(m_cnt.group(1)), "FAIL": int(m_cnt.group(2)), "WARN": int(m_cnt.group(3))}

    parsed: List[Dict[str, Any]] = []
    for ln in out.splitlines():
        m = re.search(r"!\s*\[\s*(CRITICAL|FAIL|WARN)\s*\]\s+(\S+)\s+(.*)", ln)
        if not m:
            continue
        sev, code, msg = m.group(1), m.group(2), m.group(3).strip()
        m_xyz = re.search(r"at\s*\(\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*,\s*([-0-9.]+)\s*\)", msg)
        xyz = [float(m_xyz.group(1)), float(m_xyz.group(2)), float(m_xyz.group(3))] if m_xyz else list(fb_xyz)
        parsed.append({"severity": sev, "code": code, "xyz_mm": xyz, "message": msg, "xyz_inferred": m_xyz is None})
    return bed_face, counts, parsed


# ==============================================================================
# VISIBILITY-PROBED VULKAN GPU CAMERA AIMING + CONTACT SHEET RENDERER
# ==============================================================================

def _pick_unoccluded_camera(
    mesh: trimesh.Trimesh,
    pt: np.ndarray,
    n_hint: np.ndarray,
    dist: float,
) -> Dict[str, Any]:
    """Probe 13 hemisphere directions around n_hint using raycasting so the macro camera is NEVER occluded!"""
    n = np.asarray(n_hint, dtype=float)
    nn = float(np.linalg.norm(n))
    if nn < 1e-6:
        n = np.array([0.55, -0.55, 0.62])
    else:
        n = n / nn

    # Build orthonormal frame (u, v, n)
    ref = np.array([0.0, 0.0, 1.0]) if abs(n[2]) < 0.85 else np.array([1.0, 0.0, 0.0])
    u = np.cross(ref, n)
    u /= max(float(np.linalg.norm(u)), 1e-9)
    v = np.cross(n, u)

    # Prefer slight 22-deg off-normal angle so specular highlights & fillet curvature pop!
    cands: List[Tuple[float, np.ndarray]] = []
    for tilt_deg, pref_bonus in [(22.0, 1.0), (0.0, 0.85), (42.0, 0.72), (62.0, 0.45)]:
        tr = math.radians(tilt_deg)
        if tilt_deg == 0.0:
            cands.append((pref_bonus, n))
        else:
            for az_deg in (35.0, 145.0, 225.0, 315.0):
                ar = math.radians(az_deg)
                d = math.cos(tr) * n + math.sin(tr) * (math.cos(ar) * u + math.sin(ar) * v)
                d /= max(float(np.linalg.norm(d)), 1e-9)
                cands.append((pref_bonus, d))

    best_d = cands[0][1]
    best_score = -1e9
    try:
        # Fast zero-dependency vectorized Moller-Trumbore visibility probe (no rtree/pyembree required!)
        # Subsample large meshes to <= 25k tris for ~4 ms hemisphere check
        faces = mesh.faces
        if len(faces) > 25000:
            step = max(1, len(faces) // 25000)
            faces = faces[::step]
        v0 = mesh.vertices[faces[:, 0]]
        e1 = mesh.vertices[faces[:, 1]] - v0
        e2 = mesh.vertices[faces[:, 2]] - v0
        for bonus, d in cands:
            orig = pt + 0.45 * d
            h = np.cross(np.broadcast_to(d, e2.shape), e2)
            a = np.einsum("ij,ij->i", e1, h)
            mask = np.abs(a) > 1e-8
            f = np.zeros_like(a)
            f[mask] = 1.0 / a[mask]
            s = orig - v0
            u_b = f * np.einsum("ij,ij->i", s, h)
            q = np.cross(s, e1)
            v_b = f * np.einsum("ij,ij->i", np.broadcast_to(d, q.shape), q)
            t = f * np.einsum("ij,ij->i", e2, q)
            hit = mask & (u_b >= 0.0) & (u_b <= 1.0) & (v_b >= 0.0) & (u_b + v_b <= 1.0) & (t > 0.25) & (t < dist * 0.95)
            if np.any(hit):
                min_t = float(t[hit].min())
                clear = (min_t / max(dist, 1.0)) * 0.4
            else:
                clear = 1.0
            gimbal_pen = 0.25 if abs(d[2]) > 0.94 else 0.0
            score = clear * 10.0 + bonus - gimbal_pen
            if score > best_score:
                best_score = score
                best_d = d
    except Exception:
        pass

    yaw = float(math.atan2(best_d[1], best_d[0]))
    pitch = float(math.asin(max(-0.90, min(0.90, float(best_d[2])))))
    return {
        "target": [round(float(pt[0]), 3), round(float(pt[1]), 3), round(float(pt[2]), 3)],
        "yaw": round(yaw, 4),
        "pitch": round(pitch, 4),
        "distance": round(float(dist), 2),
    }


def render_qa_contact_sheet(
    sc_path: Path,
    mesh: trimesh.Trimesh,
    part_report: Dict[str, Any],
    out_png: Path,
    *,
    max_macros: int = 3,
    tile_w: int = 640,
    tile_h: int = 480,
    body_names: Optional[Sequence[str]] = None,
) -> Path:
    """Render 3 standalone full-part angles + up to `max_macros` auto-aimed Vulkan GPU pathology zooms."""
    bmin, bmax = mesh.bounds
    ctr = (0.5 * (bmin + bmax)).tolist()
    diag = float(np.linalg.norm(bmax - bmin))
    dist_full = max(65.0, diag * 1.45)

    # Top row: 3 full-part angles covering top, front, rear, and hidden underside!
    full_views = [
        ("FULL FRONT-TOP 3/4",    {"target": ctr, "yaw": -2.35, "pitch": +0.38, "distance": dist_full}, C_ORANGE),
        ("FULL REAR-UNDER 3/4",   {"target": ctr, "yaw": +0.78, "pitch": -0.45, "distance": dist_full}, C_ORANGE),
        ("FULL SIDE / OPPOSITE",  {"target": ctr, "yaw": -0.78, "pitch": +0.28, "distance": dist_full}, C_ORANGE),
    ]

    # Bottom row: up to max_macros auto-aimed visibility-verified pathology zooms!
    # Deduplicate findings spatially (>= 8 mm apart) so macros cover distinct hotspots!
    macro_picks: List[Dict[str, Any]] = []
    for f in part_report["findings"]:
        pt = np.array(f["xyz_mm"], dtype=float)
        if all(np.linalg.norm(pt - np.array(m["xyz_mm"])) >= 8.0 for m in macro_picks):
            macro_picks.append(f)
        if len(macro_picks) >= max_macros:
            break

    # If part has fewer than max_macros findings, fill bottom row with close-up underside / corner / top detail views!
    fallback_views = [
        ("DETAIL: UNDERSIDE / BED", {"target": [ctr[0], ctr[1], float(bmin[2] + 0.15 * (bmax[2] - bmin[2]))], "yaw": -2.1, "pitch": -0.55, "distance": max(45.0, diag * 0.72)}, C_MUTED),
        ("DETAIL: TOP / MATING",    {"target": [ctr[0], ctr[1], float(bmax[2] - 0.15 * (bmax[2] - bmin[2]))], "yaw": +0.75, "pitch": +0.62, "distance": max(45.0, diag * 0.72)}, C_MUTED),
        ("DETAIL: END / CORNER",    {"target": [float(bmin[0] + 0.25 * (bmax[0] - bmin[0])), float(bmin[1] + 0.25 * (bmax[1] - bmin[1])), ctr[2]], "yaw": -2.6, "pitch": +0.18, "distance": max(45.0, diag * 0.65)}, C_MUTED),
    ]

    macro_views: List[Tuple[str, Dict[str, Any], Tuple[int, int, int], bool]] = []
    for idx, f in enumerate(macro_picks, 1):
        pt = np.array(f["xyz_mm"], dtype=float)
        n_hint = np.array(f.get("normal", [0.5, -0.5, 0.7]), dtype=float)
        fsize = float(f.get("feature_size_mm", 8.0))
        mdist = max(28.0, min(72.0, fsize * 5.2))
        cam = _pick_unoccluded_camera(mesh, pt, n_hint, mdist)
        lbl = f"MACRO #{idx} [{f['severity']}] {f['code']}"
        col = SEV_COLOR.get(f["severity"], C_ORANGE)
        macro_views.append((lbl, cam, col, True))
    while len(macro_views) < 3:
        fb = fallback_views[len(macro_views)]
        macro_views.append((fb[0], fb[1], fb[2], False))

    all_views = [(l, c, col, False) for (l, c, col) in full_views] + macro_views

    # High-contrast neutral studio clay override so dark PA-CF edges, hole blowthroughs & fillets pop cleanly!
    clay_cmds: List[SC.Cmd] = []
    if body_names:
        clay_cmds.append(SC.assign_appearance(color=[150, 160, 172], bodies=list(body_names)))
    else:
        try:
            ev_c = SC.eval_design(sc_path)
            bnames = [b["name"] for b in ev_c.get("bodies", [])]
            if bnames:
                clay_cmds.append(SC.assign_appearance(color=[150, 160, 172], bodies=bnames))
        except Exception:
            pass
    tiles: List[Image.Image] = []
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        for idx, (lbl, cam, col, draw_reticle) in enumerate(all_views):
            tp = td_p / f"t_{idx}.png"
            try:
                SC.snapshot_cad(sc_path, tp, commands=clay_cmds or None, camera=cam, width=tile_w, height=tile_h, quality="fine", no_grid=True, no_axes=True, timeout=90)
                im = Image.open(tp).convert("RGB")
            except Exception as e:
                im = Image.new("RGB", (tile_w, tile_h), C_PANEL)
                d_err = ImageDraw.Draw(im)
                d_err.text((16, tile_h // 2), f"Render err: {str(e)[:60]}", fill=C_RED, font=_load_font(13))
            draw = ImageDraw.Draw(im)
            # Subtle orange target reticle at center of pathology macro tile!
            if draw_reticle:
                cx, cy = tile_w // 2, tile_h // 2
                r_ret = 16
                draw.ellipse([(cx - r_ret, cy - r_ret), (cx + r_ret, cy + r_ret)], outline=col, width=2)
                draw.line([(cx - r_ret - 7, cy), (cx - r_ret + 4, cy)], fill=col, width=2)
                draw.line([(cx + r_ret - 4, cy), (cx + r_ret + 7, cy)], fill=col, width=2)
                draw.line([(cx, cy - r_ret - 7), (cx, cy - r_ret + 4)], fill=col, width=2)
                draw.line([(cx, cy + r_ret - 4), (cx, cy + r_ret + 7)], fill=col, width=2)
            # Crisp dark title bar overlay
            f_lbl = _load_font(13, bold=True)
            draw.rectangle([(0, 0), (tile_w, 26)], fill=(18, 18, 18))
            draw.rectangle([(0, 0), (5, 26)], fill=col)
            draw.text((12, 5), lbl[:62], fill=C_TEXT, font=f_lbl)
            tiles.append(im)

    pad = 8
    hdr = 64
    ftr = 18 * min(len(part_report["findings"]), 6) + 18
    cols = 3
    rows = 2
    sheet_w = cols * tile_w + (cols + 1) * pad
    sheet_h = hdr + rows * tile_h + (rows + 1) * pad + ftr
    sheet = Image.new("RGB", (sheet_w, sheet_h), C_BG)
    sd = ImageDraw.Draw(sheet)

    # Header bar
    sd.rectangle([(0, 0), (sheet_w, hdr)], fill=C_HDR)
    sd.line([(0, hdr), (sheet_w, hdr)], fill=C_ORANGE, width=2)
    f_h1 = _load_font(20, bold=True)
    f_sub = _load_font(13, bold=False)

    verdict = part_report["verdict"]
    v_col = C_RED if verdict == "CRITICAL" else (C_ORANGE if verdict == "FAIL" else (C_AMBER if verdict == "WARN" else C_GREEN))
    sd.text((14, 8), f"VISUAL GEOMETRY QA: {sc_path.name}", fill=C_TEXT, font=f_h1)
    m = part_report["metrics"]
    sub_txt = (
        f"Score={part_report['pathology_score']}  |  Bed={m['bed_face']}  |  MinWall={m['min_wall_mm']:.2f}mm  |  "
        f"Knife={m['knife_edge_mm']:.1f}mm  |  Sharp90={m['sharp_90_len_mm']:.0f}mm ({m['sharp_ratio_pct']:.0f}%)  |  "
        f"DFM C/F/W={m['dfm_counts']['CRIT']}/{m['dfm_counts']['FAIL']}/{m['dfm_counts']['WARN']}"
    )
    sd.text((14, 37), sub_txt, fill=C_MUTED, font=f_sub)
    sd.rectangle([(sheet_w - 135, 14), (sheet_w - 14, 48)], fill=v_col)
    sd.text((sheet_w - 122, 20), f" {verdict} ", fill=(12, 12, 12), font=_load_font(17, bold=True))

    # Paste 2x3 tiles
    for idx, im in enumerate(tiles):
        r_i, c_i = divmod(idx, cols)
        x0 = pad + c_i * (tile_w + pad)
        y0 = hdr + pad + r_i * (tile_h + pad)
        sd.rectangle([(x0 - 1, y0 - 1), (x0 + tile_w, y0 + tile_h)], outline=C_BORDER, width=1)
        sheet.paste(im, (x0, y0))

    # Footer listing top 6 findings with exact XYZ
    fy = hdr + rows * tile_h + (rows + 1) * pad + 4
    f_ft = _load_font(12, bold=False)
    if not part_report["findings"]:
        sd.text((14, fy), "0 deterministic pathologies detected — visually verify 3 full-part + 3 detail tiles above.", fill=C_GREEN, font=f_ft)
    else:
        for i, f in enumerate(part_report["findings"][:6], 1):
            col = SEV_COLOR.get(f["severity"], C_MUTED)
            xyz = f["xyz_mm"]
            line = f"#{i} [{f['severity']:8s}] {f['code']:30s} @ ({xyz[0]:6.1f}, {xyz[1]:6.1f}, {xyz[2]:6.1f})  {f['summary'][:110]}"
            sd.text((14, fy + (i - 1) * 18), line, fill=col, font=f_ft)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_png, optimize=True)
    return out_png


# ==============================================================================
# PART AUDIT ORCHESTRATOR
# ==============================================================================

def classify_part_process(sc_path: Path, project_root: Optional[Path] = None) -> str:
    """Classify part manufacturing process: 'sheetmetal' | 'cnc' | 'fdm'."""
    nm = sc_path.stem.lower()
    if any(k in nm for k in ("_scs_", "sheetmetal", "sheet_metal", "bend_al")):
        return "sheetmetal"
    if any(k in nm for k in ("_cnc_", "machined", "billet", "plate_al", "bracket_al")):
        return "cnc"
    # Optional metadata lookup in system.yaml if available
    if project_root is not None:
        sy = project_root / "system.yaml"
        if sy.exists():
            try:
                txt = sy.read_text(encoding="utf-8", errors="ignore")
                m = re.search(rf"{re.escape(sc_path.stem)}[^\n]*\n(?:[ \t]+[^\n]*\n){{0,6}}", txt)
                if m:
                    blk = m.group(0).lower()
                    if any(k in blk for k in ("sendcutsend", "sheet_metal", "sheetmetal", "laser_cut", "5052")):
                        return "sheetmetal"
                    if any(k in blk for k in ("cnc", "6061", "7075", "milled", "turned")):
                        return "cnc"
            except Exception:
                pass
    return "fdm"


def audit_single_part(
    sc_path: Path,
    stl_cache_dir: Path,
    sheet_out_dir: Path,
    *,
    render_sheet: bool = True,
    render_aesthetic: bool = False,
    run_dfm: bool = True,
    waive_flat_ceilings: bool = False,
    project_root: Optional[Path] = None,
    existing_stl_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    t0 = time.time()
    stem = sc_path.stem
    process = classify_part_process(sc_path, project_root=project_root)
    is_sm = process in ("sheetmetal", "cnc")

    # 1. Obtain content-hashed cached STL (use existing if newer than .sc, else env_core.stl_cache!)
    stl_path = None
    if existing_stl_dir is not None:
        cand = existing_stl_dir / f"{stem}.stl"
        if cand.exists() and cand.stat().st_mtime >= sc_path.stat().st_mtime:
            stl_path = cand
    if stl_path is None:
        from env_core.stl_cache import file_content_sha256

        stl_cache_dir.mkdir(parents=True, exist_ok=True)
        sc_sha = file_content_sha256(sc_path)[:16]
        stl_path = stl_cache_dir / f"{stem}_{sc_sha}.stl"
        if not stl_path.exists():
            SC.run_script([], in_file=sc_path, out_files=[stl_path], timeout=120)

    loaded = trimesh.load(str(stl_path), force="mesh")
    if isinstance(loaded, trimesh.Scene):
        geoms = list(loaded.geometry.values())
        mesh = trimesh.util.concatenate(geoms) if geoms else trimesh.Trimesh()
    else:
        mesh = loaded

    fallback_ctr = (
        [float(x) for x in (0.5 * (mesh.bounds[0] + mesh.bounds[1]))]
        if (isinstance(mesh, trimesh.Trimesh) and len(mesh.faces) > 0 and mesh.bounds is not None)
        else [0.0, 0.0, 0.0]
    )

    # 2. Run agcad-dfm (B-Rep) — skip FDM linter for sheet-metal/CNC parts
    bed_face, dfm_counts, dfm_findings = (
        run_agcad_dfm_parse(sc_path, fallback_xyz=fallback_ctr)
        if (run_dfm and not is_sm)
        else ("N/A" if is_sm else "-Z", {"CRIT": 0, "FAIL": 0, "WARN": 0}, [])
    )

    # 3. Run Veriment thin_wall_audit (process-aware!) & seam_protrusion_audit.audit_mesh_transitions
    tw_pol = dict(TWA.DEFAULT_POLICY)
    if is_sm or waive_flat_ceilings:
        tw_pol["check_flat_ceilings"] = False
    tw_res = TWA.analyze_mesh(mesh, stem, policy=tw_pol)
    tr_res = SPA.audit_mesh_transitions(mesh)

    # 4. Single eval_design call reused for body count AND contact-sheet clay appearance!
    body_names: List[str] = []
    try:
        ev_b = SC.eval_design(sc_path)
        body_names = [str(b["name"]) for b in ev_b.get("bodies", []) if b.get("name")]
    except Exception:
        pass
    exp_bodies = max(1, len(body_names))
    f_bed_fil = detect_buildplate_fillet_overhangs(mesh, bed_face, is_sheetmetal=is_sm)
    f_blow, suppressed_fps = detect_bore_sidewall_blowthrough(mesh, dfm_findings)
    f_ribs = detect_floating_or_gapped_ribs(mesh, is_sheetmetal=is_sm, expected_bodies=exp_bodies)
    sharp_stats, f_sharp = detect_unfilleted_sharp_edges(mesh, bed_face, is_sheetmetal=is_sm)
    f_nubs = detect_silly_notches_and_nubs(mesh, is_sheetmetal=is_sm)

    # 5. Merge ALL findings into a single unified, ranked, XYZ-tagged list!
    fc_tree = cKDTree(mesh.triangles_center) if len(mesh.faces) else None
    all_findings: List[Dict[str, Any]] = []
    all_findings.extend(f_blow)
    all_findings.extend(f_bed_fil)
    all_findings.extend(f_ribs)
    all_findings.extend(f_nubs)

    # Add knife-edge & critical/fail thin-wall hotspots from thin_wall_audit
    for hs in tw_res.get("knife_edge_hotspots", [])[:3]:
        pt = np.array(hs["xyz_mm"], dtype=float)
        n_out = _nearest_face_normal(mesh, pt, fc_tree)
        all_findings.append({
            "code": "KNIFE_EDGE_BLADE",
            "severity": "CRITICAL" if hs["min_val"] < 25.0 else "FAIL",
            "xyz_mm": [round(float(x), 2) for x in pt],
            "normal": [round(float(x), 3) for x in n_out],
            "feature_size_mm": 6.0,
            "summary": f"Razor knife-edge ({hs['min_val']:.1f} deg dihedral, {hs['count']} sharp edges)!",
        })
    for hs in tw_res.get("thin_wall_hotspots", [])[:2]:
        if hs["min_val"] <= (0.95 if is_sm else 1.505) and (
            int(tw_res.get("thin_samples", {}).get("crit_count", 0)) > 0
            or int(tw_res.get("thin_samples", {}).get("fail_count", 0)) >= 5
            or hs["min_val"] < (0.95 if is_sm else 1.48)
        ):
            pt = np.array(hs["xyz_mm"], dtype=float)
            n_out = _nearest_face_normal(mesh, pt, fc_tree)
            all_findings.append({
                "code": "THIN_WALL_HOTSPOT",
                "severity": "CRITICAL" if hs["min_val"] < 0.80 else "FAIL",
                "xyz_mm": [round(float(x), 2) for x in pt],
                "normal": [round(float(x), 3) for x in n_out],
                "feature_size_mm": 6.0,
                "summary": f"Thin wall {hs['min_val']:.2f} mm ({hs['count']} samples)!",
                "fix_hint": "Thicken local wall/web to >= 1.65 mm (>= 4 FDM perimeters) so thin_wall_audit hits 0 fail samples.",
            })

    # Add transition anomalies from seam_protrusion_audit
    for key, code, sev in [
        ("misaligned_step_crescents", "MISALIGNED_STEP_CRESCENT", "FAIL"),
        ("acute_grazing_pinches", "ACUTE_GRAZING_PINCH", "FAIL"),
        ("choppy_sliver_patches", "CHOPPY_SLIVER_PATCH", "WARN"),
        ("sharp_unfilleted_roots", "SHARP_UNFILLETED_ROOT", "WARN"),
    ]:
        items = tr_res.get(key, []) or []
        for it in items[:2]:
            xyz = it.get("ctr") or it.get("xyz_mm") or it.get("center_mm")
            if not xyz:
                continue
            pt = np.array(xyz, dtype=float)
            n_out = _nearest_face_normal(mesh, pt, fc_tree)
            detail_bits = []
            if "len_mm" in it:
                detail_bits.append(f"len={it['len_mm']:.1f}mm")
            if "area_mm2" in it:
                detail_bits.append(f"area={it['area_mm2']:.1f}mm2")
            if "min_conc_deg" in it:
                detail_bits.append(f"ang={it['min_conc_deg']:.1f}deg")
            elif "min_ang_deg" in it:
                detail_bits.append(f"ang={it['min_ang_deg']:.1f}deg")
            all_findings.append({
                "code": code,
                "severity": sev,
                "xyz_mm": [round(float(x), 2) for x in pt],
                "normal": [round(float(x), 3) for x in n_out],
                "feature_size_mm": 7.5,
                "summary": f"{code} ({', '.join(detail_bits)})",
            })

    # Add agcad-dfm partial fillet breaks, sliver steps & unverified DFM notices
    for df in dfm_findings:
        if df["code"] in (
            "INCONSISTENT_PARTIAL_FILLET",
            "SLIVER_STEP_ARTIFACT",
            "UNFILLETED_INTERIOR_CORNER",
            "CHAMFER_CHAIN_BREAK",
            "UNVERIFIED_DFM",
        ):
            pt = np.array(df["xyz_mm"], dtype=float)
            if df["code"] != "UNVERIFIED_DFM" and any(np.linalg.norm(pt - np.array(x["xyz_mm"])) < 4.5 for x in all_findings):
                continue
            n_out = _nearest_face_normal(mesh, pt, fc_tree)
            all_findings.append({
                "code": df["code"],
                "severity": df["severity"],
                "xyz_mm": [round(float(x), 2) for x in pt],
                "normal": [round(float(x), 3) for x in n_out],
                "feature_size_mm": 6.5,
                "summary": df["message"][:160],
            })

    all_findings.extend(f_sharp)
    all_findings.sort(key=lambda f: (SEV_RANK.get(f["severity"], 9), f["code"]))

    # Compute pathology score for priority sorting
    score = sum(
        30 if f["severity"] == "CRITICAL" else (10 if f["severity"] in ("FAIL", "MAJOR") else 3)
        for f in all_findings
    )
    if any(f["severity"] == "CRITICAL" for f in all_findings):
        verdict = "CRITICAL"
    elif any(f["severity"] in ("FAIL", "MAJOR") for f in all_findings):
        verdict = "FAIL"
    elif all_findings:
        verdict = "WARN"
    else:
        verdict = "PASS"

    # Hard-blocker gate decision for unsupervised retry loops (separates hard CAD bugs from polish warnings!)
    hard_blocker_codes = {
        "BORE_SIDEWALL_BLOWTHROUGH", "HOLE_BREACHED", "THIN_HOLE_WALL",
        "DETACHED_FLOATING_BODY", "BUILDPLATE_FILLET_OVERHANG",
        "KNIFE_EDGE_BLADE", "THIN_WALL_HOTSPOT", "FLOATING_OR_GAPPED_RIB_NUB",
    }
    has_hard_blocker = any(
        (f["severity"] == "CRITICAL") or (f["severity"] == "FAIL" and f["code"] in hard_blocker_codes)
        for f in all_findings
    )
    if has_hard_blocker:
        gate_decision = "RETRY_REQUIRED"
    elif verdict == "PASS":
        gate_decision = "PASS"
    else:
        gate_decision = "NEEDS_VISION_REVIEW"

    report: Dict[str, Any] = {
        "part": stem,
        "sc_file": str(sc_path),
        "stl_file": str(stl_path),
        "process": process,
        "is_sheetmetal": is_sm,
        "verdict": verdict,
        "gate_decision": gate_decision,
        "pathology_score": score,
        "metrics": {
            "watertight": bool(mesh.is_watertight),
            "triangles": int(len(mesh.faces)),
            "volume_cm3": round(abs(float(mesh.volume)) / 1000.0, 2),
            "extents_mm": [round(float(x), 1) for x in mesh.extents],
            "bed_face": bed_face,
            "min_wall_mm": round(float(tw_res.get("min_wall_mm") if tw_res.get("min_wall_mm") is not None else 99.0), 3),
            "thin_crit": int(tw_res.get("thin_samples", {}).get("crit_count", 0)),
            "thin_fail": int(tw_res.get("thin_samples", {}).get("fail_count", 0)),
            "knife_edge_mm": round(float(tw_res.get("knife_edge_total_len_mm", 0.0)), 1),
            "flat_ceiling_mm2": round(float(tw_res.get("flat_ceiling_area_mm2", 0.0)), 1),
            "dfm_counts": dfm_counts,
            **sharp_stats,
        },
        "findings": all_findings,
        "suppressed_false_positives": suppressed_fps,
        "elapsed_s": round(time.time() - t0, 1),
    }

    if render_sheet:
        sheet_p = sheet_out_dir / f"qa_{stem}.png"
        render_qa_contact_sheet(sc_path, mesh, report, sheet_p, body_names=body_names)
        report["contact_sheet_png"] = str(sheet_p)
    if render_aesthetic:
        ortho_p = sheet_out_dir / f"qa_ortho_{stem}.png"
        render_aesthetic_ortho_sheet(sc_path, mesh, report, ortho_p, body_names=body_names)
        report["aesthetic_sheet_png"] = str(ortho_p)

    return report


def _load_project_ignore_patterns(project_root: Path) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Read optional `mechanical.visual_qa.ignore_patterns` and `thin_wall_policy.ignore_prefixes` from `system.yaml`."""
    sy = project_root / "system.yaml"
    if not sy.exists():
        return (), ()
    try:
        import yaml

        data = yaml.safe_load(sy.read_text(encoding="utf-8")) or {}
        mech = data.get("mechanical") or {}
        vqa = mech.get("visual_qa") or {}
        twp = mech.get("thin_wall_policy") or {}
        ign_pat = tuple(str(x) for x in (vqa.get("ignore_patterns") or ()) if str(x).strip())
        ign_pre = tuple(str(x) for x in (twp.get("ignore_prefixes") or ()) if str(x).strip())
        return ign_pat, ign_pre
    except Exception:
        return (), ()


def discover_project_parts(
    project_root: Path,
    include_prefixes: Sequence[str] = ("01_", "02_"),
    ignore_patterns: Optional[Sequence[str]] = None,
) -> List[Path]:
    """Discover `.sc` part files in `cad/parts/` without any hardcoded project-specific skip lists."""
    parts_dir = project_root / "cad" / "parts"
    if not parts_dir.exists():
        return []
    cfg_patterns, cfg_prefixes = _load_project_ignore_patterns(project_root)
    skip_patterns = tuple(ignore_patterns) if ignore_patterns is not None else cfg_patterns
    found: List[Path] = []
    for p in sorted(parts_dir.glob("*.sc")):
        nm = p.stem
        if include_prefixes and not any(nm.startswith(pref) for pref in include_prefixes):
            continue
        if any(nm.startswith(pref) for pref in cfg_prefixes):
            print(f"  [SKIP] {p.name} (matched system.yaml thin_wall_policy.ignore_prefixes)", flush=True)
            continue
        matched_pat = next((pat for pat in skip_patterns if pat in nm), None)
        if matched_pat is not None:
            print(f"  [SKIP] {p.name} (matched ignore pattern '{matched_pat}')", flush=True)
            continue
        found.append(p)
    return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Autonomous CAD Pathology Scanner & Vulkan Auto-Macro Visual QA Engine")
    ap.add_argument("--project", type=Path, required=True, help="Hardware project root directory")
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory for JSON, Markdown & contact sheets")
    ap.add_argument("--parts", type=str, default=None, help="Optional comma-separated .sc stems to scan")
    ap.add_argument("--include-prefixes", type=str, default="01_,02_", help="Comma-separated filename prefixes to discover")
    ap.add_argument("--no-render", action="store_true", help="Skip Vulkan contact sheet rendering (fast math-only sweep)")
    ap.add_argument("--aesthetic-sheet", action="store_true", help="Also render 2x2 studio-clay orthographic silhouette sheets")
    ap.add_argument("--waive-flat-ceilings", action="store_true", help="Waive FDM flat-ceiling checks (e.g. dual-extruder H2D soluble supports)")
    ap.add_argument("--no-dfm", action="store_true", help="Skip agcad-dfm B-Rep pass (faster mesh-only scan)")
    args = ap.parse_args(argv)

    t_all = time.time()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stl_cache = args.out_dir / "_stl_cache"
    sheets_dir = args.out_dir / "sheets"
    existing_stl = args.project / "manufacturing" / "stl"
    if not existing_stl.exists():
        existing_stl = None

    if args.parts:
        stems = [s.strip() for s in args.parts.split(",") if s.strip()]
        part_paths = [args.project / "cad" / "parts" / f"{s}.sc" for s in stems]
        part_paths = [p for p in part_paths if p.exists()]
    else:
        prefs = tuple(s.strip() for s in args.include_prefixes.split(",") if s.strip())
        part_paths = discover_project_parts(args.project, include_prefixes=prefs)

    print(f"=== Visual Geometry QA Sweep: {args.project.name} ({len(part_paths)} parts) ===", flush=True)
    reports: List[Dict[str, Any]] = []
    for idx, p in enumerate(part_paths, 1):
        print(f"  [{idx:2d}/{len(part_paths):2d}] Scanning {p.name} ...", flush=True)
        try:
            rep = audit_single_part(
                p, stl_cache, sheets_dir,
                render_sheet=(not args.no_render),
                render_aesthetic=args.aesthetic_sheet,
                run_dfm=(not args.no_dfm),
                waive_flat_ceilings=args.waive_flat_ceilings,
                project_root=args.project,
                existing_stl_dir=existing_stl,
            )
            reports.append(rep)
            m = rep["metrics"]
            fp_note = f" | fp_filtered={len(rep.get('suppressed_false_positives', []))}" if rep.get("suppressed_false_positives") else ""
            print(
                f"        -> {rep['verdict']:8s} [{rep['gate_decision']:19s}] | score={rep['pathology_score']:3d} | "
                f"proc={rep['process']:10s} | min_wall={m['min_wall_mm']:.2f}mm | knife={m['knife_edge_mm']:.1f}mm | "
                f"sharp90={m['sharp_90_len_mm']:.0f}mm ({m['sharp_ratio_pct']:.0f}%) | "
                f"findings={len(rep['findings'])}{fp_note} ({rep['elapsed_s']:.1f}s)",
                flush=True,
            )
            for f in rep["findings"][:4]:
                print(f"           * [{f['severity']:8s}] {f['code']} @ {f['xyz_mm']}: {f['summary'][:95]}", flush=True)
        except Exception as exc:
            print(f"        -> ERROR: {exc}", flush=True)
            reports.append({"part": p.stem, "sc_file": str(p), "verdict": "ERROR", "pathology_score": 999, "error": str(exc), "findings": []})

    reports.sort(key=lambda r: -r.get("pathology_score", 0))
    summary = {
        "project": args.project.name,
        "scanned_parts": len(reports),
        "elapsed_s": round(time.time() - t_all, 1),
        "counts": {
            "CRITICAL": sum(1 for r in reports if r.get("verdict") == "CRITICAL"),
            "FAIL": sum(1 for r in reports if r.get("verdict") == "FAIL"),
            "WARN": sum(1 for r in reports if r.get("verdict") == "WARN"),
            "PASS": sum(1 for r in reports if r.get("verdict") == "PASS"),
        },
        "parts": reports,
    }
    json_p = args.out_dir / "visual_qa_report.json"
    json_p.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Write clean ranked Markdown summary
    md_lines = [
        f"# Visual Geometry QA Report — `{args.project.name}`",
        "",
        f"Scanned **{len(reports)}** parts in `{summary['elapsed_s']:.1f}s` — "
        f"`CRITICAL={summary['counts']['CRITICAL']}`, `FAIL={summary['counts']['FAIL']}`, "
        f"`WARN={summary['counts']['WARN']}`, `PASS={summary['counts']['PASS']}`.",
        "",
        "| Rank | Part | Verdict | Score | MinWall | Knife | Sharp90% | Top Findings |",
        "|---:|---|---|---:|---:|---:|---:|---|",
    ]
    for rk, r in enumerate(reports, 1):
        m = r.get("metrics", {})
        top = "; ".join(f"`{f['code']}`" for f in r.get("findings", [])[:3]) or "Clean"
        md_lines.append(
            f"| {rk} | `{r['part']}` | **{r['verdict']}** | {r.get('pathology_score',0)} | "
            f"{m.get('min_wall_mm',0):.2f} mm | {m.get('knife_edge_mm',0):.1f} mm | "
            f"{m.get('sharp_ratio_pct',0):.0f}% | {top} |"
        )
    (args.out_dir / "visual_qa_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Emit ready-to-dispatch Multimodal Vision Critic rubric & sharded subagent prompt!
    sheet_list = [r["contact_sheet_png"] for r in reports if r.get("contact_sheet_png")]
    rubric = [
        f"# Multimodal Vision Geometry Critic Brief — `{args.project.name}`",
        "",
        "Dispatch 1 fresh read-only subagent per 4-6 contact sheets below (`read_file` on each PNG).",
        "For EVERY sheet, inspect all 3 full-part angles AND all 3 auto-zoomed pathology macros and report:",
        "1. **Poke-throughs, nubs, floating fins, or clipping walls** (e.g. ribs poking through opposite faces, gapped ribs, unattached tabs).",
        "2. **Heat-set / fastener bore blowthroughs** (crescent cutouts where a bore cuts through a fillet or outer wall).",
        "3. **Buildplate-touching fillets** (curved overhangs along the bed face instead of crisp 0.5 mm 45-deg chamfers).",
        "4. **Blade edges, choppy loft steps, misaligned seams, and awkward transitions**.",
        "5. **Raw unfilleted blocky 90-deg edges or ugly proportions** (e.g. blunt nozzles, missing root fillets, sloppy pockets).",
        "",
        "Return strict JSON: `{\"part\": \"...\", \"visual_verdict\": \"PASS|POLISH|FAIL\", \"defects\": [{\"severity\": \"CRITICAL|MAJOR|COSMETIC\", \"tile\": \"...\", \"description\": \"...\", \"fix\": \"...\"}]}`.",
        "",
        "## Contact Sheets (Ranked Worst -> Best)",
        *[f"- `{sp}`" for sp in sheet_list],
    ]
    (args.out_dir / "vision_critic_brief.md").write_text("\n".join(rubric) + "\n", encoding="utf-8")
    print(f"\nSaved JSON: {json_p}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
