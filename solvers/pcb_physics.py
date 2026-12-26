"""Geometry-Extracted Multi-Layer PCB High-Power DC IR-Drop, 2.5D Thermal, HV Creepage & Loop Inductance Suite.

All physics operates directly on extracted `.kicad_pcb` geometry (`PCBGeometry`), supporting
2 oz / 3 oz+ heavy copper power boards, 24V–600V high-voltage clearances, and 50A–100A+ busbars:
  1. 2D Multi-Layer Finite-Volume DC IR-Drop & Via Crowding Solver (`solve_dc_ir_drop`)
     using VOF sub-cell copper fractions, actual filled zone polygons, and IPC-6012 via barrels.
  2. Coupled 2.5D Anisotropic Electro-Thermal PDE Solver (`solve_pcb_thermal`)
     with Cu+FR4 anisotropic thermal spreading, convection + radiation, IPC-2152 & Onderdonk I^2*t checks.
  3. Exact Geometry IPC-2221B / IEC 62368-1 HV Clearance & Creepage Auditor (`audit_hv_clearance_creepage`)
     via cKDTree + exact capsule/segment/pad distance across tracks, vias, pads & filled polygons.
  4. Switching Hot-Loop & TVS Clamp Parasitic Inductance Extractor (`extract_loop_inductance`).
  5. Minimal Dark-Orange Engineering 4-Panel Dashboard (`plot_pcb_power_thermal_dashboard`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import logging
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.path import Path as MplPath
import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve
from scipy.spatial import cKDTree

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.pcb_extractor import PCBGeometry, PadGeom, TrackSeg, ViaGeom, extract_pcb_geometry

_LOG = logging.getLogger(__name__)

# Physical constants
RHO_CU_20C = 1.7241e-8      # Ohm * m (100% IACS annealed copper at 20 C)
ALPHA_CU = 0.00393          # 1 / K temperature coefficient of resistivity
K_CU = 385.0                # W / (m * K)
K_FR4 = 0.35                # W / (m * K) in-plane FR-4 composite conductivity
K_FR4_Z = 0.30              # W / (m * K) through-plane FR-4 conductivity
SIGMA_SB = 5.670374419e-8   # W / (m^2 * K^4)
MU0 = 4.0e-7 * math.pi      # H / m
VIA_PLATING_MM = 0.025      # IPC-6012 Class 2/3 nominal barrel plating (25 um)


# ==============================================================================
# 1. IPC-2221B / IEC 62368-1 Standards Tables & IPC-2152 Cross-Checks
# ==============================================================================

def ipc2221b_min_clearance_mm(voltage_peak: float, surface_class: str = "B2") -> float:
    """Return IPC-2221B Table 6-1 minimum conductor spacing (mm) for peak working voltage.

    surface_class:
      - "B1": Internal conductors
      - "B2": External conductors, uncoated, sea level to 3050 m
      - "B4": External conductors with permanent polymer / soldermask coating (over bare copper)
      - "A6": External component lead/pad uncoated, conformal coated assembly (per design)
    """
    v = abs(float(voltage_peak))
    cls = surface_class.upper()
    if cls == "B1":  # Internal layers
        table = [(15, 0.05), (30, 0.05), (50, 0.10), (100, 0.10), (150, 0.20), (170, 0.20), (250, 0.20), (300, 0.20), (500, 0.25)]
        slope = 0.0025
    elif cls == "B4":  # Soldermask-coated external traces
        table = [(15, 0.05), (30, 0.05), (50, 0.13), (100, 0.13), (150, 0.40), (170, 0.40), (250, 0.40), (300, 0.40), (500, 0.80)]
        slope = 0.00305
    elif cls == "A6":  # External component lead/pad uncoated, conformal coated assembly
        table = [(15, 0.13), (30, 0.13), (50, 0.13), (100, 0.13), (150, 0.40), (170, 0.40), (250, 0.40), (300, 0.80), (500, 1.50)]
        slope = 0.00305
    else:  # "B2" external uncoated
        table = [(15, 0.10), (30, 0.10), (50, 0.60), (100, 0.60), (150, 0.60), (170, 1.25), (250, 1.25), (300, 1.25), (500, 2.50)]
        slope = 0.0050
    for vmax, sp in table:
        if v <= vmax:
            return sp
    return table[-1][1] + (v - 500.0) * slope


def iec60664_altitude_factor(altitude_m: float = 2000.0) -> float:
    """IEC 60664-1 Table A.2 clearance altitude correction multiplier."""
    alt = float(altitude_m)
    if alt <= 2000.0:
        return 1.0
    pts = [(2000.0, 1.00), (3000.0, 1.14), (4000.0, 1.29), (5000.0, 1.48), (6000.0, 1.70)]
    for (a0, f0), (a1, f1) in zip(pts[:-1], pts[1:]):
        if alt <= a1:
            return f0 + (f1 - f0) * (alt - a0) / (a1 - a0)
    return 1.70 + (alt - 6000.0) * 0.00022


def iec62368_creepage_mm(
    v_rms_or_dc: float,
    *,
    cti_group: str = "IIIb",
    reinforced: bool = False,
    pollution_degree: int = 2,
) -> float:
    """IEC 62368-1 / IEC 60664-1 basic/reinforced creepage (Pollution Degree 1/2/3, Material Group I..IIIb)."""
    v = abs(float(v_rms_or_dc))
    # Pollution Degree 2, Material Group IIIb (FR4 CTI 175-400) conservative interpolation
    pts = [(10, 0.04), (50, 0.56), (100, 0.90), (160, 1.60), (250, 2.50), (320, 3.20), (400, 4.00), (630, 6.30), (1000, 10.0)]
    if cti_group.upper() in ("I", "II"):
        scale = 0.72
    else:
        scale = 1.0
    pd_mult = {1: 0.72, 2: 1.0, 3: 1.4}.get(int(pollution_degree), 1.0)
    if v <= pts[0][0]:
        base = pts[0][1]
    elif v >= pts[-1][0]:
        base = pts[-1][1] * (v / pts[-1][0])
    else:
        base = pts[-1][1]
        for (v0, d0), (v1, d1) in zip(pts[:-1], pts[1:]):
            if v0 <= v <= v1:
                base = d0 + (d1 - d0) * (v - v0) / (v1 - v0)
                break
    return round(base * scale * pd_mult * (2.0 if reinforced else 1.0), 3)


def ipc2152_trace_current_a(width_mm: float, copper_thick_mm: float, dT_c: float = 20.0, *, internal: bool = False) -> float:
    """Conservative IPC-2152 trace current capacity (A) via universal cross-section correlation."""
    # Area in mil^2: 1 mm = 39.3700787 mil
    area_mm2 = max(width_mm * copper_thick_mm, 1e-6)
    area_mil2 = area_mm2 * (39.3700787 ** 2)
    # IPC-2221/IPC-2152 universal external curve closely bounded by k * dT^0.44 * A^0.725
    # Adjusted slightly conservative for isolated FR4 internal (k=0.024) vs external (k=0.048)
    k = 0.024 if internal else 0.048
    return float(k * (max(dT_c, 1.0) ** 0.44) * (area_mil2 ** 0.725))


def ipc2152_temp_rise_c(current_a: float, width_mm: float, copper_thick_mm: float, *, internal: bool = False) -> float:
    """Inverse IPC-2152/2221 temperature rise estimate (deg C) for a uniform trace."""
    area_mil2 = max(width_mm * copper_thick_mm, 1e-6) * (39.3700787 ** 2)
    k = 0.024 if internal else 0.048
    denom = k * (area_mil2 ** 0.725)
    return float((max(abs(current_a), 1e-6) / max(denom, 1e-9)) ** (1.0 / 0.44))


def onderdonk_fusing_current_a(area_mm2: float, t_sec: float = 1.0, t_amb_c: float = 25.0) -> float:
    """Onderdonk equation steady/pulse fusing current of bare copper trace/bond (Tm = 1084 C)."""
    c_mil = area_mm2 * 1973.525  # mm^2 -> circular mils
    term = math.log10((1084.0 - t_amb_c) / (234.0 + t_amb_c) + 1.0)
    return float(c_mil * math.sqrt(term / (33.0 * max(t_sec, 1e-6))))


def via_barrel_ampacity_a(drill_mm: float, plating_mm: float = VIA_PLATING_MM, dT_c: float = 30.0) -> float:
    """Plated via / THT barrel ampacity (A) from mean annular circumference * plating cross-section."""
    circ_mm = math.pi * (max(float(drill_mm), 0.05) + max(float(plating_mm), 0.005))
    return ipc2152_trace_current_a(circ_mm, max(float(plating_mm), 0.005), dT_c=dT_c, internal=False)


# ==============================================================================
# 2. Fast VOF Copper Rasterizer & Grid Helpers
# ==============================================================================

def _seg_dist_grid(xg: np.ndarray, yg: np.ndarray, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
    """Exact Euclidean distance from `(xg, yg)` meshgrid slice to line segment `(x1,y1)-(x2,y2)`."""
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return np.hypot(xg - x1, yg - y1)
    t = np.clip(((xg - x1) * dx + (yg - y1) * dy) / l2, 0.0, 1.0)
    return np.hypot(xg - (x1 + t * dx), yg - (y1 + t * dy))


def _points_in_poly_even_odd(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Winding-independent even-odd ray-casting point-in-polygon check."""
    if len(pts) == 0 or len(poly) < 3:
        return np.zeros(len(pts), dtype=bool)
    x = pts[:, 0]
    y = pts[:, 1]
    vx = poly[:, 0]
    vy = poly[:, 1]
    vx2 = np.roll(vx, -1)
    vy2 = np.roll(vy, -1)
    inside = np.zeros(len(pts), dtype=bool)
    for i in range(len(vx)):
        x1, y1 = float(vx[i]), float(vy[i])
        x2, y2 = float(vx2[i]), float(vy2[i])
        if abs(y1 - y2) <= 1e-12:
            continue
        cond = (y1 > y) != (y2 > y)
        if np.any(cond):
            xc = x1 + (y[cond] - y1) * (x2 - x1) / (y2 - y1)
            inside[cond] ^= (x[cond] < xc)
    return inside


