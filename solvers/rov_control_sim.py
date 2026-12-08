"""6-DOF Fossen Underwater ROV Dynamics, Automated Mission Grader & Live 3D PC Pilot Simulator.

Single shared physics kernel (`FossenROVSimulator`) powers:
  1. Automated 6-Mission CDR Grader (`rov.closed_loop_missions` -> dashboard PNG + 3D replay GIF)
  2. Live 60 Hz Interactive 3D PC Pilot Cockpit (`env-pilot` via HTTP + WebSocket; keyboard + gamepad)
  3. Optional ArduPilot UDP JSON SITL/HITL Bridge (`--ardupilot-udp 9002`) so the exact same plant
     accepts ArduSub SITL or a physical bench Lucid H7 flight controller in Gate-2 HITL!
"""

from __future__ import annotations

import asyncio
import http.server
import io
import json
import math
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import webbrowser

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image
import websockets

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.rov_hydrodynamics import (
    build_dynamics_model,
    compute_effective_thrust_and_power,
    load_project_force_plugins,
)
from solvers.software_stack_audit import audit_software_observability


# ==============================================================================
# 1. Quaternion & Attitude Helpers (Marine FRD <-> World NED)
# ==============================================================================

def _quat_normalize(q: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(q))
    return q / max(n, 1e-12)


def _quat_to_rotmat(q: np.ndarray) -> np.ndarray:
    """Rotation matrix R (Body FRD -> World NED) from unit quaternion [w, x, y, z]."""
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z),     2 * (x * z + w * y)],
        [2 * (x * y + w * z),     1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y),     2 * (y * z + w * x),     1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)


def _quat_to_euler(q: np.ndarray) -> Tuple[float, float, float]:
    """Return (roll, pitch, yaw) in radians (ZYX aerospace/marine sequence)."""
    w, x, y, z = q
    sinr = 2.0 * (w * x + y * z)
    cosr = 1.0 - 2.0 * (x * x + y * y)
    roll = math.atan2(sinr, cosr)

    sinp = max(-1.0, min(1.0, 2.0 * (w * y - z * x)))
    pitch = math.asin(sinp)

    siny = 2.0 * (w * z + x * y)
    cosy = 1.0 - 2.0 * (y * y + z * z)
    yaw = math.atan2(siny, cosy)
    return roll, pitch, yaw


def _quat_deriv(q: np.ndarray, omega: np.ndarray) -> np.ndarray:
    w, x, y, z = q
    p, qy, r = omega
    return 0.5 * np.array([
        -x * p - y * qy - z * r,
         w * p + y * r  - z * qy,
         w * qy - x * r + z * p,
         w * r + x * qy - y * p,
    ], dtype=np.float64)


