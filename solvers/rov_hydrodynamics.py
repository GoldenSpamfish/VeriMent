"""ROV Thruster Wrench-Rank Controllability, Propeller Cavitation & 6-DOF Fossen Hydrodynamics Extractor.

Project-agnostic hydrodynamics engine:
  - Builds exact 6xN CAD thruster allocation matrix, controllable rank, and pitch-vs-BG authority.
  - Models real marine propulsion physics:
      * Static bollard thrust vs. advance-ratio forward-speed thrust decay T(v) = T_bollard * (1 - v / v_pitch)
      * Electrical bus fuse/current ceiling (P_thrust = eta_total * V_pack * I_bus_limit = D_q * v^3)
      * Propeller tip-speed & cavitation number (sigma) audit at shallow & operating depths
  - Keeps project-specific external forces (e.g. a tether model) OUT of Environment/ via dynamic
    project-local `force_plugins` declared in each project's `system.yaml`.

Convention: Marine / ArduSub Body Frame (FRD: +X Forward, +Y Starboard, +Z Down).
"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _cad_mm_to_frd_m(xyz_mm: List[float]) -> np.ndarray:
    x, y, z = float(xyz_mm[0]), float(xyz_mm[1]), float(xyz_mm[2])
    return np.array([x, -y, -z], dtype=np.float64) / 1000.0


def _cad_dir_to_frd(d_cad: List[float]) -> np.ndarray:
    v = np.array([float(d_cad[0]), -float(d_cad[1]), -float(d_cad[2])], dtype=np.float64)
    return v / max(float(np.linalg.norm(v)), 1e-9)


def load_project_force_plugins(design: DesignIR) -> List[Any]:
    """Dynamically load optional project-local force/environment plugins declared in `fluids.force_plugins`.

    Each plugin module may expose `create_force_plugin(design, dyn)` returning an object with:
      - `name: str`
      - `surge_drag_quad_coeff() -> float` (optional, for steady speed-polar plotting)
      - `compute_body_wrench(pos_ned, rot_mat, nu_rel, sim_state) -> np.ndarray` (6-DOF FRD wrench)
    """
    plugins: List[Any] = []
    fl = design.fluids or {}
    for pspec in fl.get("force_plugins", []):
        p_path = design.resolve_path(pspec["path"] if isinstance(pspec, dict) else pspec)
        if not p_path.exists():
            continue
        mod_name = f"project_plugin_{p_path.stem}"
        spec = importlib.util.spec_from_file_location(mod_name, str(p_path))
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            cfg = pspec.get("config", {}) if isinstance(pspec, dict) else {}
            if hasattr(mod, "create_force_plugin"):
                plugins.append(mod.create_force_plugin(design, cfg))
    return plugins


def compute_effective_thrust_and_power(
    dyn: Dict[str, Any],
    speed_mps: float,
    throttle_frac: float = 1.0,
) -> Dict[str, float]:
    """Compute realistic speed-dependent forward thrust, power & current obeying advance-ratio + bus fuse limit."""
    thrusters = dyn["thrusters"]
    batt = dyn["battery"]
    v_nom = float(batt["nominal_v"])
    i_bus_cap = float(batt.get("bus_current_limit_a", sum(t["max_a"] for t in thrusters)))
    eta_tot = float(dyn.get("propulsion", {}).get("propulsive_eff", 0.52))
    v_pitch = float(dyn.get("propulsion", {}).get("zero_thrust_pitch_speed_mps", 10.5))

    t_bollard_tot = sum(t["max_fwd_N"] for t in thrusters) * np.clip(throttle_frac, 0.0, 1.0)
    # 1. Propeller advance-ratio roll-off: thrust drops linearly toward 0 as u -> v_pitch
    t_pitch_limited = t_bollard_tot * max(0.0, 1.0 - max(0.0, speed_mps) / max(v_pitch, 1.0))

    # 2. Electrical bus current / power limit:
    #    At low speed (bollard), actuator-disk static thrust T_disk = (2*rho*A_tot*(0.65*P_shaft)^2)^(1/3).
    #    At forward speed u, required electrical power P_elec = T * (u + v_induced) / eta_tot.
    p_elec_max = v_nom * i_bus_cap * np.clip(throttle_frac, 0.0, 1.0)
    # Effective induced inflow speed v_i0 at bollard (~1.8 m/s for high-loading 120mm Kort prop)
    v_i0 = float(dyn.get("propulsion", {}).get("bollard_induced_vel_mps", 2.1))
    v_eff = max(0.0, speed_mps) + v_i0 * math.exp(-max(0.0, speed_mps) / max(v_i0, 0.5))
    t_power_limited = (eta_tot * p_elec_max) / max(v_eff, 0.5)

    t_avail = min(t_pitch_limited, t_power_limited)
    p_elec_used = min(p_elec_max, (t_avail * v_eff) / max(eta_tot, 0.1))
    i_motors = p_elec_used / max(v_nom, 1.0)
    return {
        "thrust_N": float(t_avail),
        "p_elec_w": float(p_elec_used),
        "i_motors_a": float(i_motors),
        "t_pitch_limited_N": float(t_pitch_limited),
        "t_power_limited_N": float(t_power_limited),
    }


def build_dynamics_model(design: DesignIR) -> Dict[str, Any]:
    """Build complete project-agnostic Fossen 6-DOF hydrodynamic, propulsion & battery model."""
    fl = design.fluids or {}
    rho = float(fl.get("water_density_kg_m3", 1025.0))
    g = 9.80665
    mass = float(fl.get("mass_kg", 17.2))
    vol_m3 = float(fl.get("displaced_volume_L", 17.42)) / 1000.0
    buoyancy_n = rho * g * vol_m3
    weight_n = mass * g
    net_buoy_n = buoyancy_n - weight_n

    cg_frd = _cad_mm_to_frd_m(fl.get("cg_mm", [-128.0, 0.0, -4.0]))
    cb_frd = _cad_mm_to_frd_m(fl.get("cb_mm", [-128.0, 0.0, +10.5]))
    r_cb_rel_cg = cb_frd - cg_frd
    bg_z_m = float(-r_cb_rel_cg[2])

    inertia = [float(x) for x in fl.get("inertia_kg_m2", [0.22, 0.92, 0.92])]

    dims = fl.get("hull_dims_m", {})
    length = float(dims.get("length", 0.89))
    width = float(dims.get("width", 0.335))
    height = float(dims.get("height", 0.345))
    a_front = float(dims.get("frontal_area_m2", 0.044))
    a_side = float(dims.get("side_area_m2", 0.185))
    a_plan = float(dims.get("plan_area_m2", 0.175))
    cd_x = float(dims.get("cd_surge", 0.38))
    cd_y = float(dims.get("cd_sway", 1.15))
    cd_z = float(dims.get("cd_heave", 1.15))

    disp_mass = rho * vol_m3
    added_mass_diag = [
        round(v, 4)
        for v in (
            0.14 * disp_mass,
            0.85 * disp_mass,
            0.85 * disp_mass,
            0.12 * inertia[0],
            0.65 * inertia[1],
            0.65 * inertia[2],
        )
    ]

    dq_x = 0.5 * rho * cd_x * a_front
    dq_y = 0.5 * rho * cd_y * a_side
    dq_z = 0.5 * rho * cd_z * a_plan
    r_eff = 0.25 * (width + height)
    l_eff = 0.32 * length
    dq_k = 0.5 * rho * 0.9 * (a_side * 0.25) * (r_eff ** 3) + 0.35
    dq_m = 0.5 * rho * 1.1 * a_plan * (l_eff ** 3) + 1.8
    dq_n = 0.5 * rho * 1.1 * a_side * (l_eff ** 3) + 1.8
    quad_drag_diag = [round(v, 4) for v in (dq_x, dq_y, dq_z, dq_k, dq_m, dq_n)]
    lin_drag_diag = [
        round(0.18 * dq_x, 4),
        round(0.30 * dq_y, 4),
        round(0.30 * dq_z, 4),
        round(0.35 * dq_k, 4),
        round(0.35 * dq_m, 4),
        round(0.35 * dq_n, 4),
    ]

    thrusters_raw = fl.get("thrusters", [])
    thrusters: List[Dict[str, Any]] = []
    B_cols = []
    for t in thrusters_raw:
        pos_frd = _cad_mm_to_frd_m(t["pos_mm"])
        dir_frd = _cad_dir_to_frd(t["dir"])
        r_arm = pos_frd - cg_frd
        spin = float(t.get("spin", 1.0))
        k_tau = float(t.get("k_torque_m", 0.020))
        torque_per_n = np.cross(r_arm, dir_frd) + spin * k_tau * dir_frd
        B_cols.append(np.concatenate([dir_frd, torque_per_n]))
        thrusters.append({
            "id": t["id"],
            "pos_cad_mm": [float(v) for v in t["pos_mm"]],
            "pos_frd_m": pos_frd.round(5).tolist(),
            "arm_frd_m": r_arm.round(5).tolist(),
            "dir_frd": dir_frd.round(5).tolist(),
            "spin": spin,
            "max_fwd_N": float(t.get("max_fwd_N", 195.0)),
            "max_rev_N": float(t.get("max_rev_N", 135.0)),
            "k_torque_m": k_tau,
            "max_a": float(t.get("max_a", 50.0)),
            "rated_a": float(t.get("rated_a", 30.0)),
            "kv": float(t.get("kv", 140.0)),
            "prop_dia_m": float(t.get("prop_dia_m", 0.120)),
            "prop_pitch_ratio": float(t.get("prop_pitch_ratio", 1.05)),
            "tau_lag_s": float(t.get("tau_lag_s", 0.12)),
        })

    B = np.column_stack(B_cols) if B_cols else np.zeros((6, 0))
    batt = fl.get("battery", {})
    v_nom = float(batt.get("nominal_v", 44.4))
    prop_cfg = fl.get("propulsion", {})

    # Representative propeller pitch speed & tip speed at loaded RPM (~80% of KV * V_nom)
    kv0 = thrusters[0]["kv"] if thrusters else 140.0
    d_prop = thrusters[0]["prop_dia_m"] if thrusters else 0.120
    pd_ratio = thrusters[0]["prop_pitch_ratio"] if thrusters else 1.05
    loaded_rpm = float(prop_cfg.get("loaded_rpm", kv0 * v_nom * 0.80))
    v_pitch = (loaded_rpm / 60.0) * (d_prop * pd_ratio)
    v_tip = math.pi * d_prop * (loaded_rpm / 60.0)

    return {
        "project_id": design.project_id,
        "name": design.name,
        "frame": "FRD (X=Forward, Y=Starboard, Z=Down)",
        "water_density_kg_m3": rho,
        "gravity_m_s2": g,
        "mass_kg": mass,
        "displaced_volume_m3": round(vol_m3, 6),
        "weight_N": round(weight_n, 3),
        "buoyancy_N": round(buoyancy_n, 3),
        "net_buoyancy_N": round(net_buoy_n, 3),
        "cg_frd_m": cg_frd.round(5).tolist(),
        "cb_frd_m": cb_frd.round(5).tolist(),
        "r_cb_rel_cg_frd_m": r_cb_rel_cg.round(5).tolist(),
        "bg_z_mm": round(bg_z_m * 1000.0, 2),
        "inertia_diag_kg_m2": inertia,
        "added_mass_diag": added_mass_diag,
        "linear_drag_diag": lin_drag_diag,
        "quad_drag_diag": quad_drag_diag,
        "hull_dims_m": {
            "length": length,
            "width": width,
            "height": height,
            "frontal_area_m2": a_front,
            "side_area_m2": a_side,
            "plan_area_m2": a_plan,
            "cd_surge": cd_x,
            "cd_sway": cd_y,
            "cd_heave": cd_z,
        },
        "propulsion": {
            "loaded_rpm": round(loaded_rpm, 1),
            "prop_dia_m": d_prop,
            "prop_pitch_ratio": pd_ratio,
            "zero_thrust_pitch_speed_mps": round(v_pitch, 2),
            "tip_speed_mps": round(v_tip, 2),
            "propulsive_eff": float(prop_cfg.get("propulsive_eff", 0.52)),
            "bollard_induced_vel_mps": float(prop_cfg.get("bollard_induced_vel_mps", 2.1)),
        },
        "battery": {
            "nominal_v": v_nom,
            "capacity_ah": float(batt.get("capacity_ah", 10.0)),
            "esr_ohm": float(batt.get("esr_ohm", 0.055)),
            "avionics_power_w": float(batt.get("avionics_power_w", 30.0)),
            "bus_current_limit_a": float(batt.get("bus_current_limit_a", 95.0)),
        },
        "thrusters": thrusters,
        "allocation_B": np.round(B, 6).tolist(),
    }


@REGISTRY.register(
    solver_id="rov_hydrodynamics",
    check_ids=["rov.thruster_controllability", "rov.hydrodynamics_drag"],
    tier=Tier.T1_LIVE_GEOM,
    description="Analyzes thruster allocation wrench rank, advance-ratio speed/endurance, bus power limit, and propeller cavitation.",
)
def run_rov_hydrodynamics(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    if design.domain != "rov" or not design.fluids:
        return []

    dyn = build_dynamics_model(design)
    plugins = load_project_force_plugins(design)
    dyn["loaded_force_plugins"] = [getattr(p, "name", type(p).__name__) for p in plugins]
    dyn_path = out_dir / "dynamics_model.json"
    dyn_path.write_text(json.dumps(dyn, indent=2), encoding="utf-8")

    B = np.asarray(dyn["allocation_B"], dtype=np.float64)
    thrusters = dyn["thrusters"]
    n_t = len(thrusters)
    max_fwd = np.array([t["max_fwd_N"] for t in thrusters])
    max_rev = np.array([t["max_rev_N"] for t in thrusters])

    # ------------------------------------------------------------------
    # 1. Thruster Allocation Matrix & Controllability Audit
    # ------------------------------------------------------------------
    dof_names = ["Surge (Fx)", "Sway (Fy)", "Heave (Fz)", "Roll (Tx)", "Pitch (Ty)", "Yaw (Tz)"]
    row_norms = np.linalg.norm(B, axis=1)
    actuated_dofs = [dof_names[i] for i in range(6) if row_norms[i] > 1e-4]
    unactuated_dofs = [dof_names[i] for i in range(6) if row_norms[i] <= 1e-4]
    rank = int(np.linalg.matrix_rank(B, tol=1e-4))

    max_wrench = np.zeros(6)
    for i in range(6):
        pos = np.where(B[i] > 0, B[i] * max_fwd, -B[i] * max_rev)
        max_wrench[i] = float(np.sum(pos))

    bg_m = dyn["bg_z_mm"] / 1000.0
    max_righting_nm = dyn["buoyancy_N"] * bg_m
    pitch_auth_ratio = max_wrench[4] / max(max_righting_nm, 1e-6)
    roll_auth_ratio = max_wrench[3] / max(max_righting_nm, 1e-6)

    min_n1_surge = 1e9
    min_n1_rank = 6
    for kill_idx in range(n_t):
        keep = [j for j in range(n_t) if j != kill_idx]
        Bk = B[:, keep]
        min_n1_rank = min(min_n1_rank, int(np.linalg.matrix_rank(Bk, tol=1e-4)))
        min_n1_surge = min(min_n1_surge, float(np.sum(np.maximum(0.0, Bk[0]) * max_fwd[keep])))

    culprits_ctrl: List[Culprit] = []
    # Check bus current vs motor peak current mismatch!
    i_motor_peak_sum = sum(t["max_a"] for t in thrusters)
    i_bus_limit = dyn["battery"]["bus_current_limit_a"]
    if i_motor_peak_sum > i_bus_limit * 1.15:
        culprits_ctrl.append(
            Culprit(
                "Bus_Current_Limiting",
                f"4x motors can pull {i_motor_peak_sum:.0f} A peak (bollard {max_wrench[0]:.0f} N), exceeding the {i_bus_limit:.0f} A bus/fuse limit.",
                Status.WARN,
                suggested_fix=f"Set a {i_bus_limit/max(n_t,1):.1f} A per-motor current limit in AM32 / ArduSub AND verify stator FEA at true bollard thrust (~{max_fwd[0]:.0f} N/motor)!",
            )
        )

    if rank < 4:
        st_ctrl = Status.FAIL
        culprits_ctrl.append(Culprit("Thruster_Geometry", f"Allocation rank={rank} (<4).", Status.FAIL))
    elif pitch_auth_ratio < 1.5:
        st_ctrl = Status.FAIL
        culprits_ctrl.append(Culprit("Pitch_Authority", f"Pitch authority {pitch_auth_ratio:.2f}x < 1.5x BG righting.", Status.FAIL))
    elif unactuated_dofs:
        st_ctrl = Status.PASS
        culprits_ctrl.append(
            Culprit(
                "Axial_Quad_Architecture",
                f"Direct static actuation covers {rank} DOFs ({', '.join(actuated_dofs)}). {', '.join(unactuated_dofs)} are flight-coupled (dives via pitch+surge).",
                Status.WARN,
                suggested_fix="Expected for high-speed interceptor geometry; confirm handling interactively via `env-pilot`.",
            )
        )
    else:
        st_ctrl = Status.PASS

    plot_ctrl = out_dir / "rov_thruster_authority.png"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.3), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    for ax in (ax1, ax2):
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color("#334155")

    y_d = np.arange(6)
    bar_cols = ["#22c55e" if w > 0.1 else "#475569" for w in max_wrench]
    ax1.barh(y_d, max_wrench, color=bar_cols, alpha=0.92)
    ax1.set_yticks(y_d)
    ax1.set_yticklabels(dof_names)
    ax1.invert_yaxis()
    ax1.set_xlabel("Max Static Bollard Wrench (N / N·m)", color="#e2e8f0")
    ax1.set_title(f"6-DOF Thruster Authority (Rank={rank}/6, Pitch/BG={pitch_auth_ratio:.1f}x)", color="#f8fafc", fontsize=9.8, fontweight="bold")
    for i, w in enumerate(max_wrench):
        unit = "N" if i < 3 else "N·m"
        lbl = f"{w:.1f} {unit}" if w > 0.05 else "Unactuated (Flight-coupled)"
        ax1.text(w + max(2.0, max_wrench[0] * 0.015), i, lbl, va="center", color="#f1f5f9", fontsize=8)
    ax1.set_xlim(0, max(max_wrench[0] * 1.24, 50))

    for t in thrusters:
        y_mm = t["pos_cad_mm"][1]
        z_mm = t["pos_cad_mm"][2]
        col_t = "#38bdf8" if t["spin"] > 0 else "#f97316"
        ax2.scatter([y_mm], [z_mm], s=260, color=col_t, edgecolor="#f8fafc", lw=1.5, zorder=4)
        ax2.text(y_mm, z_mm + 16, f"{t['id']} ({'CW' if t['spin']>0 else 'CCW'})", ha="center", color="#f1f5f9", fontsize=8)
    ax2.scatter([0], [-dyn["cg_frd_m"][2]*1000], marker="x", s=110, color="#ef4444", lw=2.2, label="CG")
    ax2.scatter([0], [-dyn["cb_frd_m"][2]*1000], marker="o", s=90, color="#22c55e", label="CB")
    th = np.linspace(0, 2 * math.pi, 100)
    ax2.plot(57.15 * np.cos(th), 57.15 * np.sin(th), color="#94a3b8", ls="--", lw=1.2, label="4in WTE Tube")
    ax2.set_aspect("equal", "box")
    ax2.set_xlim(-165, 165)
    ax2.set_ylim(-165, 165)
    ax2.grid(True, color="#334155", alpha=0.45)
    ax2.set_xlabel("Y (mm)", color="#e2e8f0")
    ax2.set_ylabel("Z Up (mm)", color="#e2e8f0")
    ax2.set_title("Thruster YZ Geometry, Spin Pairing & CG/CB", color="#f8fafc", fontsize=9.8, fontweight="bold")
    ax2.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8, loc="lower right")

    fig.tight_layout()
    fig.savefig(plot_ctrl, facecolor=fig.get_facecolor())
    plt.close(fig)

    card_ctrl = GradeCard(
        check_id="rov.thruster_controllability",
        title="Thruster Allocation Matrix, Wrench Rank & Control Authority",
        discipline="dynamics",
        tier=Tier.T0_ANALYTICAL,
        status=st_ctrl,
        summary=(
            f"Rank {rank}/6 ({', '.join(actuated_dofs)}): static bollard={max_wrench[0]:.0f} N "
            f"(bus capped @ {i_bus_limit:.0f} A), pitch/yaw={max_wrench[4]:.1f} N·m ({pitch_auth_ratio:.1f}x BG righting), N-1 surge={min_n1_surge:.0f} N."
        ),
        solver="env.rov_hydrodynamics",
        margin=round(pitch_auth_ratio - 1.5, 2),
        confidence_note="Exact 6x4 CAD allocation matrix; bus current cap enforced to protect fuse/wire.",
        metrics=[
            Metric("Controllable Subspace Rank", f"{rank}/6", "DOFs", ">= 4"),
            Metric("Max Static Bollard Surge", round(max_wrench[0], 1), "N", f"({max_wrench[0]/9.81:.1f} kgf)"),
            Metric("Bus Current Limit vs Motor Peak", f"{i_bus_limit:.0f} / {i_motor_peak_sum:.0f}", "A", "Set ESC cap", status=Status.WARN if i_motor_peak_sum > i_bus_limit * 1.15 else Status.PASS),
            Metric("Max Pitch / Yaw Torque", round(max_wrench[4], 2), "N·m"),
            Metric("Pitch / BG Righting Ratio", round(pitch_auth_ratio, 2), "x", ">= 1.5x", round(pitch_auth_ratio - 1.5, 2), Status.PASS if pitch_auth_ratio >= 1.5 else Status.FAIL),
            Metric("Single-Thruster-Out Surge", round(min_n1_surge, 1), "N", f"rank={min_n1_rank}"),
        ],
        culprits=culprits_ctrl,
        artifacts=[ArtifactRef("Thruster Authority & YZ Layout", str(plot_ctrl), "image")],
    )

    # ------------------------------------------------------------------
    # 2. 6-DOF Hydrodynamic Drag, Advance-Ratio Thrust Polar & Cavitation Audit
    # ------------------------------------------------------------------
    dq_hull = dyn["quad_drag_diag"][0]
    dl_x = dyn["linear_drag_diag"][0]
    dq_ext = sum(float(p.surge_drag_quad_coeff()) for p in plugins if hasattr(p, "surge_drag_quad_coeff"))
    dq_tot = dq_hull + dq_ext

    # Find exact steady top speed where T_avail(v) == Drag(v)
    v_grid = np.linspace(0.05, 12.0, 480)
    t_avail_grid = np.array([compute_effective_thrust_and_power(dyn, float(v), 1.0)["thrust_N"] for v in v_grid])
    drag_bare_grid = dq_hull * (v_grid ** 2) + dl_x * v_grid
    drag_tot_grid = dq_tot * (v_grid ** 2) + dl_x * v_grid

    idx_bare = int(np.argmin(np.abs(t_avail_grid - drag_bare_grid)))
    idx_tot = int(np.argmin(np.abs(t_avail_grid - drag_tot_grid)))
    v_max_bare = float(v_grid[idx_bare])
    v_max_tot = float(v_grid[idx_tot])

    # Speed vs electrical power & endurance (for speeds up to v_max_tot)
    speeds = np.linspace(0.25, max(v_max_tot, 0.5), 60)
    batt = dyn["battery"]
    v_nom = batt["nominal_v"]
    wh_usable = v_nom * batt["capacity_ah"] * 0.80
    eta_tot = dyn["propulsion"]["propulsive_eff"]
    v_i0 = dyn["propulsion"]["bollard_induced_vel_mps"]

    p_elec = []
    endur_min = []
    for v in speeds:
        drag_n = dq_tot * (v ** 2) + dl_x * v
        v_eff = v + v_i0 * math.exp(-v / max(v_i0, 0.5))
        p_prop = (drag_n * v_eff) / max(eta_tot, 0.1)
        p_tot = p_prop + batt["avionics_power_w"]
        p_elec.append(p_tot)
        endur_min.append(60.0 * wh_usable / max(p_tot, 1.0))

    p_elec_arr = np.asarray(p_elec)
    endur_arr = np.asarray(endur_min)

    cruise_v = float(design.requirements.get("min_cruise_speed_mps", 1.5))
    drag_cruise = dq_tot * (cruise_v ** 2) + dl_x * cruise_v
    p_cruise = float(np.interp(cruise_v, speeds, p_elec_arr))
    endur_cruise_min = float(np.interp(cruise_v, speeds, endur_arr))
    req_endur = float(design.requirements.get("min_mission_endurance_min", 30.0))

    # Propeller Tip-Speed & Cavitation Number check (sigma = (P_abs - P_vap) / (0.5 * rho * v_tip^2))
    v_tip = dyn["propulsion"]["tip_speed_mps"]
    rho = dyn["water_density_kg_m3"]
    p_vap = 2500.0  # Pa @ 21 C
    sigma_shallow = (101325.0 + rho * 9.80665 * 2.0 - p_vap) / max(0.5 * rho * v_tip * v_tip, 1.0)
    sigma_deep = (101325.0 + rho * 9.80665 * 20.0 - p_vap) / max(0.5 * rho * v_tip * v_tip, 1.0)

    culprits_drag: List[Culprit] = []
    if sigma_shallow < 0.35 or v_tip > 25.0:
        culprits_drag.append(
            Culprit(
                "Propeller_Tip_Cavitation",
                f"Full 12S loaded RPM ({dyn['propulsion']['loaded_rpm']:.0f} RPM) produces tip speed {v_tip:.1f} m/s (cavitation sigma={sigma_shallow:.2f} @ 2m depth, {sigma_deep:.2f} @ 20m). Shallow full-throttle bursts will cavitate.",
                Status.WARN,
                suggested_fix="Cap shallow-depth throttle to ~70-75% (v_tip <= 22 m/s), or pair with higher-pitch (P/D=1.2-1.4) prop at lower RPM.",
            )
        )

    plot_drag = out_dir / "rov_drag_endurance.png"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.3), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    for ax in (ax1, ax2):
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color("#334155")
        ax.grid(True, color="#334155", alpha=0.45)

    mask_p = v_grid <= max(v_max_bare * 1.25, 7.5)
    ax1.plot(v_grid[mask_p], t_avail_grid[mask_p], color="#22c55e", lw=2.3, label=f"Available Thrust ({i_bus_limit:.0f}A bus + pitch limit)")
    ax1.plot(v_grid[mask_p], drag_bare_grid[mask_p], color="#38bdf8", lw=1.8, ls="--", label=f"Bare Hull Drag (v_max={v_max_bare:.2f} m/s)")
    if dq_ext > 1e-4:
        ext_lbl = ", ".join(dyn["loaded_force_plugins"])
        ax1.plot(v_grid[mask_p], drag_tot_grid[mask_p], color="#f97316", lw=2.1, label=f"Hull + {ext_lbl} (v_max={v_max_tot:.2f} m/s)")
    ax1.axvline(cruise_v, color="#eab308", ls=":", lw=1.3, label=f"Target Cruise ({cruise_v:.1f} m/s)")
    ax1.set_ylim(0, min(900, max(t_avail_grid[mask_p]) * 1.12))
    ax1.set_xlabel("Forward Speed (m/s)", color="#e2e8f0")
    ax1.set_ylabel("Force (N)", color="#e2e8f0")
    ax1.set_title(f"Speed-Dependent Thrust vs Drag ({v_max_tot:.2f} m/s / {v_max_tot*1.944:.1f} kt)", color="#f8fafc", fontsize=9.8, fontweight="bold")
    ax1.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.6)

    ax2.plot(speeds, endur_arr, color="#22c55e", lw=2.2, label="12S 10Ah Runtime (80% DoD)")
    ax2.axhline(req_endur, color="#ef4444", ls="--", lw=1.3, label=f"Target Endurance ({req_endur:.0f} min)")
    ax2.axvline(cruise_v, color="#eab308", ls=":", lw=1.3)
    ax2.set_ylim(0, min(300, float(endur_arr.max()) * 1.1))
    ax2.set_xlabel("Forward Speed (m/s)", color="#e2e8f0")
    ax2.set_ylabel("Mission Runtime (min)", color="#e2e8f0")
    ax2.set_title(f"Endurance vs Speed ({endur_cruise_min:.0f} min @ {cruise_v:.1f} m/s, {p_cruise:.0f} W)", color="#f8fafc", fontsize=9.8, fontweight="bold")
    ax2.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8)

    fig.tight_layout()
    fig.savefig(plot_drag, facecolor=fig.get_facecolor())
    plt.close(fig)

    st_drag = Status.PASS if (v_max_tot >= cruise_v * 1.5 and endur_cruise_min >= req_endur) else Status.MARGINAL
    if st_drag == Status.PASS and culprits_drag:
        st_drag = Status.WARN

    ext_note = f" + plugins {dyn['loaded_force_plugins']}" if dyn["loaded_force_plugins"] else " (untethered bare hull)"
    card_drag = GradeCard(
        check_id="rov.hydrodynamics_drag",
        title="6-DOF Hydrodynamic Drag, Advance-Ratio Speed & Cavitation Audit",
        discipline="fluids",
        tier=Tier.T1_LIVE_GEOM,
        status=st_drag,
        summary=(
            f"Fossen + advance-ratio + {i_bus_limit:.0f}A bus model{ext_note}: top speed={v_max_tot:.2f} m/s ({v_max_tot*1.944:.1f} kt; "
            f"bare={v_max_bare:.2f} m/s), cruise @ {cruise_v:.1f} m/s draws {p_cruise:.0f} W -> {endur_cruise_min:.0f} min; tip={v_tip:.1f} m/s."
        ),
        solver="env.rov_hydrodynamics",
        margin=round((endur_cruise_min - req_endur) / max(req_endur, 1.0), 2),
        confidence_note="Advance-ratio T(v) + bus power ceiling (eta=0.52) + cavitation number sigma. Refine Cd via Tier-2 OpenFOAM or 1:3 tow coupon.",
        metrics=[
            Metric("Top Speed (With Force Plugins)", round(v_max_tot, 2), "m/s", f"({v_max_tot*1.944:.1f} kt)"),
            Metric("Top Speed (Bare Hull @ Bus Cap)", round(v_max_bare, 2), "m/s", f"({v_max_bare*1.944:.1f} kt)"),
            Metric("Zero-Thrust Pitch Speed", dyn["propulsion"]["zero_thrust_pitch_speed_mps"], "m/s", f"@{dyn['propulsion']['loaded_rpm']:.0f} RPM"),
            Metric("Prop Tip Speed / Cavitation σ(2m)", f"{v_tip:.1f} m/s / σ={sigma_shallow:.2f}", "", "<= 24 m/s @ 2m", status=Status.WARN if v_tip > 25.0 else Status.PASS),
            Metric("Cruise Electrical Power", round(p_cruise, 0), "W", f"@{cruise_v:.1f} m/s"),
            Metric("Cruise Endurance (80% DoD)", round(endur_cruise_min, 1), "min", f">= {req_endur:.0f} min", round((endur_cruise_min - req_endur) / max(req_endur, 1.0), 2), Status.PASS if endur_cruise_min >= req_endur else Status.MARGINAL),
        ],
        culprits=culprits_drag,
        artifacts=[ArtifactRef("Speed-Dependent Thrust, Drag & Endurance Curves", str(plot_drag), "image")],
    )

    return [card_ctrl, card_drag]