def _point_to_poly_edge_dist(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Minimum Euclidean distance from each point in `pts` (N,2) to closed polygon edges."""
    if len(pts) == 0 or len(poly) < 2:
        return np.full(len(pts), 1e9, dtype=float)
    x = pts[:, 0]
    y = pts[:, 1]
    min_d2 = np.full(len(pts), 1e18, dtype=float)
    n_v = len(poly)
    for i in range(n_v):
        x1, y1 = float(poly[i, 0]), float(poly[i, 1])
        x2, y2 = float(poly[(i + 1) % n_v, 0]), float(poly[(i + 1) % n_v, 1])
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        if l2 <= 1e-12:
            d2 = (x - x1) ** 2 + (y - y1) ** 2
        else:
            t = np.clip(((x - x1) * dx + (y - y1) * dy) / l2, 0.0, 1.0)
            d2 = (x - (x1 + t * dx)) ** 2 + (y - (y1 + t * dy)) ** 2
        min_d2 = np.minimum(min_d2, d2)
    return np.sqrt(min_d2)


def _via_spanned_layers(via: ViaGeom, cu_layers: Sequence[str]) -> Tuple[str, ...]:
    """Return all copper layers spanned by `via`, expanding blind/buried vias through intermediate layers."""
    if not cu_layers:
        return ()
    if via.is_through:
        return tuple(cu_layers)
    idxs = [i for i, ly in enumerate(cu_layers) if ly in via.layers]
    if not idxs:
        return ()
    return tuple(cu_layers[min(idxs) : max(idxs) + 1])


def _pad_contains_local(
    shape: str,
    lx: np.ndarray,
    ly: np.ndarray,
    hx: float,
    hy: float,
    *,
    tol_x: float = 0.0,
    tol_y: float = 0.0,
    rratio: float = 0.25,
) -> np.ndarray:
    """Exact local-frame containment for KiCad pad shapes (`circle`, `oval`, `roundrect`, `rect`)."""
    sh = str(shape or "rect").lower()
    tol = min(tol_x, tol_y)
    if sh == "circle":
        r = max(hx, hy) + tol
        return (lx * lx + ly * ly) <= (r * r + 1e-9)
    if sh == "oval":
        if hx >= hy:
            r = hy + tol
            half_seg = max(0.0, hx - hy)
            dx_c = np.maximum(np.abs(lx) - half_seg, 0.0)
            return (dx_c * dx_c + ly * ly) <= (r * r + 1e-9)
        r = hx + tol
        half_seg = max(0.0, hy - hx)
        dy_c = np.maximum(np.abs(ly) - half_seg, 0.0)
        return (lx * lx + dy_c * dy_c) <= (r * r + 1e-9)
    if sh == "roundrect":
        rr = max(0.0, min(hx, hy) * max(0.0, min(float(rratio), 0.5)))
        qx = np.maximum(np.abs(lx) - max(0.0, hx - rr), 0.0)
        qy = np.maximum(np.abs(ly) - max(0.0, hy - rr), 0.0)
        return (qx * qx + qy * qy) <= ((rr + tol) ** 2 + 1e-9)
    return (np.abs(lx) <= hx + tol_x) & (np.abs(ly) <= hy + tol_y)


def _supercover_cells(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    xs: np.ndarray,
    ys: np.ndarray,
) -> List[Tuple[int, int]]:
    """Return 4-connected supercover grid cells `(iy, ix)` traversed by segment `(x1,y1)-(x2,y2)`."""
    nx, ny = len(xs), len(ys)
    dx = float(xs[1] - xs[0]) if nx > 1 else 1.0
    dy = float(ys[1] - ys[0]) if ny > 1 else 1.0
    u1 = (x1 - float(xs[0])) / dx + 0.5
    v1 = (y1 - float(ys[0])) / dy + 0.5
    u2 = (x2 - float(xs[0])) / dx + 0.5
    v2 = (y2 - float(ys[0])) / dy + 0.5

    ts: List[float] = [0.0, 1.0]
    du = u2 - u1
    dv = v2 - v1
    if abs(du) > 1e-12:
        k_lo = int(math.floor(min(u1, u2)))
        k_hi = int(math.ceil(max(u1, u2)))
        for k in range(k_lo, k_hi + 1):
            t = (k - u1) / du
            if 0.0 < t < 1.0:
                ts.append(t)
    if abs(dv) > 1e-12:
        m_lo = int(math.floor(min(v1, v2)))
        m_hi = int(math.ceil(max(v1, v2)))
        for m in range(m_lo, m_hi + 1):
            t = (m - v1) / dv
            if 0.0 < t < 1.0:
                ts.append(t)

    ts.sort()
    t_uniq: List[float] = [ts[0]]
    for t in ts[1:]:
        if t - t_uniq[-1] > 1e-9:
            t_uniq.append(t)
    if len(t_uniq) < 2:
        ix = int(np.clip(math.floor(u1), 0, nx - 1))
        iy = int(np.clip(math.floor(v1), 0, ny - 1))
        return [(iy, ix)]

    cells: List[Tuple[int, int]] = []
    seen: set[Tuple[int, int]] = set()
    prev: Optional[Tuple[int, int]] = None
    for ta, tb in zip(t_uniq[:-1], t_uniq[1:]):
        tm = 0.5 * (ta + tb)
        ix = int(np.clip(math.floor(u1 + tm * du), 0, nx - 1))
        iy = int(np.clip(math.floor(v1 + tm * dv), 0, ny - 1))
        if prev is not None and ix != prev[1] and iy != prev[0]:
            for bridge in ((prev[0], ix), (iy, prev[1])):
                if bridge not in seen:
                    seen.add(bridge)
                    cells.append(bridge)
        cur = (iy, ix)
        if cur not in seen:
            seen.add(cur)
            cells.append(cur)
        prev = cur
    return cells


def _rasterize_copper_layer(
    geom: PCBGeometry,
    xs: np.ndarray,
    ys: np.ndarray,
    layer: str,
    *,
    net_filter: Optional[str] = None,
    fill_fraction_subsamples: int = 3,
) -> np.ndarray:
    """Rasterize copper area fraction `[0, 1]` on `layer` onto `(len(ys), len(xs))` grid."""
    ny, nx = len(ys), len(xs)
    dx = float(xs[1] - xs[0]) if nx > 1 else 0.5
    dy = float(ys[1] - ys[0]) if ny > 1 else 0.5
    cell_r = 0.5 * math.hypot(dx, dy)
    cov = np.zeros((ny, nx), dtype=float)
    cu_layers = tuple(geom.copper_layer_names)

    # 1. Filled Zone Polygons (fast Pillow SxS supersampled scanline fill; falls back to Path only if PIL absent)
    n_zsub = max(1, int(fill_fraction_subsamples))
    try:
        from PIL import Image, ImageDraw
        use_pil = True
    except ImportError:
        use_pil = False

    if not use_pil:
        z_offs = np.linspace(-0.5 + 0.5 / n_zsub, 0.5 - 0.5 / n_zsub, n_zsub) if n_zsub > 1 else np.array([0.0])
        ox_grid, oy_grid = np.meshgrid(z_offs * dx, z_offs * dy)
        ox_flat = ox_grid.ravel()[:, None, None]
        oy_flat = oy_grid.ravel()[:, None, None]

    for z in geom.filled_zones_for(layer, net_filter):
        for path in z.paths_for_layer(layer):
            verts = path.vertices
            px0, py0 = float(np.min(verts[:, 0])), float(np.min(verts[:, 1]))
            px1, py1 = float(np.max(verts[:, 0])), float(np.max(verts[:, 1]))
            ix0 = max(0, int(np.searchsorted(xs, px0 - dx)))
            ix1 = min(nx, int(np.searchsorted(xs, px1 + dx)) + 1)
            iy0 = max(0, int(np.searchsorted(ys, py0 - dy)))
            iy1 = min(ny, int(np.searchsorted(ys, py1 + dy)) + 1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            if use_pil:
                w_c = ix1 - ix0
                h_c = iy1 - iy0
                img = Image.new("L", (w_c * n_zsub, h_c * n_zsub), 0)
                draw = ImageDraw.Draw(img)
                xs0 = float(xs[ix0])
                ys0 = float(ys[iy0])
                pts_px = [
                    (float(((vx - xs0) / dx + 0.5) * n_zsub), float(((vy - ys0) / dy + 0.5) * n_zsub))
                    for vx, vy in verts
                ]
                if len(pts_px) >= 3:
                    draw.polygon(pts_px, fill=1, outline=1)
                arr = np.asarray(img, dtype=float)
                if n_zsub > 1:
                    cov_z = arr.reshape(h_c, n_zsub, w_c, n_zsub).mean(axis=(1, 3))
                else:
                    cov_z = arr
            else:
                sub_x, sub_y = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
                if n_zsub > 1:
                    pts = np.column_stack([
                        (sub_x[None, :, :] + ox_flat).ravel(),
                        (sub_y[None, :, :] + oy_flat).ravel(),
                    ])
                    inside_all = path.contains_points(pts).reshape(len(z_offs) ** 2, iy1 - iy0, ix1 - ix0)
                    cov_z = np.mean(inside_all, axis=0)
                else:
                    pts = np.column_stack([sub_x.ravel(), sub_y.ravel()])
                    cov_z = path.contains_points(pts).reshape(iy1 - iy0, ix1 - ix0).astype(float)
            cov[iy0:iy1, ix0:ix1] = np.maximum(cov[iy0:iy1, ix0:ix1], cov_z)

    # 2. Tracks with VOF supersampling + 4-connected supercover guarantee on thin tracks
    for trk in geom.tracks:
        if trk.layer != layer:
            continue
        if net_filter is not None and trk.net_name != net_filter:
            continue
        hw = trk.width_mm * 0.5
        pad_box = hw + dx
        tx0, tx1 = min(trk.x1, trk.x2) - pad_box, max(trk.x1, trk.x2) + pad_box
        ty0, ty1 = min(trk.y1, trk.y2) - pad_box, max(trk.y1, trk.y2) + pad_box
        ix0 = max(0, int(np.searchsorted(xs, tx0)) - 1)
        ix1 = min(nx, int(np.searchsorted(xs, tx1)) + 1)
        iy0 = max(0, int(np.searchsorted(ys, ty0)) - 1)
        iy1 = min(ny, int(np.searchsorted(ys, ty1)) + 1)
        if ix1 <= ix0 or iy1 <= iy0:
            continue
        sub_x, sub_y = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
        # Adaptive local VOF sub-grid guarantees exact copper width integral (zero double-counting!)
        n_sub = max(fill_fraction_subsamples, min(9, int(math.ceil(1.6 * max(dx, dy) / max(trk.width_mm, 0.08)))))
        s_offs = np.linspace(-0.5 + 0.5 / n_sub, 0.5 - 0.5 / n_sub, n_sub)
        acc = np.zeros_like(sub_x, dtype=float)
        eff_hw = max(hw, 0.52 * max(dx, dy) / n_sub)
        scale_w = min(1.0, hw / eff_hw)
        for oy in s_offs:
            for ox in s_offs:
                d = _seg_dist_grid(sub_x + ox * dx, sub_y + oy * dy, trk.x1, trk.y1, trk.x2, trk.y2)
                acc += (d <= eff_hw).astype(float)
        cov_trk = (acc / (n_sub ** 2)) * scale_w
        cov[iy0:iy1, ix0:ix1] = np.maximum(cov[iy0:iy1, ix0:ix1], cov_trk)

        # Ensure thin tracks (<= dx_mm, including 45 deg <= 0.17 mm traces) never open-circuit
        if trk.width_mm < max(dx, dy):
            cov_min_sc = min(1.0, max(trk.width_mm, 0.05) / max(dx, dy))
            for cy, cx in _supercover_cells(trk.x1, trk.y1, trk.x2, trk.y2, xs, ys):
                if cov[cy, cx] < cov_min_sc:
                    cov[cy, cx] = cov_min_sc

    # 3. Pads on `layer` (accurate capsule/oval, roundrect, circle, rect shapes)
    for fp in geom.footprints:
        for p in fp.pads:
            if p.pad_type == "np_thru_hole":
                continue
            if net_filter is not None and p.net_name != net_filter:
                continue
            if layer not in p.layers:
                continue
            rad = math.radians(p.angle_deg)
            ca, sa = math.cos(rad), math.sin(rad)
            hx = max(p.size_x * 0.5, 0.25 * dx)
            hy = max(p.size_y * 0.5, 0.25 * dy)
            rmax = math.hypot(hx, hy) + dx
            ix0 = max(0, int(np.searchsorted(xs, p.x - rmax)) - 1)
            ix1 = min(nx, int(np.searchsorted(xs, p.x + rmax)) + 1)
            iy0 = max(0, int(np.searchsorted(ys, p.y - rmax)) - 1)
            iy1 = min(ny, int(np.searchsorted(ys, p.y + rmax)) + 1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            sub_x, sub_y = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
            dxp = sub_x - p.x
            dyp = sub_y - p.y
            lx = dxp * ca - dyp * sa
            ly = dxp * sa + dyp * ca
            inside = _pad_contains_local(
                p.shape, lx, ly, hx, hy,
                tol_x=0.05 * dx, tol_y=0.05 * dy,
                rratio=float(getattr(p, "roundrect_rratio", 0.25)),
            )
            if not np.any(inside):
                ix_c = int(np.clip(round((p.x - float(xs[0])) / dx), 0, nx - 1))
                iy_c = int(np.clip(round((p.y - float(ys[0])) / dy), 0, ny - 1))
                cov[iy_c, ix_c] = max(cov[iy_c, ix_c], min(1.0, max(p.size_x * p.size_y / (dx * dy), 0.1)))
            else:
                cov[iy0:iy1, ix0:ix1] = np.maximum(cov[iy0:iy1, ix0:ix1], inside.astype(float))

    # 4. Vias annular ring coverage on `layer` (including intermediate layers of blind/buried vias)
    for v in geom.vias:
        if layer not in _via_spanned_layers(v, cu_layers):
            continue
        if net_filter is not None and v.net_name != net_filter:
            continue
        rv = max(v.size_mm * 0.5, 0.4 * dx)
        ix0 = max(0, int(np.searchsorted(xs, v.x - rv - dx)) - 1)
        ix1 = min(nx, int(np.searchsorted(xs, v.x + rv + dx)) + 1)
        iy0 = max(0, int(np.searchsorted(ys, v.y - rv - dy)) - 1)
        iy1 = min(ny, int(np.searchsorted(ys, v.y + rv + dy)) + 1)
        if ix1 <= ix0 or iy1 <= iy0:
            continue
        sub_x, sub_y = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
        inside = ((sub_x - v.x) ** 2 + (sub_y - v.y) ** 2) <= (rv + 0.25 * cell_r) ** 2
        cov[iy0:iy1, ix0:ix1] = np.maximum(cov[iy0:iy1, ix0:ix1], inside.astype(float))

    return cov


# ==============================================================================
# 3. 2D Multi-Layer Sparse FVM DC IR-Drop & Current Crowding Solver
# ==============================================================================

@dataclass
class DCIRResult:
    net_name: str
    v_nom_v: float
    total_current_a: float
    v_min_v: float
    v_drop_mv: float
    r_path_mohm: float
    p_joule_w: float
    j_max_a_mm2: float
    j_max_xyz: Tuple[float, float, str]
    i_via_max_a: float
    i_via_worst_xy: Optional[Tuple[float, float]]
    via_count_active: int
    disconnected_sinks: int
    xs: np.ndarray
    ys: np.ndarray
    layers: Tuple[str, ...]
    v_maps: Dict[str, np.ndarray]
    j_maps: Dict[str, np.ndarray]
    p_joule_total_map_w_m2: np.ndarray
    cov_maps: Dict[str, np.ndarray]
    via_currents: List[Dict[str, Any]] = field(default_factory=list)
    p_joule_layer_maps_w_m2: Dict[str, np.ndarray] = field(default_factory=dict)
    v_max_v: float = 0.0


def _match_pad_selector(pad: PadGeom, sel: str) -> bool:
    s = str(sel).strip()
    if "." in s:
        r, p = s.split(".", 1)
        return pad.ref == r and pad.number == p
    return pad.ref == s


def solve_dc_ir_drop(
    geom: PCBGeometry,
    net_name: str,
    *,
    source_pads: Sequence[str],
    sinks: Dict[str, float],
    v_nom_v: float = 24.0,
    dx_mm: Optional[float] = None,
    temp_map_c: Optional[np.ndarray] = None,
    t_uniform_c: float = 25.0,
    plating_mm: float = VIA_PLATING_MM,
    temp_maps_by_layer: Optional[Dict[str, np.ndarray]] = None,
    cached_cov_maps: Optional[Dict[str, np.ndarray]] = None,
) -> DCIRResult:
    """Solve multi-layer coupled DC voltage & current density on `net_name` from extracted geometry.

    `source_pads`: list of `"Ref.Pin"` or `"Ref"` strings pinned to `v_nom_v`.
    `sinks`: map `{"Ref.Pin" | "Ref": current_out_A}` (positive means current leaving board into load).
    """
    x0, y0, x1, y1 = geom.bbox_mm
    bw, bh = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
    cu_layers = tuple(geom.copper_layer_names)
    nl = len(cu_layers)

    if dx_mm is None:
        # Target ~20k-50k active/domain cells so full 4L solve runs < 0.4 s
        target_cells = 45000.0 / max(nl, 1)
        dx_mm = max(0.25, min(0.75, math.sqrt((bw * bh) / target_cells)))
    dx = float(dx_mm)
    dy = dx

    nx = max(6, int(round(bw / dx)) + 1)
    ny = max(6, int(round(bh / dy)) + 1)
    xs = np.linspace(x0, x1, nx)
    ys = np.linspace(y0, y1, ny)
    dx = float(xs[1] - xs[0])
    dy = float(ys[1] - ys[0])

    def _resize_t_map(t_src: np.ndarray) -> np.ndarray:
        if t_src.shape == (ny, nx):
            return np.where(np.isnan(t_src), float(t_uniform_c), t_src)
        src_ny, src_nx = t_src.shape
        iy_s = np.clip(np.linspace(0, src_ny - 1, ny), 0, src_ny - 1).astype(int)
        ix_s = np.clip(np.linspace(0, src_nx - 1, nx), 0, src_nx - 1).astype(int)
        t_res = t_src[np.ix_(iy_s, ix_s)]
        return np.where(np.isnan(t_res), float(t_uniform_c), t_res)

    # Per-layer temperature & electrical conductivity S/m
    if temp_map_c is not None:
        T_base = _resize_t_map(temp_map_c)
    else:
        T_base = np.full((ny, nx), float(t_uniform_c), dtype=float)

    sigma_by_layer: Dict[str, np.ndarray] = {}
    for ly in cu_layers:
        if temp_maps_by_layer is not None and ly in temp_maps_by_layer:
            T_ly = _resize_t_map(temp_maps_by_layer[ly])
        else:
            T_ly = T_base
        sigma_by_layer[ly] = 1.0 / (RHO_CU_20C * (1.0 + ALPHA_CU * (T_ly - 20.0)))

    # Rasterize copper fraction [0..1] on each layer (reusing Picard cache when provided)
    cov_maps: Dict[str, np.ndarray] = {}
    layer_thick_m: Dict[str, float] = {}
    for ly in cu_layers:
        if cached_cov_maps is not None and ly in cached_cov_maps and cached_cov_maps[ly].shape == (ny, nx):
            cov_maps[ly] = cached_cov_maps[ly]
        else:
            cov_maps[ly] = _rasterize_copper_layer(geom, xs, ys, ly, net_filter=net_name)
        layer_thick_m[ly] = geom.copper_thickness_mm(ly) * 1e-3

    # Build active node index map (only cells with cov > 0.01 become DOFs -> blazing fast!)
    node_id = np.full((nl, ny, nx), -1, dtype=np.int32)
    active_mask = np.stack([cov_maps[ly] > 0.01 for ly in cu_layers], axis=0)
    active_coords = np.argwhere(active_mask)
    n_dof = len(active_coords)
    if n_dof == 0:
        raise ValueError(f"Net {net_name!r} has no copper geometry in {geom.path.name}")
    node_id[active_mask] = np.arange(n_dof, dtype=np.int32)

    rows: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    vals: List[np.ndarray] = []

    def _add_edges(u_idx: np.ndarray, v_idx: np.ndarray, g_val: np.ndarray) -> None:
        m = g_val > 1e-12
        if not np.any(m):
            return
        u, v, g = u_idx[m], v_idx[m], g_val[m]
        rows.extend([u, v, u, v])
        cols.extend([u, v, v, u])
        vals.extend([g, g, -g, -g])

    edge_records: List[Tuple[int, int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    # Store edge conductances for post-solve J and P_joule calculation
    for l_idx, ly in enumerate(cu_layers):
        cov = cov_maps[ly]
        t_m = layer_thick_m[ly]
        sigma_xy = sigma_by_layer[ly]
        ids = node_id[l_idx]

        # Horizontal edges (j, i) <-> (j, i+1)
        u_h = ids[:, :-1]
        v_h = ids[:, 1:]
        ok_h = (u_h >= 0) & (v_h >= 0)
        if np.any(ok_h):
            ca = cov[:, :-1][ok_h]
            cb = cov[:, 1:][ok_h]
            f_h = (2.0 * ca * cb) / np.maximum(ca + cb, 1e-9)
            sig_h = 0.5 * (sigma_xy[:, :-1][ok_h] + sigma_xy[:, 1:][ok_h])
            g_h = sig_h * t_m * f_h * (dy / dx)
            _add_edges(u_h[ok_h], v_h[ok_h], g_h)
            edge_records.append((0, l_idx, np.argwhere(ok_h), u_h[ok_h], v_h[ok_h], g_h))

        # Vertical edges (j, i) <-> (j+1, i)
        u_v = ids[:-1, :]
        v_v = ids[1:, :]
        ok_v = (u_v >= 0) & (v_v >= 0)
        if np.any(ok_v):
            ca = cov[:-1, :][ok_v]
            cb = cov[1:, :][ok_v]
            f_v = (2.0 * ca * cb) / np.maximum(ca + cb, 1e-9)
            sig_v = 0.5 * (sigma_xy[:-1, :][ok_v] + sigma_xy[1:, :][ok_v])
            g_v = sig_v * t_m * f_v * (dx / dy)
            _add_edges(u_v[ok_v], v_v[ok_v], g_v)
            edge_records.append((1, l_idx, np.argwhere(ok_v), u_v[ok_v], v_v[ok_v], g_v))

    # Couple copper layers at EVERY via & plated through-hole pad on `net_name`
    z_spans = geom.stackup.copper_z_spans_mm()
    z_mids = {ly: 0.5 * (z_spans[ly][0] + z_spans[ly][1]) for ly in cu_layers if ly in z_spans}
    via_edges: List[Dict[str, Any]] = []

    def _add_barrel_coupling(bx: float, by: float, drill_mm: float, barrel_layers: Sequence[str], tag: str) -> None:
        if nl < 2 or drill_mm <= 0.05:
            return
        ix = int(np.clip(round((bx - x0) / dx), 0, nx - 1))
        iy = int(np.clip(round((by - y0) / dy), 0, ny - 1))
        a_barrel_m2 = math.pi * (drill_mm + plating_mm) * plating_mm * 1e-6

        # Find active layer indices at (iy, ix)
        avail = [i for i, ly in enumerate(cu_layers) if ly in barrel_layers and node_id[i, iy, ix] >= 0]
        if len(avail) < 2:
            return
        seg_pairs = []
        for a_i, b_i in zip(avail[:-1], avail[1:]):
            la, lb = cu_layers[a_i], cu_layers[b_i]
            sig_loc = 0.5 * (float(sigma_by_layer[la][iy, ix]) + float(sigma_by_layer[lb][iy, ix]))
            dz_m = max(abs(z_mids.get(lb, b_i * 0.4) - z_mids.get(la, a_i * 0.4)) * 1e-3, 1e-4)
            g_via = sig_loc * a_barrel_m2 / dz_m
            ua = int(node_id[a_i, iy, ix])
            ub = int(node_id[b_i, iy, ix])
            _add_edges(np.array([ua], dtype=np.int32), np.array([ub], dtype=np.int32), np.array([g_via]))
            seg_pairs.append((ua, ub, g_via, la, lb))
        if seg_pairs:
            via_edges.append({"tag": tag, "x": bx, "y": by, "drill_mm": drill_mm, "segs": seg_pairs})

    for idx_v, v in enumerate(geom.vias_for_net(net_name)):
        lys = _via_spanned_layers(v, cu_layers)
        _add_barrel_coupling(v.x, v.y, v.drill_mm, lys, f"via_{idx_v}")
    for p in geom.pads_for_net(net_name):
        if p.is_tht and p.pad_type != "np_thru_hole" and p.drill_mm > 0.05:
            _add_barrel_coupling(p.x, p.y, p.drill_mm, p.layers, f"tht_{p.ref}.{p.number}")

    G = sparse.coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n_dof, n_dof)).tocsr() if vals else sparse.csr_matrix((n_dof, n_dof))

    # Identify source DOFs and sink DOFs
    net_pads = geom.pads_for_net(net_name)

    def _pad_dofs(p: PadGeom) -> List[int]:
        rmax = max(p.size_x, p.size_y) * 0.5 + 0.5 * dx
        ix0 = max(0, int(np.searchsorted(xs, p.x - rmax)) - 1)
        ix1 = min(nx, int(np.searchsorted(xs, p.x + rmax)) + 1)
        iy0 = max(0, int(np.searchsorted(ys, p.y - rmax)) - 1)
        iy1 = min(ny, int(np.searchsorted(ys, p.y + rmax)) + 1)
        rad = math.radians(p.angle_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        hx = max(p.size_x * 0.5, 0.45 * dx)
        hy = max(p.size_y * 0.5, 0.45 * dy)
        rratio = float(getattr(p, "roundrect_rratio", 0.25))
        out: List[int] = []
        sub_x, sub_y = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
        dxp, dyp = sub_x - p.x, sub_y - p.y
        lx = dxp * ca - dyp * sa
        ly_c = dxp * sa + dyp * ca
        in_pad = _pad_contains_local(
            p.shape, lx, ly_c, hx, hy,
            tol_x=0.35 * dx, tol_y=0.35 * dy, rratio=rratio,
        )
        for l_idx, ly in enumerate(cu_layers):
            if ly not in p.layers:
                continue
            ids_win = node_id[l_idx, iy0:iy1, ix0:ix1]
            hits = ids_win[in_pad & (ids_win >= 0)]
            if len(hits):
                out.extend(int(h) for h in hits)
        if not out:
            ix = int(np.clip(round((p.x - x0) / dx), 0, nx - 1))
            iy = int(np.clip(round((p.y - y0) / dy), 0, ny - 1))
            for l_idx, ly in enumerate(cu_layers):
                if ly in p.layers and node_id[l_idx, iy, ix] >= 0:
                    out.append(int(node_id[l_idx, iy, ix]))
        return out

    src_dofs: List[int] = []
    for p in net_pads:
        if any(_match_pad_selector(p, s) for s in source_pads):
            src_dofs.extend(_pad_dofs(p))
    src_dofs = sorted(set(src_dofs))
    if not src_dofs:
        raise ValueError(f"No copper DOFs matched source_pads={list(source_pads)} on net {net_name!r}")

    total_i = 0.0
    sink_groups: List[Tuple[List[int], float]] = []
    sink_dofs_all: List[int] = []
    for sel, i_amp in sinks.items():
        matched_pads = [p for p in net_pads if _match_pad_selector(p, sel)]
        dofs_sel = sorted({d for p in matched_pads for d in _pad_dofs(p)})
        if not dofs_sel:
            raise ValueError(f"No copper DOFs matched sink {sel!r} on net {net_name!r}")
        total_i += float(i_amp)
        sink_groups.append((dofs_sel, float(i_amp)))
        sink_dofs_all.extend(dofs_sel)

    # Check reachability on pure copper graph BEFORE equal-potential sink terminal coupling
    from scipy.sparse.csgraph import connected_components
    _, labels = connected_components(G, directed=False)
    src_comps = {int(labels[d]) for d in src_dofs}
    disconnected_sink_count = sum(1 for d in sink_dofs_all if int(labels[d]) not in src_comps)

    # Couple multi-cell source/sink pads via equal-potential conductance (auxiliary terminal nodes for sinks)
    n_sinks = len(sink_groups)
    n_aug = n_dof + n_sinks
    g_pin = 1e6
    g_eq = 1e6

    aug_rows = list(rows)
    aug_cols = list(cols)
    aug_vals = list(vals)
    b_aug = np.zeros(n_aug, dtype=float)

    for s_idx, (dofs_sel, i_amp) in enumerate(sink_groups):
        k_sink = n_dof + s_idx
        b_aug[k_sink] -= float(i_amp)
        d_arr = np.array(dofs_sel, dtype=np.int32)
        k_arr = np.full(len(dofs_sel), k_sink, dtype=np.int32)
        g_arr = np.full(len(dofs_sel), g_eq, dtype=float)
        aug_rows.extend([d_arr, k_arr, d_arr, k_arr])
        aug_cols.extend([d_arr, k_arr, k_arr, d_arr])
        aug_vals.extend([g_arr, g_arr, -g_arr, -g_arr])

    diag_add = np.full(n_aug, 1e-9, dtype=float)
    src_arr = np.array(src_dofs, dtype=np.int32)
    diag_add[src_arr] += g_pin
    b_aug[src_arr] += g_pin * float(v_nom_v)

    G_aug = sparse.coo_matrix(
        (np.concatenate(aug_vals), (np.concatenate(aug_rows), np.concatenate(aug_cols))),
        shape=(n_aug, n_aug),
    ).tocsc() if aug_vals else sparse.csc_matrix((n_aug, n_aug))
    G_solve = (G_aug + sparse.diags(diag_add, format="csc")).tocsc()

    V_aug = spsolve(G_solve, b_aug, permc_spec="MMD_AT_PLUS_A")
    if np.any(np.isnan(V_aug)):
        raise RuntimeError(f"DC IR solver produced NaNs on net {net_name!r}")
    V_dof = V_aug[:n_dof]

    # Reconstruct maps & exact FVM Joule heating + Current Density J (A/mm^2)
    v_maps: Dict[str, np.ndarray] = {}
    j_maps: Dict[str, np.ndarray] = {}
    p_cell_w = np.zeros((nl, ny, nx), dtype=float)

    for l_idx, ly in enumerate(cu_layers):
        vm = np.full((ny, nx), np.nan, dtype=float)
        ids = node_id[l_idx]
        m = ids >= 0
        vm[m] = V_dof[ids[m]]
        v_maps[ly] = vm
        j_maps[ly] = np.zeros((ny, nx), dtype=float)

    jx_sq = np.zeros((nl, ny, nx), dtype=float)
    jy_sq = np.zeros((nl, ny, nx), dtype=float)
    jx_cnt = np.zeros((nl, ny, nx), dtype=float)
    jy_cnt = np.zeros((nl, ny, nx), dtype=float)

    for orient, l_idx, rc, u, v, g in edge_records:
        dv = V_dof[u] - V_dof[v]
        p_e = g * (dv * dv)
        r_idx = rc[:, 0]
        c_idx = rc[:, 1]
        cov_l = cov_maps[cu_layers[l_idx]]
        ca_e = cov_l[r_idx, c_idx]
        cb_e = cov_l[r_idx, c_idx + 1] if orient == 0 else cov_l[r_idx + 1, c_idx]
        f_edge = (2.0 * ca_e * cb_e) / np.maximum(ca_e + cb_e, 1e-9)
        t_cu_mm = layer_thick_m[cu_layers[l_idx]] * 1e3
        w_edge_mm = dy if orient == 0 else dx
        area_edge_mm2 = np.maximum(f_edge, 1e-4) * w_edge_mm * t_cu_mm
        j_edge_amm2 = np.abs(g * dv) / area_edge_mm2

        if orient == 0:
            np.add.at(p_cell_w[l_idx], (r_idx, c_idx), 0.5 * p_e)
            np.add.at(p_cell_w[l_idx], (r_idx, c_idx + 1), 0.5 * p_e)
            np.add.at(jx_sq[l_idx], (r_idx, c_idx), j_edge_amm2)
            np.add.at(jx_sq[l_idx], (r_idx, c_idx + 1), j_edge_amm2)
            np.add.at(jx_cnt[l_idx], (r_idx, c_idx), 1.0)
            np.add.at(jx_cnt[l_idx], (r_idx, c_idx + 1), 1.0)
        else:
            np.add.at(p_cell_w[l_idx], (r_idx, c_idx), 0.5 * p_e)
            np.add.at(p_cell_w[l_idx], (r_idx + 1, c_idx), 0.5 * p_e)
            np.add.at(jy_sq[l_idx], (r_idx, c_idx), j_edge_amm2)
            np.add.at(jy_sq[l_idx], (r_idx + 1, c_idx), j_edge_amm2)
            np.add.at(jy_cnt[l_idx], (r_idx, c_idx), 1.0)
            np.add.at(jy_cnt[l_idx], (r_idx + 1, c_idx), 1.0)

    for l_idx, ly in enumerate(cu_layers):
        jx = np.divide(jx_sq[l_idx], np.maximum(jx_cnt[l_idx], 1.0))
        jy = np.divide(jy_sq[l_idx], np.maximum(jy_cnt[l_idx], 1.0))
        j_maps[ly] = np.hypot(jx, jy)

    # Via & plated THT barrel currents & Joule heating
    i_via_max = 0.0
    i_via_worst_xy: Optional[Tuple[float, float]] = None
    via_results: List[Dict[str, Any]] = []
    for ve in via_edges:
        max_seg_i = 0.0
        for ua, ub, gv, la, lb in ve["segs"]:
            iv = abs(float((V_dof[ua] - V_dof[ub]) * gv))
            pv = gv * float((V_dof[ua] - V_dof[ub]) ** 2)
            ix = int(np.clip(round((ve["x"] - x0) / dx), 0, nx - 1))
            iy = int(np.clip(round((ve["y"] - y0) / dy), 0, ny - 1))
            p_cell_w[cu_layers.index(la), iy, ix] += 0.5 * pv
            p_cell_w[cu_layers.index(lb), iy, ix] += 0.5 * pv
            if iv > max_seg_i:
                max_seg_i = iv
        area_mm2 = math.pi * (max(float(ve["drill_mm"]), 0.05) + plating_mm) * plating_mm
        amp_a = via_barrel_ampacity_a(ve["drill_mm"], plating_mm=plating_mm)
        via_results.append({
            "tag": ve["tag"],
            "kind": "tht" if ve["tag"].startswith("tht_") else "via",
            "x": ve["x"],
            "y": ve["y"],
            "drill_mm": ve["drill_mm"],
            "area_mm2": round(area_mm2, 5),
            "j_a_mm2": round(max_seg_i / max(area_mm2, 1e-6), 2),
            "ampacity_a": round(amp_a, 3),
            "current_a": max_seg_i,
        })
        if max_seg_i > i_via_max:
            i_via_max = max_seg_i
            i_via_worst_xy = (ve["x"], ve["y"])

    # Peak J location
    j_max = 0.0
    j_xyz = (x0, y0, cu_layers[0])
    for ly in cu_layers:
        jm = j_maps[ly]
        idx_flat = int(np.argmax(jm))
        val = float(jm.flat[idx_flat])
        if val > j_max:
            iy_m, ix_m = np.unravel_index(idx_flat, jm.shape)
            j_max = val
            j_xyz = (float(xs[ix_m]), float(ys[iy_m]), ly)

    # Sink voltages & power drop (handles GND return nets where v_nom_v == 0.0 or i_amp < 0!)
    sink_vs = [float(V_dof[d]) for d in sink_dofs_all] if sink_dofs_all else [float(np.nanmin(V_dof))]
    v_min_sink = min(sink_vs)
    v_max_sink = max(sink_vs)
    v_drop_mv = max(abs(v_max_sink - float(v_nom_v)), abs(float(v_nom_v) - v_min_sink)) * 1e3
    p_joule_w = float(np.sum(p_cell_w))
    r_eff_mohm = (p_joule_w / (total_i ** 2) * 1e3) if abs(total_i) > 1e-6 else 0.0
    cell_area_m2 = (dx * 1e-3) * (dy * 1e-3)
    p_map_w_m2 = np.sum(p_cell_w, axis=0) / max(cell_area_m2, 1e-12)
    p_layer_maps_w_m2 = {ly: p_cell_w[l_idx] / max(cell_area_m2, 1e-12) for l_idx, ly in enumerate(cu_layers)}

    return DCIRResult(
        net_name=net_name,
        v_nom_v=float(v_nom_v),
        total_current_a=float(total_i),
        v_min_v=float(v_min_sink),
        v_drop_mv=float(v_drop_mv),
        r_path_mohm=float(r_eff_mohm),
        p_joule_w=float(p_joule_w),
        j_max_a_mm2=float(j_max),
        j_max_xyz=j_xyz,
        i_via_max_a=float(i_via_max),
        i_via_worst_xy=i_via_worst_xy,
        via_count_active=sum(1 for vr in via_results if vr["current_a"] > 0.02),
        disconnected_sinks=int(disconnected_sink_count),
        xs=xs,
        ys=ys,
        layers=cu_layers,
        v_maps=v_maps,
        j_maps=j_maps,
        p_joule_total_map_w_m2=p_map_w_m2,
        cov_maps=cov_maps,
        via_currents=via_results,
        p_joule_layer_maps_w_m2=p_layer_maps_w_m2,
        v_max_v=float(v_max_sink),
    )


# ==============================================================================
# 4. Coupled 2.5D Anisotropic Electro-Thermal PDE Solver
# ==============================================================================

@dataclass
class PCBThermalResult:
    t_amb_c: float
    t_max_c: float
    t_mean_c: float
    t_rise_c: float
    t_hotspot_xy: Tuple[float, float]
    total_power_w: float
    xs: np.ndarray
    ys: np.ndarray
    t_map_c: np.ndarray
    ipc2152_checks: List[Dict[str, Any]] = field(default_factory=list)
    t_maps_by_layer: Dict[str, np.ndarray] = field(default_factory=dict)
    diagnostics: List[str] = field(default_factory=list)


def solve_pcb_thermal(
    geom: PCBGeometry,
    ir_results: Sequence[DCIRResult] = (),
    *,
    component_power_w: Optional[Dict[str, float]] = None,
    t_amb_c: float = 25.0,
    h_conv_top_w_m2k: float = 12.0,
    h_conv_bot_w_m2k: float = 10.0,
    emissivity: float = 0.88,
    dx_mm: Optional[float] = None,
    cached_all_cov_maps: Optional[Dict[str, np.ndarray]] = None,
    t_init_maps_by_layer: Optional[Dict[str, np.ndarray]] = None,
) -> PCBThermalResult:
    """Solve stacked N-layer 3D anisotropic PCB heat conduction + convection + radiation PDE."""
    x0, y0, x1, y1 = geom.bbox_mm
    bw, bh = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
    cu_layers = tuple(geom.copper_layer_names) or ("F.Cu",)
    nl = len(cu_layers)
    if dx_mm is None:
        dx_mm = max(0.45, min(1.25, math.sqrt((bw * bh * max(nl, 1)) / 11000.0)))
    dx = dy = float(dx_mm)
    nx = max(6, int(round(bw / dx)) + 1)
    ny = max(6, int(round(bh / dy)) + 1)
    xs = np.linspace(x0, x1, nx)
    ys = np.linspace(y0, y1, ny)
    dx = float(xs[1] - xs[0])
    dy = float(ys[1] - ys[0])
    dx_m, dy_m = dx * 1e-3, dy * 1e-3

    # Winding-independent board outline mask with slight edge margin
    gx, gy = np.meshgrid(xs, ys)
    if len(geom.board_outline) >= 3:
        bpoly = np.asarray(geom.board_outline, dtype=float)
        pts = np.column_stack([gx.ravel(), gy.ravel()])
        inside = _points_in_poly_even_odd(pts, bpoly)
        if not np.all(inside):
            outside_idx = np.where(~inside)[0]
            edge_d = _point_to_poly_edge_dist(pts[outside_idx], bpoly)
            inside[outside_idx] = edge_d <= (0.45 * dx)
        board_mask = inside.reshape(ny, nx)
        if not np.any(board_mask):
            board_mask = np.ones((ny, nx), dtype=bool)
    else:
        board_mask = np.ones((ny, nx), dtype=bool)

    # Compute stackup dielectric intervals between consecutive copper layers
    z_spans = geom.stackup.copper_z_spans_mm()
    z_mids = {ly: 0.5 * (z_spans[ly][0] + z_spans[ly][1]) for ly in cu_layers if ly in z_spans}
    dz_between_m: List[float] = []
    if nl >= 2:
        cu_stack_idx = [i for i, sly in enumerate(geom.stackup.layers) if sly.kind == "copper" and sly.name in cu_layers]
        for l_idx in range(nl - 1):
            dz_mm_val = 0.0
            if len(cu_stack_idx) == nl:
                i0, i1 = cu_stack_idx[l_idx], cu_stack_idx[l_idx + 1]
                dz_mm_val = sum(
                    sly.thickness_mm
                    for sly in geom.stackup.layers[i0 + 1 : i1]
                    if sly.kind in ("core", "prepreg")
                )
            if dz_mm_val <= 1e-4:
                la, lb = cu_layers[l_idx], cu_layers[l_idx + 1]
                dz_mm_val = max(abs(z_mids.get(lb, (l_idx + 1) * 0.4) - z_mids.get(la, l_idx * 0.4)) - 0.035, 0.05)
            dz_between_m.append(max(dz_mm_val * 1e-3, 5e-5))

    h_fr4_m = sum(ly.thickness_mm for ly in geom.stackup.layers if ly.kind in ("core", "prepreg")) * 1e-3
    t_diel_share_m: List[float] = []
    if nl == 1:
        t_diel_share_m.append(max(h_fr4_m, 1e-4))
    else:
        for l_idx in range(nl):
            sh = 0.0
            if l_idx > 0:
                sh += 0.5 * dz_between_m[l_idx - 1]
            if l_idx < nl - 1:
                sh += 0.5 * dz_between_m[l_idx]
            t_diel_share_m.append(max(sh, 5e-5))

    # Per-layer anisotropic in-plane thermal conductance k*t (W/K)
    kt_xy_layers: List[np.ndarray] = []
    for l_idx, ly in enumerate(cu_layers):
        if cached_all_cov_maps is not None and ly in cached_all_cov_maps and cached_all_cov_maps[ly].shape == (ny, nx):
            cov_all = cached_all_cov_maps[ly]
        else:
            cov_all = _rasterize_copper_layer(geom, xs, ys, ly, net_filter=None, fill_fraction_subsamples=3)
            if cached_all_cov_maps is not None:
                cached_all_cov_maps[ly] = cov_all
        t_cu_m = geom.copper_thickness_mm(ly) * 1e-3
        kt_xy_layers.append(K_CU * t_cu_m * cov_all + K_FR4 * t_diel_share_m[l_idx])

    # Per-layer heat deposition q_w_3d (W per cell)
    q_w_3d = np.zeros((nl, ny, nx), dtype=float)
    diagnostics: List[str] = []

    # 1. Joule heat from every solved DC IR rail onto its exact layers (preserving total Watts)
    for ir in ir_results:
        ix_map = np.clip(np.round((ir.xs - x0) / dx).astype(int), 0, nx - 1)
        iy_map = np.clip(np.round((ir.ys - y0) / dy).astype(int), 0, ny - 1)
        dx_src_m = float(ir.xs[1] - ir.xs[0]) * 1e-3 if len(ir.xs) > 1 else dx_m
        dy_src_m = float(ir.ys[1] - ir.ys[0]) * 1e-3 if len(ir.ys) > 1 else dy_m
        iy_grid, ix_grid = np.meshgrid(iy_map, ix_map, indexing="ij")

        if ir.p_joule_layer_maps_w_m2:
            for ly, src_p in ir.p_joule_layer_maps_w_m2.items():
                l_idx = cu_layers.index(ly) if ly in cu_layers else 0
                cell_watts = src_p * (dx_src_m * dy_src_m)
                np.add.at(q_w_3d[l_idx], (iy_grid, ix_grid), cell_watts)
        else:
            cell_watts = ir.p_joule_total_map_w_m2 * (dx_src_m * dy_src_m) / max(nl, 1)
            for l_idx in range(nl):
                np.add.at(q_w_3d[l_idx], (iy_grid, ix_grid), cell_watts)

    # 2. Deposit discrete component power over actual component pads on their mounted layer
    if component_power_w:
        rc_board = np.argwhere(board_mask)
        for ref, pw in component_power_w.items():
            if pw <= 0:
                continue
            fp = geom.footprint_by_ref(ref)
            if fp is None:
                msg = f"component_power_w ref {ref!r} ({float(pw):.2f} W) not found in PCB footprints."
                _LOG.warning(msg)
                diagnostics.append(msg)
                continue
            mount_idx = cu_layers.index(fp.layer) if fp.layer in cu_layers else 0
            pad_cells: set[Tuple[int, int, int]] = set()
            for p in fp.pads:
                if p.pad_type == "np_thru_hole":
                    continue
                if p.is_tht:
                    target_layers = [fp.layer] if (fp.layer in p.layers and fp.layer in cu_layers) else [ly for ly in p.layers if ly in cu_layers]
                else:
                    target_layers = [ly for ly in p.layers if ly in cu_layers]
                if not target_layers:
                    target_layers = [cu_layers[mount_idx]]

                rad = math.radians(p.angle_deg)
                ca, sa = math.cos(rad), math.sin(rad)
                hx = max(p.size_x * 0.5, 0.25 * dx)
                hy = max(p.size_y * 0.5, 0.25 * dy)
                rmax = math.hypot(hx, hy) + dx
                ix0 = max(0, int(np.searchsorted(xs, p.x - rmax)) - 1)
                ix1 = min(nx, int(np.searchsorted(xs, p.x + rmax)) + 1)
                iy0 = max(0, int(np.searchsorted(ys, p.y - rmax)) - 1)
                iy1 = min(ny, int(np.searchsorted(ys, p.y + rmax)) + 1)
                hit_xy: List[Tuple[int, int]] = []
                if ix1 > ix0 and iy1 > iy0:
                    sub_x, sub_y = np.meshgrid(xs[ix0:ix1], ys[iy0:iy1])
                    dxp, dyp = sub_x - p.x, sub_y - p.y
                    lx = dxp * ca - dyp * sa
                    ly_c = dxp * sa + dyp * ca
                    in_p = _pad_contains_local(
                        p.shape, lx, ly_c, hx, hy,
                        tol_x=0.10 * dx, tol_y=0.10 * dy,
                        rratio=float(getattr(p, "roundrect_rratio", 0.25)),
                    ) & board_mask[iy0:iy1, ix0:ix1]
                    for r_o, c_o in np.argwhere(in_p):
                        hit_xy.append((iy0 + int(r_o), ix0 + int(c_o)))
                if not hit_xy:
                    ix_c = int(np.clip(round((p.x - x0) / dx), 0, nx - 1))
                    iy_c = int(np.clip(round((p.y - y0) / dy), 0, ny - 1))
                    if not board_mask[iy_c, ix_c]:
                        dists_b = (xs[rc_board[:, 1]] - p.x) ** 2 + (ys[rc_board[:, 0]] - p.y) ** 2
                        iy_c, ix_c = map(int, rc_board[int(np.argmin(dists_b))])
                    hit_xy.append((iy_c, ix_c))
                for tly in target_layers:
                    li = cu_layers.index(tly)
                    for hy_i, hx_i in hit_xy:
                        pad_cells.add((li, hy_i, hx_i))

            if not pad_cells:
                msg = f"component_power_w ref {ref!r} has no copper pads; depositing at footprint origin on {cu_layers[mount_idx]}."
                _LOG.warning(msg)
                diagnostics.append(msg)
                ix_c = int(np.clip(round((fp.x - x0) / dx), 0, nx - 1))
                iy_c = int(np.clip(round((fp.y - y0) / dy), 0, ny - 1))
                if not board_mask[iy_c, ix_c]:
                    dists_b = (xs[rc_board[:, 1]] - fp.x) ** 2 + (ys[rc_board[:, 0]] - fp.y) ** 2
                    iy_c, ix_c = map(int, rc_board[int(np.argmin(dists_b))])
                q_w_3d[mount_idx, iy_c, ix_c] += float(pw)
            else:
                share_w = float(pw) / len(pad_cells)
                for li, hy_i, hx_i in pad_cells:
                    q_w_3d[li, hy_i, hx_i] += share_w

    # Build stacked N-layer 3D sparse thermal network (nl * n_2d DOFs)
    n_2d = int(np.sum(board_mask))
    ids_2d = np.full((ny, nx), -1, dtype=np.int32)
    ids_2d[board_mask] = np.arange(n_2d, dtype=np.int32)
    n_dof = nl * n_2d

    rows: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    vals: List[np.ndarray] = []

    def _add_th_edges(u_arr: np.ndarray, v_arr: np.ndarray, g_arr: np.ndarray) -> None:
        m = g_arr > 1e-14
        if not np.any(m):
            return
        u, v, g = u_arr[m], v_arr[m], g_arr[m]
        rows.extend([u, v, u, v])
        cols.extend([u, v, v, u])
        vals.extend([g, g, -g, -g])

    # In-plane conduction on each layer
    for l_idx in range(nl):
        kt_xy = kt_xy_layers[l_idx]
        ids = np.where(ids_2d >= 0, ids_2d + l_idx * n_2d, -1)
        uh, vh = ids[:, :-1], ids[:, 1:]
        okh = (uh >= 0) & (vh >= 0)
        if np.any(okh):
            k_e = 2.0 * kt_xy[:, :-1][okh] * kt_xy[:, 1:][okh] / np.maximum(kt_xy[:, :-1][okh] + kt_xy[:, 1:][okh], 1e-12)
            _add_th_edges(uh[okh], vh[okh], k_e * (dy_m / dx_m))
        uv, vv = ids[:-1, :], ids[1:, :]
        okv = (uv >= 0) & (vv >= 0)
        if np.any(okv):
            k_e = 2.0 * kt_xy[:-1, :][okv] * kt_xy[1:, :][okv] / np.maximum(kt_xy[:-1, :][okv] + kt_xy[1:, :][okv], 1e-12)
            _add_th_edges(uv[okv], vv[okv], k_e * (dx_m / dy_m))

    # Vertical inter-layer FR-4 conduction between adjacent copper layers
    base_nodes = np.arange(n_2d, dtype=np.int32)
    for l_idx in range(nl - 1):
        g_z_fr4 = K_FR4_Z * (dx_m * dy_m) / dz_between_m[l_idx]
        u_z = base_nodes + l_idx * n_2d
        v_z = base_nodes + (l_idx + 1) * n_2d
        _add_th_edges(u_z, v_z, np.full(n_2d, g_z_fr4, dtype=float))

    # Explicit vertical plated via & THT barrel thermal shunts ONLY where real vias/THT pads exist
    if nl >= 2:
        shunt_u: List[int] = []
        shunt_v: List[int] = []
        shunt_g: List[float] = []

        def _add_th_barrel(bx: float, by: float, drill_mm: float, barrel_layers: Sequence[str]) -> None:
            if drill_mm <= 0.05:
                return
            ix = int(np.clip(round((bx - x0) / dx), 0, nx - 1))
            iy = int(np.clip(round((by - y0) / dy), 0, ny - 1))
            id2 = int(ids_2d[iy, ix])
            if id2 < 0:
                return
            avail = [i for i, ly in enumerate(cu_layers) if ly in barrel_layers]
            if len(avail) < 2:
                return
            a_barrel_m2 = math.pi * (drill_mm + VIA_PLATING_MM) * VIA_PLATING_MM * 1e-6
            for a_i, b_i in zip(avail[:-1], avail[1:]):
                la, lb = cu_layers[a_i], cu_layers[b_i]
                dz_m = max(abs(z_mids.get(lb, b_i * 0.4) - z_mids.get(la, a_i * 0.4)) * 1e-3, 1e-4)
                shunt_u.append(a_i * n_2d + id2)
                shunt_v.append(b_i * n_2d + id2)
                shunt_g.append(K_CU * a_barrel_m2 / dz_m)

        for v in geom.vias:
            _add_th_barrel(v.x, v.y, v.drill_mm, _via_spanned_layers(v, cu_layers))
        for fp in geom.footprints:
            for p in fp.pads:
                if p.is_tht and p.pad_type != "np_thru_hole" and p.drill_mm > 0.05:
                    _add_th_barrel(p.x, p.y, p.drill_mm, p.layers)

        if shunt_u:
            _add_th_edges(
                np.array(shunt_u, dtype=np.int32),
                np.array(shunt_v, dtype=np.int32),
                np.array(shunt_g, dtype=float),
            )

    K_cond = sparse.coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n_dof, n_dof)).tocsc() if vals else sparse.csc_matrix((n_dof, n_dof))
    q_dof = np.concatenate([q_w_3d[l_idx, board_mask] for l_idx in range(nl)])

    # Top and bottom boundary convection & radiation ONLY (inner layers insulated inside FR-4)
    h_conv_arr = np.zeros(n_dof, dtype=float)
    rad_mult_arr = np.zeros(n_dof, dtype=float)
    if nl == 1:
        h_conv_arr[:] = float(h_conv_top_w_m2k) + float(h_conv_bot_w_m2k)
        rad_mult_arr[:] = 2.0
    else:
        h_conv_arr[:n_2d] = float(h_conv_top_w_m2k)
        rad_mult_arr[:n_2d] = 1.0
        h_conv_arr[(nl - 1) * n_2d :] = float(h_conv_bot_w_m2k)
        rad_mult_arr[(nl - 1) * n_2d :] = 1.0

    T_amb_k = float(t_amb_c) + 273.15
    if t_init_maps_by_layer is not None and all(
        ly in t_init_maps_by_layer and t_init_maps_by_layer[ly].shape == (ny, nx) for ly in cu_layers
    ):
        T_k = np.concatenate([t_init_maps_by_layer[ly][board_mask] + 273.15 for ly in cu_layers])
        T_k = np.where(np.isnan(T_k), T_amb_k + 5.0, T_k)
    else:
        T_k = np.full(n_dof, T_amb_k + 5.0, dtype=float)

    rad_coef = rad_mult_arr * emissivity * SIGMA_SB * (dx_m * dy_m)
    conv_da = h_conv_arr * (dx_m * dy_m)
    t_amb_4 = T_amb_k ** 4

    for _ in range(5):
        # Exact Newton-Raphson linearization of Stefan-Boltzmann radiation: 4*T^3*T_new - (3*T^4 + T_amb^4)
        t3 = T_k * T_k * T_k
        h_diag = conv_da + 4.0 * rad_coef * t3
        A = (K_cond + sparse.diags(h_diag, format="csc")).tocsc()
        rhs = q_dof + conv_da * T_amb_k + rad_coef * (3.0 * t3 * T_k + t_amb_4)
        T_new = np.maximum(spsolve(A, rhs, permc_spec="MMD_AT_PLUS_A"), 100.0)
        if np.max(np.abs(T_new - T_k)) < 0.15:
            T_k = T_new
            break
        T_k = T_new

    t_maps_by_layer: Dict[str, np.ndarray] = {}
    t_stack = np.full((nl, ny, nx), np.nan, dtype=float)
    for l_idx, ly in enumerate(cu_layers):
        tm = np.full((ny, nx), np.nan, dtype=float)
        tm[board_mask] = T_k[l_idx * n_2d : (l_idx + 1) * n_2d] - 273.15
        t_maps_by_layer[ly] = tm
        t_stack[l_idx] = tm

    t_map = np.full((ny, nx), np.nan, dtype=float)
    valid_c = ~np.all(np.isnan(t_stack), axis=0)
    t_map[valid_c] = np.nanmax(t_stack[:, valid_c], axis=0)
    idx_max = int(np.argmax(T_k))
    idx_2d_max = idx_max % n_2d
    rc_all = np.argwhere(board_mask)
    iy_m, ix_m = rc_all[idx_2d_max]
    t_max = float(T_k[idx_max] - 273.15)
    t_mean = float(np.mean(T_k - 273.15))

    return PCBThermalResult(
        t_amb_c=float(t_amb_c),
        t_max_c=t_max,
        t_mean_c=t_mean,
        t_rise_c=max(0.0, t_max - float(t_amb_c)),
        t_hotspot_xy=(float(xs[ix_m]), float(ys[iy_m])),
        total_power_w=float(np.sum(q_dof)),
        xs=xs,
        ys=ys,
        t_map_c=t_map,
        t_maps_by_layer=t_maps_by_layer,
        diagnostics=diagnostics,
    )


def _plate_check(geom: PCBGeometry, th: PCBThermalResult, h_air: float = 22.0, emissivity: float = 0.88) -> List[Dict[str, Any]]:
    """Average temperature of the board as one evenly warm plate that loses heat from both faces."""
    x0, y0, x1, y1 = geom.bbox_mm
    area = (x1 - x0) * (y1 - y0) * 1e-6
    amb = th.t_amb_c + 273.15
    if area <= 0 or th.total_power_w <= 0:
        return []
    t = amb + 10.0
    for _ in range(40):
        t = amb + th.total_power_w / (area * (h_air + 2 * emissivity * SIGMA_SB * (t * t + amb * amb) * (t + amb)))
    return [{"what": "Average board temperature", "by_hand": round(t - 273.15, 1), "solved": round(th.t_mean_c, 1), "unit": "°C", "how": f"Heat ÷ (area × air and radiation on both faces), as one even plate of {area * 1e4:.0f} cm²"}]


def solve_coupled_electro_thermal(
    geom: PCBGeometry,
    rails: Sequence[Dict[str, Any]],
    *,
    component_power_w: Optional[Dict[str, float]] = None,
    t_amb_c: float = 25.0,
    h_conv_top_w_m2k: float = 12.0,
    h_conv_bot_w_m2k: float = 10.0,
    passes: Optional[int] = None,
    max_passes: int = 8,
    tol_c: float = 0.25,
) -> Tuple[List[DCIRResult], PCBThermalResult]:
    """Run coupled electro-thermal Picard iteration (`rho(T)` <-> 3D stacked thermal) across all power rails."""
    t_map: Optional[np.ndarray] = None
    t_maps_by_layer: Optional[Dict[str, np.ndarray]] = None
    ir_res: List[DCIRResult] = []
    th_res: Optional[PCBThermalResult] = None
    prev_t_stack: Optional[np.ndarray] = None

    cov_cache_by_rail: Dict[Tuple[str, Optional[float]], Dict[str, np.ndarray]] = {}
    all_cov_cache: Dict[str, np.ndarray] = {}

    n_lim = max(1, int(passes)) if passes is not None else max(1, int(max_passes))
    for k in range(n_lim):
        ir_res = []
        for r in rails:
            r_dx = r.get("dx_mm")
            ckey = (str(r["net"]), float(r_dx) if r_dx is not None else None)
            ir = solve_dc_ir_drop(
                geom,
                net_name=r["net"],
                source_pads=r["source_pads"],
                sinks=r["sinks"],
                v_nom_v=float(r.get("v_nom_v", 24.0)),
                dx_mm=r_dx,
                temp_map_c=t_map,
                t_uniform_c=t_amb_c,
                temp_maps_by_layer=t_maps_by_layer,
                cached_cov_maps=cov_cache_by_rail.get(ckey),
            )
            cov_cache_by_rail[ckey] = ir.cov_maps
            ir_res.append(ir)
        th_res = solve_pcb_thermal(
            geom,
            ir_res,
            component_power_w=component_power_w,
            t_amb_c=t_amb_c,
            h_conv_top_w_m2k=h_conv_top_w_m2k,
            h_conv_bot_w_m2k=h_conv_bot_w_m2k,
            cached_all_cov_maps=all_cov_cache,
            t_init_maps_by_layer=t_maps_by_layer,
        )
        t_map = np.where(np.isnan(th_res.t_map_c), th_res.t_mean_c, th_res.t_map_c)
        t_maps_by_layer = {
            ly: np.where(np.isnan(tm), th_res.t_mean_c, tm)
            for ly, tm in th_res.t_maps_by_layer.items()
        }
        cur_t_stack = np.stack(list(th_res.t_maps_by_layer.values()), axis=0) if th_res.t_maps_by_layer else th_res.t_map_c
        if prev_t_stack is not None and k >= 1:
            diff_c = float(np.nanmax(np.abs(cur_t_stack - prev_t_stack)))
            if diff_c < tol_c:
                break
        prev_t_stack = cur_t_stack

    assert th_res is not None
    return ir_res, th_res


# ==============================================================================
# 5. Exact Geometry High-Voltage Clearance & Creepage Auditor
# ==============================================================================

def _seg_to_seg_dist_and_point(
    a1: Tuple[float, float],
    a2: Tuple[float, float],
    b1: Tuple[float, float],
    b2: Tuple[float, float],
) -> Tuple[float, float, float]:
    """Exact 2D segment-to-segment distance and closest point `(px_a, py_a)` on segment A."""
    ax, ay = a2[0] - a1[0], a2[1] - a1[1]
    bx, by = b2[0] - b1[0], b2[1] - b1[1]
    denom = ax * by - ay * bx
    cx, cy = b1[0] - a1[0], b1[1] - a1[1]
    if abs(denom) > 1e-12:
        t = (cx * by - cy * bx) / denom
        u = (cx * ay - cy * ax) / denom
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            return 0.0, a1[0] + t * ax, a1[1] + t * ay

    def _p2s_with_proj(px: float, py: float, s1: Tuple[float, float], s2: Tuple[float, float]) -> Tuple[float, float, float]:
        dx, dy = s2[0] - s1[0], s2[1] - s1[1]
        l2 = dx * dx + dy * dy
        if l2 <= 1e-12:
            return math.hypot(px - s1[0], py - s1[1]), s1[0], s1[1]
        t_ = max(0.0, min(1.0, ((px - s1[0]) * dx + (py - s1[1]) * dy) / l2))
        qx, qy = s1[0] + t_ * dx, s1[1] + t_ * dy
        return math.hypot(px - qx, py - qy), qx, qy

    d1, _, _ = _p2s_with_proj(a1[0], a1[1], b1, b2)
    d2, _, _ = _p2s_with_proj(a2[0], a2[1], b1, b2)
    d3, qa3x, qa3y = _p2s_with_proj(b1[0], b1[1], a1, a2)
    d4, qa4x, qa4y = _p2s_with_proj(b2[0], b2[1], a1, a2)
    cands = [
        (d1, a1[0], a1[1]),
        (d2, a2[0], a2[1]),
        (d3, qa3x, qa3y),
        (d4, qa4x, qa4y),
    ]
    return min(cands, key=lambda item: item[0])


def _seg_to_seg_dist(a1: Tuple[float, float], a2: Tuple[float, float], b1: Tuple[float, float], b2: Tuple[float, float]) -> float:
    """Exact 2D segment-to-segment distance."""
    return _seg_to_seg_dist_and_point(a1, a2, b1, b2)[0]


def _pad_perimeter_points(pad: PadGeom, step_mm: float = 0.25) -> Tuple[np.ndarray, float]:
    """Return dense boundary points of a pad (in board XY) for circle, oval, roundrect & rect."""
    rad = math.radians(pad.angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    hx, hy = pad.size_x * 0.5, pad.size_y * 0.5
    sh = str(pad.shape or "rect").lower()

    if sh == "circle":
        r = max(hx, hy)
        n = max(12, int(math.ceil(2.0 * math.pi * r / step_mm)))
        angs = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
        pts = np.column_stack([pad.x + r * np.cos(angs), pad.y + r * np.sin(angs)])
        return pts, 0.0

    if sh == "oval":
        swap = hy > hx
        a_h, b_h = (hy, hx) if swap else (hx, hy)
        r = max(b_h, 1e-4)
        hs = max(0.0, a_h - r)
        n_arc = max(6, int(math.ceil(math.pi * r / step_mm)))
        n_str = max(2, int(math.ceil(2.0 * hs / step_mm))) if hs > 1e-6 else 0
        parts: List[np.ndarray] = []
        if n_str > 0:
            parts.append(np.column_stack([np.linspace(-hs, hs, n_str, endpoint=False), np.full(n_str, -r)]))
        ang_r = np.linspace(-0.5 * math.pi, 0.5 * math.pi, n_arc, endpoint=False)
        parts.append(np.column_stack([hs + r * np.cos(ang_r), r * np.sin(ang_r)]))
        if n_str > 0:
            parts.append(np.column_stack([np.linspace(hs, -hs, n_str, endpoint=False), np.full(n_str, r)]))
        ang_l = np.linspace(0.5 * math.pi, 1.5 * math.pi, n_arc, endpoint=False)
        parts.append(np.column_stack([-hs + r * np.cos(ang_l), r * np.sin(ang_l)]))
        local = np.vstack(parts)
        if swap:
            local = np.column_stack([local[:, 1], local[:, 0]])
    elif sh == "roundrect":
        rr = max(0.0, min(hx, hy) * max(0.0, min(float(getattr(pad, "roundrect_rratio", 0.25)), 0.5)))
        ix, iy = max(0.0, hx - rr), max(0.0, hy - rr)
        n_arc = max(4, int(math.ceil(0.5 * math.pi * max(rr, 0.05) / step_mm))) if rr > 1e-4 else 1
        nx_e = max(2, int(math.ceil(2.0 * ix / step_mm))) if ix > 1e-6 else 1
        ny_e = max(2, int(math.ceil(2.0 * iy / step_mm))) if iy > 1e-6 else 1
        parts = []
        if ix > 1e-6:
            parts.append(np.column_stack([np.linspace(-ix, ix, nx_e, endpoint=False), np.full(nx_e, -hy)]))
        if rr > 1e-4:
            a0 = np.linspace(-0.5 * math.pi, 0.0, n_arc, endpoint=False)
            parts.append(np.column_stack([ix + rr * np.cos(a0), -iy + rr * np.sin(a0)]))
        if iy > 1e-6:
            parts.append(np.column_stack([np.full(ny_e, hx), np.linspace(-iy, iy, ny_e, endpoint=False)]))
        if rr > 1e-4:
            a1 = np.linspace(0.0, 0.5 * math.pi, n_arc, endpoint=False)
            parts.append(np.column_stack([ix + rr * np.cos(a1), iy + rr * np.sin(a1)]))
        if ix > 1e-6:
            parts.append(np.column_stack([np.linspace(ix, -ix, nx_e, endpoint=False), np.full(nx_e, hy)]))
        if rr > 1e-4:
            a2 = np.linspace(0.5 * math.pi, math.pi, n_arc, endpoint=False)
            parts.append(np.column_stack([-ix + rr * np.cos(a2), iy + rr * np.sin(a2)]))
        if iy > 1e-6:
            parts.append(np.column_stack([np.full(ny_e, -hx), np.linspace(iy, -iy, ny_e, endpoint=False)]))
        if rr > 1e-4:
            a3 = np.linspace(math.pi, 1.5 * math.pi, n_arc, endpoint=False)
            parts.append(np.column_stack([-ix + rr * np.cos(a3), -iy + rr * np.sin(a3)]))
        local = np.vstack(parts) if parts else np.array([[-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy]])
    else:
        nx_e = max(2, int(math.ceil(2.0 * hx / step_mm)))
        ny_e = max(2, int(math.ceil(2.0 * hy / step_mm)))
        top = np.column_stack([np.linspace(-hx, hx, nx_e), np.full(nx_e, -hy)])
        bot = np.column_stack([np.linspace(hx, -hx, nx_e), np.full(nx_e, hy)])
        rgt = np.column_stack([np.full(ny_e, hx), np.linspace(-hy, hy, ny_e)])
        lft = np.column_stack([np.full(ny_e, -hx), np.linspace(hy, -hy, ny_e)])
        local = np.vstack([top, rgt, bot, lft])

    bx = pad.x + local[:, 0] * ca + local[:, 1] * sa
    by = pad.y - local[:, 0] * sa + local[:, 1] * ca
    return np.column_stack([bx, by]), 0.0


def _extract_cutout_polygons(geom: PCBGeometry) -> List[np.ndarray]:
    """Normalize milled slot / cutout polygons from `getattr(geom, 'cutouts_mm', [])`."""
    raw = getattr(geom, "cutouts_mm", None) or []
    polys: List[np.ndarray] = []
    for item in raw:
        pts_raw = None
        if isinstance(item, dict):
            pts_raw = item.get("polygon") or item.get("pts") or item.get("vertices")
            if pts_raw is None and all(k in item for k in ("x0", "y0", "x1", "y1")):
                x0c, y0c, x1c, y1c = float(item["x0"]), float(item["y0"]), float(item["x1"]), float(item["y1"])
                pts_raw = [(x0c, y0c), (x1c, y0c), (x1c, y1c), (x0c, y1c)]
        else:
            pts_raw = item
        if pts_raw is None:
            continue
        arr = np.asarray(pts_raw, dtype=float)
        if arr.ndim == 2 and arr.shape[0] >= 3 and arr.shape[1] >= 2:
            polys.append(arr[:, :2])
    return polys


def _seg_strictly_crosses_seg(
    a1: Tuple[float, float],
    a2: Tuple[float, float],
    b1: Tuple[float, float],
    b2: Tuple[float, float],
    eps: float = 1e-7,
) -> bool:
    ax, ay = a2[0] - a1[0], a2[1] - a1[1]
    bx, by = b2[0] - b1[0], b2[1] - b1[1]
    denom = ax * by - ay * bx
    if abs(denom) <= 1e-12:
        return False
    cx, cy = b1[0] - a1[0], b1[1] - a1[1]
    t = (cx * by - cy * bx) / denom
    u = (cx * ay - cy * ax) / denom
    return (eps < t < 1.0 - eps) and (eps < u < 1.0 - eps)


def _seg_intersects_poly(a: Tuple[float, float], b: Tuple[float, float], poly: np.ndarray) -> bool:
    min_ax, max_ax = min(a[0], b[0]), max(a[0], b[0])
    min_ay, max_ay = min(a[1], b[1]), max(a[1], b[1])
    if max_ax < float(np.min(poly[:, 0])) - 1e-6 or min_ax > float(np.max(poly[:, 0])) + 1e-6:
        return False
    if max_ay < float(np.min(poly[:, 1])) - 1e-6 or min_ay > float(np.max(poly[:, 1])) + 1e-6:
        return False
    mid = np.array([[0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])]], dtype=float)
    if bool(_points_in_poly_even_odd(mid, poly)[0]):
        return True
    n_v = len(poly)
    for k in range(n_v):
        e0 = (float(poly[k, 0]), float(poly[k, 1]))
        e1 = (float(poly[(k + 1) % n_v, 0]), float(poly[(k + 1) % n_v, 1]))
        if _seg_strictly_crosses_seg(a, b, e0, e1, eps=-1e-9):
            return True
    return False


def _slot_detour_distance(
    p_a: Tuple[float, float],
    p_b: Tuple[float, float],
    slot_polys: Sequence[np.ndarray],
    board_poly: Optional[np.ndarray] = None,
) -> Tuple[float, bool]:
    """Return `(surface_path_mm, crossed_slot)` detouring around milled slots via visibility Dijkstra."""
    direct = math.hypot(p_b[0] - p_a[0], p_b[1] - p_a[1])
    if not slot_polys:
        return direct, False

    hitting = [poly for poly in slot_polys if _seg_intersects_poly(p_a, p_b, poly)]
    if not hitting:
        return direct, False

    # Gather intersecting slots and any nearby slots within the combined bounding box
    all_x = [p_a[0], p_b[0]] + [float(v[0]) for poly in hitting for v in poly]
    all_y = [p_a[1], p_b[1]] + [float(v[1]) for poly in hitting for v in poly]
    bx0, bx1 = min(all_x) - 2.0, max(all_x) + 2.0
    by0, by1 = min(all_y) - 2.0, max(all_y) + 2.0
    active_slots = [
        poly for poly in slot_polys
        if float(np.max(poly[:, 0])) >= bx0 and float(np.min(poly[:, 0])) <= bx1
        and float(np.max(poly[:, 1])) >= by0 and float(np.min(poly[:, 1])) <= by1
    ]

    nodes: List[Tuple[float, float]] = [p_a, p_b]
    for poly in active_slots:
        if board_poly is not None and len(board_poly) >= 3:
            in_b = _points_in_poly_even_odd(poly, board_poly)
            edge_b = _point_to_poly_edge_dist(poly, board_poly) <= 0.1
            valid = in_b | edge_b
            if np.any(valid):
                for idx_v in np.where(valid)[0]:
                    nodes.append((float(poly[idx_v, 0]), float(poly[idx_v, 1])))
                continue
        for v in poly:
            nodes.append((float(v[0]), float(v[1])))

    def _visible(u_pt: Tuple[float, float], v_pt: Tuple[float, float]) -> bool:
        samples = np.array([
            [u_pt[0] + 0.25 * (v_pt[0] - u_pt[0]), u_pt[1] + 0.25 * (v_pt[1] - u_pt[1])],
            [u_pt[0] + 0.50 * (v_pt[0] - u_pt[0]), u_pt[1] + 0.50 * (v_pt[1] - u_pt[1])],
            [u_pt[0] + 0.75 * (v_pt[0] - u_pt[0]), u_pt[1] + 0.75 * (v_pt[1] - u_pt[1])],
        ], dtype=float)
        for poly in active_slots:
            in_s = _points_in_poly_even_odd(samples, poly)
            if np.any(in_s):
                ed = _point_to_poly_edge_dist(samples[in_s], poly)
                if np.any(ed > 1e-5):
                    return False
            n_v = len(poly)
            for k in range(n_v):
                e0 = (float(poly[k, 0]), float(poly[k, 1]))
                e1 = (float(poly[(k + 1) % n_v, 0]), float(poly[(k + 1) % n_v, 1]))
                if _seg_strictly_crosses_seg(u_pt, v_pt, e0, e1):
                    return False
        return True

    n_nodes = len(nodes)
    dist = [1e18] * n_nodes
    dist[0] = 0.0
    pq: List[Tuple[float, int]] = [(0.0, 0)]
    while pq:
        d_u, u = heapq.heappop(pq)
        if d_u > dist[u] + 1e-12:
            continue
        if u == 1:
            return d_u, True
        u_pt = nodes[u]
        for v in range(n_nodes):
            if v == u:
                continue
            w_uv = math.hypot(nodes[v][0] - u_pt[0], nodes[v][1] - u_pt[1])
            nd = d_u + w_uv
            if nd >= dist[v] - 1e-12 or nd >= dist[1]:
                continue
            if _visible(u_pt, nodes[v]):
                dist[v] = nd
                heapq.heappush(pq, (nd, v))

    return (dist[1] if dist[1] < 1e17 else 999.0), True


@dataclass
class HVClearanceViolation:
    net_a: str
    net_b: str
    delta_v: float
    layer: str
    measured_mm: float
    required_mm: float
    x: float
    y: float
    violation_type: str = "clearance"


@dataclass
class HVClearanceAudit:
    passed: bool
    min_margin_mm: float
    pairs_checked: int
    violations: List[HVClearanceViolation]
    pair_summaries: List[Dict[str, Any]]
    vertical_checks: List[Dict[str, Any]] = field(default_factory=list)
    diagnostics: List[str] = field(default_factory=list)


def audit_hv_clearance_creepage(
    geom: PCBGeometry,
    net_voltages: Dict[str, float],
    *,
    extra_check_nets: Sequence[str] = (),
    standard: str = "IPC2221B",
    min_delta_v: float = 30.0,
    altitude_m: float = 2000.0,
    reinforced: bool = False,
    cti_group: str = "IIIb",
    pollution_degree: int = 2,
) -> HVClearanceAudit:
    """Audit minimum edge-to-edge clearance, IEC 62368-1 creepage (incl. slots & altitude) & vertical dielectric stress.

    Checks EVERY copper primitive (tracks, via annuli, pads, and filled zone contours) on EVERY layer.
    Enforces uncoated IPC-2221B `B2` whenever either feature is an exposed pad/via; `B4` only between
    soldermask-coated tracks/zones. Fails closed if `net_voltages` is empty or copper zones are unfilled.
    """
    # Fail closed on missing voltage map or unfilled copper zones
    if not net_voltages:
        msg = "Fail-closed HV audit: `net_voltages` dictionary is empty."
        return HVClearanceAudit(
            passed=False,
            min_margin_mm=0.0,
            pairs_checked=0,
            violations=[
                HVClearanceViolation(
                    net_a="<MISSING_NET_VOLTAGES>", net_b="<ALL>", delta_v=0.0, layer="ALL",
                    measured_mm=0.0, required_mm=0.0, x=0.0, y=0.0, violation_type="invalid_input",
                )
            ],
            pair_summaries=[],
            diagnostics=[msg],
        )

    if len(geom.zones) > 0 and not getattr(geom, "zones_filled", True):
        msg = "Fail-closed HV audit: PCB contains unfilled copper zones (`zones_filled=False`)."
        return HVClearanceAudit(
            passed=False,
            min_margin_mm=0.0,
            pairs_checked=0,
            violations=[
                HVClearanceViolation(
                    net_a="<UNFILLED_ZONES>", net_b="<ALL>", delta_v=0.0, layer="ALL",
                    measured_mm=0.0, required_mm=0.0, x=0.0, y=0.0, violation_type="invalid_input",
                )
            ],
            pair_summaries=[],
            diagnostics=[msg],
        )

    cu_layers = tuple(geom.copper_layer_names)
    all_nets = sorted(
        {t.net_name for t in geom.tracks if t.net_name}
        | {v.net_name for v in geom.vias if v.net_name}
        | {p.net_name for fp in geom.footprints for p in fp.pads if p.net_name}
        | {z.net_name for z in geom.zones if not z.is_keepout and z.net_name}
    )
    v_of = {n: float(net_voltages.get(n, 0.0)) for n in all_nets}
    hv_nets = [n for n, vv in net_voltages.items() if n in all_nets and abs(vv) >= min_delta_v * 0.5]
    gnd_zero_nets = [n for n in all_nets if abs(v_of[n]) <= 1.0]
    compare_nets = sorted(set(all_nets)) if not extra_check_nets else sorted(set(hv_nets) | set(extra_check_nets) | set(gnd_zero_nets))
    compare_set = set(compare_nets)

    slot_polys = _extract_cutout_polygons(geom)
    board_poly_arr = np.asarray(geom.board_outline, dtype=float) if len(geom.board_outline) >= 3 else None

    # Pre-index tracks per (layer, net) with cached bboxes, and build cached cKDTrees ONCE per (layer, net)
    tracks_by_ln: Dict[str, Dict[str, List[Tuple[TrackSeg, float, float, float, float]]]] = {ly: {} for ly in cu_layers}
    for tr in geom.tracks:
        if tr.layer in tracks_by_ln and tr.net_name in compare_set:
            tracks_by_ln[tr.layer].setdefault(tr.net_name, []).append(
                (tr, min(tr.x1, tr.x2), min(tr.y1, tr.y2), max(tr.x1, tr.x2), max(tr.y1, tr.y2))
            )

    samples_by_layer: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for ly in cu_layers:
        per_net_pts: Dict[str, List[np.ndarray]] = {}
        per_net_rad: Dict[str, List[np.ndarray]] = {}
        per_net_exp: Dict[str, List[np.ndarray]] = {}

        def _add(nm: str, xy: np.ndarray, rad: np.ndarray, exposed: bool) -> None:
            per_net_pts.setdefault(nm, []).append(xy)
            per_net_rad.setdefault(nm, []).append(rad)
            per_net_exp.setdefault(nm, []).append(np.full(len(xy), exposed, dtype=bool))

        for tr, _, _, _, _ in [item for nm in compare_nets for item in tracks_by_ln[ly].get(nm, [])]:
            n_s = max(2, int(math.ceil(tr.length_mm / 0.25)) + 1)
            ts = np.linspace(0.0, 1.0, n_s)
            xy = np.column_stack([tr.x1 + (tr.x2 - tr.x1) * ts, tr.y1 + (tr.y2 - tr.y1) * ts])
            _add(tr.net_name, xy, np.full(n_s, tr.width_mm * 0.5), False)

        for v in geom.vias:
            if v.net_name in compare_set and ly in _via_spanned_layers(v, cu_layers):
                _add(v.net_name, np.array([[v.x, v.y]]), np.array([v.size_mm * 0.5]), True)

        for fp in geom.footprints:
            for p in fp.pads:
                if p.pad_type != "np_thru_hole" and ly in p.layers and p.net_name in compare_set:
                    pts, _ = _pad_perimeter_points(p, step_mm=0.25)
                    _add(p.net_name, pts, np.zeros(len(pts)), True)

        for z in geom.filled_zones_for(ly):
            if z.net_name not in compare_set:
                continue
            for poly in z.filled_polygons.get(ly, []):
                arr = np.asarray(poly, dtype=float)
                if len(arr) < 3:
                    continue
                seg_pts: List[np.ndarray] = [arr]
                p_next = np.roll(arr, -1, axis=0)
                lens = np.hypot(p_next[:, 0] - arr[:, 0], p_next[:, 1] - arr[:, 1])
                for k in np.where(lens > 0.5)[0]:
                    ns = max(2, int(math.ceil(lens[k] / 0.40)))
                    ts = np.linspace(0.0, 1.0, ns, endpoint=False)[1:]
                    seg_pts.append(np.column_stack([
                        arr[k, 0] + (p_next[k, 0] - arr[k, 0]) * ts,
                        arr[k, 1] + (p_next[k, 1] - arr[k, 1]) * ts,
                    ]))
                all_p = np.vstack(seg_pts)
                _add(z.net_name, all_p, np.zeros(len(all_p)), False)

        layer_cache: Dict[str, Dict[str, Any]] = {}
        for nm in per_net_pts:
            pts_all = np.vstack(per_net_pts[nm])
            rad_all = np.concatenate(per_net_rad[nm])
            exp_all = np.concatenate(per_net_exp[nm])
            m_exp = exp_all
            m_coat = ~exp_all
            layer_cache[nm] = {
                "pts": pts_all,
                "rad": rad_all,
                "exp": exp_all,
                "tree_all": cKDTree(pts_all),
                "pts_exp": pts_all[m_exp] if np.any(m_exp) else None,
                "rad_exp": rad_all[m_exp] if np.any(m_exp) else None,
                "tree_exp": cKDTree(pts_all[m_exp]) if np.any(m_exp) else None,
                "pts_coat": pts_all[m_coat] if np.any(m_coat) else None,
                "rad_coat": rad_all[m_coat] if np.any(m_coat) else None,
                "tree_coat": cKDTree(pts_all[m_coat]) if np.any(m_coat) else None,
            }
        samples_by_layer[ly] = layer_cache

    violations: List[HVClearanceViolation] = []
    pair_summaries: List[Dict[str, Any]] = []
    vertical_checks: List[Dict[str, Any]] = []
    min_margin = 999.0
    pairs_checked = 0

    std_u = standard.upper()
    is_iec = ("IEC62368" in std_u) or ("IEC60664" in std_u)
    alt_mult = iec60664_altitude_factor(altitude_m)
    reinf_mult = 2.0 if (reinforced and is_iec) else 1.0

    def _layer_has_mask(ly: str) -> bool:
        if ly == "F.Cu":
            return any(s.kind == "mask" and ("F" in s.name or not s.name) for s in geom.stackup.layers)
        if ly == "B.Cu":
            return any(s.kind == "mask" and ("B" in s.name or not s.name) for s in geom.stackup.layers)
        return False

    def _eval_creepage(
        pts_1: np.ndarray,
        rad_1: np.ndarray,
        pts_2: np.ndarray,
        rad_2: np.ndarray,
        tree_2: cKDTree,
        dists_12: np.ndarray,
        idxs_12: np.ndarray,
        gaps_12: np.ndarray,
        req_creep: float,
    ) -> Tuple[float, float, float]:
        """Compute minimum surface creepage detouring around milled `cutouts_mm` slots."""
        k0 = int(np.argmin(gaps_12))
        gap_min = float(gaps_12[k0])
        px_0, py_0 = float(pts_1[k0, 0]), float(pts_1[k0, 1])
        if not slot_polys or gap_min >= req_creep:
            return gap_min, px_0, py_0

        cand_idx = np.where(gaps_12 < req_creep * 1.25)[0]
        if len(cand_idx) == 0:
            return gap_min, px_0, py_0

        # Check representative candidates (endpoints + slot-vertex neighbors + evenly spaced)
        if len(cand_idx) > 32:
            pick = set(int(cand_idx[j]) for j in np.linspace(0, len(cand_idx) - 1, 24, dtype=int))
            pick.add(k0)
            for sp in slot_polys:
                for vx, vy in sp:
                    dv_sq = (pts_1[cand_idx, 0] - vx) ** 2 + (pts_1[cand_idx, 1] - vy) ** 2
                    pick.add(int(cand_idx[int(np.argmin(dv_sq))]))
            cand_eval = sorted(pick)
        else:
            cand_eval = [int(c) for c in cand_idx]

        k_knn = min(6, len(pts_2))
        best_creep = 1e9
        best_xy = (px_0, py_0)
        for ci in cand_eval:
            pa = (float(pts_1[ci, 0]), float(pts_1[ci, 1]))
            ra = float(rad_1[ci])
            if k_knn > 1:
                _, nb_idxs = tree_2.query(pts_1[ci], k=k_knn)
                nb_list = [int(j) for j in np.atleast_1d(nb_idxs)]
            else:
                nb_list = [int(idxs_12[ci])]
            for j in nb_list:
                pb = (float(pts_2[j, 0]), float(pts_2[j, 1]))
                rb = float(rad_2[j])
                d_surf, _ = _slot_detour_distance(pa, pb, slot_polys, board_poly_arr)
                g_surf = d_surf - ra - rb
                if g_surf < best_creep:
                    best_creep = g_surf
                    best_xy = pa
        if best_creep > 1e8:
            return gap_min, px_0, py_0
        return best_creep, best_xy[0], best_xy[1]

    def _refine_tracks(
        ly: str,
        na_t: str,
        nb_t: str,
        gap_init: float,
        px_init: float,
        py_init: float,
        req_lim: float,
    ) -> Tuple[float, float, float]:
        tr_a = tracks_by_ln.get(ly, {}).get(na_t, [])
        tr_b = tracks_by_ln.get(ly, {}).get(nb_t, [])
        if not tr_a or not tr_b or gap_init >= max(req_lim * 1.6, 1.5):
            return gap_init, px_init, py_init
        g_best, px_b, py_b = gap_init, px_init, py_init
        pad_s = max(req_lim * 2.0, 2.0)
        for ta, ax0, ay0, ax1, ay1 in tr_a:
            for tb, bx0, by0, bx1, by1 in tr_b:
                pad_tot = ta.width_mm + tb.width_mm + pad_s
                if ax1 + pad_tot < bx0 or ax0 - pad_tot > bx1:
                    continue
                if ay1 + pad_tot < by0 or ay0 - pad_tot > by1:
                    continue
                d_cc, qx, qy = _seg_to_seg_dist_and_point((ta.x1, ta.y1), (ta.x2, ta.y2), (tb.x1, tb.y1), (tb.x2, tb.y2))
                d_seg = d_cc - 0.5 * (ta.width_mm + tb.width_mm)
                if d_seg < g_best:
                    g_best = d_seg
                    px_b, py_b = qx, qy
        return g_best, px_b, py_b

    def _refine_pts_vs_tracks(
        ly: str,
        pts_e: np.ndarray,
        rad_e: np.ndarray,
        trk_net: str,
        gap_init: float,
        px_init: float,
        py_init: float,
        req_lim: float,
    ) -> Tuple[float, float, float]:
        tr_b = tracks_by_ln.get(ly, {}).get(trk_net, [])
        if not tr_b or gap_init >= max(req_lim * 1.6, 1.5) or len(pts_e) == 0:
            return gap_init, px_init, py_init
        g_best, px_b, py_b = gap_init, px_init, py_init
        pad_s = max(req_lim * 2.0, 2.0)
        pe_x0, pe_x1 = float(np.min(pts_e[:, 0])), float(np.max(pts_e[:, 0]))
        pe_y0, pe_y1 = float(np.min(pts_e[:, 1])), float(np.max(pts_e[:, 1]))
        rad_max = float(np.max(rad_e)) if len(rad_e) else 0.0
        for tb, bx0, by0, bx1, by1 in tr_b:
            pad_tot = tb.width_mm + rad_max + pad_s
            if bx1 + pad_tot < pe_x0 or bx0 - pad_tot > pe_x1 or by1 + pad_tot < pe_y0 or by0 - pad_tot > pe_y1:
                continue
            dx_t, dy_t = tb.x2 - tb.x1, tb.y2 - tb.y1
            l2 = dx_t * dx_t + dy_t * dy_t
            if l2 <= 1e-12:
                dists = np.hypot(pts_e[:, 0] - tb.x1, pts_e[:, 1] - tb.y1)
            else:
                u = np.clip(((pts_e[:, 0] - tb.x1) * dx_t + (pts_e[:, 1] - tb.y1) * dy_t) / l2, 0.0, 1.0)
                dists = np.hypot(pts_e[:, 0] - (tb.x1 + u * dx_t), pts_e[:, 1] - (tb.y1 + u * dy_t))
            gaps = dists - rad_e - 0.5 * tb.width_mm
            k = int(np.argmin(gaps))
            if float(gaps[k]) < g_best:
                g_best = float(gaps[k])
                px_b, py_b = float(pts_e[k, 0]), float(pts_e[k, 1])
        return g_best, px_b, py_b

    # Adjacent copper layer pairs for vertical inter-layer dielectric stress check
    adj_diel_pairs: List[Tuple[str, str, float]] = []
    cu_stack_indices = [i for i, sly in enumerate(geom.stackup.layers) if sly.kind == "copper" and sly.name in cu_layers]
    for a_idx, b_idx in zip(cu_stack_indices[:-1], cu_stack_indices[1:]):
        la = geom.stackup.layers[a_idx].name
        lb = geom.stackup.layers[b_idx].name
        d_mm = sum(
            sly.thickness_mm
            for sly in geom.stackup.layers[a_idx + 1 : b_idx]
            if sly.kind in ("core", "prepreg")
        )
        if d_mm > 0.0:
            adj_diel_pairs.append((la, lb, d_mm))

    # Check every pair (hv_net, other_net) with |V_a - V_b| >= min_delta_v
    checked_net_pairs: set[Tuple[str, str]] = set()
    for na in hv_nets:
        for nb in compare_nets:
            if na == nb:
                continue
            pair_key = (min(na, nb), max(na, nb))
            if pair_key in checked_net_pairs:
                continue
            dv = abs(v_of[na] - v_of[nb])
            if dv < min_delta_v:
                continue
            checked_net_pairs.add(pair_key)
            pairs_checked += 1

            best_info: Optional[Tuple[str, float, float, float, float]] = None

            for ly in cu_layers:
                smap = samples_by_layer.get(ly, {})
                if na not in smap or nb not in smap:
                    continue
                ca = smap[na]
                cb = smap[nb]
                is_int = ly not in ("F.Cu", "B.Cu")

                if is_int:
                    req_clr = ipc2221b_min_clearance_mm(dv, "B1") * alt_mult * reinf_mult
                    dists, idxs = cb["tree_all"].query(ca["pts"], k=1)
                    gaps = dists - ca["rad"] - cb["rad"][idxs]
                    k_min = int(np.argmin(gaps))
                    gap_ly = float(gaps[k_min])
                    px_a, py_a = float(ca["pts"][k_min, 0]), float(ca["pts"][k_min, 1])
                    gap_ly, px_a, py_a = _refine_tracks(ly, na, nb, gap_ly, px_a, py_a, req_clr)
                    if ca["pts_exp"] is not None:
                        gap_ly, px_a, py_a = _refine_pts_vs_tracks(ly, ca["pts_exp"], ca["rad_exp"], nb, gap_ly, px_a, py_a, req_clr)
                    if cb["pts_exp"] is not None:
                        gap_ly, px_a, py_a = _refine_pts_vs_tracks(ly, cb["pts_exp"], cb["rad_exp"], na, gap_ly, px_a, py_a, req_clr)
                    margin_ly = gap_ly - req_clr
                    vtype = "clearance"
                    meas_ly, req_ly = gap_ly, req_clr
                else:
                    has_mask = _layer_has_mask(ly)
                    req_b2 = ipc2221b_min_clearance_mm(dv, "B2") * alt_mult * reinf_mult
                    req_b4 = ipc2221b_min_clearance_mm(dv, "B4") * alt_mult * reinf_mult
                    req_creep_iec = iec62368_creepage_mm(dv, cti_group=cti_group, reinforced=reinforced, pollution_degree=pollution_degree) if is_iec else 0.0

                    # Sub-checks: (label, pts1, rad1, pts2, rad2, tree2, req_air_clear, is_coated_only)
                    sub_results: List[Tuple[float, float, float, float, float, str]] = []
                    if not has_mask:
                        dists, idxs = cb["tree_all"].query(ca["pts"], k=1)
                        gaps = dists - ca["rad"] - cb["rad"][idxs]
                        k0 = int(np.argmin(gaps))
                        g0, px0, py0 = _refine_tracks(ly, na, nb, float(gaps[k0]), float(ca["pts"][k0, 0]), float(ca["pts"][k0, 1]), req_b2)
                        if ca["pts_exp"] is not None:
                            g0, px0, py0 = _refine_pts_vs_tracks(ly, ca["pts_exp"], ca["rad_exp"], nb, g0, px0, py0, req_b2)
                        if cb["pts_exp"] is not None:
                            g0, px0, py0 = _refine_pts_vs_tracks(ly, cb["pts_exp"], cb["rad_exp"], na, g0, px0, py0, req_b2)
                        sub_results.append((g0 - req_b2, g0, req_b2, px0, py0, "clearance"))
                        if is_iec:
                            req_cr = max(req_b2, req_creep_iec)
                            gc, pxc, pyc = _eval_creepage(ca["pts"], ca["rad"], cb["pts"], cb["rad"], cb["tree_all"], dists, idxs, gaps, req_cr)
                            sub_results.append((gc - req_cr, gc, req_cr, pxc, pyc, "creepage"))
                    else:
                        # 1) Exposed A vs Any B (requires B2)
                        if ca["pts_exp"] is not None:
                            dists, idxs = cb["tree_all"].query(ca["pts_exp"], k=1)
                            gaps = dists - ca["rad_exp"] - cb["rad"][idxs]
                            k0 = int(np.argmin(gaps))
                            g0, px0, py0 = _refine_pts_vs_tracks(
                                ly, ca["pts_exp"], ca["rad_exp"], nb,
                                float(gaps[k0]), float(ca["pts_exp"][k0, 0]), float(ca["pts_exp"][k0, 1]), req_b2,
                            )
                            sub_results.append((g0 - req_b2, g0, req_b2, px0, py0, "clearance"))
                            if is_iec:
                                req_cr = max(req_b2, req_creep_iec)
                                gc, pxc, pyc = _eval_creepage(ca["pts_exp"], ca["rad_exp"], cb["pts"], cb["rad"], cb["tree_all"], dists, idxs, gaps, req_cr)
                                sub_results.append((gc - req_cr, gc, req_cr, pxc, pyc, "creepage"))

                        # 2) Any A vs Exposed B (requires B2)
                        if cb["pts_exp"] is not None:
                            dists, idxs = ca["tree_all"].query(cb["pts_exp"], k=1)
                            gaps = dists - cb["rad_exp"] - ca["rad"][idxs]
                            k0 = int(np.argmin(gaps))
                            g0, px0, py0 = _refine_pts_vs_tracks(
                                ly, cb["pts_exp"], cb["rad_exp"], na,
                                float(gaps[k0]), float(ca["pts"][int(idxs[k0]), 0]), float(ca["pts"][int(idxs[k0]), 1]), req_b2,
                            )
                            sub_results.append((g0 - req_b2, g0, req_b2, px0, py0, "clearance"))
                            if is_iec:
                                req_cr = max(req_b2, req_creep_iec)
                                gc, pxc, pyc = _eval_creepage(cb["pts_exp"], cb["rad_exp"], ca["pts"], ca["rad"], ca["tree_all"], dists, idxs, gaps, req_cr)
                                sub_results.append((gc - req_cr, gc, req_cr, pxc, pyc, "creepage"))

                        # 3) Coated Track/Zone A vs Coated Track/Zone B (uses B4)
                        if ca["pts_coat"] is not None and cb["pts_coat"] is not None:
                            dists, idxs = cb["tree_coat"].query(ca["pts_coat"], k=1)
                            gaps = dists - ca["rad_coat"] - cb["rad_coat"][idxs]
                            k0 = int(np.argmin(gaps))
                            g0, px0, py0 = _refine_tracks(
                                ly, na, nb, float(gaps[k0]),
                                float(ca["pts_coat"][k0, 0]), float(ca["pts_coat"][k0, 1]), req_b4,
                            )
                            sub_results.append((g0 - req_b4, g0, req_b4, px0, py0, "clearance"))
                            if is_iec:
                                req_cr = max(req_b4, req_creep_iec)
                                gc, pxc, pyc = _eval_creepage(ca["pts_coat"], ca["rad_coat"], cb["pts_coat"], cb["rad_coat"], cb["tree_coat"], dists, idxs, gaps, req_cr)
                                sub_results.append((gc - req_cr, gc, req_cr, pxc, pyc, "creepage"))

                    if not sub_results:
                        continue
                    margin_ly, meas_ly, req_ly, px_a, py_a, vtype = min(sub_results, key=lambda item: item[0])

                if best_info is None or margin_ly < (best_info[1] - best_info[2]):
                    best_info = (ly, meas_ly, req_ly, px_a, py_a)
                if meas_ly < req_ly:
                    violations.append(
                        HVClearanceViolation(
                            net_a=na, net_b=nb, delta_v=dv, layer=ly,
                            measured_mm=round(meas_ly, 4), required_mm=round(req_ly, 4),
                            x=round(px_a, 2), y=round(py_a, 2),
                            violation_type=vtype,
                        )
                    )

            # Vertical inter-layer dielectric check across adjacent stackup dielectric layers
            req_b1_v = ipc2221b_min_clearance_mm(dv, "B1") * alt_mult * reinf_mult
            req_bd_v = (dv / 1000.0) / 15.0  # <= 15 kV/mm FR-4 dielectric breakdown limit
            req_dti = 0.40 if (reinforced and is_iec) else 0.0
            req_vert = max(req_b1_v, req_bd_v, req_dti)
            for la, lb, d_diel_mm in adj_diel_pairs:
                smap_a = samples_by_layer.get(la, {})
                smap_b = samples_by_layer.get(lb, {})
                for l1, n1, s1, l2, n2, s2 in (
                    (la, na, smap_a.get(na), lb, nb, smap_b.get(nb)),
                    (la, nb, smap_a.get(nb), lb, na, smap_b.get(na)),
                ):
                    if s1 is None or s2 is None:
                        continue
                    dists_v, idxs_v = s2["tree_all"].query(s1["pts"], k=1)
                    overlap_edge = dists_v <= (s1["rad"] + s2["rad"][idxs_v] + 1e-3)
                    ox = oy = None
                    if np.any(overlap_edge):
                        k_ov = int(np.where(overlap_edge)[0][0])
                        ox, oy = float(s1["pts"][k_ov, 0]), float(s1["pts"][k_ov, 1])
                    else:
                        in_z2 = geom.points_in_filled_zone(s1["pts"], l2, n2)
                        if np.any(in_z2):
                            k_ov = int(np.where(in_z2)[0][0])
                            ox, oy = float(s1["pts"][k_ov, 0]), float(s1["pts"][k_ov, 1])
                        else:
                            in_z1 = geom.points_in_filled_zone(s2["pts"], l1, n1)
                            if np.any(in_z1):
                                k_ov = int(np.where(in_z1)[0][0])
                                ox, oy = float(s2["pts"][k_ov, 0]), float(s2["pts"][k_ov, 1])
                    if ox is None or oy is None:
                        continue
                    e_kv_mm = (dv / 1000.0) / max(d_diel_mm, 1e-6)
                    v_margin = d_diel_mm - req_vert
                    vertical_checks.append({
                        "net_a": n1, "net_b": n2, "delta_v": dv,
                        "layers": f"{l1}<->{l2}", "dielectric_mm": round(d_diel_mm, 4),
                        "required_mm": round(req_vert, 4), "field_kv_mm": round(e_kv_mm, 3),
                        "margin_mm": round(v_margin, 4),
                    })
                    if d_diel_mm < req_vert or e_kv_mm > 15.0:
                        violations.append(
                            HVClearanceViolation(
                                net_a=n1, net_b=n2, delta_v=dv, layer=f"{l1}<->{l2}",
                                measured_mm=round(d_diel_mm, 4), required_mm=round(req_vert, 4),
                                x=round(ox, 2), y=round(oy, 2),
                                violation_type="vertical_dielectric",
                            )
                        )
                        min_margin = min(min_margin, v_margin)

            if best_info is not None:
                ly_b, gap_b, req_b, bx, by = best_info
                mgn = gap_b - req_b
                if mgn < min_margin:
                    min_margin = mgn
                pair_summaries.append({
                    "net_a": na, "net_b": nb, "delta_v": dv,
                    "worst_layer": ly_b, "min_gap_mm": round(gap_b, 4),
                    "required_mm": round(req_b, 4), "margin_mm": round(mgn, 4),
                    "x": round(bx, 2), "y": round(by, 2),
                })

    if not pair_summaries and not violations:
        min_margin = 99.0
    elif min_margin > 900.0 and violations:
        min_margin = min(v.measured_mm - v.required_mm for v in violations)

    return HVClearanceAudit(
        passed=(len(violations) == 0),
        min_margin_mm=float(min_margin),
        pairs_checked=pairs_checked,
        violations=violations,
        pair_summaries=sorted(pair_summaries, key=lambda d: d["margin_mm"]),
        vertical_checks=vertical_checks,
    )


# ==============================================================================
# 6. Switching Hot-Loop & TVS Clamp Parasitic Inductance Extractor
# ==============================================================================

def extract_loop_inductance(
    geom: PCBGeometry,
    loop_nodes: Sequence[str],
    *,
    di_dt_a_ns: float = 1.0,
    trace_layer: str = "F.Cu",
) -> Dict[str, Any]:
    """Estimate switching/TVS clamp loop parasitic inductance (nH) and overshoot V from routed PCB geometry.

    Traces real copper routes along `loop_nodes`, accounts for missing/split reference planes,
    divides via inductance by parallel via count, and includes enclosed loop area flux.
    """
    matched_pads: List[PadGeom] = []
    for node in loop_nodes:
        if "." in node:
            ref, pin = node.split(".", 1)
            matches = geom.find_pad(ref, pin)
        else:
            matches = geom.find_pad(node)
        if matches:
            matched_pads.append(matches[0])
    if len(matched_pads) < 2:
        return {"loop_length_mm": 0.0, "loop_area_mm2": 0.0, "l_loop_nh": 0.0, "v_overshoot_v": 0.0}

    cu_layers = tuple(geom.copper_layer_names) or ("F.Cu",)
    _, h_nom_mm, _, _ = geom.stackup.nearest_reference_plane_gap(trace_layer)

    def _trace_net_route(p_a: PadGeom, p_b: PadGeom) -> Optional[List[Dict[str, Any]]]:
        """Shortest routed copper path between two same-net pads using tracks, vias & filled zones."""
        net = p_a.net_name
        if not net or net != p_b.net_name:
            return None
        trks = geom.tracks_for_net(net)
        vias = geom.vias_for_net(net)
        pts_nodes: List[Tuple[float, float, str]] = []
        node_idx: Dict[Tuple[float, float, str], int] = {}

        def _get_node(x: float, y: float, ly: str) -> int:
            key = (round(x, 3), round(y, 3), ly)
            if key not in node_idx:
                node_idx[key] = len(pts_nodes)
                pts_nodes.append((x, y, ly))
            return node_idx[key]

        adj: Dict[int, List[Tuple[int, float, Dict[str, Any]]]] = {}

        def _add_undir(u: int, v: int, w: float, meta: Dict[str, Any]) -> None:
            if u == v:
                return
            adj.setdefault(u, []).append((v, w, meta))
            adj.setdefault(v, []).append((u, w, meta))

        for tr in trks:
            u = _get_node(tr.x1, tr.y1, tr.layer)
            v = _get_node(tr.x2, tr.y2, tr.layer)
            _add_undir(u, v, tr.length_mm, {
                "kind": "track", "x1": tr.x1, "y1": tr.y1, "x2": tr.x2, "y2": tr.y2,
                "width_mm": tr.width_mm, "layer": tr.layer, "len_mm": tr.length_mm,
            })

        # Add pad anchor nodes on their layers
        a_nodes = [_get_node(p_a.x, p_a.y, ly) for ly in p_a.layers if ly in cu_layers]
        b_nodes = [_get_node(p_b.x, p_b.y, ly) for ly in p_b.layers if ly in cu_layers]
        if not a_nodes or not b_nodes:
            return None

        # Via barrel transitions + parallel via clustering
        via_nodes_by_layer: Dict[str, List[Tuple[int, ViaGeom]]] = {}
        for v in vias:
            sp_lys = _via_spanned_layers(v, cu_layers)
            v_ids = [_get_node(v.x, v.y, ly) for ly in sp_lys]
            for ly_v, nid_v in zip(sp_lys, v_ids):
                via_nodes_by_layer.setdefault(ly_v, []).append((nid_v, v))
            n_par = sum(1 for vv in vias if math.hypot(vv.x - v.x, vv.y - v.y) <= 3.5)
            for u_v, w_v in zip(v_ids[:-1], v_ids[1:]):
                _add_undir(u_v, w_v, 0.25, {
                    "kind": "via", "x": v.x, "y": v.y, "drill_mm": v.drill_mm,
                    "n_par": max(1, n_par), "len_mm": 0.0,
                })

        # Connect nearby same-layer nodes (pads, track endpoints, vias) within copper contact radius
        pad_tol_a = max(p_a.size_x, p_a.size_y) * 0.5 + 0.35
        pad_tol_b = max(p_b.size_x, p_b.size_y) * 0.5 + 0.35
        nodes_by_ly: Dict[str, List[int]] = {}
        for idx_n, (_, _, ly_n) in enumerate(pts_nodes):
            nodes_by_ly.setdefault(ly_n, []).append(idx_n)

        for ly_n, id_list in nodes_by_ly.items():
            m = len(id_list)
            for i in range(m):
                ni = id_list[i]
                xi, yi, _ = pts_nodes[ni]
                for j in range(i + 1, m):
                    nj = id_list[j]
                    xj, yj, _ = pts_nodes[nj]
                    d_ij = math.hypot(xj - xi, yj - yi)
                    tol_ij = 0.25
                    if ni in a_nodes or nj in a_nodes:
                        tol_ij = max(tol_ij, pad_tol_a)
                    if ni in b_nodes or nj in b_nodes:
                        tol_ij = max(tol_ij, pad_tol_b)
                    if d_ij <= tol_ij:
                        _add_undir(ni, nj, d_ij, {
                            "kind": "bridge", "x1": xi, "y1": yi, "x2": xj, "y2": yj,
                            "width_mm": 1.0, "layer": ly_n, "len_mm": d_ij,
                        })

        # Connect pads sharing a filled copper pour on the same layer
        for ly_z in cu_layers:
            if not geom.filled_zones_for(ly_z, net):
                continue
            pts_chk = np.array([[p_a.x, p_a.y], [p_b.x, p_b.y]], dtype=float)
            if np.all(geom.points_in_filled_zone(pts_chk, ly_z, net, radius=0.5)):
                ua = _get_node(p_a.x, p_a.y, ly_z)
                ub = _get_node(p_b.x, p_b.y, ly_z)
                d_z = math.hypot(p_b.x - p_a.x, p_b.y - p_a.y)
                _add_undir(ua, ub, d_z, {
                    "kind": "zone", "x1": p_a.x, "y1": p_a.y, "x2": p_b.x, "y2": p_b.y,
                    "width_mm": max(4.0, 0.4 * d_z), "layer": ly_z, "len_mm": d_z,
                })

        # Multi-source Dijkstra from a_nodes to any b_node
        b_set = set(b_nodes)
        dist: Dict[int, float] = {}
        parent: Dict[int, Tuple[int, Dict[str, Any]]] = {}
        pq_d: List[Tuple[float, int]] = []
        for sa in a_nodes:
            dist[sa] = 0.0
            heapq.heappush(pq_d, (0.0, sa))

        target_hit: Optional[int] = None
        while pq_d:
            du, u = heapq.heappop(pq_d)
            if du > dist.get(u, 1e18) + 1e-12:
                continue
            if u in b_set:
                target_hit = u
                break
            for v, w, meta in adj.get(u, []):
                nd = du + w
                if nd < dist.get(v, 1e18):
                    dist[v] = nd
                    parent[v] = (u, meta)
                    heapq.heappush(pq_d, (nd, v))

        if target_hit is None:
            return None
        path_segs: List[Dict[str, Any]] = []
        cur = target_hit
        while cur in parent:
            prev_n, meta = parent[cur]
            path_segs.append(meta)
            cur = prev_n
        path_segs.reverse()
        return path_segs

    loop_poly_pts: List[Tuple[float, float]] = [(matched_pads[0].x, matched_pads[0].y)]
    routed_len = 0.0
    l_trace_nh = 0.0
    l_plane_detour_nh = 0.0
    l_via_nh = 0.0
    via_clusters_seen: List[Tuple[float, float]] = []
    par_via_counts: List[int] = []
    all_solid_plane = True

    def _accumulate_copper_segment(x1: float, y1: float, x2: float, y2: float, w_mm: float, ly: str) -> None:
        nonlocal routed_len, l_trace_nh, l_plane_detour_nh, all_solid_plane
        seg_len = math.hypot(x2 - x1, y2 - y1)
        if seg_len <= 1e-6:
            return
        routed_len += seg_len
        ref_ly, h_seg, _, _ = geom.stackup.nearest_reference_plane_gap(ly)
        has_ref = bool(ref_ly and geom.filled_zones_for(ref_ly))
        l_base_per_mm = 1.257 * h_seg / max(w_mm + h_seg, 0.15)
        if not has_ref:
            all_solid_plane = False
            h_eff = max(h_seg, 6.0)
            l_no_plane = 0.2 * (math.log(max(2.0 * h_eff / max(w_mm, 0.1), 1.5)) + 0.5)
            l_trace_nh += seg_len * l_base_per_mm
            l_plane_detour_nh += seg_len * max(0.0, l_no_plane - l_base_per_mm)
            return

        n_s = max(2, int(math.ceil(seg_len / 0.45)) + 1)
        ts = np.linspace(0.0, 1.0, n_s)
        pts_s = np.column_stack([x1 + (x2 - x1) * ts, y1 + (y2 - y1) * ts])
        cov_s = geom.points_in_filled_zone(pts_s, str(ref_ly), None)
        cov_frac = float(np.mean(cov_s))
        len_cov = seg_len * cov_frac
        len_uncov = seg_len * (1.0 - cov_frac)
        l_trace_nh += len_cov * l_base_per_mm
        if len_uncov > 0.20:
            all_solid_plane = False
            l_trace_nh += len_uncov * l_base_per_mm
            l_plane_detour_nh += len_uncov * 0.65

    for k in range(len(matched_pads)):
        pa = matched_pads[k]
        pb = matched_pads[(k + 1) % len(matched_pads)]
        routed = _trace_net_route(pa, pb)
        if routed:
            for seg in routed:
                if seg["kind"] in ("track", "bridge", "zone"):
                    _accumulate_copper_segment(seg["x1"], seg["y1"], seg["x2"], seg["y2"], seg["width_mm"], seg["layer"])
                    loop_poly_pts.append((seg["x2"], seg["y2"]))
                elif seg["kind"] == "via":
                    vx, vy = seg["x"], seg["y"]
                    if not any(math.hypot(vx - cx, vy - cy) <= 1.5 for cx, cy in via_clusters_seen):
                        via_clusters_seen.append((vx, vy))
                        n_par = max(1, int(seg["n_par"]))
                        par_via_counts.append(n_par)
                        l_single = 0.2 * h_nom_mm * (math.log(max(4.0 * h_nom_mm / max(seg["drill_mm"], 0.20), 1.2)) + 1.0)
                        l_via_nh += l_single / n_par
        else:
            # Component body bridge or unrouted chord leg
            w_leg = max(0.8, 0.5 * (max(pa.size_x, pa.size_y) + max(pb.size_x, pb.size_y)))
            ly_leg = pa.layers[0] if pa.layers else trace_layer
            _accumulate_copper_segment(pa.x, pa.y, pb.x, pb.y, w_leg, ly_leg)
            loop_poly_pts.append((pb.x, pb.y))

        # Check parallel plane-stitching vias near non-THT pads if no explicit via was traversed
        if not pa.is_tht and pa.net_name and "In1.Cu" not in pa.layers:
            near_v = [vv for vv in geom.vias_for_net(pa.net_name) if math.hypot(vv.x - pa.x, vv.y - pa.y) <= 3.5]
            if near_v and not any(math.hypot(pa.x - cx, pa.y - cy) <= 3.5 for cx, cy in via_clusters_seen):
                via_clusters_seen.append((pa.x, pa.y))
                n_par = len(near_v)
                par_via_counts.append(n_par)
                d_v = float(np.median([vv.drill_mm for vv in near_v]))
                l_single = 0.2 * h_nom_mm * (math.log(max(4.0 * h_nom_mm / max(d_v, 0.20), 1.2)) + 1.0)
                l_via_nh += l_single / n_par

    # Enclosed shoelace loop area across full routed polyline
    area2 = 0.0
    for k in range(len(loop_poly_pts)):
        x1, y1 = loop_poly_pts[k]
        x2, y2 = loop_poly_pts[(k + 1) % len(loop_poly_pts)]
        area2 += x1 * y2 - x2 * y1
    area_mm2 = abs(area2) * 0.5

    l_area_nh = (0.015 if all_solid_plane else 0.060) * math.sqrt(area_mm2)
    l_total_nh = l_trace_nh + l_plane_detour_nh + l_via_nh + l_area_nh
    v_over = l_total_nh * float(di_dt_a_ns)

    return {
        "loop_nodes": list(loop_nodes),
        "loop_perimeter_mm": round(routed_len, 2),
        "routed_length_mm": round(routed_len, 2),
        "loop_area_mm2": round(area_mm2, 2),
        "plane_gap_mm": round(h_nom_mm, 4),
        "has_solid_plane": all_solid_plane,
        "n_par_vias": int(sum(par_via_counts)) if par_via_counts else 0,
        "l_trace_nh": round(l_trace_nh, 2),
        "l_plane_detour_nh": round(l_plane_detour_nh, 2),
        "l_via_nh": round(l_via_nh, 2),
        "l_area_nh": round(l_area_nh, 2),
        "l_loop_nh": round(l_total_nh, 2),
        "v_overshoot_v": round(v_over, 2),
    }


# ==============================================================================
# 7. Dark-Orange Minimal Engineering 4-Panel Dashboard
# ==============================================================================

def plot_pcb_power_thermal_dashboard(
    geom: PCBGeometry,
    primary_ir: DCIRResult,
    thermal: PCBThermalResult,
    hv_audit: HVClearanceAudit,
    out_png: Path | str,
    *,
    board_name: str = "PCB Power & Thermal",
    all_ir: Sequence[DCIRResult] = (),
) -> Path:
    """Render VeriMent Minimal Dark-Orange 4-panel DC IR / Current Crowding / 2.5D Thermal / Margin report."""
    out_p = Path(out_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    fig, axs = plt.subplots(2, 2, figsize=(13.8, 9.2), dpi=140, facecolor="#121212")
    fig.suptitle(
        f"{board_name} — Multi-Layer DC IR-Drop, Current Crowding & Coupled 2.5D Thermal",
        fontsize=12.5, fontweight="bold", color="#f26c1d", y=0.975,
    )
    for ax in axs.flat:
        ax.set_facecolor("#1a1a1a")
        ax.tick_params(colors="#d4d4d4", labelsize=8.3)
        for sp in ax.spines.values():
            sp.set_color("#333333")

    ext = [geom.bbox_mm[0], geom.bbox_mm[2], geom.bbox_mm[3], geom.bbox_mm[1]]  # KiCad Y-down origin top-left
    bpoly = np.asarray(geom.board_outline + [geom.board_outline[0]]) if geom.board_outline else None

    def _draw_outline(ax: plt.Axes) -> None:
        if bpoly is not None:
            ax.plot(bpoly[:, 0], bpoly[:, 1], color="#666666", lw=1.0)
        ax.set_aspect("equal", adjustable="box")
        ax.set_xlabel("X (mm)", color="#cccccc", fontsize=8.5)
        ax.set_ylabel("Y (mm)", color="#cccccc", fontsize=8.5)

    # Panel 1: DC IR-Drop / bounce map on worst/primary layer (mV magnitude from V_nom)
    ax = axs[0, 0]
    drop_layers = {ly: np.abs(primary_ir.v_nom_v - vm) * 1e3 for ly, vm in primary_ir.v_maps.items()}
    best_ly = max(drop_layers.keys(), key=lambda k: float(np.nanmax(drop_layers[k])) if not np.all(np.isnan(drop_layers[k])) else -1.0)
    im1 = ax.imshow(drop_layers[best_ly], extent=ext, origin="upper", cmap="inferno", aspect="equal")
    _draw_outline(ax)
    cb1 = fig.colorbar(im1, ax=ax, fraction=0.045, pad=0.03)
    cb1.ax.tick_params(colors="#d4d4d4", labelsize=7.5)
    cb1.set_label("IR Drop (mV)", color="#cccccc", fontsize=8)
    ax.set_title(
        f"1. DC IR-Drop [{primary_ir.net_name} on {best_ly}] | Peak ΔV={primary_ir.v_drop_mv:.1f} mV",
        color="#e6e6e6", fontsize=9.8, fontweight="bold",
    )

    # Panel 2: Peak Current Density J across all layers + hotspot marker
    ax = axs[0, 1]
    j_comb = np.zeros_like(next(iter(primary_ir.j_maps.values())))
    for jm in primary_ir.j_maps.values():
        j_comb = np.maximum(j_comb, jm)
    im2 = ax.imshow(j_comb, extent=ext, origin="upper", cmap="magma", aspect="equal")
    ax.scatter([primary_ir.j_max_xyz[0]], [primary_ir.j_max_xyz[1]], s=75, facecolors="none", edgecolors="#f26c1d", lw=2.0, label=f"Peak J={primary_ir.j_max_a_mm2:.1f} A/mm² ({primary_ir.j_max_xyz[2]})")
    if primary_ir.i_via_worst_xy:
        ax.scatter([primary_ir.i_via_worst_xy[0]], [primary_ir.i_via_worst_xy[1]], s=55, marker="^", color="#4ec968", label=f"Max Via={primary_ir.i_via_max_a:.2f} A")
    _draw_outline(ax)
    cb2 = fig.colorbar(im2, ax=ax, fraction=0.045, pad=0.03)
    cb2.ax.tick_params(colors="#d4d4d4", labelsize=7.5)
    cb2.set_label("Current Density (A/mm²)", color="#cccccc", fontsize=8)
    ax.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.5, loc="lower right")
    ax.set_title("2. Current Density & Via Crowding (All Layers Max)", color="#e6e6e6", fontsize=9.8, fontweight="bold")

    # Panel 3: Coupled 2.5D Thermal Map
    ax = axs[1, 0]
    im3 = ax.imshow(thermal.t_map_c, extent=ext, origin="upper", cmap="hot", aspect="equal")
    ax.scatter([thermal.t_hotspot_xy[0]], [thermal.t_hotspot_xy[1]], s=80, marker="x", color="#4ec968", lw=2.0, label=f"Tmax={thermal.t_max_c:.1f} °C (+{thermal.t_rise_c:.1f} K)")
    _draw_outline(ax)
    cb3 = fig.colorbar(im3, ax=ax, fraction=0.045, pad=0.03)
    cb3.ax.tick_params(colors="#d4d4d4", labelsize=7.5)
    cb3.set_label("Board Temp (°C)", color="#cccccc", fontsize=8)
    ax.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.5, loc="lower right")
    ax.set_title(f"3. Coupled 2.5D Electro-Thermal (P_tot={thermal.total_power_w:.2f} W, Tamb={thermal.t_amb_c:.0f} °C)", color="#e6e6e6", fontsize=9.8, fontweight="bold")

    # Panel 4: Rail & HV Clearance Audit Summary Bars
    ax = axs[1, 1]
    ax.grid(True, axis="x", color="#2a2a2a", alpha=0.7, lw=0.6)
    items: List[Tuple[str, float, str]] = []
    for ir in (all_ir if all_ir else [primary_ir]):
        items.append((f"{ir.net_name}\nΔV (mV)", ir.v_drop_mv, "#f26c1d"))
        items.append((f"{ir.net_name}\nR (mΩ)", ir.r_path_mohm, "#e5b53a"))
    items.append(("Thermal\nRise (K)", thermal.t_rise_c, "#e05252" if thermal.t_rise_c > 55 else "#4ec968"))
    if hv_audit.pairs_checked > 0:
        hv_show = min(hv_audit.min_margin_mm, 10.0)
        items.append(("HV Min\nMargin (mm)", hv_show, "#e05252" if hv_show < 0 else "#4ec968"))

    labels = [it[0] for it in items]
    vals = [it[1] for it in items]
    cols = [it[2] for it in items]
    y_pos = np.arange(len(items))
    bars = ax.barh(y_pos, vals, color=cols, edgecolor="#333333", height=0.58)
    ax.set_yticks(y_pos)
    ax.set_yticklabels(labels, color="#d4d4d4", fontsize=8.0)
    ax.invert_yaxis()
    ax.axvline(0.0, color="#666666", lw=0.9)
    for b, v in zip(bars, vals):
        ax.text(max(v, 0.0) + max(abs(max(vals, default=1.0)) * 0.02, 0.1), b.get_y() + b.get_height() * 0.5, f"{v:.2f}", va="center", color="#e6e6e6", fontsize=8.0)
    ax.set_xlabel("Measured Value (mV / mΩ / K / mm)", color="#cccccc", fontsize=8.5)
    ax.set_title(f"4. Multi-Rail Power, Thermal & HV Clearance ({len(hv_audit.violations)} viol)", color="#e6e6e6", fontsize=9.8, fontweight="bold")

    fig.tight_layout(rect=[0, 0, 1, 0.945])
    fig.savefig(out_p, dpi=140, facecolor="#121212")
    plt.close(fig)
    return out_p


# ==============================================================================
# 8. VeriMent Registry Solver (`elec.pcb_power_thermal`)
# ==============================================================================

@REGISTRY.register(
    solver_id="pcb_power_thermal",
    check_ids=["elec.pcb_power_thermal"],
    tier=Tier.T1_LIVE_GEOM,
    description="Geometry-extracted multi-layer DC IR-drop, via crowding, 2.5D thermal PDE, hot-loop L & HV clearance.",
)
def run_pcb_power_thermal(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    elec = design.electronics or {}
    raw_boards = elec.get("boards")
    boards = [b for b in raw_boards if isinstance(b, dict)] if isinstance(raw_boards, list) and raw_boards else [elec]

    # Collect boards that declare power/thermal physics config
    entries: List[Tuple[str, Path, Dict[str, Any]]] = []
    omitted_boards: List[Tuple[str, str]] = []
    for idx, b in enumerate(boards):
        cfg = b.get("pcb_physics") or b.get("power_thermal")
        pcb_rel = b.get("kicad_pcb")
        b_lbl = str(b.get("pcb_name", f"PCB_{idx+1}"))
        if isinstance(cfg, dict) and pcb_rel:
            pp = design.resolve_path(pcb_rel)
            if pp.exists():
                entries.append((b_lbl, pp, cfg))
        elif pcb_rel and design.resolve_path(pcb_rel).exists():
            omitted_boards.append((b_lbl, str(pcb_rel)))

    if not entries:
        return []

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    culprits: List[Culprit] = []
    if len(boards) > 1:
        for b_lbl, pcb_rel in omitted_boards:
            culprits.append(
                Culprit(
                    f"{b_lbl}:Physics_Omitted",
                    f"{b_lbl} defines `{pcb_rel}` but omitted `pcb_physics` config — power/thermal audit skipped.",
                    Status.WARN,
                )
            )
    arts: List[ArtifactRef] = []

    worst_vdrop_mv = 0.0
    worst_t_max_c = 25.0
    worst_j_amm2 = 0.0
    worst_via_a = 0.0
    min_hv_margin_mm = 999.0
    total_hv_viol = 0
    board_summaries: List[str] = []
    raw_boards_out: Dict[str, Any] = {}

    for bname, pcb_path, cfg in entries:
        geom = extract_pcb_geometry(pcb_path)
        rails = cfg.get("rails", [])
        comp_pwr = {str(k): float(v) for k, v in (cfg.get("component_power_w") or {}).items()}
        t_amb = float(cfg.get("t_amb_c", 25.0))
        h_top = float(cfg.get("h_conv_top_w_m2k", 12.0))
        h_bot = float(cfg.get("h_conv_bot_w_m2k", 10.0))

        if rails:
            passes_val = int(cfg["passes"]) if "passes" in cfg else None
            ir_list, th_res = solve_coupled_electro_thermal(
                geom, rails, component_power_w=comp_pwr, t_amb_c=t_amb,
                h_conv_top_w_m2k=h_top, h_conv_bot_w_m2k=h_bot,
                passes=passes_val,
                max_passes=int(cfg.get("max_passes", 8)),
            )
        else:
            ir_list = []
            th_res = solve_pcb_thermal(
                geom, [], component_power_w=comp_pwr, t_amb_c=t_amb,
                h_conv_top_w_m2k=h_top, h_conv_bot_w_m2k=h_bot,
            )

        # Limits
        t_limit_c = float(cfg.get("max_board_temp_c", 95.0))
        j_limit_amm2 = float(cfg.get("max_current_density_a_mm2", 80.0))
        has_explicit_via_limit = "max_via_current_a" in cfg
        via_limit_a = float(cfg.get("max_via_current_a", 4.5))

        for ir, rcfg in zip(ir_list, rails):
            max_vdrop = float(rcfg.get("max_vdrop_mv", cfg.get("max_vdrop_mv", 350.0)))
            worst_vdrop_mv = max(worst_vdrop_mv, ir.v_drop_mv)
            worst_j_amm2 = max(worst_j_amm2, ir.j_max_a_mm2)
            worst_via_a = max(worst_via_a, ir.i_via_max_a)
            if ir.disconnected_sinks > 0:
                culprits.append(Culprit(f"{bname}:{ir.net_name}", f"{ir.disconnected_sinks} sink pad(s) disconnected from source!", Status.FAIL))
            if ir.v_drop_mv > max_vdrop:
                culprits.append(Culprit(f"{bname}:{ir.net_name}", f"DC IR drop {ir.v_drop_mv:.1f} mV > limit {max_vdrop:.1f} mV!", Status.FAIL))
            if ir.j_max_a_mm2 > j_limit_amm2:
                jx, jy, jly = ir.j_max_xyz
                culprits.append(Culprit(f"{bname}:{ir.net_name}", f"Current density crowding {ir.j_max_a_mm2:.1f} A/mm² > {j_limit_amm2:.1f} A/mm² at ({jx:.1f},{jy:.1f} {jly})!", Status.FAIL))

            # Per-via / plated-THT barrel ampacity scaled by plated Cu area alongside 4.5 A default
            worst_vr: Optional[Dict[str, Any]] = None
            worst_vr_ratio = 0.0
            worst_vr_lim = via_limit_a
            for vr in ir.via_currents:
                amp_area = float(vr.get("ampacity_a", via_limit_a))
                if vr.get("kind") == "tht":
                    lim_vr = max(via_limit_a, amp_area)
                elif has_explicit_via_limit:
                    lim_vr = min(via_limit_a, amp_area) if float(vr.get("drill_mm", 0.6)) < 0.55 else via_limit_a
                else:
                    lim_vr = amp_area
                ratio = float(vr["current_a"]) / max(lim_vr, 1e-6)
                if ratio > 1.0 and ratio > worst_vr_ratio:
                    worst_vr_ratio = ratio
                    worst_vr = vr
                    worst_vr_lim = lim_vr
            if worst_vr is not None:
                culprits.append(
                    Culprit(
                        f"{bname}:{ir.net_name}",
                        f"Via barrel current {worst_vr['current_a']:.2f} A > {worst_vr_lim:.2f} A (drill={worst_vr['drill_mm']:.2f}mm) at ({worst_vr['x']:.1f},{worst_vr['y']:.1f})!",
                        Status.FAIL,
                    )
                )

        worst_t_max_c = max(worst_t_max_c, th_res.t_max_c)
        if th_res.t_max_c > t_limit_c:
            culprits.append(Culprit(f"{bname}:Thermal", f"Peak PCB temperature {th_res.t_max_c:.1f} °C > limit {t_limit_c:.1f} °C at {th_res.t_hotspot_xy}!", Status.FAIL))
        for dmsg in th_res.diagnostics:
            culprits.append(Culprit(f"{bname}:ThermalDiag", dmsg, Status.WARN))

        net_voltages = {str(k): float(v) for k, v in (cfg.get("net_voltages") or {}).items()}
        hv_min_dv = float(cfg.get("min_delta_v", 30.0))
        hv_audit = audit_hv_clearance_creepage(
            geom,
            net_voltages,
            standard=str(cfg.get("hv_standard", "IPC2221B")),
            min_delta_v=hv_min_dv,
            altitude_m=float(cfg.get("altitude_m", 2000.0)),
            reinforced=bool(cfg.get("reinforced", False)),
            cti_group=str(cfg.get("cti_group", "IIIb")),
            pollution_degree=int(cfg.get("pollution_degree", 2)),
        )
        if (
            len(net_voltages) >= 2
            and (max(net_voltages.values()) - min(net_voltages.values())) >= hv_min_dv
            and hv_audit.pairs_checked == 0
            and hv_audit.passed
        ):
            culprits.append(
                Culprit(
                    f"{bname}:HV_Audit",
                    f"`net_voltages` was configured but 0 net pairs had ΔV >= {hv_min_dv:.1f} V — check net voltages/names!",
                    Status.FAIL,
                )
            )
        total_hv_viol += len(hv_audit.violations)
        if hv_audit.pairs_checked > 0 or not hv_audit.passed:
            min_hv_margin_mm = min(min_hv_margin_mm, hv_audit.min_margin_mm)
        for v in hv_audit.violations[:5]:
            culprits.append(
                Culprit(
                    f"{bname}:HV_{v.net_a}_{v.net_b}",
                    f"HV {v.violation_type} violation ({v.layer}, ΔV={v.delta_v:.0f}V): {v.measured_mm:.3f} mm < required {v.required_mm:.3f} mm at ({v.x},{v.y})",
                    Status.FAIL,
                )
            )

        # Hot-loop inductance audits
        loops_out = []
        for lcfg in cfg.get("hot_loops", []):
            lres = extract_loop_inductance(
                geom, lcfg.get("nodes", []),
                di_dt_a_ns=float(lcfg.get("di_dt_a_ns", 1.0)),
                trace_layer=str(lcfg.get("layer", "F.Cu")),
            )
            max_over_v = lcfg.get("max_overshoot_v")
            if max_over_v is not None and lres["v_overshoot_v"] > float(max_over_v):
                culprits.append(Culprit(f"{bname}:{lcfg.get('name', 'HotLoop')}", f"Switching loop L={lres['l_loop_nh']:.1f} nH gives {lres['v_overshoot_v']:.1f} V > {max_over_v} V!", Status.FAIL))
            loops_out.append(lres)

        if ir_list:
            slug = bname.lower().replace(" ", "_")
            dash = plot_pcb_power_thermal_dashboard(
                geom, max(ir_list, key=lambda r: r.p_joule_w), th_res, hv_audit,
                out_dir / f"pcb_power_thermal_{slug}.png",
                board_name=bname, all_ir=ir_list,
            )
            arts.append(ArtifactRef(f"{bname} Power/Thermal Map", str(dash), "image"))

        scene_err = None
        try:
            from env_core.live_viewer import LiveSessionHub, build_pcb_thermal_scene

            slug3 = bname.lower().replace(" ", "_")
            scene = build_pcb_thermal_scene(
                scene_id=f"pcb_thermal_{slug3}",
                title=f"Board temperature — {bname}",
                xs=th_res.xs,
                ys=th_res.ys,
                temp_maps_c=th_res.t_maps_by_layer or {"F.Cu": th_res.t_map_c},
                thickness_mm=geom.thickness_mm,
                t_amb_c=t_amb,
                temp_limit_c=t_limit_c,
                hotspot_xy=th_res.t_hotspot_xy,
                readout=[
                    {"label": "Hottest point", "value": round(th_res.t_max_c, 1), "unit": "°C", "limit": t_limit_c, "sense": "max"},
                    {"label": "Average", "value": round(th_res.t_mean_c, 1), "unit": "°C"},
                    {"label": "Heat", "value": round(th_res.total_power_w, 2), "unit": "W"},
                    *([{"label": "Worst voltage drop", "value": round(max(r.v_drop_mv for r in ir_list), 1), "unit": "mV"}] if ir_list else []),
                ],
                method={
                    "solver": "VeriMent board solver",
                    "analysis": "Steady heat flow in every copper layer, with trace losses" if ir_list else "Steady heat flow in every copper layer",
                    "mesh": f"{len(th_res.xs)} by {len(th_res.ys)} squares on {max(1, len(th_res.t_maps_by_layer or {}))} layers, {abs(float(th_res.xs[1] - th_res.xs[0])):.2f} mm",
                    "loads": f"{th_res.total_power_w:.2f} W from parts and traces",
                    "held": f"Air at {t_amb:g} °C on both faces",
                    "assumes": "Still air, bare board. No enclosure or heat sink",
                    "accuracy": "Parts are flat heat patches, so a chip's own case runs hotter. Not checked on a real board",
                },
                hand=_plate_check(geom, th_res),
            )
            scene_p = Path(out_dir) / f"pcb_thermal_{slug3}_scene3d.json"
            scene_p.write_text(json.dumps(scene, ensure_ascii=False), encoding="utf-8")
            if not os.environ.get("VERIMENT_LIVE_DISABLE"):
                LiveSessionHub().publish_scene3d(scene["scene_id"], f"Thermal · {bname}", scene, badge=f"{th_res.t_max_c:.0f} °C", status="ready")
        except Exception as exc:  # noqa: BLE001
            scene_err = f"{type(exc).__name__}: {exc}"

        raw_boards_out[bname] = {
            **({"scene3d_error": scene_err} if scene_err else {}),
            "rails": [{"net": r.net_name, "v_drop_mv": round(r.v_drop_mv, 2), "r_mohm": round(r.r_path_mohm, 3), "j_max_a_mm2": round(r.j_max_a_mm2, 2), "i_via_max_a": round(r.i_via_max_a, 2)} for r in ir_list],
            "t_max_c": round(th_res.t_max_c, 2),
            "hv_violations": len(hv_audit.violations),
            "min_hv_margin_mm": round(hv_audit.min_margin_mm, 3),
            "hot_loops": loops_out,
        }
        board_summaries.append(f"{bname}: ΔVmax={max((r.v_drop_mv for r in ir_list), default=0.0):.1f}mV, Tmax={th_res.t_max_c:.1f}°C, HV_viol={len(hv_audit.violations)}")

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity in (Status.WARN, Status.MARGINAL) for c in culprits)
    st = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)
    hv_disp = round(min_hv_margin_mm, 3) if min_hv_margin_mm < 500 else 99.0

    return [
        GradeCard(
            check_id="elec.pcb_power_thermal",
            title=f"PCB Multi-Layer DC IR-Drop, 2.5D Thermal & HV Clearance ({len(entries)} board{'s' if len(entries)>1 else ''})",
            discipline="power",
            tier=Tier.T1_LIVE_GEOM,
            status=st,
            summary=" | ".join(board_summaries),
            solver="veriment.pcb_physics_fvm",
            margin=1.0 if st == Status.PASS else (-float(len(culprits)) if has_fail else 0.1),
            confidence_note="Extracted directly from `.kicad_pcb` tracks, vias, pads & filled zones using VOF multi-layer FVM + coupled 2.5D heat equation + IPC-2221B geometry scan.",
            metrics=[
                Metric("Worst Rail DC IR Drop", round(worst_vdrop_mv, 1), "mV", status=Status.PASS if not any("IR drop" in c.message for c in culprits) else Status.FAIL),
                Metric("Peak Coupled PCB Temp", round(worst_t_max_c, 1), "°C", status=Status.PASS if not any("temperature" in c.message for c in culprits) else Status.FAIL),
                Metric("Peak Copper Current Density", round(worst_j_amm2, 1), "A/mm²"),
                Metric("Peak Single-Via Current", round(worst_via_a, 2), "A"),
                Metric("HV Clearance Violations", total_hv_viol, "", "0", status=Status.PASS if total_hv_viol == 0 else Status.FAIL),
                Metric("Min HV Clearance Margin", hv_disp, "mm"),
            ],
            culprits=culprits[:15],
            artifacts=arts,
            raw={"boards": raw_boards_out},
        )
    ]
