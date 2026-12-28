"""2D Inhomogeneous Laplace FEM EM Field Solver & Geometry-Extracted PCB SI/Eye/TDR/PDN Suite.

Supports DC–20 GHz / 1–10+ Gbps differential links, controlled-impedance RF lines,
return-path discontinuities, via open-stub resonances, NEXT/FEXT crosstalk, Causal ABCD/IFFT
TDR & PRBS-7 Eye Diagrams (with `ngspice.dll` O/T sanity), and live `ngspice.dll` PDN sweeps extracted
directly from native KiCad `.kicad_pcb` geometry (`PCBGeometry`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve
from scipy.spatial import cKDTree

from cad_adapters.kicad.libraries import find_ngspice_dll
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.eda_kicad import NgSpiceSession
from solvers.pcb_extractor import PCBGeometry, TrackSeg, ViaGeom, extract_pcb_geometry


C0 = 299792458.0                  # m / s
EPS0 = 8.8541878128e-12           # F / m
MU0 = 4.0e-7 * math.pi            # H / m
ETA0 = math.sqrt(MU0 / EPS0)      # ~376.730313 Ohm
SIGMA_CU = 5.80e7                 # S / m


# ==============================================================================
# 1. Analytical Reference Formulas (Hammerstad-Jensen, Wadell, Cohn)
# ==============================================================================

def analytic_microstrip_z0(w_mm: float, h_mm: float, er: float, t_mm: float = 0.035) -> Tuple[float, float]:
    """Hammerstad-Jensen (1980) coated/thickness-corrected microstrip `(Z0_ohm, eps_eff)`."""
    er = max(float(er), 1.0)
    u = max(w_mm / max(h_mm, 1e-6), 1e-4)
    if t_mm > 0 and h_mm > 0:
        tn = max(t_mm / h_mm, 1e-6)
        du1 = (tn / math.pi) * math.log(1.0 + (4.0 * math.e) / (tn * (1.0 / math.tanh(math.sqrt(6.517 * u))) ** 2))
        dur = 0.5 * (1.0 + 1.0 / math.cosh(math.sqrt(max(er - 1.0, 0.0)))) * du1
        ur = max(u + dur, 1e-4)
    else:
        ur = u
    a = 1.0 + (1.0 / 49.0) * math.log((ur ** 4 + (ur / 52.0) ** 2) / (ur ** 4 + 0.432)) + (1.0 / 18.7) * math.log(1.0 + (ur / 18.1) ** 3)
    b = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
    e_eff = 0.5 * (er + 1.0) + 0.5 * (er - 1.0) * (1.0 + 10.0 / ur) ** (-a * b)
    fu = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / ur) ** 0.7528))
    z01 = (ETA0 / (2.0 * math.pi)) * math.log(fu / ur + math.sqrt(1.0 + (2.0 / ur) ** 2))
    z0 = z01 / math.sqrt(e_eff)
    return float(z0), float(e_eff)


def analytic_stripline_z0(w_mm: float, b_mm: float, er: float, t_mm: float = 0.035) -> float:
    """Wadell / Cohn symmetric stripline characteristic impedance (`b_mm` = ground-to-ground dielectric + t)."""
    b = max(b_mm, t_mm + 1e-4)
    tb = min(t_mm / b, 0.45)
    cf = (1.0 / math.pi) * (
        (2.0 / (1.0 - tb)) * math.log(1.0 / (1.0 - tb) + 1.0)
        - (1.0 / (1.0 - tb) - 1.0) * math.log(1.0 / ((1.0 - tb) ** 2) - 1.0)
    ) if tb > 1e-4 else (2.0 / math.pi) * math.log(2.0)
    if w_mm / max(b - t_mm, 1e-4) >= 0.35:
        ct_over_eps = 4.0 * w_mm / (b - t_mm) + 4.0 * cf
        return float((ETA0 / math.sqrt(er)) / max(ct_over_eps, 1e-9))
    # Narrow strip blend (IPC-2141 / Cohn)
    z_narrow = (60.0 / math.sqrt(er)) * math.log(4.0 * b / (0.67 * math.pi * (0.8 * w_mm + t_mm)))
    ct_over_eps = 4.0 * w_mm / (b - t_mm) + 4.0 * cf
    z_wide = (ETA0 / math.sqrt(er)) / max(ct_over_eps, 1e-9)
    alpha = min(1.0, (w_mm / max(b - t_mm, 1e-4)) / 0.35)
    return float((1.0 - alpha) * z_narrow + alpha * z_wide)


def analytic_asym_stripline_z0(
    w_mm: float,
    h1_mm: float,
    h2_mm: float,
    er1: float,
    er2: Optional[float] = None,
    t_mm: float = 0.035,
) -> float:
    """Offset/asymmetric stripline impedance via Wadell half-space parallel capacitance decomposition."""
    e2 = float(er2) if er2 is not None else er1
    if abs(h1_mm - h2_mm) <= 0.02 * max(h1_mm + h2_mm, 1e-4) and abs(er1 - e2) <= 0.05:
        return analytic_stripline_z0(w_mm, h1_mm + t_mm + h2_mm, 0.5 * (er1 + e2), t_mm)
    z1 = analytic_stripline_z0(w_mm, 2.0 * max(h1_mm, 1e-4) + t_mm, er1, t_mm)
    z2 = analytic_stripline_z0(w_mm, 2.0 * max(h2_mm, 1e-4) + t_mm, e2, t_mm)
    return float(2.0 / (1.0 / max(z1, 1e-6) + 1.0 / max(z2, 1e-6)))


def analytic_diff_microstrip(w_mm: float, s_mm: float, h_mm: float, er: float, t_mm: float = 0.035) -> Tuple[float, float, float]:
    """Kirschning-Jansen (1984) finite-thickness edge-coupled differential microstrip `(Z_diff, Z_even, Z_odd)`."""
    z0, e_eff = analytic_microstrip_z0(w_mm, h_mm, er, t_mm)
    u = max(w_mm / max(h_mm, 1e-6), 1e-4)
    g = max(s_mm / max(h_mm, 1e-6), 1e-4)
    v = u * (20.0 + g * g) / (10.0 + g * g) + g * math.exp(-g)
    ae = 1.0 + math.log((v ** 4 + (v / 52.0) ** 2) / (v ** 4 + 0.432)) / 49.0 + math.log(1.0 + (v / 18.1) ** 3) / 18.7
    be = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
    ee_even = 0.5 * (er + 1.0) + 0.5 * (er - 1.0) * (1.0 + 10.0 / v) ** (-ae * be)
    a0 = 0.7287 * (e_eff - 0.5 * (er + 1.0)) * (1.0 - math.exp(-0.179 * u))
    b0 = 0.747 * er / (0.15 + er)
    c0_kj = b0 - (b0 - 0.207) * math.exp(-0.414 * u)
    d0 = 0.593 + 0.694 * math.exp(-0.562 * u)
    ee_odd = (0.5 * (er + 1.0) + a0 - e_eff) * math.exp(-c0_kj * (g ** d0)) + e_eff
    q1 = 0.8695 * (u ** 0.194)
    q2 = 1.0 + 0.7519 * g + 0.189 * (g ** 2.31)
    q3 = 0.1975 + (16.6 + (8.4 / g) ** 6) ** (-0.387) + math.log((g ** 10) / (1.0 + (g / 3.4) ** 10)) / 241.0
    q4 = (2.0 * q1 / q2) / (math.exp(-g) * (u ** q3) + (2.0 - math.exp(-g)) * (u ** (-q3)))
    q5 = 1.794 + 1.14 * math.log(1.0 + 0.638 / (g + 0.517 * (g ** 2.43)))
    q6 = 0.2305 + math.log((g ** 10) / (1.0 + (g / 5.8) ** 10)) / 281.3 + math.log(1.0 + 0.598 * (g ** 1.154)) / 5.1
    q7 = (10.0 + 190.0 * g * g) / (1.0 + 82.3 * (g ** 3))
    q8 = math.exp(-6.5 - 0.95 * math.log(g) - min((g / 0.15) ** 5, 50.0))
    q9 = math.log(q7) * (q8 + 1.0 / 16.5)
    q10 = (q2 * q4 - q5 * math.exp(math.log(u) * q6 * (u ** (-q9)))) / q2
    z_even = z0 * math.sqrt(e_eff / ee_even) / max(1.0 - (z0 / ETA0) * math.sqrt(e_eff) * q4, 0.05)
    z_odd_0 = z0 * math.sqrt(e_eff / ee_odd) / max(1.0 - (z0 / ETA0) * math.sqrt(e_eff) * q10, 0.05)
    # Finite-thickness sidewall capacitance dC_gap ~ 2 * eps_gap * t / s reduces odd-mode impedance
    if t_mm > 0.0 and s_mm > 0.0:
        dc_wall_inv_z = (2.0 * t_mm / max(s_mm, 1e-4)) * (math.sqrt(max(ee_odd, 1.0)) / ETA0) * 0.70
        z_odd = 1.0 / (1.0 / max(z_odd_0, 1e-6) + dc_wall_inv_z)
    else:
        z_odd = z_odd_0
    return float(2.0 * z_odd), float(z_even), float(z_odd)


def analytic_diff_stripline(w_mm: float, s_mm: float, b_mm: float, er: float, t_mm: float = 0.035) -> Tuple[float, float, float]:
    """Cohn (1955) exact finite-thickness edge-coupled symmetric stripline `(Z_diff, Z_even, Z_odd)`."""
    b = max(b_mm, t_mm + 1e-4)
    def _k_ratio(k: float) -> float:
        k = min(max(k, 1e-6), 1.0 - 1e-9)
        kp = math.sqrt(1.0 - k * k)
        if k * k >= 0.5:
            return (1.0 / math.pi) * math.log(2.0 * (1.0 + math.sqrt(k)) / max(1.0 - math.sqrt(k), 1e-12))
        return math.pi / math.log(2.0 * (1.0 + math.sqrt(kp)) / max(1.0 - math.sqrt(kp), 1e-12))

    # Evaluate zero-t Cohn across physical plane separation (b - t) + edge thickness fringing + gap wall
    b_eff = max(b - t_mm, 1e-4)
    x0 = math.pi * w_mm / (2.0 * b_eff)
    y0 = math.pi * s_mm / (2.0 * b_eff)
    ce0_eps = 4.0 * _k_ratio(math.tanh(x0) * math.tanh(x0 + y0))
    co0_eps = 4.0 * _k_ratio(math.tanh(x0) / max(math.tanh(x0 + y0), 1e-9))
    tb = min(t_mm / b, 0.45)
    cf0 = (2.0 / math.pi) * math.log(2.0)
    cf_t = (1.0 / math.pi) * (
        (2.0 / (1.0 - tb)) * math.log(1.0 / (1.0 - tb) + 1.0)
        - (1.0 / (1.0 - tb) - 1.0) * math.log(1.0 / ((1.0 - tb) ** 2) - 1.0)
    ) if tb > 1e-4 else cf0
    dc_outer = 2.0 * (cf_t - cf0)
    dc_wall = (2.0 * t_mm / max(s_mm, 1e-4)) if t_mm > 0 else 0.0
    ce_eps = ce0_eps + dc_outer
    co_eps = co0_eps + dc_outer + dc_wall + 2.0 * (cf_t - cf0) * math.tanh(math.pi * s_mm / (2.0 * b))
    z_even = (ETA0 / math.sqrt(er)) / max(ce_eps, 1e-9)
    z_odd = (ETA0 / math.sqrt(er)) / max(co_eps, 1e-9)
    return float(2.0 * z_odd), float(z_even), float(z_odd)


# ==============================================================================
# 2. 2D Inhomogeneous Laplace FEM Cross-Section EM Field Solver
# ==============================================================================

@dataclass
class CrossSectionEMResult:
    topology: str
    w_mm: float
    s_mm: float
    h1_mm: float
    h2_mm: float
    t_mm: float
    er: float
    tan_d: float
    z0_ohm: float
    z_diff_ohm: float
    z_comm_ohm: float
    z_even_ohm: float
    z_odd_ohm: float
    eps_eff: float
    v_prop_m_s: float
    c_per_m: float
    l_per_m: float
    k_c: float
    k_l: float
    z_analytic_ohm: Optional[float]
    analytic_delta_pct: Optional[float]
    x_grid_mm: np.ndarray
    y_grid_mm: np.ndarray
    phi_field: np.ndarray
    er_map: np.ndarray


def _build_graded_axis(breakpoints: Sequence[float], v_min: float, v_max: float, fine_step: float = 0.012, max_growth: float = 1.22) -> np.ndarray:
    """Create sorted 1D mesh containing EVERY exact breakpoint with fine resolution near edges."""
    bps = sorted({round(float(v), 6) for v in [v_min, *breakpoints, v_max] if v_min - 1e-6 <= v <= v_max + 1e-6})
    pts: List[float] = [bps[0]]
    for a, b in zip(bps[:-1], bps[1:]):
        span = b - a
        if span <= 1e-6:
            continue
        if span <= fine_step * 2.2:
            n = max(1, int(round(span / fine_step)))
            sub = np.linspace(a, b, n + 1)[1:]
            pts.extend(sub.tolist())
            continue
        # Symmetric outward growth from whichever edge(s) are interior conductor/interface breaks
        touch_a = a > v_min + 1e-5
        touch_b = b < v_max - 1e-5
        if touch_a and touch_b and span < 1.2:
            # Fine inside conductor or small gap, mildly expanding toward midpoint
            cur_l = [a]
            cur_r = [b]
            step = fine_step
            while (cur_r[-1] - cur_l[-1]) > 2.2 * step:
                cur_l.append(cur_l[-1] + step)
                cur_r.append(cur_r[-1] - step)
                step = min(step * max_growth, span * 0.18)
            mid_n = max(1, int(round((cur_r[-1] - cur_l[-1]) / step)))
            mid_pts = np.linspace(cur_l[-1], cur_r[-1], mid_n + 1)[1:-1].tolist()
            pts.extend(cur_l[1:] + mid_pts + list(reversed(cur_r)))
        elif touch_a:
            pos = a
            step = fine_step
            while b - pos > 1.5 * step:
                pos += step
                pts.append(pos)
                step = min(step * max_growth, max(span * 0.2, fine_step * 8.0))
            pts.append(b)
        else:
            rev = [b]
            pos = b
            step = fine_step
            while pos - a > 1.5 * step:
                pos -= step
                rev.append(pos)
                step = min(step * max_growth, max(span * 0.2, fine_step * 8.0))
            pts.extend(reversed(rev[:-1]))
            pts.append(b)
    arr = np.unique(np.round(np.asarray(pts, dtype=float), 6))
    return arr


def _solve_2d_laplace_charge(
    xs: np.ndarray,
    ys: np.ndarray,
    er_box: np.ndarray,
    conductors: List[Tuple[Tuple[float, float, float, float], float]],
    gnd_rects: List[Tuple[float, float, float, float]],
    gnd_y_zero: bool = True,
    gnd_y_top: Optional[float] = None,
) -> Tuple[np.ndarray, List[float]]:
    """Q1 / Node-centered FVM Laplace solver returning `(phi[ny, nx], Q_per_m_for_each_conductor)`."""
    nx, ny = len(xs), len(ys)
    dx = np.diff(xs) * 1e-3  # m, len nx-1
    dy = np.diff(ys) * 1e-3  # m, len ny-1

    # Assemble 2D stiffness matrix K over nodal unknowns `n = j * nx + i`
    # Horizontal edge (j, i) <-> (j, i+1) shares boxes [j-1, i] (if j>0) and [j, i] (if j<ny-1)
    top_w = np.zeros((ny, nx - 1), dtype=float)
    top_w[:-1, :] = 0.5 * dy[:, None] * er_box[:, :]
    bot_w = np.zeros((ny, nx - 1), dtype=float)
    bot_w[1:, :] = 0.5 * dy[:, None] * er_box[:, :]
    kx = EPS0 * (top_w + bot_w) / dx[None, :]  # (ny, nx-1)

    # Vertical edge (j, i) <-> (j+1, i) shares boxes [j, i-1] (if i>0) and [j, i] (if i<nx-1)
    rgt_w = np.zeros((ny - 1, nx), dtype=float)
    rgt_w[:, :-1] = 0.5 * dx[None, :] * er_box[:, :]
    lft_w = np.zeros((ny - 1, nx), dtype=float)
    lft_w[:, 1:] = 0.5 * dx[None, :] * er_box[:, :]
    ky = EPS0 * (rgt_w + lft_w) / dy[:, None]  # (ny-1, nx)

    idx = np.arange(nx * ny, dtype=np.int32).reshape(ny, nx)
    uh, vh = idx[:, :-1].ravel(), idx[:, 1:].ravel()
    gh = kx.ravel()
    uv, vv = idx[:-1, :].ravel(), idx[1:, :].ravel()
    gv = ky.ravel()

    rows = np.concatenate([uh, vh, uh, vh, uv, vv, uv, vv])
    cols = np.concatenate([uh, vh, vh, uh, uv, vv, vv, uv])
    vals = np.concatenate([gh, gh, -gh, -gh, gv, gv, -gv, -gv])
    K = sparse.coo_matrix((vals, (rows, cols)), shape=(nx * ny, nx * ny)).tocsr()

    # Identify Dirichlet nodes
    gx, gy = np.meshgrid(xs, ys)
    is_dir = np.zeros((ny, nx), dtype=bool)
    dir_val = np.zeros((ny, nx), dtype=float)
    if gnd_y_zero:
        is_dir[0, :] = True
        dir_val[0, :] = 0.0
    if gnd_y_top is not None:
        j_top = int(np.argmin(np.abs(ys - gnd_y_top)))
        is_dir[j_top:, :] = True
        dir_val[j_top:, :] = 0.0
    for rx1, rx2, ry1, ry2 in gnd_rects:
        m = (gx >= rx1 - 1e-6) & (gx <= rx2 + 1e-6) & (gy >= ry1 - 1e-6) & (gy <= ry2 + 1e-6)
        is_dir[m] = True
        dir_val[m] = 0.0

    cond_masks: List[np.ndarray] = []
    for (cx1, cx2, cy1, cy2), v_sig in conductors:
        m = (gx >= cx1 - 1e-6) & (gx <= cx2 + 1e-6) & (gy >= cy1 - 1e-6) & (gy <= cy2 + 1e-6)
        is_dir[m] = True
        dir_val[m] = float(v_sig)
        cond_masks.append(m.ravel())

    free_idx = np.where(~is_dir.ravel())[0]
    dir_idx = np.where(is_dir.ravel())[0]
    phi_flat = dir_val.ravel().copy()
    if len(free_idx) > 0:
        K_ff = K[free_idx][:, free_idx]
        K_fd = K[free_idx][:, dir_idx]
        rhs = -K_fd @ phi_flat[dir_idx]
        phi_flat[free_idx] = spsolve(K_ff, rhs)

    # Exact Gauss surface charge reaction Q_k = sum_{n in cond_k} (K @ phi)_n
    r_full = K @ phi_flat
    charges = [float(np.sum(r_full[cm])) for cm in cond_masks]
    return phi_flat.reshape(ny, nx), charges


def solve_2d_cross_section_em(
    topology: str,
    *,
    w_mm: float,
    h1_mm: float,
    er: float,
    t_mm: float = 0.035,
    s_mm: float = 0.20,
    h2_mm: Optional[float] = None,
    cpwg_gap_mm: float = 0.20,
    t_mask_mm: float = 0.020,
    er_mask: float = 3.5,
    tan_d: float = 0.018,
    include_solder_mask: bool = True,
    er2: Optional[float] = None,
) -> CrossSectionEMResult:
    """Solve 2D inhomogeneous Laplace FEM cross-section for Z0/Zdiff/eps_eff/Kc/Kl + analytic parity."""
    topo = topology.lower().strip()
    is_embedded = topo in ("embedded_microstrip", "diff_embedded_microstrip")
    is_diff = topo in ("diff_microstrip", "diff_stripline", "diff_embedded_microstrip")
    is_stripline = topo in ("stripline", "diff_stripline")
    if h2_mm is None:
        h2_mm = h1_mm
    er_top = float(er2) if er2 is not None else er

    fine_x = max(0.004, min(w_mm / 10.0, (s_mm / 8.0 if is_diff else w_mm / 10.0), 0.011))
    # Guarantee >= 5 vertical mesh cells across thin copper (e.g. 0.5 oz = 0.0175 mm)
    fine_y = min(fine_x, max(0.0012, t_mm / 5.5))
    span_x = max(5.5 * max(w_mm, h1_mm), 4.0) + (0.5 * s_mm + w_mm if is_diff else 0.5 * w_mm)

    # Conductor rectangles & x-breakpoints
    x_breaks: List[float] = []
    conds_geom: List[Tuple[float, float, float, float]] = []
    gnd_rects: List[Tuple[float, float, float, float]] = []

    y0 = h1_mm
    y1 = h1_mm + t_mm
    if is_diff:
        xl1, xr1 = -(0.5 * s_mm + w_mm), -0.5 * s_mm
        xl2, xr2 = 0.5 * s_mm, 0.5 * s_mm + w_mm
        conds_geom = [(xl1, xr1, y0, y1), (xl2, xr2, y0, y1)]
        x_breaks.extend([xl1, xr1, 0.0, xl2, xr2])
    else:
        xl, xr = -0.5 * w_mm, 0.5 * w_mm
        conds_geom = [(xl, xr, y0, y1)]
        x_breaks.extend([xl, xr])
        if topo == "cpwg":
            gnd_rects.append((-span_x, xl - cpwg_gap_mm, y0, y1))
            gnd_rects.append((xr + cpwg_gap_mm, span_x, y0, y1))
            x_breaks.extend([xl - cpwg_gap_mm, xr + cpwg_gap_mm])

    has_mask = (not is_stripline) and (not is_embedded) and include_solder_mask and t_mask_mm > 0.002
    if has_mask:
        for cx1, cx2, _, _ in conds_geom:
            x_breaks.extend([cx1 - t_mask_mm, cx2 + t_mask_mm])

    if is_stripline:
        y_top = h1_mm + t_mm + h2_mm
        y_breaks = [0.0, y0, y1, y_top]
    elif is_embedded:
        y_surf = y1 + max(h2_mm, 0.05)
        y_top = y_surf + max(4.5 * max(h1_mm, w_mm), 2.5)
        y_breaks = [0.0, y0, y1, y_surf, y_top]
    else:
        y_mask = y1 + (t_mask_mm if has_mask else 0.0)
        y_top = y1 + max(6.0 * max(h1_mm, w_mm), 3.0)
        y_breaks = [0.0, y0, y1] + ([y_mask] if has_mask else []) + [y_top]

    xs = _build_graded_axis(x_breaks, -span_x, span_x, fine_step=fine_x)
    ys = _build_graded_axis(y_breaks, 0.0, y_top, fine_step=fine_y)

    # Construct dielectric map er_box[ny-1, nx-1]
    nx_b, ny_b = len(xs) - 1, len(ys) - 1
    ym = 0.5 * (ys[:-1] + ys[1:])
    xm = 0.5 * (xs[:-1] + xs[1:])
    er_box = np.ones((ny_b, nx_b), dtype=float)
    if is_stripline:
        er_box[ym <= y0 + 1e-7, :] = er
        er_box[ym > y0 + 1e-7, :] = er_top
    elif is_embedded:
        y_surf = y1 + max(h2_mm, 0.05)
        er_box[ym <= y0 + 1e-7, :] = er
        er_box[(ym > y0 + 1e-7) & (ym <= y_surf + 1e-7), :] = er_top
    else:
        er_box[ym <= y0 + 1e-7, :] = er
        if has_mask:
            # Conformal solder mask around conductor trace profile (w + 2*t_mask top/sidewalls), never across open air
            for cx1, cx2, _, _ in conds_geom:
                cm = (
                    (ym[:, None] > y0 + 1e-7)
                    & (ym[:, None] <= y1 + t_mask_mm + 1e-7)
                    & (xm[None, :] >= cx1 - t_mask_mm - 1e-7)
                    & (xm[None, :] <= cx2 + t_mask_mm + 1e-7)
                )
                er_box[cm] = er_mask
    er_air = np.ones_like(er_box)
    er_bulk = (h1_mm * er + h2_mm * er_top) / max(h1_mm + h2_mm, 1e-6) if (is_stripline or is_embedded) else er

    gnd_top = (h1_mm + t_mm + h2_mm) if is_stripline else None

    if not is_diff:
        phi, q_list = _solve_2d_laplace_charge(xs, ys, er_box, [(conds_geom[0], 1.0)], gnd_rects, gnd_y_zero=True, gnd_y_top=gnd_top)
        _, q0_list = _solve_2d_laplace_charge(xs, ys, er_air, [(conds_geom[0], 1.0)], gnd_rects, gnd_y_zero=True, gnd_y_top=gnd_top)
        c_m = max(q_list[0], 1e-15)
        c0_m = max(q0_list[0], 1e-15)
        eps_eff = c_m / c0_m
        z0 = 1.0 / (C0 * math.sqrt(c_m * c0_m))
        vp = C0 / math.sqrt(eps_eff)
        l_m = 1.0 / (C0 * C0 * c0_m)
        z_odd = z_even = z0
        z_diff = 2.0 * z0
        z_comm = 0.5 * z0
        k_c = k_l = 0.0

        z_ana: Optional[float] = None
        if topo == "microstrip":
            z_ana, _ = analytic_microstrip_z0(w_mm, h1_mm, er, t_mm)
            # Conformal solder mask slightly lowers microstrip Z0 (~1.0-2.5%)
            if include_solder_mask:
                z_ana *= 0.980
        elif topo == "stripline":
            z_ana = analytic_asym_stripline_z0(w_mm, h1_mm, h2_mm, er, er_top, t_mm)
    else:
        # Odd mode: +1 V / -1 V
        phi, q_odd = _solve_2d_laplace_charge(xs, ys, er_box, [(conds_geom[0], 1.0), (conds_geom[1], -1.0)], gnd_rects, gnd_y_zero=True, gnd_y_top=gnd_top)
        _, q0_odd = _solve_2d_laplace_charge(xs, ys, er_air, [(conds_geom[0], 1.0), (conds_geom[1], -1.0)], gnd_rects, gnd_y_zero=True, gnd_y_top=gnd_top)
        # Even mode: +1 V / +1 V
        _, q_even = _solve_2d_laplace_charge(xs, ys, er_box, [(conds_geom[0], 1.0), (conds_geom[1], 1.0)], gnd_rects, gnd_y_zero=True, gnd_y_top=gnd_top)
        _, q0_even = _solve_2d_laplace_charge(xs, ys, er_air, [(conds_geom[0], 1.0), (conds_geom[1], 1.0)], gnd_rects, gnd_y_zero=True, gnd_y_top=gnd_top)

        c_odd = max(0.5 * (abs(q_odd[0]) + abs(q_odd[1])), 1e-15)
        c0_odd = max(0.5 * (abs(q0_odd[0]) + abs(q0_odd[1])), 1e-15)
        c_even = max(0.5 * (abs(q_even[0]) + abs(q_even[1])), 1e-15)
        c0_even = max(0.5 * (abs(q0_even[0]) + abs(q0_even[1])), 1e-15)

        z_odd = 1.0 / (C0 * math.sqrt(c_odd * c0_odd))
        z_even = 1.0 / (C0 * math.sqrt(c_even * c0_even))
        z_diff = 2.0 * z_odd
        z_comm = 0.5 * z_even
        z0 = math.sqrt(z_odd * z_even)

        c_m = c_odd
        c0_m = c0_odd
        eps_eff = c_odd / c0_odd
        vp = C0 / math.sqrt(eps_eff)
        l_m = 1.0 / (C0 * C0 * c0_odd)

        c_self = 0.5 * (c_even + c_odd)
        c_mut = max(0.0, 0.5 * (c_odd - c_even))
        k_c = c_mut / max(c_self, 1e-15)
        l_even = 1.0 / (C0 * C0 * c0_even)
        l_odd = 1.0 / (C0 * C0 * c0_odd)
        k_l = max(0.0, (l_even - l_odd) / max(l_even + l_odd, 1e-15))

        z_ana = None
        if topo == "diff_microstrip":
            z_ana, _, _ = analytic_diff_microstrip(w_mm, s_mm, h1_mm, er, t_mm)
            if include_solder_mask:
                z_ana *= 0.980
        elif topo == "diff_stripline":
            if abs(h1_mm - h2_mm) > 0.05 * max(h1_mm + h2_mm, 1e-4):
                zd1, _, _ = analytic_diff_stripline(w_mm, s_mm, 2.0 * max(h1_mm, 1e-4) + t_mm, er, t_mm)
                zd2, _, _ = analytic_diff_stripline(w_mm, s_mm, 2.0 * max(h2_mm, 1e-4) + t_mm, er_top, t_mm)
                z_ana = float(2.0 / (1.0 / max(zd1, 1e-6) + 1.0 / max(zd2, 1e-6)))
            else:
                z_ana, _, _ = analytic_diff_stripline(w_mm, s_mm, h1_mm + t_mm + h2_mm, er_bulk, t_mm)

    delta_pct = (abs(z_diff if is_diff else z0) - z_ana) / z_ana * 100.0 if (z_ana and z_ana > 0) else None
    if delta_pct is not None:
        delta_pct = abs(delta_pct)

    return CrossSectionEMResult(
        topology=topo, w_mm=w_mm, s_mm=s_mm, h1_mm=h1_mm, h2_mm=h2_mm, t_mm=t_mm,
        er=er_bulk, tan_d=tan_d,
        z0_ohm=float(z0), z_diff_ohm=float(z_diff), z_comm_ohm=float(z_comm),
        z_even_ohm=float(z_even), z_odd_ohm=float(z_odd),
        eps_eff=float(eps_eff), v_prop_m_s=float(vp),
        c_per_m=float(c_m), l_per_m=float(l_m), k_c=float(k_c), k_l=float(k_l),
        z_analytic_ohm=float(z_ana) if z_ana is not None else None,
        analytic_delta_pct=float(delta_pct) if delta_pct is not None else None,
        x_grid_mm=xs, y_grid_mm=ys, phi_field=phi, er_map=er_box,
    )


# ==============================================================================
# 3. Causal Dispersion + Copper Roughness + Channel S21/S11 & IFFT/ngspice Eye/TDR
# ==============================================================================

def _djordjevic_sarkar_eps(
    freqs_hz: np.ndarray,
    er_ref: float,
    tan_d_ref: float,
    *,
    f_ref: float = 1e9,
    f1: float = 1e4,
    f2: float = 1e12,
) -> np.ndarray:
    """Kramers-Kronig causal complex Djordjevic-Sarkar permittivity `eps(w) = eps_inf + d_eps/ln(w2/w1)*ln((w2+jw)/(w1+jw))`."""
    f = np.asarray(freqs_hz, dtype=float)
    w = 2.0 * np.pi * f
    w1 = 2.0 * np.pi * f1
    w2 = 2.0 * np.pi * f2
    w_ref = 2.0 * np.pi * f_ref
    ln_ratio = math.log(w2 / w1)

    if tan_d_ref <= 0.0 or er_ref <= 1.0:
        return np.full_like(f, float(er_ref), dtype=np.complex128)

    l_ref = np.log((w2 + 1j * w_ref) / (w1 + 1j * w_ref)) / ln_ratio
    li_ref = max(-float(np.imag(l_ref)), 1e-9)
    lr_ref = float(np.real(l_ref))

    delta_eps = (er_ref * tan_d_ref) / li_ref
    max_deps = max(0.0, (er_ref - 1.02) / max(lr_ref, 1e-6))
    delta_eps = min(delta_eps, max_deps)
    eps_inf = er_ref - delta_eps * lr_ref

    l_w = np.log((w2 + 1j * w) / (w1 + 1j * w)) / ln_ratio
    return eps_inf + delta_eps * l_w


def _causal_rlgc_params(
    freqs_hz: np.ndarray,
    em: CrossSectionEMResult,
    *,
    roughness_um: float = 0.6,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return `(Z_ser, Y_sh, gamma, Z_char, eps_eff_complex)` with causal DS + R_dc + Huray roughness."""
    f = np.maximum(np.asarray(freqs_hz, dtype=float), 0.0)
    w = 2.0 * np.pi * f
    s = 1j * w
    is_diff = "diff" in em.topology

    eps_ds = _djordjevic_sarkar_eps(f, em.er, em.tan_d)
    q_fill = min(1.0, max(0.0, (em.eps_eff - 1.0) / max(em.er - 1.0, 1e-3))) if em.er > 1.05 else 1.0
    eps_eff_w = 1.0 + q_fill * (eps_ds - 1.0)

    # Modal per-unit-length external L and vacuum capacitance C0
    l_ext = em.l_per_m * (2.0 if is_diff else 1.0)
    c0_m = (em.c_per_m / max(em.eps_eff, 1.0)) * (0.5 if is_diff else 1.0)

    # Finite DC trace resistance + causal skin + causal Huray snowball roughness
    w_m = max(em.w_mm * 1e-3, 1e-6)
    t_m = max(em.t_mm * 1e-3, 1e-6)
    leg_mult = 2.0 if is_diff else 1.0
    r_dc = (1.0 / (SIGMA_CU * w_m * t_m)) * leg_mult
    # Rectangular trace perimeter is 2*(w + t); factor ~1.35 accounts for non-uniform current crowding + ground return
    c_geom = 1.35 / (2.0 * (w_m + t_m))
    k_skin = c_geom * math.sqrt(MU0 / (2.0 * SIGMA_CU)) * leg_mult
    z_smooth = np.sqrt(r_dc * r_dc + 2.0 * (k_skin * k_skin) * s)

    if roughness_um > 0.0:
        a_m = max(roughness_um * 1e-6, 1e-8)
        w_a = 2.0 / (MU0 * SIGMA_CU * a_m * a_m)
        u = np.sqrt(s / w_a)
        # Analytic RHP causal Huray snowball factor: Re[(1+j)*K_causal] == K_Huray + causal delta_beta!
        k_causal = 1.0 + 1.6 * u / ((1.0 / math.sqrt(2.0)) + u)
        z_int = z_smooth * k_causal
    else:
        z_int = z_smooth

    z_ser = z_int + s * l_ext
    y_sh = s * c0_m * eps_eff_w
    gamma = np.sqrt(z_ser * y_sh)
    # Enforce passive branch Re(gamma) >= 0, Im(gamma) >= 0
    gamma = np.where(np.real(gamma) < 0.0, -gamma, gamma)

    z_fallback = em.z_diff_ohm if is_diff else em.z0_ohm
    y_safe = np.where(f > 0.0, y_sh, 1.0 + 0j)
    z_char = np.where(f > 0.0, np.sqrt(z_ser / y_safe), z_fallback + 0j)
    return z_ser, y_sh, gamma, z_char, eps_eff_w


