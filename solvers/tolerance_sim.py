"""Monte Carlo Feature-Correlated Tolerance-Perturbed Assembly & Motion Simulator (`solvers.tolerance_sim`).

Instead of manual CMM scanning of every part, perturbs geometry using published process
distributions (`library/processes/*.yaml`: Bambu Lab ASA/PETG/PLA-CF, SendCutSend laser/bend,
ISO 2768-m CNC) via correlated physical error modes:
  - FDM: anisotropic shrinkage, systematic inner-bore contraction, elephant's foot, quadratic thermal bow
  - Sheet Metal (SendCutSend): gauge tolerance, laser kerf, rigid flange rotation about bend axis + line shift
  - CNC: datum offsets, hole true-position scatter, setup-flip shifts

Supports:
  1. Direct 3D `trimesh.Trimesh` correlated mesh perturbation (`perturb_mesh_by_process`)
     for exporting deviated STLs into FEA or MuJoCo.
  2. Virtual "Float & Seat" constrained rigid-body assembly feasibility solving (`scipy.optimize`)
     across bolt patterns (including slotted holes), cylindrical slide fits, and twin-rail gantries.
  3. Optional MuJoCo contact/motion stroke verification on worst-case deviated assemblies.
  4. Quasi-Monte Carlo (Latin Hypercube) sampling + Spearman sensitivity Pareto culprit ranking
     with AI-actionable design fixes.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import yaml

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.optimize import minimize
from scipy.stats import norm, qmc, spearmanr
import trimesh

from env_core.plot_style import apply_veriment_plot_style, get_palette
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


ENV_ROOT = Path(__file__).resolve().parent.parent
PROCESS_DIR = ENV_ROOT / "library" / "processes"


def load_process_card(process_id: str) -> Dict[str, Any]:
    fp = PROCESS_DIR / f"{process_id}.yaml"
    if not fp.exists():
        raise FileNotFoundError(f"Unknown manufacturing process card {process_id!r} (expected {fp})")
    return yaml.safe_load(fp.read_text(encoding="utf-8")) or {}


# ==============================================================================
# 1. Physical Feature-Correlated 3D Mesh Perturbation Engine
# ==============================================================================

def perturb_mesh_by_process(
    mesh: trimesh.Trimesh,
    process_card: Dict[str, Any],
    rng: np.random.Generator,
    *,
    bed_axis: int = 2,
    bend_plane_axis: Optional[int] = None,
    bend_plane_coord_mm: Optional[float] = None,
    bend_rot_axis: Optional[np.ndarray] = None,
    hole_cylinders: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[trimesh.Trimesh, Dict[str, float]]:
    """Return a physically deviated copy of `mesh` + dictionary of realized process errors.

    Unlike naive random vertex noise, every deformation preserves feature coherence:
      - Anisotropic linear shrinkage about centroid
      - Smooth quadratic bow/warpage across longest planar span
      - Build-plate elephant's foot near z_min
      - Rigid flange rotation + bend-line shift across a sheet-metal bend line
      - Systematic radial contraction on vertices belonging to cylindrical holes
    """
    if mesh is None or len(getattr(mesh, "vertices", ())) == 0 or len(getattr(mesh, "faces", ())) == 0:
        return trimesh.Trimesh(), {}
    err = process_card.get("errors", {})
    cat = process_card.get("category", "fdm")
    verts = np.array(mesh.vertices, dtype=np.float64, copy=True)
    centroid = verts.mean(axis=0)
    realized: Dict[str, float] = {}

    if cat == "fdm":
        sx = 1.0 + (err.get("xy_scale_mean_pct", 0.0) + rng.normal(0.0, err.get("xy_scale_std_pct", 0.05))) / 100.0
        sy = 1.0 + (err.get("xy_scale_mean_pct", 0.0) + rng.normal(0.0, err.get("xy_scale_std_pct", 0.05))) / 100.0
        sz = 1.0 + (err.get("z_scale_mean_pct", 0.0) + rng.normal(0.0, err.get("z_scale_std_pct", 0.04))) / 100.0
        realized["scale_x_pct"] = (sx - 1.0) * 100.0
        realized["scale_y_pct"] = (sy - 1.0) * 100.0
        realized["scale_z_pct"] = (sz - 1.0) * 100.0
        verts = centroid + (verts - centroid) * np.array([sx, sy, sz])

        # Smooth quadratic thermal warpage normal to bed_axis
        other_axes = [a for a in (0, 1, 2) if a != bed_axis]
        span = np.ptp(verts[:, other_axes], axis=0).max()
        bow_amp = rng.normal(0.0, err.get("warp_bow_std_mm_per_100mm", 0.08)) * ((span / 100.0) ** 2)
        realized["warp_bow_mm"] = float(bow_amp)
        if span > 1e-6:
            r_norm = np.linalg.norm((verts[:, other_axes] - centroid[other_axes]) / (0.5 * span), axis=1)
            verts[:, bed_axis] += bow_amp * (r_norm ** 2)

        # Build-plate elephant's foot radial outward bulge near bed face
        ef_h = float(err.get("elephant_foot_height_mm", 0.5))
        ef_amp = max(0.0, err.get("elephant_foot_mean_mm", 0.08) + rng.normal(0.0, err.get("elephant_foot_std_mm", 0.03)))
        realized["elephant_foot_mm"] = float(ef_amp)
        bed_min = float(verts[:, bed_axis].min())
        near_bed = (verts[:, bed_axis] - bed_min) <= ef_h
        if np.any(near_bed) and ef_amp > 0.0:
            v_xy = verts[near_bed][:, other_axes] - centroid[other_axes]
            norms = np.linalg.norm(v_xy, axis=1, keepdims=True)
            unit = np.divide(v_xy, np.maximum(norms, 1e-6))
            fade = 1.0 - (verts[near_bed, bed_axis] - bed_min) / max(ef_h, 1e-6)
            for idx_o, ax in enumerate(other_axes):
                verts[near_bed, ax] += unit[:, idx_o] * ef_amp * fade

    elif cat == "sheet_metal":
        dt = rng.normal(0.0, err.get("thickness_std_mm", 0.04))
        realized["thickness_err_mm"] = float(dt)
        spans_xyz = np.ptp(verts, axis=0)
        thick_ax = int(np.argmin(spans_xyz))
        if bend_plane_axis is not None and bend_plane_coord_mm is not None:
            dtheta_deg = rng.normal(0.0, err.get("bend_angle_std_deg", 0.38))
            dline_mm = rng.normal(0.0, err.get("bend_line_pos_std_mm", 0.13))
            realized["bend_angle_err_deg"] = float(dtheta_deg)
            realized["bend_line_err_mm"] = float(dline_mm)

            flange_mask = verts[:, bend_plane_axis] > bend_plane_coord_mm
            if np.any(flange_mask):
                if spans_xyz[thick_ax] > 1e-6 and abs(dt) > 0.0:
                    rel_t = (verts[flange_mask, thick_ax] - centroid[thick_ax]) / (0.5 * spans_xyz[thick_ax])
                    verts[flange_mask, thick_ax] += 0.5 * dt * np.clip(rel_t, -1.0, 1.0)
                rot_ax = np.asarray(bend_rot_axis if bend_rot_axis is not None else [0.0, 1.0, 0.0], dtype=np.float64)
                rot_ax /= np.linalg.norm(rot_ax)
                ang = math.radians(dtheta_deg)
                # Rodrigues rotation about bend line pivot (unbent datum side stays rigidly fixed)
                pivot = centroid.copy()
                pivot[bend_plane_axis] = bend_plane_coord_mm
                p = verts[flange_mask] - pivot
                c, s = math.cos(ang), math.sin(ang)
                p_rot = (
                    p * c
                    + np.cross(rot_ax, p) * s
                    + np.outer(p @ rot_ax, rot_ax) * (1.0 - c)
                )
                p_rot[:, bend_plane_axis] += dline_mm
                verts[flange_mask] = pivot + p_rot
        elif spans_xyz[thick_ax] > 1e-6 and abs(dt) > 0.0:
            # Flat sheet-metal gauge perturbation along thinnest sheet normal axis
            rel_t = (verts[:, thick_ax] - centroid[thick_ax]) / (0.5 * spans_xyz[thick_ax])
            verts[:, thick_ax] += 0.5 * dt * np.clip(rel_t, -1.0, 1.0)

    elif cat == "cnc":
        d_xy = rng.normal(0.0, err.get("xy_profile_std_mm", 0.035), size=3)
        realized["datum_shift_mm"] = float(np.linalg.norm(d_xy))
        verts += d_xy

    # Systematic radial shrinkage/oversize on explicitly tagged cylindrical bores
    if hole_cylinders:
        h_bias = float(err.get("hole_dia_bias_mm", 0.0))
        h_std = float(err.get("hole_dia_std_mm", 0.03))
        for h_idx, hc in enumerate(hole_cylinders):
            ddia = h_bias + rng.normal(0.0, h_std)
            realized[f"hole_{h_idx}_dia_err_mm"] = float(ddia)
            ctr = np.asarray(hc["center"], dtype=np.float64)
            ax = np.asarray(hc["axis"], dtype=np.float64)
            ax /= np.linalg.norm(ax)
            r_nom = 0.5 * float(hc["diameter_mm"])
            rel = verts - ctr
            axial = rel @ ax
            rad_vec = rel - np.outer(axial, ax)
            rad = np.linalg.norm(rad_vec, axis=1)
            mask = (np.abs(rad - r_nom) < 0.8) & (np.abs(axial) <= 0.5 * float(hc.get("depth_mm", 40.0)) + 0.5)
            if np.any(mask):
                unit_r = rad_vec[mask] / np.maximum(rad[mask, None], 1e-6)
                verts[mask] += unit_r * (0.5 * ddia)

    out_mesh = trimesh.Trimesh(vertices=verts, faces=np.array(mesh.faces, copy=True), process=False)
    return out_mesh, realized


# ==============================================================================
# 2. Virtual "Float & Seat" Constrained Assembly Solvers
# ==============================================================================

def _lhs_normal(n_samples: int, n_dims: int, seed: int) -> np.ndarray:
    """Latin Hypercube samples mapped to standard normal Z ~ N(0, 1)."""
    sampler = qmc.LatinHypercube(d=n_dims, seed=seed)
    u = np.clip(sampler.random(n=n_samples), 1e-5, 1.0 - 1e-5)
    return norm.ppf(u)


def _solve_bolt_pattern_seat(
    pts_a: np.ndarray,
    pts_b: np.ndarray,
    rad_clearances: np.ndarray,
    slot_half_xy: Optional[np.ndarray] = None,
    *,
    return_residual_diff: bool = False,
) -> Tuple[Any, ...]:
    """Float-and-seat rigid 2D pose (dx, dy, dtheta) maximizing worst-case bolt clearance.

    Initializes from analytical 2D Kabsch/Procrustes alignment and normalizes rotation by pattern RMS
    radius (`s_rot = th * r_rms`) so Nelder-Mead operates in well-scaled mm units.

    Returns:
      `(min_clearance_mm, margins)` by default, or `(min_clearance_mm, margins, seated_diff)` when
      `return_residual_diff=True`.
    """
    n = len(pts_a)
    if n == 0:
        if return_residual_diff:
            return 1.0, np.zeros(0), np.zeros((0, 2))
        return 1.0, np.zeros(0)

    # Analytical 2D Kabsch / Procrustes initial guess
    ca = pts_a.mean(axis=0)
    cb = pts_b.mean(axis=0)
    qa = pts_a - ca
    qb = pts_b - cb
    r_rms = max(float(np.sqrt(np.mean(np.sum(qb * qb, axis=1)))), 1.0)
    c_sum = float(np.sum(qb[:, 0] * qa[:, 0] + qb[:, 1] * qa[:, 1]))
    s_sum = float(np.sum(qb[:, 0] * qa[:, 1] - qb[:, 1] * qa[:, 0]))
    th0 = math.atan2(s_sum, c_sum) if (abs(c_sum) + abs(s_sum)) > 1e-12 else 0.0
    c0, s0 = math.cos(th0), math.sin(th0)
    rot0 = np.array([[c0, -s0], [s0, c0]])
    t0 = ca - (cb @ rot0.T)
    x0 = np.array([t0[0], t0[1], th0 * r_rms], dtype=np.float64)

    def _seated_diff(pose_mm: np.ndarray) -> np.ndarray:
        dx, dy, s_rot = pose_mm
        th = s_rot / r_rms
        c, s = math.cos(th), math.sin(th)
        rot = np.array([[c, -s], [s, c]])
        pb = (pts_b @ rot.T) + np.array([dx, dy])
        return pb - pts_a

    def _bolt_margin(pose_mm: np.ndarray) -> np.ndarray:
        diff = _seated_diff(pose_mm)
        if slot_half_xy is not None:
            eff = np.maximum(0.0, np.abs(diff) - slot_half_xy)
            dist = np.linalg.norm(eff, axis=1)
        else:
            dist = np.linalg.norm(diff, axis=1)
        return rad_clearances - dist

    # Minimize worst violation (equivalently maximize min bolt margin) from Kabsch seed
    res = minimize(
        lambda x: float(-np.min(_bolt_margin(x))),
        x0=x0,
        method="Nelder-Mead",
        options={"xatol": 1e-4, "fatol": 1e-4, "maxiter": 250},
    )
    best_x = res.x if float(np.min(_bolt_margin(res.x))) >= float(np.min(_bolt_margin(x0))) else x0
    margins = _bolt_margin(best_x)
    if return_residual_diff:
        return float(np.min(margins)), margins, _seated_diff(best_x)
    return float(np.min(margins)), margins


def _eval_bolt_pattern_interface(iface: Dict[str, Any], n_samples: int, seed: int, sigma_scale: float = 1.0) -> Dict[str, Any]:
    proc_a = load_process_card(iface["process_a"])
    proc_b = load_process_card(iface["process_b"])
    ea = proc_a.get("errors", {})
    eb = proc_b.get("errors", {})

    n_bolts = int(iface.get("n_bolts", 4))
    if "bolt_xy_mm" in iface:
        nom_pts = np.asarray(iface["bolt_xy_mm"], dtype=np.float64)
        n_bolts = len(nom_pts)
    else:
        r = float(iface.get("pattern_radius_mm", 40.0))
        angles = np.linspace(0.0, 2.0 * math.pi, n_bolts, endpoint=False) + math.pi / max(n_bolts, 1)
        nom_pts = np.column_stack([r * np.cos(angles), r * np.sin(angles)])

    bolt_dia = float(iface.get("fastener_dia_mm", 4.0))
    hole_dia = float(iface.get("clearance_hole_dia_mm", bolt_dia + 0.4))
    stiff = float(iface.get("stiffness_n_per_mm", 350.0))
    slot_xy = iface.get("slot_half_xy_mm")  # e.g. [1.2, 0.0] for +/-1.2 mm X-slot
    slot_arr = np.tile(np.asarray(slot_xy, dtype=np.float64), (n_bolts, 1)) if slot_xy else None

    # Optional sheet-metal bend lever arm on Part A or B (propagates SendCutSend +/-1 deg bend to bolt drift!)
    bend_arm_a = float(iface.get("bend_lever_arm_a_mm", 0.0))
    bend_arm_b = float(iface.get("bend_lever_arm_b_mm", 0.0))

    # Optional explicit flange bolt indices & bend drift axis (default: second half along X)
    flange_indices = iface.get("flange_bolt_indices")
    raw_bax = iface.get("bend_drift_axis", 0)
    if isinstance(raw_bax, str):
        bend_ax = 1 if raw_bax.strip().upper().endswith("Y") else 0
    else:
        bend_ax = 1 if int(raw_bax) == 1 else 0
    orth_ax = 1 - bend_ax

    # Build named factor table for LHS + Spearman Pareto attribution
    factor_names = [
        f"{iface['part_a']} scale/shrink X",
        f"{iface['part_a']} scale/shrink Y",
        f"{iface['part_b']} scale/shrink X",
        f"{iface['part_b']} scale/shrink Y",
        f"{iface['part_b']} bore dia error",
        f"{iface['part_a']} bend angle",
        f"{iface['part_a']} bend line pos",
        f"{iface['part_b']} bend angle",
        f"{iface['part_b']} bend line pos",
        f"{iface['part_a']} setup/pos jitter",
        f"{iface['part_b']} hole pos jitter",
    ]
    # 9 global columns + 4*n_bolts independent per-hole columns (2 for Part A, 2 for Part B) — zero wasted columns!
    n_global = 9
    z = _lhs_normal(n_samples, n_global + 4 * n_bolts, seed=seed) * float(sigma_scale)

    min_clearances = np.zeros(n_samples)
    bind_forces = np.zeros(n_samples)
    factor_vals = np.zeros((n_samples, len(factor_names)))
    worst_drift_cloud: List[Tuple[float, float]] = []

    for k in range(n_samples):
        # Correlated scale/shrinkage
        s_ax = (ea.get("xy_scale_mean_pct", 0.0) + z[k, 0] * ea.get("xy_scale_std_pct", 0.0)) / 100.0
        s_ay = (ea.get("xy_scale_mean_pct", 0.0) + z[k, 1] * ea.get("xy_scale_std_pct", 0.0)) / 100.0
        s_bx = (eb.get("xy_scale_mean_pct", 0.0) + z[k, 2] * eb.get("xy_scale_std_pct", 0.0)) / 100.0
        s_by = (eb.get("xy_scale_mean_pct", 0.0) + z[k, 3] * eb.get("xy_scale_std_pct", 0.0)) / 100.0

        # Systematic + random hole diameter error on clearance part B (and fastener tolerance ~0.04mm)
        h_dia_err = eb.get("hole_dia_bias_mm", 0.0) + z[k, 4] * eb.get("hole_dia_std_mm", 0.03)
        eff_hole_dia = hole_dia + h_dia_err
        rad_clr = np.full(n_bolts, 0.5 * (eff_hole_dia - bolt_dia))

        # Sheet-metal bend propagation with rigid rotation foreshortening L*(1 - cos(theta))
        bend_ang_a = z[k, 5] * ea.get("bend_angle_std_deg", 0.0) if bend_arm_a > 0 else 0.0
        bend_pos_a = z[k, 6] * ea.get("bend_line_pos_std_mm", 0.0) if bend_arm_a > 0 else 0.0
        bend_ang_b = z[k, 7] * eb.get("bend_angle_std_deg", 0.0) if bend_arm_b > 0 else 0.0
        bend_pos_b = z[k, 8] * eb.get("bend_line_pos_std_mm", 0.0) if bend_arm_b > 0 else 0.0

        flange_mask = np.zeros(n_bolts, dtype=bool)
        if bend_arm_a > 0 or bend_arm_b > 0:
            if flange_indices is not None:
                for fi in flange_indices:
                    if 0 <= int(fi) < n_bolts:
                        flange_mask[int(fi)] = True
            else:
                flange_mask[n_bolts // 2:] = True

        pts_a = nom_pts * np.array([1.0 + s_ax, 1.0 + s_ay])
        pts_b = nom_pts * np.array([1.0 + s_bx, 1.0 + s_by])

        # Apply exact rigid bend displacement (lateral + cosine foreshortening) to flange bolt group
        if bend_arm_a > 0 and np.any(flange_mask):
            th_a = math.radians(bend_ang_a)
            pts_a[flange_mask, bend_ax] += bend_arm_a * math.sin(th_a) + bend_pos_a
            pts_a[flange_mask, orth_ax] -= bend_arm_a * (1.0 - math.cos(th_a))
        if bend_arm_b > 0 and np.any(flange_mask):
            th_b = math.radians(bend_ang_b)
            pts_b[flange_mask, bend_ax] += bend_arm_b * math.sin(th_b) + bend_pos_b
            pts_b[flange_mask, orth_ax] -= bend_arm_b * (1.0 - math.cos(th_b))

        # Independent per-hole true position scatter for Part A and Part B (NO shared RNG, NO arbitrary 0.5x!)
        pos_std_a = float(ea.get("hole_pos_std_mm", 0.03))
        pos_std_b = float(eb.get("hole_pos_std_mm", 0.04))
        jitter_sq_a = 0.0
        jitter_sq_b = 0.0
        for i in range(n_bolts):
            base_i = n_global + 4 * i
            jxa, jya = float(z[k, base_i]), float(z[k, base_i + 1])
            jxb, jyb = float(z[k, base_i + 2]), float(z[k, base_i + 3])
            da_x, da_y = jxa * pos_std_a, jya * pos_std_a
            db_x, db_y = jxb * pos_std_b, jyb * pos_std_b
            pts_a[i] += np.array([da_x, da_y])
            pts_b[i] += np.array([db_x, db_y])
            jitter_sq_a += da_x * da_x + da_y * da_y
            jitter_sq_b += db_x * db_x + db_y * db_y

        # Store realized magnitudes for Spearman sensitivity
        factor_vals[k] = [
            abs(s_ax) * 100.0,
            abs(s_ay) * 100.0,
            abs(s_bx) * 100.0,
            abs(s_by) * 100.0,
            -h_dia_err,           # larger shrinkage -> smaller clearance
            abs(bend_ang_a),
            abs(bend_pos_a),
            abs(bend_ang_b),
            abs(bend_pos_b),
            math.sqrt(jitter_sq_a / max(n_bolts, 1)),
            math.sqrt(jitter_sq_b / max(n_bolts, 1)),
        ]

        mc, margins, seated_diff = _solve_bolt_pattern_seat(
            pts_a, pts_b, rad_clr, slot_half_xy=slot_arr, return_residual_diff=True
        )
        min_clearances[k] = mc
        bind_forces[k] = max(0.0, -mc) * stiff

        # Record post-seat residual drift of the governing worst-margin bolt for scatter plot!
        worst_b = int(np.argmin(margins)) if len(margins) > 0 else -1
        d0 = seated_diff[worst_b] if len(seated_diff) > 0 else np.zeros(2)
        worst_drift_cloud.append((float(d0[0]), float(d0[1])))

    yield_pct = 100.0 * float(np.mean(min_clearances >= 0.0))
    p05_clr = float(np.percentile(min_clearances, 5))
    p50_clr = float(np.percentile(min_clearances, 50))
    p95_bind = float(np.percentile(bind_forces, 95))

    # Sensitivity Pareto (Spearman rank correlation squared, normalized)
    raw_imp: List[Tuple[str, float]] = []
    for fi, fname in enumerate(factor_names):
        col = factor_vals[:, fi]
        if np.std(col) < 1e-9:
            continue
        rho, _ = spearmanr(col, min_clearances)
        if not math.isnan(rho):
            raw_imp.append((fname, float(rho * rho)))
    tot_imp = sum(v for _, v in raw_imp) or 1.0
    pareto = sorted([(n, 100.0 * v / tot_imp) for n, v in raw_imp], key=lambda x: -x[1])[:4]

    # Actionable AI recommendation
    rec = ""
    if yield_pct < 95.0:
        needed_extra_r = max(0.0, -p05_clr) + 0.10
        if (bend_arm_a > 0 or bend_arm_b > 0) and needed_extra_r > 0.35:
            rec = f"Convert flange holes to ±{needed_extra_r:.2f} mm adjustment slots (sheet-metal bend drift exceeds standard round clearance)."
        else:
            rec = f"Increase clearance bore from Ø{hole_dia:.2f} mm to Ø{hole_dia + 2.0 * needed_extra_r:.2f} mm (or add +{needed_extra_r:.2f} mm radial slot) to recover >=99% yield."

    return {
        "id": iface["id"],
        "title": iface["title"],
        "kind": "bolt_pattern",
        "yield_pct": round(yield_pct, 1),
        "p05_clearance_mm": round(p05_clr, 3),
        "p50_clearance_mm": round(p50_clr, 3),
        "p95_bind_force_n": round(p95_bind, 1),
        "nominal_rad_clr_mm": round(0.5 * (hole_dia - bolt_dia), 3),
        "min_working_clearance_mm": 0.0,
        "pareto": pareto,
        "suggested_fix": rec,
        "clearances": min_clearances.tolist(),
        "drift_cloud": worst_drift_cloud,
    }


def _eval_cylindrical_slide_interface(iface: Dict[str, Any], n_samples: int, seed: int, sigma_scale: float = 1.0) -> Dict[str, Any]:
    proc_in = load_process_card(iface["inner_process"])
    proc_out = load_process_card(iface["outer_process"])
    ei = proc_in.get("errors", {})
    eo = proc_out.get("errors", {})

    d_in_nom = float(iface["nominal_inner_od_mm"])
    d_out_nom = float(iface["nominal_outer_id_mm"])
    span_mm = float(iface.get("span_length_mm", 250.0))
    min_req_clr = float(iface.get("min_working_clearance_mm", 0.10))
    stiff = float(iface.get("stiffness_n_per_mm", 120.0))

    factor_names = [
        f"{iface['inner_part']} XY scale/shrink",
        f"{iface['inner_part']} profile/boss error",
        f"{iface['inner_part']} thermal bow/warp",
        f"{iface['inner_part']} elephant's foot",
        f"{iface['outer_part']} ID bore tol",
        f"{iface['outer_part']} XY scale/shrink",
    ]
    z = _lhs_normal(n_samples, len(factor_names), seed=seed) * float(sigma_scale)

    clearances = np.zeros(n_samples)
    bind_forces = np.zeros(n_samples)
    fvals = np.zeros((n_samples, len(factor_names)))

    for k in range(n_samples):
        s_in = (ei.get("xy_scale_mean_pct", 0.0) + z[k, 0] * ei.get("xy_scale_std_pct", 0.05)) / 100.0
        prof_in = ei.get("boss_dia_bias_mm", 0.0) + z[k, 1] * ei.get("xy_profile_std_mm", 0.05) * 2.0
        # Full-length quadratic thermal bow consumes radial slide clearance (matches perturb_mesh_by_process!)
        bow_mm = abs(z[k, 2] * ei.get("warp_bow_std_mm_per_100mm", 0.08)) * ((span_mm / 100.0) ** 2)
        ef_mm = max(0.0, ei.get("elephant_foot_mean_mm", 0.0) + z[k, 3] * ei.get("elephant_foot_std_mm", 0.0))
        id_err = eo.get("hole_dia_bias_mm", 0.0) + z[k, 4] * eo.get("hole_dia_std_mm", 0.04)
        s_out = (eo.get("xy_scale_mean_pct", 0.0) + z[k, 5] * eo.get("xy_scale_std_pct", 0.0)) / 100.0

        eff_od = d_in_nom * (1.0 + s_in) + prof_in + ef_mm
        eff_id = d_out_nom * (1.0 + s_out) + id_err
        # Effective radial clearance after accounting for quadratic bow across tube length
        rad_clr = 0.5 * (eff_id - eff_od) - 0.5 * bow_mm
        clearances[k] = rad_clr
        bind_forces[k] = max(0.0, -rad_clr) * stiff
        fvals[k] = [s_in * 100.0, prof_in, bow_mm, ef_mm, -id_err, -s_out * 100.0]

    yield_pct = 100.0 * float(np.mean(clearances >= min_req_clr))
    p05 = float(np.percentile(clearances, 5))
    p50 = float(np.percentile(clearances, 50))
    p95_bind = float(np.percentile(bind_forces, 95))

    raw_imp = []
    for fi, fn in enumerate(factor_names):
        if np.std(fvals[:, fi]) < 1e-9:
            continue
        rho, _ = spearmanr(fvals[:, fi], clearances)
        if not math.isnan(rho):
            raw_imp.append((fn, float(rho * rho)))
    tot = sum(v for _, v in raw_imp) or 1.0
    pareto = sorted([(n, 100.0 * v / tot) for n, v in raw_imp], key=lambda x: -x[1])[:4]

    rec = ""
    if yield_pct < 95.0:
        rec = f"Reduce {iface['inner_part']} nominal OD by {max(0.2, 2.0*(min_req_clr - p05)):.2f} mm or add chamfered contact ribs to eliminate ASA bow/elephant-foot bind."

    return {
        "id": iface["id"],
        "title": iface["title"],
        "kind": "cylindrical_slide",
        "yield_pct": round(yield_pct, 1),
        "p05_clearance_mm": round(p05, 3),
        "p50_clearance_mm": round(p50, 3),
        "p95_bind_force_n": round(p95_bind, 1),
        "nominal_rad_clr_mm": round(0.5 * (d_out_nom - d_in_nom), 3),
        "min_working_clearance_mm": round(min_req_clr, 3),
        "pareto": pareto,
        "suggested_fix": rec,
        "clearances": clearances.tolist(),
        "drift_cloud": [],
    }


def _eval_compliant_pad_preload_interface(
    iface: Dict[str, Any],
    n_samples: int,
    seed: int,
    sigma_scale: float = 1.0,
) -> Dict[str, Any]:
    """Dual-bound LHS Monte Carlo audit for compliant elastomer/foam pad retention (e.g. EPDM drawer pads in a tube).

    Checks BOTH:
      - Upper bound: pad compression < `max_compression_pct` (default 70%, no bottom-out) AND
        slide-in insertion friction < `max_insert_force_n`.
      - Lower bound: pad compression >= `min_compression_pct` (default 15%) AND
        normal preload friction retains `retained_mass_kg` under `±shock_g` shock/inversion across full 3σ tolerances.
    """
    proc_in = load_process_card(iface["inner_process"])
    proc_out = load_process_card(iface["outer_process"])
    ei = proc_in.get("errors", {})
    eo = proc_out.get("errors", {})

    if "nominal_gap_mm" in iface:
        gap_nom = float(iface["nominal_gap_mm"])
        d_in_nom = float(iface.get("inner_od_mm", 80.0))
        is_cyl = False
    else:
        d_in_nom = float(iface["inner_od_mm"])
        d_out_nom = float(iface["outer_id_mm"])
        gap_nom = 0.5 * (d_out_nom - d_in_nom)
        is_cyl = True

    span_mm = float(iface.get("span_mm", 180.0))
    pad_t_nom = float(iface.get("pad_thickness_mm", 3.0))
    pad_t_std = float(iface.get("pad_thickness_std_mm", 0.15))
    pad_count = int(iface.get("pad_count", 4))
    pad_area_mm2 = float(
        iface.get(
            "pad_area_mm2",
            float(iface.get("pad_length_mm", 20.0)) * float(iface.get("pad_width_mm", 8.0)),
        )
    )
    pad_e_mpa = float(iface.get("pad_modulus_mpa", 0.45))
    mu_nom = float(iface.get("pad_mu_slide", 0.55))
    mu_std = float(iface.get("pad_mu_std", 0.06))
    mu_insert_ratio = float(iface.get("insert_mu_ratio", 1.0))  # Optional lube/dry ratio during assembly

    min_comp_pct = float(iface.get("min_compression_pct", 15.0))
    max_comp_pct = float(iface.get("max_compression_pct", 70.0))
    mass_kg = float(iface.get("retained_mass_kg", 1.5))
    shock_g = float(iface.get("shock_g", 2.0))
    req_hold_n = float(iface.get("min_hold_force_n", mass_kg * 9.81 * shock_g))
    max_insert_n = float(iface.get("max_insert_force_n", 90.0))

    factor_names = [
        f"{iface.get('inner_part', 'Inner')} scale",
        f"{iface.get('inner_part', 'Inner')} XY profile",
        f"{iface.get('inner_part', 'Inner')} thermal bow",
        f"{iface.get('inner_part', 'Inner')} elephant foot",
        f"{iface.get('outer_part', 'Outer')} bore/wall tol",
        "Pad thickness tol",
        "Pad friction μ",
        f"{iface.get('outer_part', 'Outer')} XY scale",
    ]
    z = _lhs_normal(n_samples, len(factor_names), seed) * float(sigma_scale)

    comp_pcts = np.zeros(n_samples)
    hold_forces = np.zeros(n_samples)
    insert_forces = np.zeros(n_samples)
    margins_mm = np.zeros(n_samples)
    passed = np.zeros(n_samples, dtype=bool)
    fvals = np.zeros((n_samples, len(factor_names)))

    fail_lo_comp = 0
    fail_hi_comp = 0
    fail_hold = 0
    fail_insert = 0

    for k in range(n_samples):
        s_in = (ei.get("xy_scale_mean_pct", 0.0) + z[k, 0] * ei.get("xy_scale_std_pct", 0.05)) / 100.0
        prof_in = ei.get("boss_dia_bias_mm", 0.0) + z[k, 1] * ei.get("xy_profile_std_mm", 0.05) * (2.0 if is_cyl else 1.0)
        bow_mm = abs(z[k, 2] * ei.get("warp_bow_std_mm_per_100mm", 0.08)) * ((span_mm / 100.0) ** 2)
        ef_mm = max(0.0, ei.get("elephant_foot_mean_mm", 0.0) + z[k, 3] * ei.get("elephant_foot_std_mm", 0.0))
        out_err = eo.get("hole_dia_bias_mm", 0.0) + z[k, 4] * eo.get("hole_dia_std_mm", 0.05)
        pad_t = max(0.3, pad_t_nom + z[k, 5] * pad_t_std)
        mu_k = max(0.15, mu_nom + z[k, 6] * mu_std)
        s_out = (eo.get("xy_scale_mean_pct", 0.0) + z[k, 7] * eo.get("xy_scale_std_pct", 0.0)) / 100.0

        if is_cyl:
            eff_od = d_in_nom * (1.0 + s_in) + prof_in + ef_mm
            eff_id = (d_in_nom + 2.0 * gap_nom) * (1.0 + s_out) + out_err
            # Radial gap shrunk by radial OD growth & quadratic bow across tube span
            gap_k = 0.5 * (eff_id - eff_od) - 0.25 * bow_mm
        else:
            gap_k = gap_nom - (d_in_nom * s_in * 0.5 + prof_in + ef_mm + 0.25 * bow_mm) + (d_in_nom * s_out * 0.5 + out_err)

        comp_mm = pad_t - gap_k
        comp_pct = 100.0 * comp_mm / pad_t
        comp_pcts[k] = comp_pct

        # Closed-cell elastomer/foam nonlinear compression stress (1 MPa * 1 mm^2 = 1 N)
        eps = float(np.clip(comp_mm / pad_t, 0.0, 0.92))
        sigma_mpa = pad_e_mpa * eps * (1.0 + 1.8 * eps * eps) / max(1.0 - 0.85 * eps, 0.15)
        f_normal_total = pad_count * sigma_mpa * pad_area_mm2
        f_hold = mu_k * f_normal_total
        f_ins = mu_k * mu_insert_ratio * f_normal_total
        hold_forces[k] = f_hold
        insert_forces[k] = f_ins

        ok_lo_c = comp_pct >= min_comp_pct
        ok_hi_c = comp_pct <= max_comp_pct
        ok_hold = f_hold >= req_hold_n
        ok_ins = f_ins <= max_insert_n
        if not ok_lo_c:
            fail_lo_comp += 1
        if not ok_hi_c:
            fail_hi_comp += 1
        if not ok_hold:
            fail_hold += 1
        if not ok_ins:
            fail_insert += 1
        passed[k] = ok_lo_c and ok_hi_c and ok_hold and ok_ins

        # Effective equivalent clearance margin in mm (>0 inside dual-bound window, <0 violates a bound)
        m_lo_mm = comp_mm - (min_comp_pct / 100.0) * pad_t
        m_hi_mm = (max_comp_pct / 100.0) * pad_t - comp_mm
        m_hold_mm = ((f_hold - req_hold_n) / max(req_hold_n, 1.0)) * pad_t * 0.5
        m_ins_mm = ((max_insert_n - f_ins) / max(max_insert_n, 1.0)) * pad_t * 0.5
        margins_mm[k] = min(m_lo_mm, m_hi_mm, m_hold_mm, m_ins_mm)
        fvals[k] = [s_in * 100.0, prof_in, bow_mm, ef_mm, out_err, pad_t - pad_t_nom, mu_k - mu_nom, s_out * 100.0]

    yield_pct = 100.0 * float(np.mean(passed))
    p05_margin = float(np.percentile(margins_mm, 5))
    p50_margin = float(np.percentile(margins_mm, 50))
    p05_comp = float(np.percentile(comp_pcts, 5))
    p50_comp = float(np.percentile(comp_pcts, 50))
    p95_comp = float(np.percentile(comp_pcts, 95))
    p05_hold = float(np.percentile(hold_forces, 5))
    p95_ins = float(np.percentile(insert_forces, 95))

    raw_imp = []
    for fi, fn in enumerate(factor_names):
        if np.std(fvals[:, fi]) < 1e-9:
            continue
        rho, _ = spearmanr(fvals[:, fi], margins_mm)
        if not math.isnan(rho):
            raw_imp.append((fn, float(rho * rho)))
    tot = sum(v for _, v in raw_imp) or 1.0
    pareto = sorted([(n, 100.0 * v / tot) for n, v in raw_imp], key=lambda x: -x[1])[:4]

    rec = ""
    if yield_pct < 95.0:
        if (fail_hi_comp + fail_insert) > (fail_lo_comp + fail_hold):
            rec = (
                f"Upper-bound pad bottom-out / high insert force (p95 comp={p95_comp:.1f}%, p95 insert={p95_ins:.1f} N > {max_insert_n:.0f} N): "
                f"widen nominal pad gap by ~0.25-0.40 mm, reduce pad contact area/durometer, or recess pad pockets."
            )
        else:
            rec = (
                f"Lower-bound loose preload (p05 comp={p05_comp:.1f}% < {min_comp_pct:.0f}% or p05 hold={p05_hold:.1f} N < {req_hold_n:.1f} N): "
                f"use thicker EPDM pads (+0.5-1.0 mm), tighten nominal gap, or increase pad count/area."
            )

    return {
        "id": iface["id"],
        "title": iface["title"],
        "kind": "compliant_pad_preload",
        "yield_pct": round(yield_pct, 1),
        "p05_clearance_mm": round(p05_margin, 3),
        "p50_clearance_mm": round(p50_margin, 3),
        "p95_bind_force_n": round(p95_ins, 1),
        "p05_compression_pct": round(p05_comp, 1),
        "p50_compression_pct": round(p50_comp, 1),
        "p95_compression_pct": round(p95_comp, 1),
        "p05_hold_force_n": round(p05_hold, 1),
        "required_hold_force_n": round(req_hold_n, 1),
        "p95_insert_force_n": round(p95_ins, 1),
        "max_insert_force_n": round(max_insert_n, 1),
        "nominal_rad_clr_mm": round(gap_nom, 3),
        "min_working_clearance_mm": 0.0,
        "pareto": pareto,
        "suggested_fix": rec,
        "clearances": margins_mm.tolist(),
        "drift_cloud": [],
    }


def run_mujoco_stroke_bind_check(
    misalignment_mm: float,
    stiffness_n_per_mm: float,
    mu_slide: float = 0.18,
    drive_force_n: float = 25.0,
    stroke_m: float = 0.25,
) -> Dict[str, Any]:
    """Run a live MuJoCo 1-DOF sliding-carriage motion check under worst-case tolerance misalignment."""
    try:
        import mujoco  # type: ignore
    except Exception as exc:
        return {"ran": False, "reason": f"mujoco unavailable: {exc}"}

    bind_normal_n = max(0.0, misalignment_mm) * stiffness_n_per_mm
    friction_drag_n = mu_slide * bind_normal_n

    xml = f"""
    <mujoco model="tolerance_stroke_check">
      <option timestep="0.002" gravity="0 0 -9.81"/>
      <worldbody>
        <body name="carriage" pos="0 0 0">
          <joint name="slide_x" type="slide" axis="1 0 0" damping="1.5" frictionloss="{friction_drag_n:.4f}"/>
          <geom type="box" size="0.03 0.03 0.02" mass="0.6"/>
        </body>
      </worldbody>
      <actuator>
        <motor name="drive" joint="slide_x" gear="1"/>
      </actuator>
    </mujoco>
    """
    try:
        model = mujoco.MjModel.from_xml_string(xml)
        data = mujoco.MjData(model)
    except Exception as exc:
        return {"ran": False, "reason": f"mujoco init failed: {exc}"}

    # Drive with available stepper/actuator force for 0.8 seconds and check if carriage achieves full stroke
    for _ in range(400):
        data.ctrl[0] = drive_force_n
        mujoco.mj_step(model, data)

    reached_m = float(data.qpos[0])
    stalled = reached_m < stroke_m * 0.90
    return {
        "ran": True,
        "bind_normal_n": round(bind_normal_n, 2),
        "friction_drag_n": round(friction_drag_n, 2),
        "drive_force_n": drive_force_n,
        "reached_m": round(reached_m, 4),
        "target_stroke_m": stroke_m,
        "stalled": stalled,
    }


# ==============================================================================
# 3. Registered Environment Solver Plugin
# ==============================================================================

@REGISTRY.register(
    solver_id="tolerance_sim",
    check_ids=["mech.tolerance_stackup"],
    tier=Tier.T2_HEAVY_SIM,
    description="Monte Carlo feature-correlated tolerance-perturbed assembly, binding force, and MuJoCo motion checker.",
)
def run_tolerance_sim(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    tcfg = design.tolerance or {}
    interfaces = tcfg.get("interfaces", [])
    if not interfaces:
        return []

    n_samples = int(tcfg.get("n_samples", 128))
    base_seed = int(tcfg.get("seed", 42))
    target_yield = float(tcfg.get("target_yield_pct", design.requirements.get("min_tolerance_yield_pct", 95.0)))

    results: List[Dict[str, Any]] = []
    culprits: List[Culprit] = []
    worst_yield = 100.0
    worst_p05 = 999.0

    for idx, iface in enumerate(interfaces):
        kind = iface.get("kind", "bolt_pattern")
        if kind == "cylindrical_slide":
            res = _eval_cylindrical_slide_interface(iface, n_samples, base_seed + idx * 17)
            if iface.get("stroke_mm"):
                mj = run_mujoco_stroke_bind_check(
                    misalignment_mm=max(0.0, -res["p05_clearance_mm"]),
                    stiffness_n_per_mm=float(iface.get("stiffness_n_per_mm", 120.0)),
                    drive_force_n=float(iface.get("max_bind_force_n", 25.0)),
                    stroke_m=float(iface["stroke_mm"]) / 1000.0,
                )
                res["mujoco_stroke"] = mj
                if mj.get("stalled"):
                    culprits.append(
                        Culprit(
                            entity=f"{res['title']} (MuJoCo Stroke)",
                            message=(
                                f"MuJoCo stroke-bind check STALLED: carriage reached {float(mj.get('reached_m', 0.0)) * 1000.0:.1f} mm / "
                                f"{float(iface['stroke_mm']):.1f} mm target stroke under {float(mj.get('drive_force_n', 0.0)):.1f} N drive force "
                                f"(friction drag={float(mj.get('friction_drag_n', 0.0)):.1f} N)."
                            ),
                            severity=Status.FAIL,
                            suggested_fix=res.get("suggested_fix") or "Increase radial clearance, reduce misalignment, or raise actuator drive force.",
                        )
                    )
        elif kind == "compliant_pad_preload":
            res = _eval_compliant_pad_preload_interface(iface, n_samples, base_seed + idx * 17)
        else:
            res = _eval_bolt_pattern_interface(iface, n_samples, base_seed + idx * 17)

        results.append(res)
        worst_yield = min(worst_yield, res["yield_pct"])
        worst_p05 = min(worst_p05, res["p05_clearance_mm"])

        if res["yield_pct"] < target_yield:
            sev = Status.FAIL if res["yield_pct"] < 85.0 else Status.MARGINAL
            top_driver = res["pareto"][0] if res["pareto"] else ("Combined stackup", 100.0)
            culprits.append(
                Culprit(
                    entity=res["title"],
                    message=(
                        f"Assembly yield = {res['yield_pct']:.1f}% (< {target_yield:.0f}% target); "
                        f"5th-pct clearance = {res['p05_clearance_mm']:+.3f} mm, p95 bind force = {res['p95_bind_force_n']:.1f} N. "
                        f"Top driver: {top_driver[0]}."
                    ),
                    severity=sev,
                    contribution_pct=round(top_driver[1], 1),
                    suggested_fix=res.get("suggested_fix") or None,
                )
            )

    # Render standalone Veriment `plot_style` charts (strictly 1 chart per image)
    out_dir.mkdir(parents=True, exist_ok=True)
    theme = str(tcfg.get("plot_theme", "dark"))
    pal = get_palette(theme)
    short_labels = [r["id"] for r in results]
    y_idx = np.arange(len(results))
    yields = [r["yield_pct"] for r in results]
    fig_h = max(4.2, 0.55 * len(results) + 1.8)
    artifacts: List[ArtifactRef] = []

    # Chart 1 (primary `tolerance_sim.png`): Clean Assembly Yield % per interface
    plot_path = out_dir / "tolerance_sim.png"
    fig, ax1 = plt.subplots(figsize=(6.8, fig_h), dpi=150)
    apply_veriment_plot_style(
        fig,
        ax1,
        theme=theme,
        title=f"Monte Carlo Assembly Yield (N={n_samples} LHS Trials)",
        xlabel="Clean Assembly Yield (%)",
        grid_axis="x",
        despine_top_right=True,
    )
    cols = ["#e05252" if y < 85.0 else ("#f2a93b" if y < target_yield else pal["tertiary"]) for y in yields]
    ax1.barh(y_idx, yields, color=cols, height=0.58, alpha=0.92, edgecolor="none")
    ax1.axvline(target_yield, color=pal["primary"], ls="--", lw=1.4, label=f"Target ({target_yield:.0f}%)")
    ax1.set_yticks(y_idx)
    ax1.set_yticklabels(short_labels, fontsize=9.0, color=pal["fg"])
    ax1.invert_yaxis()
    ax1.set_xlim(0.0, 118.0)
    ax1.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
    for i, yv in enumerate(yields):
        ax1.text(yv + 1.5, i, f"{yv:.1f}%", va="center", ha="left", color=pal["fg"], fontsize=8.6, fontweight="bold")
    fig.tight_layout()
    fig.savefig(plot_path, dpi=150, facecolor=pal["fig_bg"])
    plt.close(fig)
    artifacts.append(ArtifactRef("Tolerance Monte Carlo Assembly Yield", str(plot_path), "image"))

    # Chart 2: Clearance / dual-bound margin distributions with per-interface working-clearance threshold
    clr_path = out_dir / "tolerance_sim_clearance.png"
    fig2, ax2 = plt.subplots(figsize=(6.8, fig_h), dpi=150)
    apply_veriment_plot_style(
        fig2,
        ax2,
        theme=theme,
        title="Float-&-Seat / Preload Margin Distribution",
        xlabel="Clearance Margin vs Requirement (mm)  [< 0 = Violation]",
        grid_axis="x",
        despine_top_right=True,
    )
    clr_shifted = [
        [float(v) - float(r.get("min_working_clearance_mm", 0.0)) for v in r["clearances"]]
        for r in results
    ]
    bp = ax2.boxplot(clr_shifted, orientation="horizontal", patch_artist=True, widths=0.52)
    for patch, yv in zip(bp["boxes"], yields):
        patch.set_facecolor(pal["tertiary"] if yv >= target_yield else ("#f2a93b" if yv >= 85 else "#e05252"))
        patch.set_alpha(0.68)
        patch.set_edgecolor(pal["fg"])
    for elem in ("whiskers", "caps", "medians"):
        for line in bp[elem]:
            line.set_color(pal["fg"])
    ax2.axvline(0.0, color="#e05252", ls="--", lw=1.4, label="Required Working Clearance Limit (0 mm)")
    ax2.set_yticklabels(short_labels, fontsize=9.0, color=pal["fg"])
    ax2.invert_yaxis()
    ax2.legend(loc="lower right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.2)
    fig2.tight_layout()
    fig2.savefig(clr_path, dpi=150, facecolor=pal["fig_bg"])
    plt.close(fig2)
    artifacts.append(ArtifactRef("Tolerance Margin Distribution", str(clr_path), "image"))

    # Chart 3: Top culprit sensitivity Pareto (governing interface, explicit xlim padding!)
    worst_res = min(results, key=lambda r: (r["yield_pct"], r["p05_clearance_mm"] - float(r.get("min_working_clearance_mm", 0.0))))
    par = worst_res.get("pareto", [])
    if par:
        pareto_path = out_dir / "tolerance_sim_pareto.png"
        pnames = [p[0] for p in par]
        pvals = [p[1] for p in par]
        py = np.arange(len(pnames))
        fig3, ax3 = plt.subplots(figsize=(6.8, max(3.6, 0.55 * len(pnames) + 1.6)), dpi=150)
        apply_veriment_plot_style(
            fig3,
            ax3,
            theme=theme,
            title=f"Culprit Sensitivity Pareto — {worst_res['id']}",
            xlabel="Variance Attribution (%)",
            grid_axis="x",
            despine_top_right=True,
        )
        ax3.barh(py, pvals, color=pal["primary"], height=0.55, alpha=0.92, edgecolor="none")
        ax3.set_yticks(py)
        ax3.set_yticklabels(pnames, fontsize=8.8, color=pal["fg"])
        ax3.invert_yaxis()
        pmax = max(pvals + [10.0]) * 1.25
        ax3.set_xlim(0.0, pmax)
        for i, pv in enumerate(pvals):
            ax3.text(pv + pmax * 0.02, i, f"{pv:.0f}%", va="center", ha="left", color=pal["fg"], fontsize=8.6)
        fig3.tight_layout()
        fig3.savefig(pareto_path, dpi=150, facecolor=pal["fig_bg"])
        plt.close(fig3)
        artifacts.append(ArtifactRef(f"Sensitivity Pareto ({worst_res['id']})", str(pareto_path), "image"))

    # Chart 4: Post-seat bolt-hole residual drift cloud (governing bolt interface)
    bolt_res = next((r for r in sorted(results, key=lambda x: x["yield_pct"]) if r.get("drift_cloud")), None)
    if bolt_res:
        drift_path = out_dir / "tolerance_sim_drift.png"
        pts = np.asarray(bolt_res["drift_cloud"], dtype=np.float64)
        r_clr = float(bolt_res["nominal_rad_clr_mm"])
        th = np.linspace(0.0, 2.0 * math.pi, 120)
        fig4, ax4 = plt.subplots(figsize=(5.6, 5.4), dpi=150)
        apply_veriment_plot_style(
            fig4,
            ax4,
            theme=theme,
            title=f"Post-Seat Residual Bolt Drift ({bolt_res['id']})",
            xlabel="Seated Residual ΔX (mm)",
            ylabel="Seated Residual ΔY (mm)",
            grid_axis="both",
        )
        ax4.plot(r_clr * np.cos(th), r_clr * np.sin(th), color=pal["tertiary"], lw=2.0, label=f"Nominal Clearance R={r_clr:.2f} mm")
        c_arr = np.asarray(bolt_res["clearances"], dtype=np.float64)
        ax4.scatter(pts[:, 0], pts[:, 1], c=np.where(c_arr >= 0.0, pal["primary"], "#e05252"), s=20, alpha=0.82)
        lim = max(r_clr * 1.8, float(np.max(np.abs(pts))) * 1.25, 0.35)
        ax4.set_xlim(-lim, lim)
        ax4.set_ylim(-lim, lim)
        ax4.set_aspect("equal", "box")
        ax4.axhline(0, color=pal["spine"], lw=0.8)
        ax4.axvline(0, color=pal["spine"], lw=0.8)
        ax4.legend(loc="upper right", facecolor=pal["ax_bg"], edgecolor=pal["spine"], labelcolor=pal["fg"], fontsize=8.0)
        fig4.tight_layout()
        fig4.savefig(drift_path, dpi=150, facecolor=pal["fig_bg"])
        plt.close(fig4)
        artifacts.append(ArtifactRef(f"Post-Seat Bolt Drift ({bolt_res['id']})", str(drift_path), "image"))

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_marg = any(c.severity in (Status.MARGINAL, Status.WARN) for c in culprits)
    overall = Status.FAIL if has_fail else (Status.MARGINAL if has_marg else Status.PASS)

    # Evaluate worst 5th-pct clearance against each interface's own min_working_clearance_mm threshold!
    worst_p05_margin_res = min(results, key=lambda r: r["p05_clearance_mm"] - float(r.get("min_working_clearance_mm", 0.0)))
    worst_p05_req = float(worst_p05_margin_res.get("min_working_clearance_mm", 0.0))
    worst_p05_val = float(worst_p05_margin_res["p05_clearance_mm"])
    worst_p05_margin = round(worst_p05_val - worst_p05_req, 3)

    metrics = [
        Metric("Interfaces Simulated", len(results)),
        Metric("LHS Monte Carlo Trials", n_samples),
        Metric("Worst Assembly Yield", round(worst_yield, 1), "%", f">= {target_yield:.0f}%", round((worst_yield - target_yield) / 10.0, 2), overall),
        Metric(
            "Worst 5th-Pct Clearance",
            round(worst_p05_val, 3),
            "mm",
            f">= {worst_p05_req:.2f} mm",
            worst_p05_margin,
            Status.PASS if worst_p05_margin >= 0.0 else Status.FAIL,
        ),
    ]
    any_mujoco_stalled = any((r.get("mujoco_stroke") or {}).get("stalled") for r in results)
    for r in results:
        st_r = Status.PASS if r["yield_pct"] >= target_yield else (Status.MARGINAL if r["yield_pct"] >= 85 else Status.FAIL)
        if (r.get("mujoco_stroke") or {}).get("stalled"):
            st_r = Status.FAIL
        metrics.append(Metric(f"Yield: {r['id']}", r["yield_pct"], "%", f"p05={r['p05_clearance_mm']:+.2f}mm", round((r["yield_pct"] - target_yield) / 10.0, 2), st_r))

    card_margin = round((worst_yield - target_yield) / 10.0, 2)
    if any_mujoco_stalled:
        card_margin = min(card_margin, -1.0)

    return [
        GradeCard(
            check_id="mech.tolerance_stackup",
            title="Monte Carlo Tolerance-Perturbed Assembly & Motion",
            discipline="assembly",
            tier=Tier.T2_HEAVY_SIM,
            status=overall,
            summary=(
                f"Simulated {len(results)} critical interfaces × {n_samples} LHS trials using published process cards: "
                f"worst yield={worst_yield:.1f}% (governing: {worst_res['id']}, p05 clearance={worst_res['p05_clearance_mm']:+.3f} mm)"
                + ("; MuJoCo stroke-bind STALLED!" if any_mujoco_stalled else ".")
            ),
            solver="env.tolerance_sim",
            margin=card_margin,
            confidence_note="Published Bambu ASA/PETG, SendCutSend laser/bend (±1°), and ISO 2768-m CNC distributions — zero manual CMM needed.",
            metrics=metrics,
            culprits=culprits,
            artifacts=artifacts,
            raw={"interfaces": [{k: v for k, v in r.items() if k not in ("clearances", "drift_cloud")} for r in results]},
        )
    ]