def _wrap_pi(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


# ==============================================================================
# 2. Shared 6-DOF Fossen Underwater Physics Engine
# ==============================================================================

class FossenROVSimulator:
    """Real-time RK4 6-DOF marine rigid-body + Fossen hydrodynamics + advance-ratio propulsion simulator."""

    def __init__(
        self,
        dyn: Dict[str, Any],
        force_plugins: Optional[List[Any]] = None,
        observable_states: Optional[Set[str]] = None,
    ) -> None:
        self.dyn = dyn
        self.force_plugins: List[Any] = list(force_plugins or [])
        # When `observable_states` is provided, the autopilot strictly obeys real physical sensor observability!
        self.observable_states: Optional[Set[str]] = set(observable_states) if observable_states is not None else None
        self.m = float(dyn["mass_kg"])
        self.g = float(dyn["gravity_m_s2"])
        self.rho = float(dyn["water_density_kg_m3"])
        self.vol = float(dyn["displaced_volume_m3"])
        self.B_buoy = float(dyn["buoyancy_N"])
        self.W_grav = float(dyn["weight_N"])
        self.r_cb = np.asarray(dyn["r_cb_rel_cg_frd_m"], dtype=np.float64)

        I_rb = np.asarray(dyn["inertia_diag_kg_m2"], dtype=np.float64)
        M_rb = np.array([self.m, self.m, self.m, I_rb[0], I_rb[1], I_rb[2]], dtype=np.float64)
        M_a = np.asarray(dyn["added_mass_diag"], dtype=np.float64)
        self.M_diag = M_rb + M_a
        self.M_inv = 1.0 / self.M_diag
        self.D_lin = np.asarray(dyn["linear_drag_diag"], dtype=np.float64)
        self.D_quad = np.asarray(dyn["quad_drag_diag"], dtype=np.float64)

        # Thrusters & allocation
        self.thrusters = dyn["thrusters"]
        self.n_t = len(self.thrusters)
        self.B = np.asarray(dyn["allocation_B"], dtype=np.float64)
        self.max_fwd = np.array([t["max_fwd_N"] for t in self.thrusters], dtype=np.float64)
        self.max_rev = np.array([t["max_rev_N"] for t in self.thrusters], dtype=np.float64)
        self.max_a = np.array([t["max_a"] for t in self.thrusters], dtype=np.float64)
        self.tau_lag = np.array([t["tau_lag_s"] for t in self.thrusters], dtype=np.float64)

        # Pseudoinverse for 4-DOF / 6-DOF wrench allocation (weights only actuated rows)
        row_mask = np.linalg.norm(self.B, axis=1) > 1e-4
        self.B_act_idx = np.where(row_mask)[0]
        self.B_pinv_act = np.linalg.pinv(self.B[self.B_act_idx, :])

        # Propulsion & battery parameters (advance-ratio + bus fuse current cap)
        prop = dyn.get("propulsion", {})
        self.v_pitch = float(prop.get("zero_thrust_pitch_speed_mps", 10.5))
        self.eta_tot = float(prop.get("propulsive_eff", 0.52))
        self.v_i0 = float(prop.get("bollard_induced_vel_mps", 2.1))
        batt = dyn["battery"]
        self.v_nom = float(batt["nominal_v"])
        self.cap_ah = float(batt["capacity_ah"])
        self.esr = float(batt["esr_ohm"])
        self.p_avionics = float(batt["avionics_power_w"])
        self.bus_current_limit_a = float(batt.get("bus_current_limit_a", 95.0))

        # Hydrodynamic aft-shroud & tailboom weathervane lift stabilization (opposes Munk moment (M_z - M_x)*u*w!)
        # 4x Kort nozzles + aft tailboom + dorsal/ventral fins behind CG yield positive static stability margin.
        munk_pitch = max(0.0, self.M_diag[2] - self.M_diag[0])
        munk_yaw = max(0.0, self.M_diag[1] - self.M_diag[0])
        self.c_fin_pitch = float(dyn.get("propulsion", {}).get("c_fin_pitch", munk_pitch * 1.45 + 4.0))
        self.c_fin_yaw = float(dyn.get("propulsion", {}).get("c_fin_yaw", munk_yaw * 1.45 + 4.0))

        self.reset()

    def reset(self, depth_m: float = 2.0, yaw_rad: float = 0.0) -> None:
        self.t = 0.0
        self.pos = np.array([0.0, 0.0, depth_m], dtype=np.float64)  # NED (Z=depth down)
        cy, sy = math.cos(0.5 * yaw_rad), math.sin(0.5 * yaw_rad)
        self.quat = np.array([cy, 0.0, 0.0, sy], dtype=np.float64)
        self.nu = np.zeros(6, dtype=np.float64)                       # [u, v, w, p, q, r]
        self.thrust_act = np.zeros(self.n_t, dtype=np.float64)
        self.thrust_cmd = np.zeros(self.n_t, dtype=np.float64)
        self.thruster_health = np.ones(self.n_t, dtype=np.float64)    # 1.0=OK, 0.0=killed
        self.bilge_leak = False
        self.v_current_ned = np.zeros(3, dtype=np.float64)
        self.soc = 1.0
        self.ah_used = 0.0
        self.pack_v = self.v_nom * 1.08   # ~48.0V charged
        self.pack_a = self.p_avionics / self.pack_v
        self.pack_w = self.p_avionics
        self.depth_int = 0.0
        self.last_accel_body = np.array([0.0, 0.0, -self.g], dtype=np.float64)

    def can_observe(self, state_name: str) -> bool:
        """True if no sensor whitelist was supplied, or if a compatible BOM sensor observes `state_name`."""
        return self.observable_states is None or (state_name in self.observable_states)

    def allocate_wrench(self, desired_wrench: np.ndarray) -> np.ndarray:
        """Map desired 6-DOF body wrench [Fx,Fy,Fz,Tx,Ty,Tz] -> saturated thruster forces (N)."""
        if self.bilge_leak and self.can_observe("bilge_leak_flag"):
            return np.zeros(self.n_t, dtype=np.float64)
        w_act = desired_wrench[self.B_act_idx]
        # Only engage fault-aware N-1 thruster reallocation if the BOM actually observes motor telemetry!
        if np.all(self.thruster_health > 0.5) or not self.can_observe("motor_rpm_telem"):
            raw_t = self.B_pinv_act @ w_act
        else:
            # Degraded N-1 mode: prioritize Surge, Pitch, Yaw over Roll so hydrostatic BG stays upright
            weights = np.array([1.0, 1.0, 1.0, 0.15, 2.0, 2.0])[self.B_act_idx]
            W = np.diag(weights)
            B_eff = (W @ self.B[self.B_act_idx, :]) * self.thruster_health[None, :]
            raw_t = np.linalg.pinv(B_eff, rcond=1e-2) @ (W @ w_act)
            raw_t *= self.thruster_health
        return np.clip(raw_t, -self.max_rev, self.max_fwd)

    def compute_autopilot_wrench(
        self,
        *,
        mode: str = "STABILIZE",
        surge_cmd: float = 0.0,
        pitch_cmd: float = 0.0,
        yaw_cmd: float = 0.0,
        roll_cmd: float = 0.0,
        target_depth_m: Optional[float] = None,
        target_yaw_rad: Optional[float] = None,
        dt: float = 0.02,
    ) -> np.ndarray:
        """Compute body-frame control wrench for MANUAL, STABILIZE, or DEPTH_CRUISE modes."""
        roll, pitch, yaw = _quat_to_euler(self.quat)
        u, v, w, p, q, r = self.nu
        fx_max = float(np.sum(self.max_fwd))
        w_des = np.zeros(6, dtype=np.float64)

        if mode == "MANUAL":
            w_des[0] = surge_cmd * fx_max * 0.85
            w_des[3] = roll_cmd * 4.5
            w_des[4] = pitch_cmd * 10.0
            w_des[5] = yaw_cmd * 10.0
            return w_des

        # Target attitude & rates
        if mode == "DEPTH_CRUISE" and target_depth_m is not None:
            if self.can_observe("water_depth_m"):
                z_meas = float(self.pos[2])
                z_err = target_depth_m - z_meas
                self.depth_int = float(np.clip(self.depth_int + z_err * dt, -6.0, 6.0))
                theta_ref = float(np.clip(-0.24 * z_err - 0.05 * self.depth_int + 0.08 * w, math.radians(-42.0), math.radians(42.0)))
                min_dive_surge = min(0.28, 0.08 * abs(z_err))
                surge_eff = max(surge_cmd, min_dive_surge) if abs(z_err) > 0.25 else surge_cmd
            else:
                # NO wet depth sensor (sealed internal baro cannot read water depth!) -> cannot close depth loop!
                theta_ref = 0.0
                surge_eff = surge_cmd
            phi_ref = 0.0
            w_des[0] = surge_eff * fx_max * 0.90
        else:
            # STABILIZE: sticks command target pitch (±52 deg), roll (±40 deg), yaw rate (±90 deg/s)
            theta_ref = pitch_cmd * math.radians(52.0)
            phi_ref = roll_cmd * math.radians(40.0)
            w_des[0] = surge_cmd * fx_max * 0.95

        # PD Attitude Stabilization (scaled cleanly for high-authority thrusters & high-speed fin damping)
        w_des[3] = 14.0 * (phi_ref - roll) - 5.0 * p
        w_des[4] = 30.0 * (theta_ref - pitch) - 11.0 * q

        if target_yaw_rad is not None:
            yaw_err = _wrap_pi(target_yaw_rad - yaw)
            w_des[5] = 26.0 * yaw_err - 9.5 * r
        else:
            r_ref = yaw_cmd * math.radians(95.0)
            w_des[5] = 14.0 * (r_ref - r)

        return w_des

    def _body_accel(self, pos: np.ndarray, quat: np.ndarray, nu: np.ndarray, thrust: np.ndarray) -> np.ndarray:
        R = _quat_to_rotmat(quat)
        u, v, w, p, q, r = nu
        v_body = nu[:3]
        omega = nu[3:]

        # Water surface submersion fraction (smooth float at z=0)
        subm = float(np.clip((pos[2] + 0.17) / 0.34, 0.0, 1.0))

        # Gravity + Buoyancy in body FRD
        f_g = R.T @ np.array([0.0, 0.0, self.W_grav])
        f_b = R.T @ np.array([0.0, 0.0, -subm * self.B_buoy])
        tau_b = np.cross(self.r_cb, f_b)
        tau_hydro = np.concatenate([f_g + f_b, tau_b])

        # Relative velocity wrt ambient water current
        v_curr_body = R.T @ self.v_current_ned
        nu_rel = nu.copy()
        nu_rel[:3] -= v_curr_body

        # Fossen linear + quadratic drag
        tau_drag = -(self.D_lin * nu_rel + self.D_quad * np.abs(nu_rel) * nu_rel)
        # Slender-body/tailboom aerodynamic-like fin restoring moments in forward flight
        tau_drag[4] += -self.c_fin_pitch * nu_rel[0] * nu_rel[2]
        tau_drag[5] += +self.c_fin_yaw * nu_rel[0] * nu_rel[1]

        # Optional project-local external force plugins (e.g., Squid tether model in Squid/sim/)
        tau_ext = np.zeros(6, dtype=np.float64)
        for plugin in self.force_plugins:
            if hasattr(plugin, "compute_body_wrench"):
                tau_ext += np.asarray(plugin.compute_body_wrench(pos, R, nu_rel, self), dtype=np.float64)

        # Rigid-body + added-mass Coriolis coupling
        p_lin = self.M_diag[:3] * v_body
        p_ang = self.M_diag[3:] * omega
        tau_cor = np.concatenate([-np.cross(omega, p_lin), -np.cross(omega, p_ang) - np.cross(v_body, p_lin)])

        # Thruster wrench
        tau_thr = self.B @ thrust

        tau_tot = tau_thr + tau_hydro + tau_drag + tau_ext + tau_cor
        return self.M_inv * tau_tot

    def step(self, thrust_cmd_N: np.ndarray, dt: float = 0.02) -> None:
        """Advance physics by `dt` seconds with advance-ratio roll-off, bus current cap & RK4."""
        # 1. Raw command & bilge-leak cutoff (ONLY automatic if a physical leak sensor exists!)
        raw_cmd = np.clip(thrust_cmd_N, -self.max_rev, self.max_fwd) * self.thruster_health
        if self.bilge_leak and self.can_observe("bilge_leak_flag"):
            raw_cmd[:] = 0.0

        # 1. Advance-ratio forward-speed thrust roll-off (propellers lose thrust as u -> v_pitch)
        u_fwd = max(0.0, float(self.nu[0]))
        pitch_factor = max(0.05, 1.0 - u_fwd / max(self.v_pitch, 1.0))
        scaled_cmd = np.where(raw_cmd > 0.0, raw_cmd * pitch_factor, raw_cmd)

        # 2. Electrical bus fuse / AM32 current cap (enforces P_elec <= V_oc * bus_current_limit_a)
        v_oc = 39.6 + 10.8 * self.soc
        v_eff = u_fwd + self.v_i0 * math.exp(-u_fwd / max(self.v_i0, 0.5))
        p_req = float(np.sum(np.abs(scaled_cmd))) * v_eff / max(self.eta_tot, 0.1)
        p_cap = v_oc * self.bus_current_limit_a
        if p_req > p_cap and p_req > 1e-6:
            scaled_cmd = scaled_cmd * (p_cap / p_req)

        self.thrust_cmd = scaled_cmd

        # First-order thruster spool lag
        alpha = np.clip(dt / np.maximum(self.tau_lag, 1e-3), 0.0, 1.0)
        self.thrust_act += alpha * (self.thrust_cmd - self.thrust_act)

        # RK4 integration of (pos, quat, nu)
        def deriv(pos_s: np.ndarray, q_s: np.ndarray, nu_s: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
            qn = _quat_normalize(q_s)
            R = _quat_to_rotmat(qn)
            dpos = R @ nu_s[:3]
            dq = _quat_deriv(qn, nu_s[3:])
            dnu = self._body_accel(pos_s, qn, nu_s, self.thrust_act)
            return dpos, dq, dnu

        k1_p, k1_q, k1_n = deriv(self.pos, self.quat, self.nu)
        k2_p, k2_q, k2_n = deriv(self.pos + 0.5 * dt * k1_p, self.quat + 0.5 * dt * k1_q, self.nu + 0.5 * dt * k1_n)
        k3_p, k3_q, k3_n = deriv(self.pos + 0.5 * dt * k2_p, self.quat + 0.5 * dt * k2_q, self.nu + 0.5 * dt * k2_n)
        k4_p, k4_q, k4_n = deriv(self.pos + dt * k3_p, self.quat + dt * k3_q, self.nu + dt * k3_n)

        self.pos += (dt / 6.0) * (k1_p + 2 * k2_p + 2 * k3_p + k4_p)
        self.quat = _quat_normalize(self.quat + (dt / 6.0) * (k1_q + 2 * k2_q + 2 * k3_q + k4_q))
        self.nu += (dt / 6.0) * (k1_n + 2 * k2_n + 2 * k3_n + k4_n)
        self.last_accel_body = k1_n[:3] - (_quat_to_rotmat(self.quat).T @ np.array([0.0, 0.0, self.g]))

        # Surface clamp (cannot fly out of water)
        if self.pos[2] < -0.05:
            self.pos[2] = -0.05
            R = _quat_to_rotmat(self.quat)
            v_w = R @ self.nu[:3]
            if v_w[2] < 0.0:
                v_w[2] = 0.0
                self.nu[:3] = R.T @ v_w

        # Coupled 12S battery & harness power flow update (consistent with P = T * v_eff / eta_tot)
        p_motors_w = float(np.sum(np.abs(self.thrust_act))) * v_eff / max(self.eta_tot, 0.1)
        i_motors = p_motors_w / max(v_oc, 30.0)
        i_av = self.p_avionics / max(v_oc, 30.0)
        self.pack_a = min(self.bus_current_limit_a + i_av, i_motors + i_av)
        self.pack_v = max(30.0, v_oc - self.pack_a * self.esr)
        self.pack_w = self.pack_v * self.pack_a
        self.ah_used += self.pack_a * (dt / 3600.0)
        self.soc = float(np.clip(1.0 - self.ah_used / self.cap_ah, 0.0, 1.0))
        self.t += dt

    def telemetry_dict(self) -> Dict[str, Any]:
        roll, pitch, yaw = _quat_to_euler(self.quat)
        speed = float(np.linalg.norm(self.nu[:3]))
        return {
            "t": round(self.t, 3),
            "pos_ned": [round(float(x), 3) for x in self.pos],
            "quat": [round(float(x), 5) for x in self.quat],
            "euler_deg": [round(math.degrees(roll), 2), round(math.degrees(pitch), 2), round(math.degrees(yaw), 2)],
            "vel_body": [round(float(x), 3) for x in self.nu[:3]],
            "omega_dps": [round(math.degrees(float(x)), 2) for x in self.nu[3:]],
            "speed_mps": round(speed, 2),
            "depth_m": round(float(self.pos[2]), 2),
            "thrusters_N": [round(float(x), 2) for x in self.thrust_act],
            "thruster_health": [int(x > 0.5) for x in self.thruster_health],
            "bilge_leak": self.bilge_leak,
            "pack_v": round(self.pack_v, 2),
            "pack_a": round(self.pack_a, 1),
            "pack_w": round(self.pack_w, 0),
            "soc_pct": round(self.soc * 100.0, 1),
            "current_ned": [round(float(x), 2) for x in self.v_current_ned],
            "has_tether": any("tether" in getattr(p, "name", "").lower() for p in self.force_plugins),
        }


# ==============================================================================
# 3. Automated 6-Mission CDR Grader + Animated 3D Replay GIF
# ==============================================================================

def _run_automated_missions(
    dyn: Dict[str, Any],
    out_dir: Path,
    force_plugins: Optional[List[Any]] = None,
    observable_states: Optional[Set[str]] = None,
) -> Tuple[Dict[str, Any], Path, Path]:
    dt = 0.02
    sim = FossenROVSimulator(dyn, force_plugins=force_plugins, observable_states=observable_states)

    # --- M1: Top-Speed Surge & Pack Sag (full 100% throttle under bus current cap) ---
    sim.reset(depth_m=5.0)
    m1_t, m1_u, m1_v, m1_a = [], [], [], []
    for _ in range(int(14.0 / dt)):
        w = sim.compute_autopilot_wrench(mode="DEPTH_CRUISE", surge_cmd=1.25, target_depth_m=5.0, target_yaw_rad=0.0, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        m1_t.append(sim.t); m1_u.append(sim.nu[0]); m1_v.append(sim.pack_v); m1_a.append(sim.pack_a)
    m1_vmax = max(m1_u)
    m1_vmin = min(m1_v)

    # --- M2: Depth Dive Step (1m -> 12m) & Level Hold ---
    sim.reset(depth_m=1.0)
    m2_t, m2_z, m2_pitch, m2_u = [], [], [], []
    m2_traj = []
    for _ in range(int(24.0 / dt)):
        w = sim.compute_autopilot_wrench(mode="DEPTH_CRUISE", surge_cmd=0.22, target_depth_m=12.0, target_yaw_rad=0.0, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        _, pit, _ = _quat_to_euler(sim.quat)
        m2_t.append(sim.t); m2_z.append(sim.pos[2]); m2_pitch.append(math.degrees(pit)); m2_u.append(sim.nu[0])
        if len(m2_t) % 10 == 0:
            m2_traj.append((sim.t, sim.pos.copy(), sim.quat.copy(), sim.thrust_act.copy(), "M2: Dive 1m->12m"))
    m2_final_err = abs(m2_z[-1] - 12.0)
    m2_overshoot = max(0.0, max(m2_z) - 12.0)

    # --- M3: 90-deg Yaw Turn Maneuver ---
    sim.reset(depth_m=6.0, yaw_rad=0.0)
    m3_t, m3_yaw, m3_roll, m3_xy = [], [], [], []
    for _ in range(int(14.0 / dt)):
        w = sim.compute_autopilot_wrench(mode="DEPTH_CRUISE", surge_cmd=0.20, target_depth_m=6.0, target_yaw_rad=math.pi / 2.0, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        rl, _, yw = _quat_to_euler(sim.quat)
        m3_t.append(sim.t); m3_yaw.append(math.degrees(yw)); m3_roll.append(math.degrees(rl)); m3_xy.append((sim.pos[0], sim.pos[1]))
    m3_final_err = abs(_wrap_pi(math.radians(m3_yaw[-1]) - math.pi / 2.0)) * 180.0 / math.pi
    m3_max_roll = max(abs(r) for r in m3_roll)

    # --- M4: 0.75 m/s (1.5 kt) Cross-Current Tracking ---
    # Strictly respect observability: ONLY use lateral position feedback if DVL/position sensor is present!
    has_dvl = sim.can_observe("velocity_xy_body") or sim.can_observe("position_xy_ned")
    sim.reset(depth_m=8.0, yaw_rad=0.0)
    sim.v_current_ned = np.array([0.0, 0.75, 0.0])  # 1.5 knot starboard cross-current!
    m4_t, m4_y, m4_yaw = [], [], []
    for _ in range(int(18.0 / dt)):
        yaw_crab = float(np.clip(-0.18 * sim.pos[1], math.radians(-38.0), math.radians(38.0))) if has_dvl else 0.0
        w = sim.compute_autopilot_wrench(mode="DEPTH_CRUISE", surge_cmd=0.25, target_depth_m=8.0, target_yaw_rad=yaw_crab, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        _, _, yw = _quat_to_euler(sim.quat)
        m4_t.append(sim.t); m4_y.append(sim.pos[1]); m4_yaw.append(math.degrees(yw))
    m4_max_drift = max(abs(y) for y in m4_y)

    # --- M5: Single-Thruster-Out (T1_UR Killed @ 10m Depth) Recovery ---
    sim.reset(depth_m=10.0, yaw_rad=0.0)
    sim.thruster_health[0] = 0.0  # Kill T1_UR!
    m5_t, m5_z, m5_roll = [], [], []
    m5_traj = []
    for _ in range(int(24.0 / dt)):
        w = sim.compute_autopilot_wrench(mode="DEPTH_CRUISE", surge_cmd=0.16, target_depth_m=0.2, target_yaw_rad=0.0, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        rl, _, _ = _quat_to_euler(sim.quat)
        m5_t.append(sim.t); m5_z.append(sim.pos[2]); m5_roll.append(math.degrees(rl))
        if len(m5_t) % 10 == 0:
            m5_traj.append((sim.t, sim.pos.copy(), sim.quat.copy(), sim.thrust_act.copy(), "M5: T1-Out Surface Recovery"))
    m5_surfaced = m5_z[-1] < 1.2
    m5_max_roll = max(abs(r) for r in m5_roll)

    # --- M6: Bilge-Leak Emergency Thruster Cutoff & Passive Upright Float-Up (90s window) ---
    sim.reset(depth_m=10.0, yaw_rad=0.0)
    # Give initial disturbed roll + forward motion when leak triggers
    sim.nu[0] = 1.5
    sim.nu[3] = 0.4
    sim.bilge_leak = True
    m6_t, m6_z, m6_roll = [], [], []
    m6_surface_time = 90.0
    for _ in range(int(90.0 / dt)):
        sim.step(np.zeros(sim.n_t), dt)
        rl, _, _ = _quat_to_euler(sim.quat)
        m6_t.append(sim.t); m6_z.append(sim.pos[2]); m6_roll.append(math.degrees(rl))
        if sim.pos[2] < 0.8 and m6_surface_time == 90.0:
            m6_surface_time = sim.t
    m6_surfaced = m6_z[-1] < 0.8
    m6_upright = abs(m6_roll[-1]) < 5.0

    summary = {
        "depth_sensor_observable": bool(sim.can_observe("water_depth_m")),
        "dvl_observable": bool(has_dvl),
        "motor_telem_observable": bool(sim.can_observe("motor_rpm_telem")),
        "leak_sensor_observable": bool(sim.can_observe("bilge_leak_flag")),
        "m1_top_speed_mps": round(float(m1_vmax), 2),
        "m1_min_pack_v": round(float(m1_vmin), 2),
        "m2_depth_final_err_m": round(float(m2_final_err), 2),
        "m2_depth_overshoot_m": round(float(m2_overshoot), 2),
        "m3_yaw90_err_deg": round(float(m3_final_err), 1),
        "m3_max_roll_deg": round(float(m3_max_roll), 1),
        "m4_cross_current_max_drift_m": round(float(m4_max_drift), 2),
        "m5_thruster_out_surfaced": bool(m5_surfaced),
        "m5_thruster_out_final_depth_m": round(float(m5_z[-1]), 2),
        "m5_thruster_out_max_roll_deg": round(float(m5_max_roll), 1),
        "m6_leak_passive_surfaced": bool(m6_surfaced),
        "m6_leak_final_depth_m": round(float(m6_z[-1]), 2),
        "m6_leak_surface_time_s": round(float(m6_surface_time), 1),
        "m6_leak_upright": bool(m6_upright),
    }

    # --- Render 6-Panel Telemetry Dashboard PNG ---
    dash_path = out_dir / "rov_missions_dashboard.png"
    fig, axes = plt.subplots(2, 3, figsize=(14.0, 7.8), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    for ax in axes.flat:
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=8)
        for sp in ax.spines.values():
            sp.set_color("#334155")
        ax.grid(True, color="#334155", alpha=0.4)

    # M1
    ax = axes[0, 0]
    ax.plot(m1_t, m1_u, color="#38bdf8", lw=2.0, label=f"Surge ({m1_vmax:.2f} m/s)")
    ax_r = ax.twinx()
    ax_r.plot(m1_t, m1_v, color="#f59e0b", lw=1.6, ls="--", label=f"Pack V (min {m1_vmin:.1f}V)")
    ax_r.tick_params(colors="#fbbf24", labelsize=8)
    ax.set_title("M1: Full-Throttle Surge & 12S Voltage Sag", color="#f8fafc", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#e2e8f0"); ax.set_ylabel("Speed (m/s)", color="#38bdf8")

    # M2
    ax = axes[0, 1]
    ax.plot(m2_t, m2_z, color="#22c55e", lw=2.2, label="Depth (m)")
    ax.axhline(12.0, color="#ef4444", ls="--", lw=1.2, label="Target 12m")
    ax.invert_yaxis()
    ax.set_title(f"M2: Pitch-to-Dive 1m->12m (err={m2_final_err:.2f}m)", color="#f8fafc", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#e2e8f0"); ax.set_ylabel("Depth (m)", color="#e2e8f0")
    ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5)

    # M3
    ax = axes[0, 2]
    ax.plot(m3_t, m3_yaw, color="#a78bfa", lw=2.2, label="Yaw (deg)")
    ax.plot(m3_t, m3_roll, color="#38bdf8", lw=1.4, ls="--", label=f"Roll (max {m3_max_roll:.1f}°)")
    ax.axhline(90.0, color="#22c55e", ls=":", lw=1.2)
    ax.set_title(f"M3: 90° Turn Maneuver (err={m3_final_err:.1f}°)", color="#f8fafc", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#e2e8f0"); ax.set_ylabel("Angle (deg)", color="#e2e8f0")
    ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5)

    # M4
    ax = axes[1, 0]
    ax.plot(m4_t, m4_y, color="#f97316", lw=2.2, label=f"Cross-track Y (max {m4_max_drift:.2f}m)")
    ax.axhline(0.0, color="#22c55e", ls=":", lw=1.2)
    ax.set_title("M4: 1.5 kt (0.75 m/s) Cross-Current Crab Hold", color="#f8fafc", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#e2e8f0"); ax.set_ylabel("Lateral Offset (m)", color="#e2e8f0")
    ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5)

    # M5
    ax = axes[1, 1]
    ax.plot(m5_t, m5_z, color="#ef4444", lw=2.2, label=f"Depth (end {m5_z[-1]:.2f}m)")
    ax.axhline(0.2, color="#22c55e", ls="--", lw=1.2, label="Surface Safe")
    ax.invert_yaxis()
    ax.set_title(f"M5: Thruster T1-Out Recovery (max roll {m5_max_roll:.0f}°)", color="#f8fafc", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#e2e8f0"); ax.set_ylabel("Depth (m)", color="#e2e8f0")
    ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5)

    # M6
    ax = axes[1, 2]
    ax.plot(m6_t, m6_z, color="#38bdf8", lw=2.2, label=f"Passive Depth (end {m6_z[-1]:.2f}m)")
    ax.axhline(0.0, color="#22c55e", ls="--", lw=1.2, label="Waterline")
    ax.invert_yaxis()
    ax.set_title("M6: Bilge-Leak Cutoff Passive Buoyant Surface", color="#f8fafc", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#e2e8f0"); ax.set_ylabel("Depth (m)", color="#e2e8f0")
    ax.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5)

    fig.tight_layout()
    fig.savefig(dash_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    # --- Render Compact 3D Animated Swim Replay GIF ---
    gif_path = out_dir / "rov_mission_replay.gif"
    frames: List[Image.Image] = []
    # Combine M2 Dive + M5 Thruster-Out Recovery keyframes (~45 frames @ 12 fps)
    all_kf = m2_traj[::3] + m5_traj[::3]
    xs_m2 = [k[1][0] for k in m2_traj]
    zs_m2 = [k[1][2] for k in m2_traj]
    xs_m5 = [k[1][0] for k in m5_traj]
    zs_m5 = [k[1][2] for k in m5_traj]

    for kf_idx, (t_s, pos, quat, thr, phase) in enumerate(all_kf):
        fig_f = plt.figure(figsize=(7.6, 4.3), dpi=105)
        fig_f.patch.set_facecolor("#0b1120")
        ax_f = fig_f.add_subplot(111)
        ax_f.set_facecolor("#082f49")
        for sp in ax_f.spines.values():
            sp.set_color("#1e3a5f")
        ax_f.tick_params(colors="#cbd5e1", labelsize=8)

        is_m2 = "M2" in phase
        tx = xs_m2 if is_m2 else xs_m5
        tz = zs_m2 if is_m2 else zs_m5
        ax_f.axhline(0.0, color="#38bdf8", lw=2.2, label="Water Surface (0m)")
        if is_m2:
            ax_f.axhline(12.0, color="#22c55e", ls="--", lw=1.2, label="Target Depth (12m)")
        ax_f.plot(tx, tz, color="#7dd3fc", lw=1.5, alpha=0.55, ls="--")

        # Draw oriented ROV silhouette + 4 thruster vectors in X-Z side plane
        R = _quat_to_rotmat(quat)
        body_pts = np.array([
            [+0.48, 0.0,  0.00],   # Nose dome
            [+0.15, 0.0, -0.15],   # Dorsal cowl
            [-0.45, 0.0, -0.06],   # Tailboom top
            [-0.55, 0.0,  0.00],   # Tail tip
            [-0.45, 0.0, +0.08],   # Tailboom bottom
            [+0.15, 0.0, +0.13],   # Ventral keel
            [+0.48, 0.0,  0.00],
        ]) * 2.2  # Slight visual scale so hull attitude reads clearly at 30m arena view
        world_pts = (body_pts @ R.T) + pos
        ax_f.fill(world_pts[:, 0], world_pts[:, 2], color="#e2e8f0", edgecolor="#38bdf8", lw=1.6, zorder=5)

        # Draw thrust plume vector aft of ROV
        fwd_w = R @ np.array([-1.0, 0.0, 0.0])
        thr_max_tot = max(float(np.sum(sim.max_fwd)), 1.0)
        thr_mag = float(np.sum(np.maximum(0.0, thr))) / thr_max_tot
        plume_end = pos + fwd_w * (1.0 + 3.8 * thr_mag)
        ax_f.plot([pos[0], plume_end[0]], [pos[2], plume_end[2]], color="#f97316", lw=4.5, alpha=0.85, zorder=4)

        rl, pit, yw = _quat_to_euler(quat)
        ax_f.set_xlim(min(tx) - 3.0, max(tx) + 4.0)
        ax_f.set_ylim(14.5, -1.2)
        ax_f.set_xlabel("Horizontal Distance X (m)", color="#e2e8f0")
        ax_f.set_ylabel("Depth Z (m)", color="#e2e8f0")
        ax_f.set_title(
            f"{phase}  |  t={t_s:4.1f}s  |  Depth={pos[2]:4.1f}m  |  Pitch={math.degrees(pit):+5.1f}°  |  Thrust={np.sum(thr):5.0f} N",
            color="#f8fafc", fontsize=9.2, fontweight="bold",
        )
        ax_f.grid(True, color="#0c4a6e", alpha=0.6)
        fig_f.tight_layout()
        buf = io.BytesIO()
        fig_f.savefig(buf, format="png", facecolor=fig_f.get_facecolor())
        plt.close(fig_f)
        buf.seek(0)
        frames.append(Image.open(buf).convert("P", palette=Image.Palette.ADAPTIVE))

    if frames:
        frames[0].save(gif_path, save_all=True, append_images=frames[1:], duration=95, loop=0)

    return summary, dash_path, gif_path


@REGISTRY.register(
    solver_id="rov_control_sim",
    check_ids=["rov.closed_loop_missions"],
    tier=Tier.T2_HEAVY_SIM,
    description="Runs 6 automated 6-DOF closed-loop underwater missions (dive, turn, current, thruster fault, leak surface).",
)
def run_rov_missions(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    if design.domain != "rov" or not design.fluids:
        return []

    dyn = build_dynamics_model(design)
    plugins = load_project_force_plugins(design)
    sw_audit = audit_software_observability(design)
    obs_states = sw_audit["observable_states"] if sw_audit.get("configured") else None
    summary, dash_path, gif_path = _run_automated_missions(dyn, out_dir, force_plugins=plugins, observable_states=obs_states)

    req_cruise = float(design.requirements.get("min_cruise_speed_mps", 1.5))
    culprits: List[Culprit] = []
    if not summary["depth_sensor_observable"]:
        culprits.append(
            Culprit(
                "M2_Depth_Dive",
                f"UNOBSERVABLE DEPTH SENSOR: closed-loop depth dive refused ground-truth depth cheating (ended with err={summary['m2_depth_final_err_m']} m). No wet external pressure sensor (e.g. Bar30/MS5837) declared in `software.peripherals`!",
                Status.FAIL,
                suggested_fix="Add a wet Bar30/MS5837 depth sensor + hull penetrator to BOM & system.yaml, or remove autonomous depth_hold from required_modes.",
            )
        )
    elif summary["m2_depth_final_err_m"] > 1.0:
        culprits.append(Culprit("M2_Depth_Dive", f"Depth dive tracking error {summary['m2_depth_final_err_m']} m > 1.0 m.", Status.FAIL))

    if summary["m1_top_speed_mps"] < req_cruise:
        culprits.append(Culprit("M1_Surge", f"Top speed {summary['m1_top_speed_mps']} m/s < {req_cruise} m/s target.", Status.FAIL))
    if not summary["m5_thruster_out_surfaced"]:
        culprits.append(Culprit("M5_Thruster_Out", f"Failed to surface after T1_UR failure (ended at {summary['m5_thruster_out_final_depth_m']} m).", Status.FAIL))
    if not (summary["m6_leak_passive_surfaced"] and summary["m6_leak_upright"]):
        culprits.append(Culprit("M6_Bilge_Leak", f"Passive buoyant surface failed (depth={summary['m6_leak_final_depth_m']} m, upright={summary['m6_leak_upright']}).", Status.FAIL))
    if not summary["dvl_observable"] and summary["m4_cross_current_max_drift_m"] > 3.5:
        culprits.append(
            Culprit(
                "M4_Cross_Current",
                f"No DVL/USBL declared -> M4 ran strictly open-loop heading hold (no ground-truth Y cheating): drifted {summary['m4_cross_current_max_drift_m']:.2f} m in 1.5 kt cross-current.",
                Status.WARN,
                suggested_fix="Expected without DVL (pilot crabs visually via FPV camera). Add DVL-A50 only if autonomous current station-keeping is required.",
            )
        )
    elif summary["m4_cross_current_max_drift_m"] > 3.5:
        culprits.append(
            Culprit(
                "M4_Cross_Current",
                f"1.5 kt cross-current caused {summary['m4_cross_current_max_drift_m']:.2f} m lateral drift before crabbing stabilized.",
                Status.WARN,
                suggested_fix="Test lateral station-keeping feel interactively in `env-pilot`.",
            )
        )

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity in (Status.WARN, Status.MARGINAL) for c in culprits)
    status = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    m1_ok = summary["m1_top_speed_mps"] >= req_cruise
    m2_ok = summary["m2_depth_final_err_m"] <= 1.0
    m3_ok = summary["m3_yaw90_err_deg"] <= 5.0
    m4_ok = summary["m4_cross_current_max_drift_m"] <= 3.5
    m5_ok = bool(summary["m5_thruster_out_surfaced"])
    m6_ok = bool(summary["m6_leak_passive_surfaced"] and summary["m6_leak_upright"])

    fault_txt = "T1-out & bilge-leak recovery PASSED" if (m5_ok and m6_ok) else "fault recovery had issues"
    return [
        GradeCard(
            check_id="rov.closed_loop_missions",
            title="6-DOF Closed-Loop Mission Suite (Dive, Turn, Current, Faults, Battery)",
            discipline="dynamics",
            tier=Tier.T2_HEAVY_SIM,
            status=status,
            summary=(
                f"6/6 missions simulated: top speed={summary['m1_top_speed_mps']} m/s (pack min {summary['m1_min_pack_v']}V), "
                f"12m dive err={summary['m2_depth_final_err_m']}m, 90° turn err={summary['m3_yaw90_err_deg']}°, "
                f"1.5kt current drift={summary['m4_cross_current_max_drift_m']}m, {fault_txt} (passive surface {summary['m6_leak_surface_time_s']}s)."
            ),
            solver="env.rov_control_sim",
            margin=1.0 if not has_fail else -1.0,
            confidence_note="RK4 50Hz Fossen 6-DOF + tether drag + 12S battery sag. Pilot live on your PC via `env-pilot`!",
            metrics=[
                Metric("M1 Top Speed (Tethered)", summary["m1_top_speed_mps"], "m/s", f">= {req_cruise:.1f} m/s", status=Status.PASS if m1_ok else Status.FAIL),
                Metric("M1 12S Pack Min Voltage", summary["m1_min_pack_v"], "V", ">= 38.0 V", status=Status.PASS if summary["m1_min_pack_v"] >= 38.0 else Status.FAIL),
                Metric("M2 12m Dive Settling Err", summary["m2_depth_final_err_m"], "m", "<= 1.0 m", status=Status.PASS if m2_ok else Status.FAIL),
                Metric("M3 90° Yaw Turn Error", summary["m3_yaw90_err_deg"], "deg", "<= 5.0 deg", status=Status.PASS if m3_ok else Status.FAIL),
                Metric("M4 1.5kt Current Max Drift", summary["m4_cross_current_max_drift_m"], "m", "<= 3.5 m",
                       round((3.5 - summary["m4_cross_current_max_drift_m"]) / 3.5, 2),
                       Status.PASS if m4_ok else Status.WARN),
                Metric("M5 Single-Thruster-Out Surface", "PASS" if m5_ok else "FAIL", "", f"end={summary['m5_thruster_out_final_depth_m']}m, max roll={summary['m5_thruster_out_max_roll_deg']}°", status=Status.PASS if m5_ok else Status.FAIL),
                Metric("M6 Bilge-Leak Passive Surface", "PASS" if m6_ok else "FAIL", "", f"{summary['m6_leak_surface_time_s']}s from 10m (upright <5°)", status=Status.PASS if m6_ok else Status.FAIL),
            ],
            culprits=culprits,
            artifacts=[
                ArtifactRef("Animated 6-DOF Dive & Fault Recovery Replay", str(gif_path), "gif"),
                ArtifactRef("6-Mission Telemetry Dashboard", str(dash_path), "image"),
            ],
            raw=summary,
        )
    ]


# ==============================================================================
# 4. Live Interactive 3D PC Pilot Cockpit + ArduPilot UDP JSON SITL/HITL Bridge
# ==============================================================================

def launch_live_pilot(
    design: DesignIR,
    out_dir: Path,
    *,
    port: int = 8765,
    ardupilot_udp_port: int = 0,
    open_browser: bool = True,
) -> None:
    """Launch real-time 60 Hz interactive 3D underwater pilot simulator in the browser.

    Serves `pilot_ui.html` over HTTP on `port` and streams live 6-DOF state/controls over
    WebSocket on `port + 1`. Optionally binds an ArduPilot JSON physics UDP socket on
    `ardupilot_udp_port` (e.g. 9002) for direct ArduSub SITL or Gate-2 Lucid H7 Bench HITL.
    """
    dyn = build_dynamics_model(design)
    plugins = load_project_force_plugins(design)
    sw_audit = audit_software_observability(design)
    obs_states = sw_audit["observable_states"] if sw_audit.get("configured") else None
    sim = FossenROVSimulator(dyn, force_plugins=plugins, observable_states=obs_states)
    sim.reset(depth_m=3.0, yaw_rad=0.0)

    ui_html_path = Path(__file__).resolve().parent / "pilot_ui.html"
    ui_html = ui_html_path.read_text(encoding="utf-8")
    ws_port = port + 1
    max_t_display = max(float(np.max(sim.max_fwd)), 50.0)
    ui_html = (
        ui_html.replace("__WS_PORT__", str(ws_port))
        .replace("__ROV_NAME__", design.name)
        .replace("__MAX_THRUST_N__", f"{max_t_display:.1f}")
    )

    # Shared pilot command state
    cmd_state: Dict[str, Any] = {
        "mode": "STABILIZE",
        "surge": 0.0,
        "pitch": 0.0,
        "yaw": 0.0,
        "roll": 0.0,
        "target_depth": 3.0,
        "current_mps": 0.0,
        "ardupilot_active": False,
        "ardupilot_pwms": None,
    }

    # Optional ArduPilot UDP JSON Bridge (runs in daemon thread if port > 0)
    if ardupilot_udp_port > 0:
        def _ardupilot_udp_loop() -> None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", ardupilot_udp_port))
            sock.settimeout(0.2)
            print(f"[ArduPilot SITL/HITL Bridge] Listening UDP JSON on 127.0.0.1:{ardupilot_udp_port}")
            while True:
                try:
                    pkt, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                # ArduPilot JSON servo packet: magic(u16=18458), frame_rate(u16), frame_count(u32), pwm[16](u16)
                if len(pkt) >= 40:
                    magic, _, _ = struct.unpack_from("<HHI", pkt, 0)
                    if magic == 18458:
                        pwms = struct.unpack_from("<16H", pkt, 8)
                        cmd_state["ardupilot_active"] = True
                        cmd_state["ardupilot_pwms"] = list(pwms[: sim.n_t])
                        roll, pitch, yaw = _quat_to_euler(sim.quat)
                        R = _quat_to_rotmat(sim.quat)
                        vel_ned = (R @ sim.nu[:3]).tolist()
                        reply = {
                            "timestamp": sim.t,
                            "imu": {
                                "gyro": sim.nu[3:].tolist(),
                                "accel_body": sim.last_accel_body.tolist(),
                            },
                            "position": sim.pos.tolist(),
                            "attitude": [roll, pitch, yaw],
                            "velocity": vel_ned,
                        }
                        sock.sendto(("\n" + json.dumps(reply) + "\n").encode("utf-8"), addr)
        threading.Thread(target=_ardupilot_udp_loop, daemon=True).start()

    # Lightweight HTTP server for pilot_ui.html
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = ui_html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/dynamics.json":
                body = json.dumps(dyn).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    url = f"http://127.0.0.1:{port}/"
    print(f"\n=== Live 3D ROV Pilot Cockpit: {design.name} ===")
    print(f"  Cockpit URL : {url}")
    print(f"  WebSocket   : ws://127.0.0.1:{ws_port}")
    print("  Controls    : W/S surge | Up/Down pitch | A/D yaw | Q/E roll | Space/Shift depth | Xbox/PS Gamepad")
    print("  Press Ctrl+C to stop.\n")

    if open_browser:
        webbrowser.open(url)

    async def _ws_main() -> None:
        clients: set[Any] = set()

        async def _handler(ws: Any) -> None:
            clients.add(ws)
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "controls":
                        cmd_state["surge"] = float(msg.get("surge", 0.0))
                        cmd_state["pitch"] = float(msg.get("pitch", 0.0))
                        cmd_state["yaw"] = float(msg.get("yaw", 0.0))
                        cmd_state["roll"] = float(msg.get("roll", 0.0))
                        if "mode" in msg:
                            cmd_state["mode"] = str(msg["mode"])
                        if "target_depth" in msg:
                            cmd_state["target_depth"] = float(msg["target_depth"])
                    elif mtype == "fault":
                        if "toggle_thruster" in msg:
                            idx = int(msg["toggle_thruster"])
                            if 0 <= idx < sim.n_t:
                                sim.thruster_health[idx] = 0.0 if sim.thruster_health[idx] > 0.5 else 1.0
                        if "bilge_leak" in msg:
                            sim.bilge_leak = bool(msg["bilge_leak"])
                        if "current_mps" in msg:
                            c_spd = float(msg["current_mps"])
                            sim.v_current_ned = np.array([0.0, c_spd, 0.0])
                        if msg.get("reset"):
                            sim.reset(depth_m=3.0, yaw_rad=0.0)
                            cmd_state["target_depth"] = 3.0
            except Exception:
                pass
            finally:
                clients.discard(ws)

        async def _physics_loop() -> None:
            dt = 1.0 / 50.0
            while True:
                t0 = time.perf_counter()
                if cmd_state["ardupilot_active"] and cmd_state["ardupilot_pwms"]:
                    # Map ArduSub 1100-1900 us PWM (1500 neutral) -> thruster N
                    pwms = np.asarray(cmd_state["ardupilot_pwms"], dtype=np.float64)
                    norm_u = np.clip((pwms - 1500.0) / 400.0, -1.0, 1.0)
                    t_cmd = np.where(norm_u >= 0, norm_u * sim.max_fwd, norm_u * sim.max_rev)
                else:
                    w_des = sim.compute_autopilot_wrench(
                        mode=cmd_state["mode"],
                        surge_cmd=cmd_state["surge"],
                        pitch_cmd=cmd_state["pitch"],
                        yaw_cmd=cmd_state["yaw"],
                        roll_cmd=cmd_state["roll"],
                        target_depth_m=cmd_state["target_depth"],
                        dt=dt,
                    )
                    t_cmd = sim.allocate_wrench(w_des)

                sim.step(t_cmd, dt)

                if clients:
                    payload = sim.telemetry_dict()
                    payload["mode"] = cmd_state["mode"]
                    payload["target_depth"] = round(cmd_state["target_depth"], 2)
                    payload["ardupilot_active"] = cmd_state["ardupilot_active"]
                    txt = json.dumps(payload)
                    await asyncio.gather(*(c.send(txt) for c in list(clients)), return_exceptions=True)

                elapsed = time.perf_counter() - t0
                await asyncio.sleep(max(0.001, dt - elapsed))

        async with websockets.serve(_handler, "127.0.0.1", ws_port):
            await _physics_loop()

    try:
        asyncio.run(_ws_main())
    except KeyboardInterrupt:
        print("\nPilot cockpit closed.")
    finally:
        httpd.shutdown()