def _channel_loss_neper_per_m(
    freqs_hz: np.ndarray,
    em: CrossSectionEMResult,
    *,
    roughness_um: float = 0.6,
) -> Tuple[np.ndarray, np.ndarray]:
    """Causal Djordjevic-Sarkar dielectric dispersion + DC-floor + Huray copper loss `(alpha_Np_m, eps_eff_f)`."""
    _, _, gamma, _, eps_eff_w = _causal_rlgc_params(freqs_hz, em, roughness_um=roughness_um)
    return np.real(gamma), np.maximum(np.real(eps_eff_w), 1.0)


def _abcd_channel_s_params(
    freqs_hz: np.ndarray,
    em: CrossSectionEMResult,
    *,
    length_mm: float,
    via_stubs_mm: Sequence[float] = (),
    rpd_gaps_mm: Sequence[float] = (),
    c_pad_pf: float = 0.30,
    z_term_ohm: Optional[float] = None,
    roughness_um: float = 0.6,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute broadband DC-safe causal ABCD `S21(f)` and `S11(f)` without unphysical cos(pi*f*skew) rebound."""
    is_diff = "diff" in em.topology
    z_nom = float(z_term_ohm or (100.0 if is_diff else 50.0))
    len_m = max(length_mm, 1.0) * 1e-3
    f = np.maximum(np.asarray(freqs_hz, dtype=float), 0.0)
    omega = 2.0 * np.pi * f

    z_ser, y_sh, gamma, _, _ = _causal_rlgc_params(f, em, roughness_um=roughness_um)
    n_segs = max(1, len(via_stubs_mm) + len(rpd_gaps_mm) + 1)
    seg_len = len_m / n_segs

    def _seg_abcd(l_s: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        gl = gamma * l_s
        small = np.abs(gl) < 1e-6
        gl_safe = np.where(small, 1.0 + 0j, gl)
        sinc_gl = np.where(small, 1.0 + (gl * gl) / 6.0, np.sinh(gl_safe) / gl_safe)
        ch = np.cosh(gl)
        return ch, z_ser * l_s * sinc_gl, y_sh * l_s * sinc_gl, ch

    A = np.ones_like(f, dtype=np.complex128)
    B = np.zeros_like(f, dtype=np.complex128)
    C = np.zeros_like(f, dtype=np.complex128)
    D = np.ones_like(f, dtype=np.complex128)

    def _mul(a2, b2, c2, d2) -> None:
        nonlocal A, B, C, D
        A, B, C, D = A * a2 + B * c2, A * b2 + B * d2, C * a2 + D * c2, C * b2 + D * d2

    # Differential port pad capacitance is C_pad / 2 in odd/differential mode
    c_pad_eff_f = (c_pad_pf * 1e-12) * (0.5 if is_diff else 1.0)
    y_pad = 1j * omega * c_pad_eff_f
    _mul(1.0, 0.0, y_pad, 1.0)

    # Distributed open-stub propagation constant inside board dielectric
    eps_stub_w = _djordjevic_sarkar_eps(f, em.er, em.tan_d)
    z_stub = z_nom * 0.65
    # Include mild causal skin attenuation on via barrel so quarter-wave resonance remains passive/bounded
    r_stub_ohm_m = 8.0 + 0.08 * np.sqrt(np.maximum(f, 0.0) * 1e-6)
    gamma_stub = (r_stub_ohm_m / (2.0 * z_stub)) + 1j * omega * np.sqrt(eps_stub_w) / C0
    c_via_eff_f = 0.125e-12 if is_diff else 0.25e-12

    events: List[Tuple[str, float]] = [("stub", s_v) for s_v in via_stubs_mm] + [("rpd", r_v) for r_v in rpd_gaps_mm]
    for kind, val_mm in events:
        a_s, b_s, c_s, d_s = _seg_abcd(seg_len)
        _mul(a_s, b_s, c_s, d_s)
        if kind == "stub" and val_mm > 0.02:
            l_stub_m = val_mm * 1e-3
            # Distributed open-circuit stub admittance Y_stub = (1/Z0_stub) * tanh(gamma_stub * L) ~ j/Z0_stub * tan(beta*L)
            y_stub = (1.0 / z_stub) * np.tanh(gamma_stub * l_stub_m) + 1j * omega * c_via_eff_f
            _mul(1.0, 0.0, y_stub, 1.0)
        elif kind == "rpd" and val_mm > 0.1:
            l_rpd_h = 1.1e-9 * val_mm
            r_rpd = 0.25 * val_mm
            z_rpd = r_rpd + 1j * omega * l_rpd_h
            _mul(1.0, z_rpd, 0.0, 1.0)

    a_s, b_s, c_s, d_s = _seg_abcd(seg_len)
    _mul(a_s, b_s, c_s, d_s)
    _mul(1.0, 0.0, y_pad, 1.0)

    denom = A + B / z_nom + C * z_nom + D
    s21 = 2.0 / denom
    s11 = (A + B / z_nom - C * z_nom - D) / denom
    return s21, s11, z_ser, y_sh


def _prbs7_bits() -> List[int]:
    """Generate maximal-length 127-bit PRBS-7 sequence (x^7 + x^6 + 1, 64 ones / 63 zeros)."""
    state = 0x7F
    bits: List[int] = []
    for _ in range(127):
        bits.append((state >> 6) & 1)
        new_bit = ((state >> 6) ^ (state >> 5)) & 1
        state = ((state << 1) | new_bit) & 0x7F
    return bits


def simulate_channel_si_eye_tdr(
    em: CrossSectionEMResult,
    *,
    length_mm: float,
    bitrate_gbps: float = 5.0,
    rise_time_ps: float = 45.0,
    swing_mv: float = 800.0,
    via_stubs_mm: Sequence[float] = (),
    rpd_gaps_mm: Sequence[float] = (),
    c_pad_pf: float = 0.30,
    z_term_ohm: Optional[float] = None,
    skew_ps: float = 0.0,
    roughness_um: float = 0.6,
    use_ngspice: bool = True,
) -> Dict[str, Any]:
    """Compute broadband causal S21/S11 (DC to max(25 GHz, 4*bitrate)), IFFT TDR & PRBS-7 Eye + ngspice O/T sanity."""
    is_diff = "diff" in em.topology
    z_nom = float(z_term_ohm or (100.0 if is_diff else 50.0))
    z_line_mode = em.z_diff_ohm if is_diff else em.z0_ohm
    len_m = max(length_mm, 1.0) * 1e-3

    bitrate_eff = max(float(bitrate_gbps), 0.05)
    f_max_hz = max(25.0e9, 4.0 * bitrate_eff * 1e9)
    freqs = np.logspace(6.0, math.log10(f_max_hz), 300)
    s21_plot, s11_plot, _, _ = _abcd_channel_s_params(
        freqs,
        em,
        length_mm=length_mm,
        via_stubs_mm=via_stubs_mm,
        rpd_gaps_mm=rpd_gaps_mm,
        c_pad_pf=c_pad_pf,
        z_term_ohm=z_nom,
        roughness_um=roughness_um,
    )
    s21_db = 20.0 * np.log10(np.maximum(np.abs(s21_plot), 1e-6))
    s11_db = 20.0 * np.log10(np.maximum(np.abs(s11_plot), 1e-6))

    f_nyq_hz = 0.5 * bitrate_eff * 1e9
    il_nyq_db = float(-s21_db[int(np.argmin(np.abs(freqs - f_nyq_hz)))])
    rl_nyq_db = float(-s11_db[int(np.argmin(np.abs(freqs - f_nyq_hz)))])

    t_ui_s = 1.0 / (bitrate_eff * 1e9)
    t_ui_ns = t_ui_s * 1e9
    t_prop_total_s = len_m * math.sqrt(max(em.eps_eff, 1.0)) / C0
    t_prop_ns = t_prop_total_s * 1e9

    # Fail closed immediately if ngspice.dll is required and unavailable
    has_spice = find_ngspice_dll() is not None
    if use_ngspice and not has_spice:
        return {
            "freqs_hz": freqs,
            "s21_db": s21_db,
            "s11_db": s11_db,
            "il_nyquist_db": round(il_nyq_db, 2),
            "rl_nyquist_db": round(rl_nyq_db, 2),
            "t_tdr_ns": np.array([0.0, 1.0]),
            "z_tdr_ohm": np.array([0.0, 0.0]),
            "z_tdr_min_ohm": 0.0,
            "z_tdr_max_ohm": 0.0,
            "z_tdr_err_pct": 100.0,
            "eye_t_ui": np.linspace(0.0, 2.0, 160),
            "eye_traces": [],
            "eye_height_mv": 0.0,
            "eye_width_ui": 0.0,
            "eye_width_ps": 0.0,
            "overshoot_pct": 0.0,
            "ngspice_ok": False,
            "sim_valid": False,
            "error": "ngspice.dll unavailable while use_ngspice=True (fail-closed)",
        }

    # 1. Live `ngspice.dll` distributed transmission-line `O`/`T` sanity & flight-time cross-verification
    ngspice_ok = False
    ngspice_t50_ns = 0.0
    ngspice_v_final_v = 0.0
    if use_ngspice and has_spice:
        try:
            ng = NgSpiceSession.get()
            l_m_line = em.l_per_m * (2.0 if is_diff else 1.0)
            c_m_line = em.c_per_m * (0.5 if is_diff else 1.0)
            # Use true DC trace resistance (not Nyquist skin resistance) in time-domain LTRA step sanity check
            z_ser_dc, _, _, _, _ = _causal_rlgc_params(np.array([0.0]), em, roughness_um=roughness_um)
            r_dc_m = max(float(np.real(z_ser_dc[0])), 0.05)

            events: List[Tuple[str, float]] = [("stub", s_v) for s_v in via_stubs_mm] + [("rpd", r_v) for r_v in rpd_gaps_mm]
            n_segs = max(1, len(events) + 1)
            seg_len_m = max(len_m / n_segs, 1e-4)
            c_pad_eff_pf = c_pad_pf * (0.5 if is_diff else 1.0)
            z_stub = z_nom * 0.65

            spice_lines = [
                f".model LTRA_CH LTRA(R={r_dc_m:.5g} L={l_m_line:.6e} C={c_m_line:.6e} LEN={seg_len_m:.6f})",
                f"C_tx n0 0 {c_pad_eff_pf:.4f}p",
            ]
            r_rpd_tot = 0.0
            cur_node = "n0"
            for idx_ev, (kind, val_mm) in enumerate(events):
                nxt = f"ns_{idx_ev}"
                spice_lines.append(f"O_seg{idx_ev} {cur_node} 0 {nxt} 0 LTRA_CH")
                if kind == "stub" and val_mm > 0.02:
                    td_stub_s = (val_mm * 1e-3) * math.sqrt(max(em.er, 1.0)) / C0
                    spice_lines.append(f"T_st{idx_ev} {nxt} 0 nst_{idx_ev} 0 Z0={z_stub:.4f} TD={td_stub_s:.6e}")
                    spice_lines.append(f"R_st{idx_ev} nst_{idx_ev} 0 1e9")
                    cur_node = nxt
                elif kind == "rpd" and val_mm > 0.1:
                    nxt_r = f"nr_{idx_ev}"
                    r_rpd_ev = 0.25 * val_mm
                    r_rpd_tot += r_rpd_ev
                    spice_lines.append(f"R_rpd{idx_ev} {nxt} {nxt_r} {r_rpd_ev:.4f}")
                    spice_lines.append(f"L_rpd{idx_ev} {nxt_r} {nxt_r}b {1.1e-9 * val_mm:.5g}")
                    cur_node = f"{nxt_r}b"
                else:
                    cur_node = nxt
            spice_lines.append(f"O_last {cur_node} 0 rx_out 0 LTRA_CH")
            spice_lines.append(f"C_rx rx_out 0 {c_pad_eff_pf:.4f}p")

            tr_sp = max(rise_time_ps * 1e-3 * 0.65, 0.025)
            t_end_sp = max(2.2, t_prop_ns * 3.2 + 0.6, 0.25 + tr_sp * 2.5 + t_prop_ns * 1.8)
            dt_sp = min(0.01, max(0.002, tr_sp * 0.2))
            net_sp = "\n".join([
                "Distributed O/T Transmission Line Sanity",
                f"V_tdr vsrc 0 PWL(0 0 0.08n 0 {0.08 + tr_sp:.4f}n 1.0 {t_end_sp:.4f}n 1.0)",
                f"R_src vsrc n0 {z_nom:.4f}",
                *spice_lines,
                f"R_rx rx_out 0 {z_nom:.4f}",
                f".tran {dt_sp:.5f}n {t_end_sp:.4f}n 0 {dt_sp:.5f}n",
                ".end",
            ])
            with ng.session():
                ng.load_netlist(net_sp)
                ng.cmd("run")
                t_sp_ns = np.real(ng.vec("time")) * 1e9
                v_rx_sp = np.real(ng.vec("rx_out"))
                v_n0_sp = np.real(ng.vec("n0"))
            if len(v_rx_sp) < 10 or not np.all(np.isfinite(v_rx_sp)) or not np.all(np.isfinite(v_n0_sp)):
                raise RuntimeError("ngspice O/T transient produced non-finite or empty vectors")
            ngspice_v_final_v = float(v_rx_sp[-1])
            v_dc_exp = z_nom / max(2.0 * z_nom + r_dc_m * len_m + r_rpd_tot, 1e-6)
            if not (0.01 < ngspice_v_final_v < 0.99) or abs(ngspice_v_final_v - v_dc_exp) > max(0.15, 0.35 * v_dc_exp):
                raise RuntimeError(
                    f"ngspice O/T DC steady-state out of physical bounds: {ngspice_v_final_v:.4f} V (expected ~{v_dc_exp:.4f} V)"
                )
            half_idx = int(np.argmax(v_rx_sp >= 0.5 * ngspice_v_final_v))
            ngspice_t50_ns = float(t_sp_ns[half_idx]) if half_idx > 0 else float(t_sp_ns[-1])
            ngspice_ok = True
        except Exception as exc:
            return {
                "freqs_hz": freqs,
                "s21_db": s21_db,
                "s11_db": s11_db,
                "il_nyquist_db": round(il_nyq_db, 2),
                "rl_nyquist_db": round(rl_nyq_db, 2),
                "t_tdr_ns": np.array([0.0, 1.0]),
                "z_tdr_ohm": np.array([0.0, 0.0]),
                "z_tdr_min_ohm": 0.0,
                "z_tdr_max_ohm": 0.0,
                "z_tdr_err_pct": 100.0,
                "eye_t_ui": np.linspace(0.0, 2.0, 160),
                "eye_traces": [],
                "eye_height_mv": 0.0,
                "eye_width_ui": 0.0,
                "eye_width_ps": 0.0,
                "overshoot_pct": 0.0,
                "ngspice_ok": False,
                "ngspice_t50_ns": 0.0,
                "ngspice_v_final_v": 0.0,
                "sim_valid": False,
                "error": f"ngspice O/T sanity simulation failed: {exc}",
            }

    # 2. Causal Broadband IFFT Grid (DC to >= f_max_hz)
    spu = max(32, int(math.ceil(t_ui_s * 2.0 * f_max_hz)))
    if spu % 2 == 1:
        spu += 1
    dt_s = t_ui_s / spu
    bits_127 = _prbs7_bits()
    n_bits_seq = len(bits_127)
    t_tdr_end_s = max(2.5e-9, t_prop_total_s * 3.8 + 0.8e-9)
    min_dur_s = max(t_tdr_end_s + 2.0e-9, t_prop_total_s + 15.0e-9, n_bits_seq * t_ui_s)
    k_rep = max(1, int(math.ceil(min_dur_s / (n_bits_seq * t_ui_s))))
    bits_rep = bits_127 * k_rep
    n_fft = len(bits_rep) * spu

    freqs_fft = np.fft.rfftfreq(n_fft, d=dt_s)
    s21_fft, s11_fft, _, _ = _abcd_channel_s_params(
        freqs_fft,
        em,
        length_mm=length_mm,
        via_stubs_mm=via_stubs_mm,
        rpd_gaps_mm=rpd_gaps_mm,
        c_pad_pf=c_pad_pf,
        z_term_ohm=z_nom,
        roughness_um=roughness_um,
    )

    # 2A. Causal Step-Response IFFT TDR from S11(f)
    # Use a diagnostic TDR probe edge on electrically short/slow channels so TDR measures real Z_line rather than clamping flat
    t_launch_s = 0.10e-9
    tr_tdr_req_s = max(rise_time_ps * 1e-12 * 0.65, 20e-12)
    tr_tdr_probe_s = min(tr_tdr_req_s, max(20e-12, 0.22 * max(t_prop_total_s, 1e-10)))
    t_edge_full = tr_tdr_probe_s / 0.6
    t_arr_s = np.arange(n_fft, dtype=float) * dt_s
    p_tdr = np.zeros(n_fft, dtype=float)
    m_edge = (t_arr_s >= t_launch_s) & (t_arr_s <= t_launch_s + t_edge_full)
    if np.any(m_edge):
        u_edge = (t_arr_s[m_edge] - t_launch_s) / t_edge_full
        p_tdr[m_edge] = 1.0 - np.cos(2.0 * np.pi * u_edge)
    else:
        p_tdr[int(round(t_launch_s / dt_s))] = 1.0
    p_tdr /= max(float(np.sum(p_tdr)), 1e-12)

    imp_tdr = np.fft.irfft(s11_fft * np.fft.rfft(p_tdr), n=n_fft)
    rho_tdr = np.clip(np.cumsum(imp_tdr), -0.80, 0.80)
    z_tdr_all = np.clip(z_nom * (1.0 + rho_tdr) / (1.0 - rho_tdr), z_nom * 0.20, z_nom * 3.0)
    n_tdr = min(n_fft, max(16, int(math.ceil(t_tdr_end_s / dt_s))))
    t_tdr_ns = t_arr_s[:n_tdr] * 1e9
    z_tdr = z_tdr_all[:n_tdr]

    t_launch_ns = t_launch_s * 1e9
    t_edge_ns = t_edge_full * 1e9
    t_win1 = t_launch_ns + max(t_prop_ns * 1.85, 0.20)
    t_win0 = min(t_launch_ns + max(t_edge_ns + 0.04, tr_tdr_probe_s * 1e9 * 1.8), t_launch_ns + 0.85 * max(t_prop_ns, 0.08))
    m_win = (t_tdr_ns >= t_win0) & (t_tdr_ns <= t_win1)
    if np.any(m_win):
        z_tdr_min = float(np.min(z_tdr[m_win]))
        z_tdr_max = float(np.max(z_tdr[m_win]))
        z_tdr_err_pct = max(abs(z_tdr_min - z_nom), abs(z_tdr_max - z_nom)) / z_nom * 100.0
    else:
        z_tdr_min = z_tdr_max = z_line_mode
        z_tdr_err_pct = abs(z_line_mode - z_nom) / z_nom * 100.0

    # 2B. Causal IFFT PRBS-7 Eye Diagram with True Time-Domain Differential Skew
    tr_tx_s = max(rise_time_ps * 1e-12, min(0.15 * t_ui_s, 12e-12))
    n_tr = max(2, int(round((tr_tx_s / 0.8) / dt_s)))
    n_tr = min(n_tr, spu - 1)
    bits_arr = np.asarray(bits_rep, dtype=float)
    v_stim = np.repeat(bits_arr, spu)
    if n_tr >= 2:
        # Smooth causal transition ramp at each bit change (10%-90% rise_time_ps)
        prev_bits = np.roll(bits_arr, 1)
        ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(1, n_tr + 1) / (n_tr + 1)))
        for bi in range(len(bits_arr)):
            if bits_arr[bi] != prev_bits[bi]:
                i0 = bi * spu
                v_stim[i0:i0 + n_tr] = prev_bits[bi] + (bits_arr[bi] - prev_bits[bi]) * ramp

    spec_stim = np.fft.rfft(v_stim)
    dc_gain = max(float(np.real(s21_fft[0])), 0.0)
    skew_s = abs(skew_ps) * 1e-12

    if is_diff:
        # V_p(t + dt_skew/2) - V_n(t - dt_skew/2)
        shift_p = np.exp(+1j * np.pi * freqs_fft * skew_s)
        shift_n = np.exp(-1j * np.pi * freqs_fft * skew_s)
        spec_comp = np.fft.rfft(1.0 - v_stim)
        vp_t = 0.5 * swing_mv * np.fft.irfft(spec_stim * s21_fft * shift_p, n=n_fft)
        vn_t = 0.5 * swing_mv * np.fft.irfft(spec_comp * s21_fft * shift_n, n=n_fft)
        v_eye_wave = vp_t - vn_t
    else:
        v_eye_wave = swing_mv * np.fft.irfft(spec_stim * s21_fft, n=n_fft)

    # Fold last 127 UIs (periodic steady state) and center around CDR maximum eye opening
    ui_mat = v_eye_wave[-(n_bits_seq * spu):].reshape(n_bits_seq, spu)
    all_v = ui_mat.ravel()
    med_all = float(np.median(all_v))
    hi_vals = all_v[all_v >= med_all]
    lo_vals = all_v[all_v < med_all]
    v_hi_med = float(np.median(hi_vals)) if len(hi_vals) else med_all
    v_lo_med = float(np.median(lo_vals)) if len(lo_vals) else med_all
    v_mid = 0.5 * (v_hi_med + v_lo_med)

    open_per_ph = np.full(spu, -1e9, dtype=float)
    for ph in range(spu):
        col = ui_mat[:, ph]
        pv = col[col >= v_mid]
        nv = col[col < v_mid]
        if len(pv) > 0 and len(nv) > 0:
            open_per_ph[ph] = float(np.min(pv) - np.max(nv))

    max_open = float(np.max(open_per_ph))
    eye_height_mv = max(0.0, max_open)

    # CDR centering: locate circular centroid of the open eye region and place at 0.5 UI
    if eye_height_mv > 0.0:
        good_ph = np.where(open_per_ph >= 0.70 * max_open)[0]
        ang = 2.0 * np.pi * good_ph / spu
        ang_mean = math.atan2(float(np.mean(np.sin(ang))), float(np.mean(np.cos(ang))))
        if ang_mean < 0.0:
            ang_mean += 2.0 * np.pi
        ph_center = int(round(ang_mean / (2.0 * np.pi) * spu)) % spu
    else:
        ph_center = spu // 2

    shift_cols = (spu // 2) - ph_center
    ui_centered = np.roll(ui_mat, shift_cols, axis=1)
    open_centered = np.roll(open_per_ph, shift_cols)

    # Build 2-UI eye traces on standard 160-point [0..2 UI] grid using continuous next sample at t = 2.0 UI
    eye_t_ui = np.linspace(0.0, 2.0, 160)
    two_ui_flat = ui_centered.ravel()
    n_2ui = (len(two_ui_flat) // (2 * spu))
    t_2ui_src = np.linspace(0.0, 2.0, 2 * spu, endpoint=False)
    eye_traces: List[np.ndarray] = []
    n_flat = len(two_ui_flat)
    for k in range(n_2ui):
        seg2 = two_ui_flat[k * 2 * spu:(k + 1) * 2 * spu]
        nxt_val = two_ui_flat[((k + 1) * 2 * spu) % n_flat]
        eye_traces.append(np.interp(eye_t_ui, np.append(t_2ui_src, 2.0), np.append(seg2, nxt_val)))

    if eye_height_mv > 0.0:
        v_eye_pp = max(abs(v_hi_med - v_lo_med), 1.0)
        thr_w = max(10.0, min(0.12 * swing_mv, 0.12 * v_eye_pp))
        eye_width_ui = float(np.sum(open_centered > thr_w) / spu)
        v_half_steady = max(0.5 * swing_mv * max(dc_gain, 0.15), 1.0)
        overshoot_pct = max(0.0, (float(np.max(np.abs(ui_centered - v_mid))) - v_half_steady) / v_half_steady * 100.0)
    else:
        eye_width_ui = 0.0
        overshoot_pct = 0.0

    return {
        "freqs_hz": freqs,
        "s21_db": s21_db,
        "s11_db": s11_db,
        "il_nyquist_db": round(il_nyq_db, 2),
        "rl_nyquist_db": round(rl_nyq_db, 2),
        "t_tdr_ns": t_tdr_ns,
        "z_tdr_ohm": z_tdr,
        "z_tdr_min_ohm": round(z_tdr_min, 1),
        "z_tdr_max_ohm": round(z_tdr_max, 1),
        "z_tdr_err_pct": round(z_tdr_err_pct, 1),
        "eye_t_ui": eye_t_ui,
        "eye_traces": eye_traces,
        "eye_height_mv": round(eye_height_mv, 1),
        "eye_width_ui": round(eye_width_ui, 3),
        "eye_width_ps": round(eye_width_ui * t_ui_ns * 1e3, 1),
        "overshoot_pct": round(overshoot_pct, 1),
        "ngspice_ok": ngspice_ok,
        "ngspice_t50_ns": round(ngspice_t50_ns, 3),
        "ngspice_v_final_v": round(ngspice_v_final_v, 4),
        "sim_valid": True,
    }


# ==============================================================================
# 4. Layout-Extracted High-Speed Audits (RPD, Stubs, Skew, Crosstalk, Eye)
# ==============================================================================

def _extract_net_geometry_summary(geom: PCBGeometry, net_name: str) -> Dict[str, Any]:
    tracks = geom.tracks_for_net(net_name)
    total_len = sum(t.length_mm for t in tracks)
    if not tracks:
        return {"length_mm": 0.0, "width_mm": 0.25, "primary_layer": "F.Cu", "tracks": [], "vias": []}
    layers_len: Dict[str, float] = {}
    for t in tracks:
        layers_len[t.layer] = layers_len.get(t.layer, 0.0) + t.length_mm
    prim_layer = max(layers_len.keys(), key=lambda k: layers_len[k])
    widths = [t.width_mm for t in tracks if t.layer == prim_layer]
    w_med = float(np.median(widths)) if widths else tracks[0].width_mm
    return {
        "length_mm": float(total_len),
        "width_mm": float(w_med),
        "primary_layer": prim_layer,
        "tracks": tracks,
        "vias": geom.vias_for_net(net_name),
    }


def _extract_diff_pair_spacing_mm(tracks_p: Sequence[TrackSeg], tracks_n: Sequence[TrackSeg], w_mm: float) -> Optional[float]:
    """Measure edge-to-edge gap `s_mm` between `+` and `-` traces on matching copper layers."""
    by_ly_p: Dict[str, List[TrackSeg]] = {}
    by_ly_n: Dict[str, List[TrackSeg]] = {}
    for t in tracks_p:
        by_ly_p.setdefault(t.layer, []).append(t)
    for t in tracks_n:
        by_ly_n.setdefault(t.layer, []).append(t)

    common_layers = [ly for ly in by_ly_p if ly in by_ly_n]
    all_dists: List[np.ndarray] = []
    for ly in common_layers:
        pts_p: List[Tuple[float, float]] = []
        pts_n: List[Tuple[float, float]] = []
        for t in by_ly_p[ly]:
            n = max(2, int(math.ceil(t.length_mm / 0.5)) + 1)
            for k in range(n):
                u = k / (n - 1)
                pts_p.append((t.x1 + (t.x2 - t.x1) * u, t.y1 + (t.y2 - t.y1) * u))
        for t in by_ly_n[ly]:
            n = max(2, int(math.ceil(t.length_mm / 0.5)) + 1)
            for k in range(n):
                u = k / (n - 1)
                pts_n.append((t.x1 + (t.x2 - t.x1) * u, t.y1 + (t.y2 - t.y1) * u))
        if pts_p and pts_n:
            dists, _ = cKDTree(np.asarray(pts_n)).query(np.asarray(pts_p), k=1)
            all_dists.append(dists)

    if not all_dists:
        return None
    merged_dists = np.concatenate(all_dists)
    # Exclude fanout endpoints where pair opens out; take 25th percentile center-to-center distance along coupled trunk
    c2c = float(np.percentile(merged_dists, 25.0))
    return max(0.03, c2c - w_mm)


def _poly_area_mm2(poly: Sequence[Tuple[float, float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    arr = np.asarray(poly, dtype=float)
    x = arr[:, 0]
    y = arr[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _zone_coverage_ratio(geom: PCBGeometry, layer: str, net_name: Optional[str]) -> float:
    board_area = _poly_area_mm2(geom.board_outline)
    if board_area <= 1e-3:
        board_area = max(geom.width_mm * geom.height_mm, 1.0)
    zones = geom.filled_zones_for(layer, net_name)
    if not zones:
        return 0.0
    z_area = sum(_poly_area_mm2(poly) for z in zones for poly in z.filled_polygons.get(layer, []))
    return min(1.0, z_area / board_area)


def _find_reference_planes_for_layer(
    geom: PCBGeometry,
    sig_layer: str,
    ref_net: Optional[str] = "GND",
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Scan up and down stackup from `sig_layer` for valid reference planes with filled `ref_net` zones.

    Accepts filled `ref_net` pours (>= 15% board area) on outer layers (`F.Cu`/`B.Cu`, where KiCad always tags
    `role='signal'`) and on 2-layer boards (or boards where no inner layer carries explicit `plane`/`mixed` roles).
    Stops scanning past intervening solid copper planes (>= 50% board area) of another net.
    """
    layers = geom.stackup.layers
    idx = next((i for i, ly in enumerate(layers) if ly.name == sig_layer), None)
    if idx is None:
        return None, None

    cu_layers = geom.stackup.copper_layers
    outer_names = {cu_layers[0].name, cu_layers[-1].name} if cu_layers else {"F.Cu", "B.Cu"}
    has_explicit_inner_planes = any(
        getattr(ly, "role", "signal") in ("plane", "mixed") for ly in cu_layers if ly.name not in outer_names
    )

    def _scan(direction: int) -> Optional[Dict[str, Any]]:
        h = 0.0
        er_num = 0.0
        tand_num = 0.0
        diel_h = 0.0
        j = idx + direction
        while 0 <= j < len(layers):
            ly = layers[j]
            if ly.kind in ("core", "prepreg"):
                h += ly.thickness_mm
                diel_h += ly.thickness_mm
                er_num += ly.thickness_mm * ly.er
                tand_num += ly.thickness_mm * ly.tan_d
            elif ly.kind == "copper":
                role = getattr(ly, "role", "plane")
                has_ref_zone = bool(geom.filled_zones_for(ly.name, ref_net)) if ref_net else bool(geom.filled_zones_for(ly.name, None))
                is_outer_or_2l = (ly.name in outer_names) or (len(cu_layers) <= 2)
                if has_ref_zone and h > 0.0:
                    if role != "signal":
                        return {
                            "layer": ly.name,
                            "h_mm": h,
                            "er": er_num / max(diel_h, 1e-6),
                            "tan_d": tand_num / max(diel_h, 1e-6),
                        }
                    if (is_outer_or_2l or not has_explicit_inner_planes) and _zone_coverage_ratio(geom, ly.name, ref_net) >= 0.15:
                        return {
                            "layer": ly.name,
                            "h_mm": h,
                            "er": er_num / max(diel_h, 1e-6),
                            "tan_d": tand_num / max(diel_h, 1e-6),
                        }
                # Solid filled plane of another net shields fields from layers beyond it
                if role != "signal" and _zone_coverage_ratio(geom, ly.name, None) >= 0.50:
                    return None
                # Pass through sparse/empty intermediate copper layers adding their spacing
                h += ly.thickness_mm
            j += direction
        return None

    return _scan(-1), _scan(1)


def _prep_zone_polys(
    polys: Sequence[Sequence[Tuple[float, float]]],
) -> List[Tuple[np.ndarray, float, float, float, float]]:
    out: List[Tuple[np.ndarray, float, float, float, float]] = []
    for poly in polys:
        if len(poly) < 3:
            continue
        arr = np.asarray(poly, dtype=float)
        out.append((
            arr,
            float(np.min(arr[:, 0])),
            float(np.min(arr[:, 1])),
            float(np.max(arr[:, 0])),
            float(np.max(arr[:, 1])),
        ))
    return out


def _seg_poly_crossing_params(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    prepped_polys: Sequence[Tuple[np.ndarray, float, float, float, float]],
) -> List[float]:
    """Compute exact intersection parameters `u in (0, 1)` where segment crosses any prepped polygon boundary."""
    dpx, dpy = x2 - x1, y2 - y1
    sx_min, sx_max = min(x1, x2) - 1e-4, max(x1, x2) + 1e-4
    sy_min, sy_max = min(y1, y2) - 1e-4, max(y1, y2) + 1e-4
    hits: List[float] = []
    for arr, px_min, py_min, px_max, py_max in prepped_polys:
        if px_max < sx_min or px_min > sx_max or py_max < sy_min or py_min > sy_max:
            continue
        a = arr
        b = np.roll(arr, -1, axis=0)
        dq = b - a
        denom = dpx * dq[:, 1] - dpy * dq[:, 0]
        valid = np.abs(denom) > 1e-12
        if not np.any(valid):
            continue
        a_v = a[valid]
        dq_v = dq[valid]
        den_v = denom[valid]
        rx = a_v[:, 0] - x1
        ry = a_v[:, 1] - y1
        u = (rx * dq_v[:, 1] - ry * dq_v[:, 0]) / den_v
        v = (rx * dpy - ry * dpx) / den_v
        m = (u > 1e-6) & (u < 1.0 - 1e-6) & (v >= -1e-5) & (v <= 1.0 + 1e-5)
        if np.any(m):
            hits.extend(u[m].tolist())
    return hits


def _check_rpd_along_tracks(
    geom: PCBGeometry,
    tracks: Sequence[TrackSeg],
    ref_net: Optional[str] = "GND",
    channel_vias: Sequence[ViaGeom] = (),
) -> Tuple[List[Dict[str, Any]], float]:
    """Verify continuous `ref_net` reference plane coverage at <=0.15 mm + exact polygon crossing checks."""
    rpd_events: List[Dict[str, Any]] = []
    max_gap_mm = 0.0

    # Fail closed if copper zones exist on the board but have not been filled
    if geom.zones and getattr(geom, "zones_filled", True) is False:
        tot = max(1.0, sum(t.length_mm for t in tracks))
        x0 = tracks[0].x1 if tracks else 0.0
        y0 = tracks[0].y1 if tracks else 0.0
        rpd_events.append({
            "layer": tracks[0].layer if tracks else "F.Cu",
            "ref_layer": "NONE",
            "gap_mm": round(tot, 2),
            "x": round(x0, 2),
            "y": round(y0, 2),
            "reason": "Copper zones are unfilled (zones_filled=False) — cannot verify return path",
        })
        return rpd_events, tot

    by_layer: Dict[str, List[TrackSeg]] = {}
    for t in tracks:
        by_layer.setdefault(t.layer, []).append(t)

    eff_ref_net = ref_net if ref_net else "GND"
    for ly, tlist in by_layer.items():
        p_up, p_dn = _find_reference_planes_for_layer(geom, ly, eff_ref_net)
        cands = [p for p in (p_up, p_dn) if p is not None]
        ref_info = min(cands, key=lambda d: d["h_mm"]) if cands else None
        if ref_info is None:
            tot = sum(t.length_mm for t in tlist)
            if tot > 0.2:
                rpd_events.append({
                    "layer": ly, "ref_layer": "NONE", "gap_mm": round(tot, 2),
                    "x": round(tlist[0].x1, 2), "y": round(tlist[0].y1, 2),
                    "reason": f"No filled {eff_ref_net} reference plane adjacent to {ly}",
                })
                max_gap_mm = max(max_gap_mm, tot)
            continue

        ref_ly = ref_info["layer"]
        zones_ref = geom.filled_zones_for(ref_ly, eff_ref_net)
        if not zones_ref:
            tot = sum(t.length_mm for t in tlist)
            if tot > 0.2:
                rpd_events.append({
                    "layer": ly, "ref_layer": ref_ly, "gap_mm": round(tot, 2),
                    "x": round(tlist[0].x1, 2), "y": round(tlist[0].y1, 2),
                    "reason": f"No filled {eff_ref_net} zone on {ref_ly}",
                })
                max_gap_mm = max(max_gap_mm, tot)
            continue

        prepped_polys = _prep_zone_polys([poly for z in zones_ref for poly in z.filled_polygons.get(ref_ly, [])])
        ref_zone_clr = max((float(getattr(z, "clearance_mm", 0.35) or 0.35) for z in zones_ref), default=0.35)
        net_set = {t.net_name for t in tlist if t.net_name}
        channel_pth_pads = [
            p for fp in geom.footprints for p in fp.pads
            if p.drill_mm > 0.0 and p.net_name in net_set
        ]
        # Collect uncovered void sub-runs per net BEFORE thresholding >= 0.20 mm so chained short segments cannot evade RPD
        raw_runs: List[Dict[str, Any]] = []
        for t in tlist:
            seg_len = t.length_mm
            if seg_len < 1e-4:
                continue
            n_s = max(2, int(math.ceil(seg_len / 0.12)) + 1)
            u_dense = np.linspace(0.0, 1.0, n_s)
            u_hits = _seg_poly_crossing_params(t.x1, t.y1, t.x2, t.y2, prepped_polys)
            u_all = np.unique(np.round(np.concatenate([u_dense, np.asarray(u_hits, dtype=float)]), 6))
            if len(u_all) < 2:
                continue
            u_mid = 0.5 * (u_all[:-1] + u_all[1:])
            du_mm = np.diff(u_all) * seg_len
            pts_mid = np.column_stack([t.x1 + (t.x2 - t.x1) * u_mid, t.y1 + (t.y2 - t.y1) * u_mid])
            covered = geom.points_in_filled_zone(pts_mid, ref_ly, eff_ref_net)
            if np.all(covered):
                continue

            bad_idx = np.where(~covered)[0]
            runs = np.split(bad_idx, np.where(np.diff(bad_idx) != 1)[0] + 1)
            for r in runs:
                gap_len = float(np.sum(du_mm[r]))
                if gap_len <= 1e-4:
                    continue
                pts_r = pts_mid[r]
                mid_i = int(r[len(r) // 2])
                mx, my = float(pts_mid[mid_i, 0]), float(pts_mid[mid_i, 1])

                ua0, ua1 = float(u_all[r[0]]), float(u_all[r[-1] + 1])
                raw_runs.append({
                    "net": t.net_name,
                    "sx": t.x1 + (t.x2 - t.x1) * ua0,
                    "sy": t.y1 + (t.y2 - t.y1) * ua0,
                    "ex": t.x1 + (t.x2 - t.x1) * ua1,
                    "ey": t.y1 + (t.y2 - t.y1) * ua1,
                    "gap_mm": gap_len,
                    "mx": mx,
                    "my": my,
                    "pts_r": pts_r,
                })

        # Stitch connected void runs across consecutive segments on the same net via cKDTree + Union-Find O(R log R)
        merged_runs: List[Dict[str, Any]] = []
        if raw_runs:
            runs_by_net: Dict[str, List[int]] = {}
            for idx_r, rr in enumerate(raw_runs):
                runs_by_net.setdefault(rr["net"], []).append(idx_r)

            for rnet, r_indices in runs_by_net.items():
                m_r = len(r_indices)
                parent_uf = list(range(m_r))

                def _uf_find(a: int) -> int:
                    while parent_uf[a] != a:
                        parent_uf[a] = parent_uf[parent_uf[a]]
                        a = parent_uf[a]
                    return a

                def _uf_union(a: int, b: int) -> None:
                    ra, rb = _uf_find(a), _uf_find(b)
                    if ra != rb:
                        parent_uf[rb] = ra

                if m_r > 1:
                    ep_coords = np.empty((2 * m_r, 2), dtype=float)
                    for loc_i, r_idx in enumerate(r_indices):
                        rr = raw_runs[r_idx]
                        ep_coords[2 * loc_i] = (rr["sx"], rr["sy"])
                        ep_coords[2 * loc_i + 1] = (rr["ex"], rr["ey"])
                    for pa, pb in cKDTree(ep_coords).query_pairs(r=0.12):
                        ia, ib = pa // 2, pb // 2
                        if ia != ib:
                            _uf_union(ia, ib)

                groups: Dict[int, List[Dict[str, Any]]] = {}
                for loc_i, r_idx in enumerate(r_indices):
                    groups.setdefault(_uf_find(loc_i), []).append(raw_runs[r_idx])

                for comp_runs in groups.values():
                    all_pts = np.vstack([c["pts_r"] for c in comp_runs])
                    tot_gap = sum(c["gap_mm"] for c in comp_runs)
                    endpoints = [pt for c in comp_runs for pt in ((c["sx"], c["sy"]), (c["ex"], c["ey"]))]
                    merged_runs.append({
                        "net": rnet,
                        "gap_mm": tot_gap,
                        "mx": sum(c["mx"] * c["gap_mm"] for c in comp_runs) / max(tot_gap, 1e-9),
                        "my": sum(c["my"] * c["gap_mm"] for c in comp_runs) / max(tot_gap, 1e-9),
                        "endpoints": endpoints,
                        "all_pts": all_pts,
                    })

        for mr in merged_runs:
            gap_len = float(mr["gap_mm"])
            if gap_len < 0.20:
                continue
            all_pts = mr["all_pts"]
            ep_pts = mr["endpoints"]
            mnet = mr["net"]

            # Exclude ONLY when ALL uncovered points in stitched run fall inside a single own-net via/PTH antipad
            near_own_via = False
            for v in channel_vias:
                if v.net_name == mnet:
                    r_anti = 0.5 * v.size_mm + max(0.22, ref_zone_clr + 0.08)
                    at_end = any(math.hypot(px - v.x, py - v.y) <= r_anti for px, py in ep_pts)
                    if at_end and bool(np.all(np.hypot(all_pts[:, 0] - v.x, all_pts[:, 1] - v.y) <= r_anti)):
                        near_own_via = True
                        break
            if near_own_via:
                continue

            near_own_pth = False
            if channel_pth_pads:
                for pad in channel_pth_pads:
                    if pad.net_name != mnet:
                        continue
                    r_pad_anti = 0.5 * max(pad.size_x, pad.size_y) + ref_zone_clr + 0.15
                    at_end = any(math.hypot(px - pad.x, py - pad.y) <= r_pad_anti for px, py in ep_pts)
                    if at_end and bool(np.all(np.hypot(all_pts[:, 0] - pad.x, all_pts[:, 1] - pad.y) <= r_pad_anti)):
                        near_own_pth = True
                        break
            if near_own_pth:
                continue

            max_gap_mm = max(max_gap_mm, gap_len)
            rpd_events.append({
                "layer": ly, "ref_layer": ref_ly, "gap_mm": round(gap_len, 2),
                "x": round(float(mr["mx"]), 2), "y": round(float(mr["my"]), 2),
                "reason": f"Trace crosses {eff_ref_net} plane split/void on {ref_ly}",
            })
    return rpd_events, max_gap_mm


def _infer_net_swing_mv(
    net_name: str,
    default_mv: float,
    net_swings_mv: Optional[Dict[str, float]] = None,
) -> float:
    """Resolve aggressor voltage swing from explicit `net_swings_mv` or net-name rail tags (`24V`/`48V`/`5V`...)."""
    if net_swings_mv:
        if net_name in net_swings_mv:
            return float(net_swings_mv[net_name])
        nu_l = net_name.lower()
        for k, v in net_swings_mv.items():
            if k.lower() == nu_l:
                return float(v)

    nu = net_name.upper()
    m_vdec = re.search(r"(?<![A-Z0-9])(\d+)V(\d+)(?![A-Z0-9])", nu)
    if m_vdec:
        volts = float(f"{m_vdec.group(1)}.{m_vdec.group(2)}")
        return max(default_mv, volts * 1000.0)
    m_v = re.search(r"(?<![A-Z0-9])(\d+(?:\.\d+)?)\s*V(?![A-Z])", nu)
    if m_v:
        volts = float(m_v.group(1))
        return max(default_mv, volts * 1000.0)
    m_pv = re.search(r"(?:^|[_-])V(\d+(?:\.\d+)?)(?=$|[_-])", nu)
    if m_pv:
        return max(default_mv, float(m_pv.group(1)) * 1000.0)
    if any(tok in nu for tok in ("MOTOR", "PHASE", "HV", "VBAT")):
        return max(default_mv, 24000.0)
    if any(tok in nu for tok in ("PWM", "GATE", "SW_", "ESC")):
        return max(default_mv, 12000.0)
    return float(default_mv)


def _solve_broadside_2d_em(
    w_mm: float,
    w_agg_mm: float,
    dx_mm: float,
    dz_mm: float,
    h_bot_mm: float,
    h_top_mm: float,
    er: float,
    t_mm: float = 0.0175,
    *,
    open_top: bool = False,
    open_bot: bool = False,
    t_mask_mm: float = 0.020,
    er_mask: float = 3.5,
) -> Tuple[float, float, float]:
    """2D Laplace FEM cross-section for broadside coupling `(k_c, k_l, v_prop)` across adjacent signal layers.

    Models inhomogeneous air/solder-mask boundaries when either signal layer is an outer layer (`F.Cu`/`B.Cu`),
    preventing bogus `k_c == k_l` (zero broadside FEXT) on 2L boards and outer-to-inner signal layer pairs.
    """
    if open_bot and not open_top:
        # Mirror vertically so open air sits on top and bottom reference sits at y = 0
        return _solve_broadside_2d_em(
            w_agg_mm, w_mm, dx_mm, dz_mm, h_top_mm, h_bot_mm, er, t_mm=t_mm,
            open_top=True, open_bot=False, t_mask_mm=t_mask_mm, er_mask=er_mask,
        )

    y_a0 = h_bot_mm
    y_a1 = y_a0 + t_mm
    y_b0 = y_a1 + dz_mm
    y_b1 = y_b0 + t_mm
    if open_top:
        y_air_pad = max(4.5 * max(dz_mm, w_mm, w_agg_mm), 2.0)
        y_top = y_b1 + y_air_pad
        y_breaks = [0.0, y_a0, y_a1, y_b0, y_b1, y_b1 + t_mask_mm, y_top]
    else:
        y_top = y_b1 + h_top_mm
        y_breaks = [0.0, y_a0, y_a1, y_b0, y_b1, y_top]

    xa1, xa2 = -0.5 * w_mm, 0.5 * w_mm
    xb1, xb2 = dx_mm - 0.5 * w_agg_mm, dx_mm + 0.5 * w_agg_mm
    span_x = max(4.5 * max(h_bot_mm, h_top_mm, dz_mm, w_mm), 2.5) + abs(dx_mm) + 0.5 * max(w_mm, w_agg_mm)
    fine_x = max(0.006, min(w_mm / 6.0, w_agg_mm / 6.0, 0.020))
    fine_y = max(0.004, min(t_mm / 3.0, dz_mm / 6.0, 0.018))

    xs = _build_graded_axis(sorted({xa1, xa2, xb1, xb2}), -span_x, span_x, fine_step=fine_x)
    ys = _build_graded_axis(y_breaks, 0.0, y_top, fine_step=fine_y)
    ym = 0.5 * (ys[:-1] + ys[1:])
    if open_top:
        er_box = np.ones((len(ys) - 1, len(xs) - 1), dtype=float)
        er_box[ym <= y_b0 + 1e-7, :] = er
        er_box[(ym > y_b0 + 1e-7) & (ym <= y_b1 + t_mask_mm + 1e-7), :] = er_mask
        gnd_top_val: Optional[float] = None
    else:
        er_box = np.full((len(ys) - 1, len(xs) - 1), er, dtype=float)
        gnd_top_val = y_top
    er_air = np.ones_like(er_box)

    ca = (xa1, xa2, y_a0, y_a1)
    cb = (xb1, xb2, y_b0, y_b1)
    _, qo = _solve_2d_laplace_charge(xs, ys, er_box, [(ca, 1.0), (cb, -1.0)], [], True, gnd_top_val)
    _, q0o = _solve_2d_laplace_charge(xs, ys, er_air, [(ca, 1.0), (cb, -1.0)], [], True, gnd_top_val)
    _, qe = _solve_2d_laplace_charge(xs, ys, er_box, [(ca, 1.0), (cb, 1.0)], [], True, gnd_top_val)
    _, q0e = _solve_2d_laplace_charge(xs, ys, er_air, [(ca, 1.0), (cb, 1.0)], [], True, gnd_top_val)

    c_odd = max(0.5 * (abs(qo[0]) + abs(qo[1])), 1e-15)
    c0_odd = max(0.5 * (abs(q0o[0]) + abs(q0o[1])), 1e-15)
    c_even = max(0.5 * (abs(qe[0]) + abs(qe[1])), 1e-15)
    c0_even = max(0.5 * (abs(q0e[0]) + abs(q0e[1])), 1e-15)

    c_self = 0.5 * (c_even + c_odd)
    c_mut = max(0.0, 0.5 * (c_odd - c_even))
    k_c = c_mut / max(c_self, 1e-15)
    l_even = 1.0 / (C0 * C0 * c0_even)
    l_odd = 1.0 / (C0 * C0 * c0_odd)
    k_l = max(0.0, (l_even - l_odd) / max(l_even + l_odd, 1e-15))
    v_prop = C0 / math.sqrt(max(c_odd / c0_odd, 1.0))
    return float(k_c), float(k_l), float(v_prop)


def _sample_segs_with_dir(segs: Sequence[TrackSeg], step_mm: float = 0.25) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Sample segments returning `(pts[N,2], unit_dirs[N,2], widths[N])`."""
    pts_l: List[np.ndarray] = []
    dir_l: List[np.ndarray] = []
    wid_l: List[np.ndarray] = []
    for t in segs:
        ln = t.length_mm
        if ln < 1e-5:
            continue
        ns = max(2, int(math.ceil(ln / step_mm)) + 1)
        us = np.linspace(0.0, 1.0, ns)
        pts_l.append(np.column_stack([t.x1 + (t.x2 - t.x1) * us, t.y1 + (t.y2 - t.y1) * us]))
        ux, uy = (t.x2 - t.x1) / ln, (t.y2 - t.y1) / ln
        dir_l.append(np.tile([ux, uy], (ns, 1)))
        wid_l.append(np.full(ns, t.width_mm, dtype=float))
    if not pts_l:
        return np.zeros((0, 2)), np.zeros((0, 2)), np.zeros((0,))
    return np.vstack(pts_l), np.vstack(dir_l), np.concatenate(wid_l)


def _extract_adjacent_crosstalk(
    geom: PCBGeometry,
    em: CrossSectionEMResult,
    victim_nets: Sequence[str],
    *,
    rise_time_ps: float,
    agg_swing_mv: float = 1000.0,
    victim_swing_mv: Optional[float] = None,
    net_swings_mv: Optional[Dict[str, float]] = None,
    ref_net: Optional[str] = "GND",
) -> List[Dict[str, Any]]:
    """Detect parallel coplanar & unshielded broadside aggressors, compute diff-mode NEXT/FEXT mV."""
    vset = set(victim_nets)
    v_tracks = [t for t in geom.tracks if t.net_name in vset]
    if not v_tracks:
        return []
    ref_upper = (ref_net or "GND").upper()
    other_tracks = [
        t for t in geom.tracks
        if t.net_name and t.net_name not in vset and t.net_name.upper() not in ("GND", "VSS", "AGND", "DGND", "PGND", ref_upper)
    ]
    if not other_tracks:
        return []

    v_swing_eff = float(victim_swing_mv if victim_swing_mv is not None else agg_swing_mv)
    is_diff_victim = len(victim_nets) == 2
    tr_s = max(rise_time_ps * 1e-12, 20e-12)
    step_mm = 0.25

    agg_groups: Dict[Tuple[str, str], List[TrackSeg]] = {}
    for ot in other_tracks:
        agg_groups.setdefault((ot.layer, ot.net_name), []).append(ot)

    # Precompute victim sample arrays & cKDTrees ONCE per (layer, victim_net)
    victim_tree_cache: Dict[Tuple[str, str], Optional[Tuple[cKDTree, np.ndarray, np.ndarray, float]]] = {}
    for v_ly_k in sorted({t.layer for t in v_tracks}):
        for v_net in victim_nets:
            v_segs_n = [t for t in v_tracks if t.layer == v_ly_k and t.net_name == v_net]
            if not v_segs_n:
                victim_tree_cache[(v_ly_k, v_net)] = None
                continue
            vp, vdir, vwid = _sample_segs_with_dir(v_segs_n, step_mm)
            if len(vp) == 0:
                victim_tree_cache[(v_ly_k, v_net)] = None
                continue
            victim_tree_cache[(v_ly_k, v_net)] = (cKDTree(vp), vdir, vwid, float(np.median([t.width_mm for t in v_segs_n])))

    # Per-layer stackup resolver + memoized 2D FEM crosstalk caches
    cu_names_all = list(geom.copper_layer_names)
    outer_set = {cu_names_all[0], cu_names_all[-1]} if cu_names_all else {"F.Cu", "B.Cu"}
    layer_geom_cache: Dict[str, Tuple[str, float, float, float, float, float, Optional[float]]] = {}

    def _layer_stack_params(ly_name: str) -> Tuple[str, float, float, float, float, float, Optional[float]]:
        if ly_name in layer_geom_cache:
            return layer_geom_cache[ly_name]
        t_ly = geom.copper_thickness_mm(ly_name)
        p_up_l, p_dn_l = _find_reference_planes_for_layer(geom, ly_name, ref_net or "GND")
        if ly_name in outer_set:
            ref_i = p_dn_l if (cu_names_all and ly_name == cu_names_all[0]) else p_up_l
            if ref_i is None:
                ref_i = p_up_l or p_dn_l
            if ref_i is not None:
                h1_l, er_l, td_l = ref_i["h_mm"], ref_i["er"], ref_i["tan_d"]
            else:
                _, h1_l, er_l, td_l = geom.stackup.nearest_reference_plane_gap(ly_name)
            res_p = ("diff_microstrip", h1_l, h1_l, er_l, t_ly, td_l, None)
        elif p_up_l is not None and p_dn_l is not None:
            p_lo, p_hi = (p_up_l, p_dn_l) if p_up_l["h_mm"] <= p_dn_l["h_mm"] else (p_dn_l, p_up_l)
            res_p = ("diff_stripline", p_lo["h_mm"], p_hi["h_mm"], p_lo["er"], t_ly, p_lo["tan_d"], p_hi["er"])
        else:
            p_only = p_up_l or p_dn_l
            if p_only is not None:
                h1_l, er_l, td_l = p_only["h_mm"], p_only["er"], p_only["tan_d"]
            else:
                _, h1_l, er_l, td_l = geom.stackup.nearest_reference_plane_gap(ly_name)
            res_p = ("diff_embedded_microstrip", h1_l, max(h1_l, 0.20), er_l, t_ly, td_l, None)
        layer_geom_cache[ly_name] = res_p
        return res_p

    coplanar_fem_cache: Dict[Tuple[Any, ...], Tuple[float, float, float]] = {}
    broadside_fem_cache: Dict[Tuple[Any, ...], Tuple[float, float, float]] = {}

    findings: List[Dict[str, Any]] = []

    # 1. Coplanar parallel coupling on same layer (excluding orthogonal crossings |cos(theta)| <= 0.85)
    for (ly, agg_net), agg_segs in agg_groups.items():
        if not any(victim_tree_cache.get((ly, vn)) is not None for vn in victim_nets):
            continue

        ap, adir, awid = _sample_segs_with_dir(agg_segs, step_mm)
        if len(ap) == 0:
            continue
        eff_agg_mv = _infer_net_swing_mv(agg_net, agg_swing_mv, net_swings_mv)
        w_agg_med = float(np.median([t.width_mm for t in agg_segs]))
        topo_pair, h1_ly, h2_ly, er_ly, t_ly, td_ly, er2_ly = _layer_stack_params(ly)

        leg_results: List[Tuple[float, float, float, float, float, float]] = []
        for v_net in victim_nets:
            v_entry = victim_tree_cache.get((ly, v_net))
            if v_entry is None:
                leg_results.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                continue
            vtree, vdir, vwid, w_v_med = v_entry

            dists, v_idx = vtree.query(ap, k=1)
            cos_th = np.abs(np.sum(adir * vdir[v_idx], axis=1))
            edge_gaps = dists - 0.5 * (vwid[v_idx] + awid)
            coupled_mask = (cos_th > 0.85) & (edge_gaps <= max(4.5 * h1_ly, 0.8))
            if int(np.sum(coupled_mask)) < 4:
                leg_results.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                continue

            # Project unique matched victim indices to avoid aggressor double-counting
            uniq_v = np.unique(v_idx[coupled_mask])
            coupled_len_mm = float(len(uniq_v) * step_mm)
            if coupled_len_mm < 1.5:
                leg_results.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                continue
            min_gap_mm = max(0.03, float(np.percentile(edge_gaps[coupled_mask], 15.0)))
            if min_gap_mm > 5.0 * h1_ly and min_gap_mm > 1.2:
                leg_results.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                continue

            w_pair = 0.5 * (w_v_med + w_agg_med)
            ckey = (
                topo_pair, round(w_pair, 3), round(min_gap_mm, 3), round(h1_ly, 3),
                round(h2_ly, 3), round(er_ly, 2), round(t_ly, 4), round(er2_ly, 2) if er2_ly is not None else None,
            )
            if ckey not in coplanar_fem_cache:
                em_xt = solve_2d_cross_section_em(
                    topo_pair, w_mm=w_pair, h1_mm=h1_ly, h2_mm=h2_ly,
                    er=er_ly, t_mm=t_ly, s_mm=min_gap_mm, tan_d=td_ly,
                    include_solder_mask=(topo_pair == "diff_microstrip"), er2=er2_ly,
                )
                coplanar_fem_cache[ckey] = (em_xt.k_c, em_xt.k_l, em_xt.v_prop_m_s)
            kc_c, kl_c, vp_c = coplanar_fem_cache[ckey]
            kb = 0.25 * (kc_c + kl_c)
            kf = 0.5 * (kc_c - kl_c)
            l_sat_m = 0.5 * tr_s * vp_c
            l_coup_m = coupled_len_mm * 1e-3
            sat_ratio = min(1.0, l_coup_m / max(l_sat_m, 1e-6))
            next_leg = abs(eff_agg_mv * kb * sat_ratio)
            t_pd_s = l_coup_m / max(vp_c, 1e6)
            fext_leg = min(0.5 * eff_agg_mv, abs(eff_agg_mv * kf * (t_pd_s / tr_s)))
            leg_results.append((min_gap_mm, coupled_len_mm, kc_c, kl_c, next_leg, fext_leg))

        active = [r for r in leg_results if r[1] > 0.0]
        if not active:
            continue
        if is_diff_victim and len(leg_results) == 2:
            # Differential receiver rejects common-mode component across P and N legs
            next_mv = abs(leg_results[0][4] - leg_results[1][4])
            fext_mv = abs(leg_results[0][5] - leg_results[1][5])
            best_leg = min(active, key=lambda r: r[0])
        else:
            best_leg = active[0]
            next_mv, fext_mv = best_leg[4], best_leg[5]

        findings.append({
            "aggressor_net": agg_net,
            "layer": ly,
            "coupling_mode": "coplanar",
            "edge_gap_mm": round(best_leg[0], 3),
            "coupled_len_mm": round(best_leg[1], 1),
            "k_c": round(best_leg[2], 4),
            "k_l": round(best_leg[3], 4),
            "agg_swing_mv": round(eff_agg_mv, 1),
            "next_mv": round(next_mv, 1),
            "fext_mv": round(fext_mv, 1),
            "victim_swing_pct": round(max(next_mv, fext_mv) / max(v_swing_eff, 1.0) * 100.0, 2),
        })

    # 2. Broadside adjacent-layer coupling when no reference plane separates two signal layers
    stack_layers = geom.stackup.layers
    cu_indices = {ly.name: i for i, ly in enumerate(stack_layers) if ly.kind == "copper"}
    v_layers = sorted({t.layer for t in v_tracks})
    for v_ly in v_layers:
        if v_ly not in cu_indices:
            continue
        idx_v = cu_indices[v_ly]
        for (agg_ly, agg_net), agg_segs in agg_groups.items():
            if agg_ly == v_ly or agg_ly not in cu_indices:
                continue
            idx_a = cu_indices[agg_ly]
            lo_i, hi_i = min(idx_v, idx_a), max(idx_v, idx_a)
            # Check whether ANY intermediate copper plane with a filled zone shields v_ly from agg_ly
            shielded = False
            dz_mm = 0.0
            er_num = 0.0
            diel_h = 0.0
            for j in range(lo_i + 1, hi_i):
                sly = stack_layers[j]
                if sly.kind == "copper":
                    role = getattr(sly, "role", "plane")
                    if role != "signal" and geom.filled_zones_for(sly.name, None):
                        shielded = True
                        break
                    dz_mm += sly.thickness_mm
                elif sly.kind in ("core", "prepreg"):
                    dz_mm += sly.thickness_mm
                    diel_h += sly.thickness_mm
                    er_num += sly.thickness_mm * sly.er
            if shielded or dz_mm <= 0.0 or dz_mm > 0.65:
                continue
            er_mid = er_num / max(diel_h, 1e-6)

            ap, adir, awid = _sample_segs_with_dir(agg_segs, step_mm)
            if len(ap) == 0:
                continue
            eff_agg_mv = _infer_net_swing_mv(agg_net, agg_swing_mv, net_swings_mv)
            w_agg_med = float(np.median([t.width_mm for t in agg_segs]))
            lat_limit = max(3.0 * dz_mm, 0.5) + 0.5 * (em.w_mm + w_agg_med)

            # Determine outer-layer boundary conditions for broadside FEM
            top_ly_name = stack_layers[lo_i].name
            bot_ly_name = stack_layers[hi_i].name
            is_top_outer = top_ly_name in outer_set
            is_bot_outer = bot_ly_name in outer_set
            _, h1_v, h2_v, _, t_v_ly, _, _ = _layer_stack_params(v_ly)

            leg_bs: List[Tuple[float, float, float, float, float, float]] = []
            for v_net in victim_nets:
                v_entry = victim_tree_cache.get((v_ly, v_net))
                if v_entry is None:
                    leg_bs.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                    continue
                vtree, vdir, _, w_v_med = v_entry
                dists, v_idx = vtree.query(ap, k=1)
                cos_th = np.abs(np.sum(adir * vdir[v_idx], axis=1))
                coupled_mask = (cos_th > 0.85) & (dists <= lat_limit)
                if int(np.sum(coupled_mask)) < 4:
                    leg_bs.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                    continue
                coupled_len_mm = float(len(np.unique(v_idx[coupled_mask])) * step_mm)
                if coupled_len_mm < 1.5:
                    leg_bs.append((999.0, 0.0, 0.0, 0.0, 0.0, 0.0))
                    continue
                dx_lat = float(np.percentile(dists[coupled_mask], 15.0))
                bkey = (
                    round(w_v_med, 3), round(w_agg_med, 3), round(dx_lat, 3), round(dz_mm, 3),
                    round(max(h1_v, 0.15), 3), round(max(h2_v, 0.15), 3), round(er_mid, 2),
                    round(t_v_ly, 4), is_top_outer, is_bot_outer,
                )
                if bkey not in broadside_fem_cache:
                    broadside_fem_cache[bkey] = _solve_broadside_2d_em(
                        w_v_med, w_agg_med, dx_lat, dz_mm,
                        max(h1_v, 0.15), max(h2_v, 0.15), er_mid, t_mm=t_v_ly,
                        open_top=is_top_outer, open_bot=is_bot_outer,
                    )
                kc_b, kl_b, vp_b = broadside_fem_cache[bkey]
                kb = 0.25 * (kc_b + kl_b)
                kf = 0.5 * (kc_b - kl_b)
                l_sat_m = 0.5 * tr_s * vp_b
                l_coup_m = coupled_len_mm * 1e-3
                sat_ratio = min(1.0, l_coup_m / max(l_sat_m, 1e-6))
                next_leg = abs(eff_agg_mv * kb * sat_ratio)
                t_pd_s = l_coup_m / max(vp_b, 1e6)
                fext_leg = min(0.5 * eff_agg_mv, abs(eff_agg_mv * kf * (t_pd_s / tr_s)))
                leg_bs.append((math.hypot(dx_lat, dz_mm), coupled_len_mm, kc_b, kl_b, next_leg, fext_leg))

            active_bs = [r for r in leg_bs if r[1] > 0.0]
            if not active_bs:
                continue
            if is_diff_victim and len(leg_bs) == 2:
                next_mv = abs(leg_bs[0][4] - leg_bs[1][4])
                fext_mv = abs(leg_bs[0][5] - leg_bs[1][5])
                best_bs = min(active_bs, key=lambda r: r[0])
            else:
                best_bs = active_bs[0]
                next_mv, fext_mv = best_bs[4], best_bs[5]

            findings.append({
                "aggressor_net": agg_net,
                "layer": f"{v_ly}<->{agg_ly}",
                "coupling_mode": "broadside",
                "edge_gap_mm": round(best_bs[0], 3),
                "coupled_len_mm": round(best_bs[1], 1),
                "k_c": round(best_bs[2], 4),
                "k_l": round(best_bs[3], 4),
                "agg_swing_mv": round(eff_agg_mv, 1),
                "next_mv": round(next_mv, 1),
                "fext_mv": round(fext_mv, 1),
                "victim_swing_pct": round(max(next_mv, fext_mv) / max(v_swing_eff, 1.0) * 100.0, 2),
            })

    findings.sort(key=lambda d: max(d["next_mv"], d["fext_mv"]), reverse=True)
    return findings


def _group_diff_via_stubs_mm(
    geom: PCBGeometry,
    vias_p: Sequence[ViaGeom],
    vias_n: Sequence[ViaGeom],
) -> List[float]:
    """Group differential pair transition vias per leg (preserving dual open stubs on inner-to-inner through-vias)."""
    def _via_stubs(v: ViaGeom) -> List[float]:
        if hasattr(geom, "via_open_stubs_mm"):
            return geom.via_open_stubs_mm(v)
        s = geom.via_stub_length_mm(v)
        return [s] if s > 0.02 else []

    if not vias_n:
        return [s for v in vias_p for s in _via_stubs(v)]
    stubs: List[float] = []
    used_n: set[int] = set()
    for vp in vias_p:
        sp = _via_stubs(vp)
        best_j = -1
        best_d = 5.0
        for j, vn in enumerate(vias_n):
            if j in used_n:
                continue
            d = math.hypot(vp.x - vn.x, vp.y - vn.y)
            if d < best_d:
                best_d = d
                best_j = j
        if best_j >= 0:
            used_n.add(best_j)
            sn = _via_stubs(vias_n[best_j])
            # Take element-wise max across top/bottom open stubs per pair
            sp_s = sorted(sp, reverse=True)
            sn_s = sorted(sn, reverse=True)
            for k in range(max(len(sp_s), len(sn_s))):
                sv = max(sp_s[k] if k < len(sp_s) else 0.0, sn_s[k] if k < len(sn_s) else 0.0)
                if sv > 0.02:
                    stubs.append(sv)
        else:
            stubs.extend(sp)
    for j, vn in enumerate(vias_n):
        if j not in used_n:
            stubs.extend(_via_stubs(vn))
    return stubs


def _audit_transition_return_vias(
    geom: PCBGeometry,
    all_vias: Sequence[ViaGeom],
    all_tracks: Sequence[TrackSeg],
    ref_net: Optional[str],
) -> Tuple[float, Optional[ViaGeom]]:
    """Measure max distance from each signal layer-transition via to nearest `ref_net` return stitching via."""
    if not all_vias:
        return 0.0, None
    eff_ref = ref_net or "GND"
    ref_vias = geom.vias_for_net(eff_ref)

    worst_gap = 0.0
    worst_via: Optional[ViaGeom] = None
    for sv in all_vias:
        r_chk = sv.size_mm * 0.5 + 0.25
        sig_layers: set[str] = set()
        for t in all_tracks:
            if t.net_name != sv.net_name:
                continue
            dx, dy = t.x2 - t.x1, t.y2 - t.y1
            l2 = dx * dx + dy * dy
            if l2 <= 1e-12:
                d_pt = math.hypot(sv.x - t.x1, sv.y - t.y1)
            else:
                u = max(0.0, min(1.0, ((sv.x - t.x1) * dx + (sv.y - t.y1) * dy) / l2))
                d_pt = math.hypot(sv.x - (t.x1 + u * dx), sv.y - (t.y1 + u * dy))
            if d_pt <= r_chk + 0.5 * t.width_mm:
                sig_layers.add(t.layer)
        if len(sig_layers) < 2:
            continue

        # Identify reference planes adjacent to the connected signal layers
        req_refs: set[str] = set()
        for sly in sig_layers:
            pu, pd = _find_reference_planes_for_layer(geom, sly, eff_ref)
            cands = [p for p in (pu, pd) if p is not None]
            if cands:
                req_refs.add(min(cands, key=lambda d: d["h_mm"])["layer"])

        if not ref_vias:
            return 999.0, sv

        best_d = 999.0
        for rv in ref_vias:
            if rv.is_through or not req_refs or req_refs.issubset(set(rv.layers)):
                d = math.hypot(rv.x - sv.x, rv.y - sv.y)
                if d < best_d:
                    best_d = d
        if best_d > worst_gap:
            worst_gap = best_d
            worst_via = sv

    return worst_gap, worst_via


def audit_pcb_high_speed(
    geom: PCBGeometry,
    channels: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Audit all declared high-speed single-ended / differential channels extracted from `.kicad_pcb`."""
    results: List[Dict[str, Any]] = []
    for ch in channels:
        name = ch.get("name", "HS_Link")
        nets = list(ch.get("nets", []))
        is_diff = len(nets) == 2
        z_target = float(ch.get("z_target_ohm", 90.0 if is_diff else 50.0))
        z_tol_pct = float(ch.get("z_tol_pct", 12.0))
        bitrate = float(ch.get("bitrate_gbps", 5.0))
        tr_ps = float(ch.get("rise_time_ps", max(28.0, 200.0 / max(bitrate, 0.2))))
        swing_mv = float(ch.get("swing_mv", 800.0))
        max_skew_mm = float(ch.get("max_skew_mm", 0.50))
        max_xtalk_pct = float(ch.get("max_crosstalk_pct", 5.0))
        min_eye_mv = float(ch.get("min_eye_height_mv", 0.30 * swing_mv))
        min_eye_ui = float(ch.get("min_eye_width_ui", 0.45))
        ref_net = ch.get("ref_net", "GND")
        use_ngspice = bool(ch.get("use_ngspice", True))
        crosstalk_only = bool(ch.get("crosstalk_only", False))

        if not nets:
            continue
        s0 = _extract_net_geometry_summary(geom, nets[0])
        s1 = _extract_net_geometry_summary(geom, nets[1]) if is_diff else None

        prim_ly = s0["primary_layer"]
        w_mm = min(s0["width_mm"], s1["width_mm"]) if s1 else s0["width_mm"]
        len_mm = 0.5 * (s0["length_mm"] + s1["length_mm"]) if s1 else s0["length_mm"]
        skew_mm = abs(s0["length_mm"] - s1["length_mm"]) if s1 else 0.0
        leg_layer_mismatch = bool(s1 and s0["tracks"] and s1["tracks"] and s0["primary_layer"] != s1["primary_layer"])
        leg_width_mismatch = bool(s1 and s0["tracks"] and s1["tracks"] and abs(s0["width_mm"] - s1["width_mm"]) > 0.04)

        # Determine stackup topology respecting layer role AND real ref_net zones
        cu_names = list(geom.copper_layer_names)
        is_outer = prim_ly in (cu_names[0], cu_names[-1])
        t_cu_mm = geom.copper_thickness_mm(prim_ly)
        p_up, p_dn = _find_reference_planes_for_layer(geom, prim_ly, ref_net or "GND")
        er2: Optional[float] = None
        include_mask = is_outer

        if is_outer:
            topo = "diff_microstrip" if is_diff else "microstrip"
            ref_info = p_dn if prim_ly == cu_names[0] else p_up
            if ref_info is None:
                ref_info = p_up or p_dn
            if ref_info is not None:
                ref_ly, h1_mm, er, tan_d = ref_info["layer"], ref_info["h_mm"], ref_info["er"], ref_info["tan_d"]
            else:
                ref_ly, h1_mm, er, tan_d = geom.stackup.nearest_reference_plane_gap(prim_ly)
            h2_mm = h1_mm
        else:
            if p_up is not None and p_dn is not None:
                topo = "diff_stripline" if is_diff else "stripline"
                if p_up["h_mm"] <= p_dn["h_mm"]:
                    p_lo, p_hi = p_up, p_dn
                else:
                    p_lo, p_hi = p_dn, p_up
                ref_ly = p_lo["layer"]
                h1_mm, er, tan_d = p_lo["h_mm"], p_lo["er"], p_lo["tan_d"]
                h2_mm, er2 = p_hi["h_mm"], p_hi["er"]
                include_mask = False
            elif p_up is not None or p_dn is not None:
                # Single valid reference plane on an inner layer: model as embedded FR-4 microstrip (NOT open air!)
                p_only = p_up or p_dn
                assert p_only is not None
                topo = "diff_embedded_microstrip" if is_diff else "embedded_microstrip"
                ref_ly, h1_mm, er, tan_d = p_only["layer"], p_only["h_mm"], p_only["er"], p_only["tan_d"]
                z_spans_su = geom.stackup.copper_z_spans_mm()
                if prim_ly in z_spans_su and z_spans_su:
                    z0_l, z1_l = z_spans_su[prim_ly]
                    z_bot_board = max(v[1] for v in z_spans_su.values())
                    h2_mm = max(0.08, (z_bot_board - z1_l) if p_up is not None else z0_l)
                else:
                    h2_mm = max(h1_mm, 0.25)
                include_mask = False
            else:
                topo = "diff_embedded_microstrip" if is_diff else "embedded_microstrip"
                ref_ly, h1_mm, er, tan_d = geom.stackup.nearest_reference_plane_gap(prim_ly)
                h2_mm = max(h1_mm, 0.25)
                include_mask = False

        pair_gap = _extract_diff_pair_spacing_mm(s0["tracks"], s1["tracks"], w_mm) if s1 else 0.20
        if pair_gap is None:
            pair_gap = 0.20

        em = solve_2d_cross_section_em(
            topo, w_mm=w_mm, h1_mm=h1_mm, h2_mm=h2_mm, er=er, t_mm=t_cu_mm,
            s_mm=pair_gap, tan_d=tan_d, include_solder_mask=include_mask, er2=er2,
        )
        z_meas = em.z_diff_ohm if is_diff else em.z0_ohm
        z_err_pct = abs(z_meas - z_target) / max(z_target, 1.0) * 100.0
        skew_ps = (skew_mm * 1e-3 / em.v_prop_m_s) * 1e12

        # RPD + Transition Return-Via + Via-Stub Audits (skipped only for explicit 2L low-speed crosstalk_only checks)
        all_tr = s0["tracks"] + (s1["tracks"] if s1 else [])
        all_vias = s0["vias"] + (s1["vias"] if s1 else [])
        if crosstalk_only:
            rpd_ev, rpd_max = [], 0.0
            ret_via_gap_mm, ret_via_worst = 0.0, None
            stubs_mm: List[float] = []
            worst_stub_mm = 0.0
            f_stub_min_ghz = 999.0
            stub_fail = False
        else:
            rpd_ev, rpd_max = _check_rpd_along_tracks(geom, all_tr, ref_net, channel_vias=all_vias)
            ret_via_gap_mm, ret_via_worst = _audit_transition_return_vias(geom, all_vias, all_tr, ref_net)

            # Via Stub Resonance Audit (grouped per differential via pair, preserving dual open stubs)
            f_knee_hz = max(0.5 / max(tr_ps * 1e-12, 1e-12), 0.75 * bitrate * 1e9)
            if is_diff and s1 is not None:
                stubs_mm = _group_diff_via_stubs_mm(geom, s0["vias"], s1["vias"])
            else:
                stubs_mm = []
                for v in all_vias:
                    if hasattr(geom, "via_open_stubs_mm"):
                        stubs_mm.extend(geom.via_open_stubs_mm(v))
                    else:
                        s = geom.via_stub_length_mm(v)
                        if s > 0.02:
                            stubs_mm.append(s)
            stubs_mm.sort(reverse=True)

            worst_stub_mm = max(stubs_mm, default=0.0)
            f_stub_min_ghz = min(
                (C0 / (4.0 * (sl * 1e-3) * math.sqrt(max(er, 1.0))) * 1e-9 for sl in stubs_mm),
                default=999.0,
            )
            stub_fail = bool(stubs_mm) and (f_stub_min_ghz * 1e9 < 1.5 * f_knee_hz)

        # Adjacent + Broadside Crosstalk Audit
        xt_list = _extract_adjacent_crosstalk(
            geom, em, nets, rise_time_ps=tr_ps,
            agg_swing_mv=float(ch.get("agg_swing_mv", swing_mv)),
            victim_swing_mv=swing_mv,
            net_swings_mv=ch.get("net_swings_mv"),
            ref_net=ref_net,
        )
        worst_xt_pct = max((x["victim_swing_pct"] for x in xt_list), default=0.0)
        worst_next_mv = max((x["next_mv"] for x in xt_list), default=0.0)
        worst_fext_mv = max((x["fext_mv"] for x in xt_list), default=0.0)

        # Channel S21/TDR/Eye Simulation (Causal IFFT + live ngspice O/T sanity)
        if crosstalk_only:
            sim = {
                "sim_valid": True,
                "freqs_hz": np.array([], dtype=float),
                "s21_db": np.array([], dtype=float),
                "s11_db": np.array([], dtype=float),
                "eye_traces": [],
                "eye_t_ui": np.array([], dtype=float),
                "t_tdr_ns": np.array([], dtype=float),
                "z_tdr_ohm": np.array([], dtype=float),
                "il_nyquist_db": 0.0,
                "rl_nyquist_db": 99.0,
                "z_tdr_min_ohm": round(z_meas, 2),
                "z_tdr_max_ohm": round(z_meas, 2),
                "eye_height_mv": round(swing_mv, 1),
                "eye_width_ui": 1.0,
                "eye_width_ps": 0.0,
            }
        else:
            layer_obj = next((ly for ly in geom.stackup.layers if ly.name == prim_ly), None)
            rough_um = float(ch.get("roughness_um", getattr(layer_obj, "roughness_um", 0.6)))
            rpd_sorted = sorted(rpd_ev, key=lambda ev: float(ev.get("gap_mm", 0.0)), reverse=True)
            sim = simulate_channel_si_eye_tdr(
                em,
                length_mm=max(len_mm, 5.0),
                bitrate_gbps=bitrate,
                rise_time_ps=tr_ps,
                swing_mv=swing_mv,
                via_stubs_mm=sorted(stubs_mm, reverse=True)[:4],
                rpd_gaps_mm=[ev["gap_mm"] for ev in rpd_sorted[:3]],
                z_term_ohm=z_target,
                skew_ps=skew_ps,
                roughness_um=rough_um,
                use_ngspice=use_ngspice,
            )

        # Check Pass/Fail gates
        fails: List[str] = []
        if not crosstalk_only and not sim.get("sim_valid", True):
            fails.append(str(sim.get("error", "Channel SI simulation failed (ngspice unavailable)")))
        if len_mm < 0.1:
            fails.append("Unrouted net (0 mm)")
        if not crosstalk_only:
            if leg_layer_mismatch and s1 is not None:
                fails.append(f"Differential leg layer mismatch: {nets[0]} on {s0['primary_layer']} vs {nets[1]} on {s1['primary_layer']}")
            if leg_width_mismatch and s1 is not None:
                fails.append(f"Differential leg width mismatch: {s0['width_mm']:.3f} vs {s1['width_mm']:.3f} mm")
            if z_err_pct > z_tol_pct:
                action = "widen trace" if z_meas > z_target else "narrow trace"
                gap_str = f", s={pair_gap:.3f}mm" if is_diff else ""
                fails.append(
                    f"Impedance {z_meas:.1f} Ohm deviates {z_err_pct:.1f}% from {z_target:.0f} Ohm (> {z_tol_pct:.0f}%) "
                    f"[{prim_ly} {topo}: w={w_mm:.3f}mm{gap_str}, h={h1_mm:.3f}mm -> {action}]"
                )
            if is_diff and skew_mm > max_skew_mm:
                fails.append(f"Intra-pair skew {skew_mm:.2f} mm ({skew_ps:.1f} ps) > {max_skew_mm:.2f} mm")
            if rpd_ev:
                fails.append(f"{len(rpd_ev)} return-path discontinuity(s) on {ref_ly or 'NONE'} (max {rpd_max:.2f} mm at ({rpd_ev[0]['x']},{rpd_ev[0]['y']}))")
            if (bitrate >= 0.5 or tr_ps <= 1500.0) and ret_via_gap_mm > 3.5 and ret_via_worst is not None:
                fails.append(
                    f"Signal transition via at ({ret_via_worst.x:.1f},{ret_via_worst.y:.1f}) lacks nearby {ref_net or 'GND'} "
                    f"return stitching via (nearest {ret_via_gap_mm:.2f} mm > 3.5 mm)"
                )
            if stub_fail:
                fails.append(f"Via open stub {worst_stub_mm:.2f} mm resonates at {f_stub_min_ghz:.2f} GHz < 1.5*f_knee ({1.5*f_knee_hz*1e-9:.2f} GHz)")
        if worst_xt_pct > max_xtalk_pct:
            top_xt = xt_list[0]
            fails.append(
                f"Crosstalk from {top_xt['aggressor_net']} ({top_xt['victim_swing_pct']:.1f}%, "
                f"{top_xt['coupling_mode']} on {top_xt['layer']}, gap={top_xt['edge_gap_mm']}mm, "
                f"coupled={top_xt['coupled_len_mm']}mm) > {max_xtalk_pct:.1f}%"
            )
        if not crosstalk_only and (sim["eye_height_mv"] < min_eye_mv or sim["eye_width_ui"] < min_eye_ui):
            fails.append(f"Eye closed: {sim['eye_height_mv']:.0f}mV x {sim['eye_width_ui']:.2f}UI (< {min_eye_mv:.0f}mV / {min_eye_ui:.2f}UI)")

        results.append({
            "name": name,
            "mode": "crosstalk_only" if crosstalk_only else "high_speed",
            "nets": nets,
            "layer": prim_ly,
            "topology": topo,
            "width_mm": round(w_mm, 3),
            "pair_gap_mm": round(pair_gap, 3) if is_diff else None,
            "length_mm": round(len_mm, 2),
            "skew_mm": round(skew_mm, 3),
            "skew_ps": round(skew_ps, 2),
            "z_target_ohm": z_target,
            "z_fem_ohm": round(z_meas, 2),
            "z_err_pct": 0.0 if crosstalk_only else round(z_err_pct, 2),
            "analytic_delta_pct": round(em.analytic_delta_pct, 2) if em.analytic_delta_pct is not None else None,
            "rpd_count": len(rpd_ev),
            "rpd_events": rpd_ev,
            "return_via_gap_mm": round(ret_via_gap_mm, 2),
            "worst_via_stub_mm": round(worst_stub_mm, 3),
            "via_stub_res_ghz": round(f_stub_min_ghz, 2) if stubs_mm else None,
            "crosstalk": xt_list,
            "worst_next_mv": round(worst_next_mv, 1),
            "worst_fext_mv": round(worst_fext_mv, 1),
            "il_nyquist_db": sim["il_nyquist_db"],
            "rl_nyquist_db": sim["rl_nyquist_db"],
            "z_tdr_min_ohm": sim["z_tdr_min_ohm"],
            "z_tdr_max_ohm": sim["z_tdr_max_ohm"],
            "eye_height_mv": sim["eye_height_mv"],
            "eye_width_ui": sim["eye_width_ui"],
            "eye_width_ps": sim["eye_width_ps"],
            "passed": (len(fails) == 0),
            "failures": fails,
            "em": em,
            "sim": sim,
        })
    return results


# ==============================================================================
# 5. Multi-Rail PDN Target Impedance & Anti-Resonance Sweep (live ngspice.dll)
# ==============================================================================

def _parse_cap_farads(val_str: str) -> Optional[float]:
    """Parse capacitor values: standard (`10uF`, `16V 10uF`), European RKM (`4u7`, `2n2`, `0u1`), and 3-digit EIA (`104`)."""
    s = val_str.strip().lower().replace("µ", "u").replace("μ", "u")
    if not s:
        return None
    mult_map = {"p": 1e-12, "pf": 1e-12, "n": 1e-9, "nf": 1e-9, "u": 1e-6, "uf": 1e-6, "m": 1e-3, "mf": 1e-3, "f": 1.0}
    tokens = [tok for tok in re.split(r"[\s/,_;-]+", s) if tok]
    # Pass 1: Look for European RKM (`4u7`, `2n2`, `0u1`) or explicit capacitance unit (`10uF`, `100n`, `4.7pF`)
    for tok in tokens:
        m_eu = re.fullmatch(r"(\d+)([pnum])(\d+)f?", tok)
        if m_eu:
            num = float(f"{m_eu.group(1)}.{m_eu.group(3)}")
            return num * mult_map[m_eu.group(2)]
        m_std = re.fullmatch(r"(\d+(?:\.\d+)?)(pf|nf|uf|mf|p|n|u|m|f)", tok)
        if m_std:
            return float(m_std.group(1)) * mult_map[m_std.group(2)]
    # Pass 2: Handle space-separated unit like "10 uF" or "16V 10 uF"
    m_sp = re.search(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*(pf|nf|uf|mf|p|n|u|m|f)(?![a-z0-9])", s)
    if m_sp:
        return float(m_sp.group(1)) * mult_map[m_sp.group(2)]
    # Pass 3: 3-digit EIA capacitor code (e.g. "104" -> 10 * 10^4 pF = 100 nF)
    for tok in tokens:
        if re.fullmatch(r"[1-9]\d[0-6]", tok):
            sig = int(tok[:2])
            exp = int(tok[2])
            return sig * (10.0 ** exp) * 1e-12
    return None


def _compute_overlapping_plane_cap_f(
    geom: PCBGeometry,
    pwr_net: str,
    gnd_net: str,
) -> float:
    """Compute real interplane capacitance (F) via harmonic series dielectric stackup across overlapping filled zones."""
    layers = geom.stackup.layers
    pwr_indices = [
        i for i, ly in enumerate(layers)
        if ly.kind == "copper" and geom.filled_zones_for(ly.name, pwr_net)
    ]
    if not pwr_indices:
        return 0.0

    total_c_f = 0.0
    seen_pairs: set[Tuple[str, str]] = set()
    for idx_p in pwr_indices:
        ly_p = layers[idx_p].name
        for direction in (-1, 1):
            # Series capacitance per unit area: 1/C_A = sum(d_i / (EPS0 * er_i)) over core/prepreg dielectrics ONLY
            inv_c_per_m2 = 0.0
            j = idx_p + direction
            while 0 <= j < len(layers):
                ly = layers[j]
                if ly.kind in ("core", "prepreg"):
                    inv_c_per_m2 += (ly.thickness_mm * 1e-3) / (EPS0 * max(ly.er, 1.0))
                elif ly.kind == "copper":
                    if geom.filled_zones_for(ly.name, gnd_net) and inv_c_per_m2 > 0.0:
                        pair_key = (ly_p, ly.name)
                        if pair_key not in seen_pairs:
                            seen_pairs.add(pair_key)
                            z_p = geom.filled_zones_for(ly_p, pwr_net)
                            z_g = geom.filled_zones_for(ly.name, gnd_net)
                            pts_p = [pt for z in z_p for poly in z.filled_polygons.get(ly_p, []) for pt in poly]
                            pts_g = [pt for z in z_g for poly in z.filled_polygons.get(ly.name, []) for pt in poly]
                            if pts_p and pts_g:
                                ap = np.asarray(pts_p, dtype=float)
                                ag = np.asarray(pts_g, dtype=float)
                                x0 = max(float(np.min(ap[:, 0])), float(np.min(ag[:, 0])))
                                y0 = max(float(np.min(ap[:, 1])), float(np.min(ag[:, 1])))
                                x1 = min(float(np.max(ap[:, 0])), float(np.max(ag[:, 0])))
                                y1 = min(float(np.max(ap[:, 1])), float(np.max(ag[:, 1])))
                                if x1 > x0 + 1e-3 and y1 > y0 + 1e-3:
                                    nx = min(120, max(32, int(round((x1 - x0) / 0.5))))
                                    ny = min(120, max(32, int(round((y1 - y0) / 0.5))))
                                    gx, gy = np.meshgrid(np.linspace(x0, x1, nx), np.linspace(y0, y1, ny))
                                    grid_pts = np.column_stack([gx.ravel(), gy.ravel()])
                                    in_both = (
                                        geom.points_in_filled_zone(grid_pts, ly_p, pwr_net)
                                        & geom.points_in_filled_zone(grid_pts, ly.name, gnd_net)
                                    )
                                    area_mm2 = float(np.mean(in_both)) * (x1 - x0) * (y1 - y0)
                                    total_c_f += (area_mm2 * 1e-6) / inv_c_per_m2
                        break
                    # Stop if blocked by an intermediate filled plane (copper adds zero dielectric thickness!)
                    if getattr(ly, "role", "plane") != "signal" and geom.filled_zones_for(ly.name, None):
                        break
                j += direction
    return float(total_c_f)


def _pkg_esl_esr(fp_id: str, cap_f: float) -> Tuple[float, float]:
    fl = fp_id.lower()
    if "0201" in fl:
        esl = 0.30e-9
    elif "0402" in fl:
        esl = 0.42e-9
    elif "0603" in fl:
        esl = 0.58e-9
    elif "0805" in fl:
        esl = 0.78e-9
    elif "1206" in fl or "1210" in fl:
        esl = 1.05e-9
    else:
        esl = 3.8e-9  # radial / electrolytic bulk cap
    if cap_f >= 47e-6:
        esr = 0.035
    elif cap_f >= 1e-6:
        esr = 0.012
    else:
        esr = 0.035
    return esl, esr


def audit_pdn_impedance(
    geom: PCBGeometry,
    rails: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Extract real decoupling caps & via inductances from `.kicad_pcb` and run live ngspice PDN sweep."""
    has_spice = find_ngspice_dll() is not None
    out: List[Dict[str, Any]] = []

    for rcfg in rails:
        net = rcfg["net"]
        gnd = rcfg.get("gnd_net", "GND")
        v_nom = float(rcfg.get("v_nom_v", 3.3))
        ripple_pct = float(rcfg.get("ripple_pct", 5.0))
        i_trans_a = float(rcfg.get("i_transient_a", 2.0))
        f_max_hz = float(rcfg.get("f_max_hz", 500e6))
        z_target = (v_nom * (ripple_pct / 100.0)) / max(i_trans_a, 0.05)

        # Find all decoupling caps bridging `(net, gnd)` on `.kicad_pcb`
        caps: List[Dict[str, Any]] = []
        v_gnd = [v for v in geom.vias if v.net_name == gnd]
        v_pwr = [v for v in geom.vias if v.net_name == net]
        zone_layers_pwr = {
            fly for z in geom.zones
            if not z.is_keepout and z.net_name == net and z.filled_polygons
            for fly, polys in z.filled_polygons.items() if polys
        }
        zone_layers_gnd = {
            fly for z in geom.zones
            if not z.is_keepout and z.net_name == gnd and z.filled_polygons
            for fly, polys in z.filled_polygons.items() if polys
        }
        has_zone_pwr = bool(zone_layers_pwr)
        has_zone_gnd = bool(zone_layers_gnd)
        ic_pwr_pads = [
            p for fp in geom.footprints for p in fp.pads
            if p.net_name == net and not fp.ref.upper().startswith(("C", "H", "FID", "MH"))
        ]
        ic_gnd_pads = [
            p for fp in geom.footprints for p in fp.pads
            if p.net_name == gnd and not fp.ref.upper().startswith(("C", "H", "FID", "MH"))
        ]
        for fp in geom.footprints:
            if not (fp.ref.upper().startswith("C") and len(fp.pads) >= 2):
                continue
            p_nets = {p.net_name for p in fp.pads if p.net_name}
            if {net, gnd}.issubset(p_nets):
                cap_f = _parse_cap_farads(fp.value)
                if cap_f is None:
                    continue
                # Voltage-aware MLCC DC-bias derating (Class I C0G/NP0 and bulk >=47uF stay 1.0x)
                val_u = fp.value.upper()
                fp_l = fp.fp_id.lower()
                is_large_mlcc = ("1206" in fp_l) or ("1210" in fp_l) or ("1812" in fp_l)
                if "C0G" in val_u or "NP0" in val_u or cap_f >= 47e-6 or "cp_" in fp_l or "elec" in fp_l:
                    dc_derate = 1.0
                elif v_nom >= 20.0 and cap_f >= 100e-9:
                    dc_derate = 0.55 if is_large_mlcc else 0.40
                elif v_nom >= 10.0 and cap_f >= 1e-6:
                    dc_derate = 0.70 if is_large_mlcc else 0.55
                elif v_nom >= 3.0 and cap_f >= 1e-6:
                    dc_derate = 0.80 if is_large_mlcc else 0.70
                else:
                    dc_derate = 0.90 if ("0402" in fp_l or "0603" in fp_l) else 0.95
                cap_eff_f = cap_f * dc_derate

                esl_pkg, esr = _pkg_esl_esr(fp.fp_id, cap_eff_f)
                # Real via loop inductance for plane-fed rails vs nearest target IC/connector trace loop when un-planed
                p_p = next((p for p in fp.pads if p.net_name == net), fp.pads[0])
                p_g = next((p for p in fp.pads if p.net_name == gnd), fp.pads[1])
                other_zone_pwr = has_zone_pwr and bool(zone_layers_pwr - set(p_p.layers))
                other_zone_gnd = has_zone_gnd and bool(zone_layers_gnd - set(p_g.layers))
                if p_p.is_tht:
                    d_pwr = 0.3
                elif any(geom.points_in_filled_zone(np.array([[p_p.x, p_p.y]]), ly, net)[0] for ly in p_p.layers):
                    d_pwr = 0.3
                elif other_zone_pwr and v_pwr:
                    d_pwr = min(math.hypot(v.x - p_p.x, v.y - p_p.y) for v in v_pwr)
                elif ic_pwr_pads:
                    d_pwr = min(20.0, max(0.5, min(math.hypot(ip.x - p_p.x, ip.y - p_p.y) for ip in ic_pwr_pads)))
                else:
                    d_pwr = 2.0

                if p_g.is_tht:
                    d_gnd = 0.3
                elif any(geom.points_in_filled_zone(np.array([[p_g.x, p_g.y]]), ly, gnd)[0] for ly in p_g.layers):
                    d_gnd = 0.3
                elif other_zone_gnd and v_gnd:
                    d_gnd = min(math.hypot(v.x - p_g.x, v.y - p_g.y) for v in v_gnd)
                elif ic_gnd_pads:
                    d_gnd = min(20.0, max(0.5, min(math.hypot(ig.x - p_g.x, ig.y - p_g.y) for ig in ic_gnd_pads)))
                else:
                    d_gnd = 2.0

                d_loop = d_pwr + d_gnd
                l_mount = 0.25e-9 + 0.45e-9 * min(d_loop, 20.0)
                caps.append({
                    "ref": fp.ref,
                    "val": fp.value,
                    "c_f": cap_eff_f,
                    "esl_h": esl_pkg + l_mount,
                    "esr": esr,
                    "d_pwr_mm": round(d_pwr, 3),
                    "d_gnd_mm": round(d_gnd, 3),
                })

        # VRM output model + real overlapping power/ground plane capacitance
        r_vrm = float(rcfg.get("r_vrm_ohm", 0.008))
        l_vrm = float(rcfg.get("l_vrm_uh", 0.15)) * 1e-6
        if "c_plane_pf" in rcfg and rcfg["c_plane_pf"] is not None:
            c_plane = float(rcfg["c_plane_pf"]) * 1e-12
        else:
            c_plane = _compute_overlapping_plane_cap_f(geom, net, gnd)

        freqs = np.logspace(1.0, math.log10(f_max_hz), 180)
        z_mag = np.full_like(freqs, z_target * 2.0, dtype=float)
        pdn_sim_ok = False
        pdn_error: Optional[str] = None

        if has_spice and caps:
            try:
                ng = NgSpiceSession.get()
                cap_lines = [
                    f"L_vrm 0 n_vrm {l_vrm:.4g}",
                    f"R_vrm n_vrm pdn {r_vrm:.4g}",
                ]
                if c_plane > 1e-15:
                    cap_lines.insert(0, f"C_pl pdn 0 {c_plane:.4g}")
                for idx_c, c in enumerate(caps):
                    na = f"ca{idx_c}"
                    nb = f"cb{idx_c}"
                    cap_lines.append(f"L_c{idx_c} pdn {na} {c['esl_h']:.4g}")
                    cap_lines.append(f"R_c{idx_c} {na} {nb} {c['esr']:.4g}")
                    cap_lines.append(f"C_c{idx_c} {nb} 0 {c['c_f']:.4g}")
                net_pdn = "\n".join([
                    f"Live PDN {net}",
                    "I_inj 0 pdn AC 1",
                    *cap_lines,
                    f".ac dec 45 10 {f_max_hz:.4g}",
                    ".end",
                ])
                with ng.session():
                    ng.load_netlist(net_pdn)
                    ng.cmd("run")
                    freqs = np.real(ng.vec("frequency"))
                    z_mag = np.abs(ng.vec("pdn"))
                pdn_sim_ok = len(freqs) > 0 and bool(np.all(np.isfinite(z_mag)))
            except Exception as exc:
                pdn_sim_ok = False
                pdn_error = f"ngspice PDN sweep failed: {exc}"
        elif not has_spice:
            pdn_error = "ngspice unavailable"
        elif not caps:
            pdn_error = "0 decoupling capacitors found"

        band_eval = (freqs >= 1e3) & (freqs <= f_max_hz)
        z_peak = float(np.max(z_mag[band_eval])) if np.any(band_eval) else float(np.max(z_mag))
        f_peak = float(freqs[band_eval][int(np.argmax(z_mag[band_eval]))]) if np.any(band_eval) else 1e6
        # Evaluate PDN pass/fail (fail closed if ngspice unavailable, failed, or 0 caps)
        ok = pdn_sim_ok and (len(caps) > 0) and (z_peak <= z_target)

        out.append({
            "net": net,
            "v_nom_v": v_nom,
            "cap_count": len(caps),
            "caps": caps,
            "c_plane_pf": round(c_plane * 1e12, 2),
            "z_target_ohm": round(z_target, 4),
            "z_peak_ohm": round(z_peak, 4),
            "f_peak_mhz": round(f_peak * 1e-6, 2),
            "margin_ohm": round(z_target - z_peak, 4),
            "passed": ok,
            "simulated": pdn_sim_ok,
            "error": pdn_error,
            "freqs_hz": freqs,
            "z_mag_ohm": z_mag,
        })
    return out


# ==============================================================================
# 6. Dark-Orange Minimal Engineering 4-Panel EM/SI/Eye/PDN Dashboard
# ==============================================================================

def plot_pcb_em_si_dashboard(
    hs_results: Sequence[Dict[str, Any]],
    pdn_results: Sequence[Dict[str, Any]],
    out_png: Path | str,
    *,
    board_name: str = "High-Speed SI & PDN",
) -> Path:
    out_p = Path(out_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    fig, axs = plt.subplots(2, 2, figsize=(13.8, 9.2), dpi=140, facecolor="#141414")
    fig.suptitle(
        f"{board_name} — 2D Laplace FEM EM, Channel S21/TDR, PRBS-7 Eye & PDN Target Z",
        fontsize=12.5, fontweight="bold", color="#e6e6e6", y=0.975,
    )
    for ax in axs.flat:
        ax.set_facecolor("#1e1e1e")
        ax.tick_params(colors="#d4d4d4", labelsize=8.3)
        for sp in ax.spines.values():
            sp.set_color("#4b4b4b")
        ax.grid(True, which="both", color="#2d2d2d", alpha=0.75, lw=0.6)

    prim = hs_results[0] if hs_results else None

    # Panel 1: 2D Laplace FEM E-Field Potential
    ax = axs[0, 0]
    if prim is not None:
        em: CrossSectionEMResult = prim["em"]
        im = ax.pcolormesh(em.x_grid_mm, em.y_grid_mm, em.phi_field, shading="auto", cmap="inferno")
        cb = fig.colorbar(im, ax=ax, fraction=0.045, pad=0.03)
        cb.ax.tick_params(colors="#d4d4d4", labelsize=7.5)
        cb.set_label("Potential ϕ (V)", color="#cccccc", fontsize=8)
        ax.axhline(em.h1_mm, color="#666666", lw=0.9, ls="--")
        ax.set_xlim(-max(1.2, em.w_mm * 5.0), max(1.2, em.w_mm * 5.0))
        if "stripline" in em.topology:
            ax.set_ylim(0.0, float(em.y_grid_mm[-1]))
        else:
            ax.set_ylim(0.0, min(float(em.y_grid_mm[-1]), max(em.h1_mm * 4.5 + em.t_mm, em.h1_mm + em.h2_mm + em.t_mm * 2.0)))
        z_str = f"Zdiff={em.z_diff_ohm:.1f}Ω" if "diff" in em.topology else f"Z0={em.z0_ohm:.1f}Ω"
        ax.set_title(f"1. 2D Laplace FEM [{prim['name']}] {z_str} (ε_eff={em.eps_eff:.2f})", color="#e6e6e6", fontsize=9.8, fontweight="bold")
        ax.set_xlabel("Cross-Section X (mm)", color="#cccccc")
        ax.set_ylabel("Stackup Z (mm)", color="#cccccc")
    else:
        ax.text(0.5, 0.5, "No High-Speed Links Configured", ha="center", va="center", color="#888888", transform=ax.transAxes)
        ax.set_title("1. 2D Laplace FEM Field", color="#e6e6e6", fontsize=9.8, fontweight="bold")

    # Panel 2: Channel S21 Insertion Loss + Return Loss
    ax = axs[0, 1]
    f_plot_max_ghz = 25.0
    plotted_sparam = False
    if hs_results:
        pal = ["#38b6ff", "#5fb38a", "#e5b53a", "#e08d8d"]
        for i, res in enumerate(hs_results[:4]):
            sim = res["sim"]
            freqs = np.asarray(sim.get("freqs_hz", []))
            if len(freqs) == 0:
                continue
            plotted_sparam = True
            c = pal[i % len(pal)]
            f_plot_max_ghz = max(f_plot_max_ghz, float(freqs[-1] * 1e-9))
            ax.semilogx(freqs * 1e-9, sim["s21_db"], color=c, lw=2.0, label=f"{res['name']} S21 (Nyq -{res['il_nyquist_db']:.1f}dB)")
            if i == 0:
                ax.semilogx(freqs * 1e-9, sim["s11_db"], color="#888888", lw=1.2, ls="--", label=f"{res['name']} S11 (Nyq -{res['rl_nyquist_db']:.1f}dB)")
        if plotted_sparam:
            ax.set_xlim(1e-2, f_plot_max_ghz)
            ax.set_ylim(-35, 3)
            ax.legend(facecolor="#1e1e1e", edgecolor="#4b4b4b", labelcolor="#d4d4d4", fontsize=7.5, loc="lower left")
    if not plotted_sparam:
        ax.text(0.5, 0.5, "Crosstalk-Only Low-Speed Mode\n(Broadband S21/S11 N/A)", ha="center", va="center", color="#9a9a9a", transform=ax.transAxes)
    ax.set_title(f"2. Broadband Channel S21 / S11 (10 MHz – {f_plot_max_ghz:.0f} GHz)", color="#e6e6e6", fontsize=9.8, fontweight="bold")
    ax.set_xlabel("Frequency (GHz)", color="#cccccc")
    ax.set_ylabel("Magnitude (dB)", color="#cccccc")

    # Panel 3: PRBS-7 Eye Diagram (or Coplanar/Broadside Crosstalk Summary for crosstalk_only)
    ax = axs[1, 0]
    if prim is not None and prim["sim"].get("eye_traces"):
        sim = prim["sim"]
        t_ui = sim["eye_t_ui"]
        for tr in sim["eye_traces"][:80]:
            ax.plot(t_ui, tr, color="#38b6ff", alpha=0.22, lw=1.0)
        ax.axhline(0.0, color="#555555", lw=0.8, ls=":")
        ax.set_xlim(0.0, 2.0)
        ax.set_title(
            f"3. Causal ABCD/IFFT PRBS-7 Eye [{prim['name']}]: {sim['eye_height_mv']:.0f} mV × {sim['eye_width_ui']:.2f} UI",
            color="#e6e6e6", fontsize=9.8, fontweight="bold",
        )
        ax.set_xlabel("Normalized Time (UI)", color="#cccccc")
        ax.set_ylabel("Eye Voltage (mV)", color="#cccccc")
    elif prim is not None and len(prim["sim"].get("t_tdr_ns", [])) > 0:
        sim = prim["sim"]
        ax.plot(sim["t_tdr_ns"], sim["z_tdr_ohm"], color="#38b6ff", lw=2.0)
        ax.set_title("3. Live TDR Impedance Profile (Ω)", color="#e6e6e6", fontsize=9.8, fontweight="bold")
    elif prim is not None and prim.get("mode") == "crosstalk_only":
        xts = prim.get("crosstalk", [])[:6]
        if xts:
            labels = [x["aggressor_net"] for x in xts]
            vals = [x["victim_swing_pct"] for x in xts]
            ax.barh(labels[::-1], vals[::-1], color="#38b6ff", alpha=0.85)
            ax.set_xlabel("Victim Swing Coupling (%)", color="#cccccc")
        else:
            ax.text(0.5, 0.5, "Zero Significant Aggressors (<0.01%)", ha="center", va="center", color="#5fb38a", transform=ax.transAxes)
        ax.set_title(f"3. Coplanar/Broadside Crosstalk [{prim['name']}]", color="#e6e6e6", fontsize=9.8, fontweight="bold")
    else:
        ax.text(0.5, 0.5, "No Eye Data", ha="center", va="center", color="#888888", transform=ax.transAxes)
        ax.set_title("3. PRBS-7 Eye Diagram", color="#e6e6e6", fontsize=9.8, fontweight="bold")

    # Panel 4: Multi-Rail PDN |Z_PDN(f)| vs Z_target
    ax = axs[1, 1]
    if pdn_results:
        pal = ["#5fb38a", "#38b6ff", "#e5b53a", "#e08d8d"]
        f_hi = 5e8
        for i, pd in enumerate(pdn_results[:4]):
            c = pal[i % len(pal)]
            f_arr = np.asarray(pd["freqs_hz"], dtype=float)
            if len(f_arr):
                f_hi = max(f_hi, float(np.max(f_arr)))
            unsim_tag = "" if pd.get("simulated", True) else f" [UNSIMULATED: {pd.get('error') or 'no SPICE/caps'}]"
            ls_curve = "-" if pd.get("simulated", True) else ":"
            ax.loglog(
                f_arr, np.asarray(pd["z_mag_ohm"], dtype=float) * 1e3, color=c, lw=2.0, ls=ls_curve,
                label=f"{pd['net']} ({pd['cap_count']} caps, peak={pd['z_peak_ohm']*1e3:.1f}mΩ@{pd['f_peak_mhz']}M){unsim_tag}",
            )
            ax.axhline(pd["z_target_ohm"] * 1e3, color=c, lw=1.2, ls="--", alpha=0.8)
        ax.set_xlim(1e2, f_hi)
        ax.legend(facecolor="#1e1e1e", edgecolor="#4b4b4b", labelcolor="#d4d4d4", fontsize=7.2, loc="upper left")
    else:
        ax.text(0.5, 0.5, "No PDN Rails Configured", ha="center", va="center", color="#888888", transform=ax.transAxes)
    ax.set_title("4. PDN Target Impedance |Z_PDN(f)| vs Target (mΩ)", color="#e6e6e6", fontsize=9.8, fontweight="bold")
    ax.set_xlabel("Frequency (Hz)", color="#cccccc")
    ax.set_ylabel("|Z_PDN| (mΩ)", color="#cccccc")

    fig.tight_layout(rect=[0, 0, 1, 0.945])
    fig.savefig(out_p, dpi=140, facecolor="#141414")
    plt.close(fig)
    return out_p


# ==============================================================================
# 7. Veriment Registry Solver (`elec.pcb_3d_em_si`)
# ==============================================================================

@REGISTRY.register(
    solver_id="pcb_2d_em_si",
    check_ids=["elec.pcb_3d_em_si"],
    tier=Tier.T1_LIVE_GEOM,
    description="Geometry-extracted 2D Laplace FEM cross-section EM, S21/TDR, PRBS-7 Eye, RPD, Via Stub, Crosstalk & PDN audit.",
)
def run_pcb_em_si(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    elec = design.electronics or {}
    raw_boards = elec.get("boards")
    boards = [b for b in raw_boards if isinstance(b, dict)] if isinstance(raw_boards, list) and raw_boards else [elec]

    entries: List[Tuple[str, Path, Dict[str, Any]]] = []
    omitted_boards: List[Tuple[str, str]] = []
    for idx, b in enumerate(boards):
        cfg = b.get("em_si") or b.get("pcb_em_si")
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
                    f"{b_lbl}:EM_SI_Omitted",
                    f"{b_lbl} defines `{pcb_rel}` but omitted `em_si` config — high-speed/crosstalk audit skipped.",
                    Status.WARN,
                )
            )
    arts: List[ArtifactRef] = []

    worst_z_err_pct = 0.0
    total_rpd = 0
    min_eye_mv = 9999.0
    min_eye_ui = 1.0
    any_eye_sim = False
    worst_xt_pct = 0.0
    pdn_fails = 0
    board_summaries: List[str] = []
    raw_boards_out: Dict[str, Any] = {}

    for bname, pcb_path, cfg in entries:
        geom = extract_pcb_geometry(pcb_path)
        hs_list = audit_pcb_high_speed(geom, cfg.get("channels", []))
        pdn_list = audit_pdn_impedance(geom, cfg.get("pdn_rails", []))

        for hr in hs_list:
            worst_z_err_pct = max(worst_z_err_pct, hr["z_err_pct"])
            total_rpd += hr["rpd_count"]
            if hr.get("mode") != "crosstalk_only":
                any_eye_sim = True
                min_eye_mv = min(min_eye_mv, hr["eye_height_mv"])
                min_eye_ui = min(min_eye_ui, hr["eye_width_ui"])
            for x in hr["crosstalk"]:
                worst_xt_pct = max(worst_xt_pct, x["victim_swing_pct"])
            for msg in hr["failures"]:
                culprits.append(Culprit(f"{bname}:{hr['name']}", msg, Status.FAIL))

        for pr in pdn_list:
            if not pr["passed"]:
                pdn_fails += 1
                culprits.append(
                    Culprit(
                        f"{bname}:PDN_{pr['net']}",
                        f"PDN |Z|={pr['z_peak_ohm']*1e3:.1f} mΩ @ {pr['f_peak_mhz']} MHz exceeds target {pr['z_target_ohm']*1e3:.1f} mΩ ({pr['cap_count']} caps)!",
                        Status.FAIL,
                    )
                )

        if hs_list or pdn_list:
            slug = bname.lower().replace(" ", "_")
            dash = plot_pcb_em_si_dashboard(
                hs_list, pdn_list, out_dir / f"pcb_em_si_{slug}.png", board_name=bname,
            )
            arts.append(ArtifactRef(f"{bname} EM/SI/Eye/PDN Report", str(dash), "image"))

        raw_boards_out[bname] = {
            "channels": [{k: v for k, v in hr.items() if k not in ("em", "sim")} for hr in hs_list],
            "pdn": [{k: v for k, v in pr.items() if k not in ("freqs_hz", "z_mag_ohm")} for pr in pdn_list],
        }
        ch_ok = sum(1 for hr in hs_list if hr["passed"])
        pdn_ok = sum(1 for pr in pdn_list if pr["passed"])
        board_summaries.append(f"{bname}: links {ch_ok}/{len(hs_list)} PASS, PDN {pdn_ok}/{len(pdn_list)} PASS")

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity in (Status.WARN, Status.MARGINAL) for c in culprits)
    st = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)
    return [
        GradeCard(
            check_id="elec.pcb_3d_em_si",
            title=f"PCB 2D FEM EM, SI/Eye/TDR & PDN Audit ({len(entries)} board{'s' if len(entries)>1 else ''})",
            discipline="emi",
            tier=Tier.T1_LIVE_GEOM,
            status=st,
            summary=" | ".join(board_summaries),
            solver="veriment.pcb_em_si_fem",
            margin=-float(len(culprits)) if has_fail else (0.1 if has_warn else 1.0),
            confidence_note="2D Laplace FEM field solve + real filled-polygon RPD + via-stub resonance + FEM crosstalk + Causal ABCD/IFFT PRBS-7 Eye/TDR (ngspice O/T sanity) + live ngspice.dll PDN sweep.",
            metrics=[
                Metric("Worst Impedance Deviation", round(worst_z_err_pct, 2), "%"),
                Metric("Return-Path Discontinuities", total_rpd, "", "0", status=Status.PASS if total_rpd == 0 else Status.FAIL),
                Metric("Min PRBS-7 Eye Height", round(min_eye_mv, 1) if any_eye_sim and min_eye_mv < 9000 else 0.0, "mV"),
                Metric("Min PRBS-7 Eye Width", round(min_eye_ui, 3) if any_eye_sim else 0.0, "UI"),
                Metric("Peak Adjacent Crosstalk", round(worst_xt_pct, 2), "%"),
                Metric("PDN Target Violations", pdn_fails, "", "0", status=Status.PASS if pdn_fails == 0 else Status.FAIL),
            ],
            culprits=culprits[:15],
            artifacts=arts,
            raw={"boards": raw_boards_out},
        )
    ]
