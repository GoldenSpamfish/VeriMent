"""6-DOF Fossen ROV Closed-Loop Mission Simulator, Quaternion Autopilot & Live 3D WebGL2 Cockpit.

Single shared physics kernel (`FossenROVSimulator`) powers:
  1. Automated 6-mission CDR grading (`rov.closed_loop_missions`) + animated 3D replay GIF + dashboard PNG.
  2. Live 50 Hz interactive 3D WebGL2 PC Pilot Simulator (`env-pilot`) with keyboard/gamepad control,
     live fault injection, gain sliders, and real-time sparkline scope.
  3. True lockstep ArduPilot JSON UDP server (`--ardupilot-udp 9002`) with realistic ESC boot-neutral
     arming gate + pure-Python MAVLink v2 bridge (`--mavlink udp:0.0.0.0:14550`) for ArduSub SITL & HITL.

Physics & Controls (Promoted v0.6.0):
  - Exact Fossen 2011 Coriolis separation: `C_RB(nu) * nu + C_A(nu_rel) * nu_rel` (captures Munk moment).
  - Exact IMU specific force kinematics: `dv_body/dt + omega x v_body - R^T * g_ned`.
  - Nonlinear quadratic ESC/propeller model (deadband, asymmetric fwd/rev, spin-up lag `tau_motor_s`,
    advance-ratio roll-off, battery sag + bus current cap) & depth-dependent cavitation derating `sigma_i`.
  - Noisy IMU/Bar30/compass/eRPM `ROVStateObserver` (Mahony AHRS with accel gating, Bar30 alpha-beta depth
    observer, eRPM forward-speed estimate, and real-time eRPM N-1 thruster fault detection with recovery probe).
  - Quaternion gimbal-lock-free cascaded attitude/rate PID (`ROVController`) with hydrostatic BG feedforward,
    speed-scheduled gains, prioritized `Pitch/Yaw > Surge > Roll` allocator (`PrioritizedROVAllocator` with
    BG-safe N-1 surge cap), reverse-safe depth hold, and Integral Line-of-Sight (ILOS) cross-current tracking.
  - Project-agnostic: reads geometry/hydrodynamics from `system.yaml` + optional `force_plugins`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import http.server
import io
import json
import math
from pathlib import Path
import socket
import struct
import threading
import time
import traceback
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
from solvers.rov_hydrodynamics import build_dynamics_model, load_project_force_plugins
from solvers.software_stack_audit import audit_software_observability


# ==============================================================================
# 1. Quaternion & Frame Math Helpers (Marine FRD Body <-> NED World)
# ==============================================================================

def _cross3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.array([
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ], dtype=np.float64)


def _quat_normalize(q: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(q))
    return q / n if n > 1e-12 else np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)


def _quat_mul(q1: np.ndarray, q2: np.ndarray) -> np.ndarray:
    w1, x1, y1, z1 = q1
    w2, x2, y2, z2 = q2
    return np.array([
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
    ], dtype=np.float64)


def _quat_conj(q: np.ndarray) -> np.ndarray:
    return np.array([q[0], -q[1], -q[2], -q[3]], dtype=np.float64)


def _quat_to_rotmat(q: np.ndarray) -> np.ndarray:
    """Body-to-NED 3x3 rotation matrix from unit quaternion [w, x, y, z]."""
    w, x, y, z = _quat_normalize(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)


def _quat_to_euler(q: np.ndarray) -> Tuple[float, float, float]:
    """Return (roll, pitch, yaw) in radians (ZYX marine convention)."""
    w, x, y, z = _quat_normalize(q)
    sinr_cosp = 2.0 * (w * x + y * z)
    cosr_cosp = 1.0 - 2.0 * (x * x + y * y)
    roll = math.atan2(sinr_cosp, cosr_cosp)

    sinp = 2.0 * (w * y - z * x)
    pitch = math.copysign(math.pi / 2.0, sinp) if abs(sinp) >= 1.0 else math.asin(sinp)

    siny_cosp = 2.0 * (w * z + x * y)
    cosy_cosp = 1.0 - 2.0 * (y * y + z * z)
    yaw = math.atan2(siny_cosp, cosy_cosp)
    return roll, pitch, yaw


def _euler_to_quat(roll: float, pitch: float, yaw: float) -> np.ndarray:
    cr, sr = math.cos(roll * 0.5), math.sin(roll * 0.5)
    cp, sp = math.cos(pitch * 0.5), math.sin(pitch * 0.5)
    cy, sy = math.cos(yaw * 0.5), math.sin(yaw * 0.5)
    return _quat_normalize(np.array([
        cr * cp * cy + sr * sp * sy,
        sr * cp * cy - cr * sp * sy,
        cr * sp * cy + sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
    ], dtype=np.float64))


def _quat_deriv(q: np.ndarray, omega_body: np.ndarray) -> np.ndarray:
    p, qr, r = float(omega_body[0]), float(omega_body[1]), float(omega_body[2])
    omega_q = np.array([0.0, p, qr, r], dtype=np.float64)
    return 0.5 * _quat_mul(q, omega_q)


def _wrap_pi(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


# ==============================================================================
# 2. Sensor Measurements & Onboard State Observer (Mahony AHRS + Bar30 + eRPM)
# ==============================================================================

@dataclass
class SensorPacket:
    t: float
    gyro_body: np.ndarray           # rad/s (IMU)
    accel_body: np.ndarray          # m/s^2 specific force (IMU)
    mag_body: np.ndarray            # normalized magnetic field vector
    depth_m: float                  # m (external wet pressure sensor or stuck sealed baro)
    depth_valid: bool               # True if wet depth sensor is installed & healthy
    esc_erpm: np.ndarray            # Mechanical RPM reported by bidirectional ESC telemetry
    esc_current_a: np.ndarray       # Per-motor current estimate (A)
    pack_v: float                   # Traction bus voltage (V)
    pack_a: float                   # Total pack current (A)
    bilge_leak_flag: bool           # Leak detector comparator flag


@dataclass
class EstimatedState:
    quat: np.ndarray                # Estimated body attitude [w, x, y, z]
    euler_rad: Tuple[float, float, float]
    omega_body: np.ndarray          # Filtered gyro rates [p, q, r] rad/s
    depth_m: float                  # Estimated depth (m)
    vz_ned: float                   # Estimated vertical speed (+down, m/s)
    u_est: float                    # Estimated forward speed (m/s, from eRPM when no DVL)
    depth_valid: bool
    pos_ned_hint: Optional[np.ndarray]  # Position reference ONLY when DVL/USBL observable
    thruster_health_est: np.ndarray     # Fault-detector output (1=OK, 0=FAULT) from ESC eRPM


class ROVStateObserver:
    """Mahony quaternion AHRS (with accel gating) + Bar30 depth observer + eRPM N-1 fault detector."""

    def __init__(
        self,
        n_thrusters: int = 4,
        prop_pitch_m: float = 0.126,
        max_rpm: float = 4973.0,
        motor_telem_observable: bool = True,
    ) -> None:
        self.n_t = max(1, int(n_thrusters))
        self.prop_pitch_m = float(prop_pitch_m)
        self.max_rpm = float(max_rpm)
        self.motor_telem_observable = bool(motor_telem_observable)
        self.reset()

    def reset(self, depth_m: float = 2.0, yaw_rad: float = 0.0) -> None:
        self.q = _euler_to_quat(0.0, 0.0, yaw_rad)
        self.gyro_bias_est = np.zeros(3, dtype=np.float64)
        self.omega_filt = np.zeros(3, dtype=np.float64)
        self.depth_est = float(depth_m)
        self.vz_est = 0.0
        self.u_est = 0.0
        self.fault_timers = np.zeros(self.n_t, dtype=np.float64)
        self.health_est = np.ones(self.n_t, dtype=np.float64)
        self.probe_timers = np.zeros(self.n_t, dtype=np.float64)

    def clear_thruster_fault(self, idx: int) -> None:
        if 0 <= idx < self.n_t:
            self.health_est[idx] = 1.0
            self.fault_timers[idx] = 0.0
            self.probe_timers[idx] = 0.0

    def get_recovery_probe_mask(self) -> np.ndarray:
        """Return 1.0 for faulted motors currently in a brief periodic spin-up recovery probe."""
        mask = np.zeros(self.n_t, dtype=np.float64)
        for i in range(self.n_t):
            if self.health_est[i] < 0.5 and (self.probe_timers[i] % 1.4) >= 1.15:
                mask[i] = 1.0
        return mask

    def update_fault_detector(self, u_cmd_norm: np.ndarray, esc_erpm: np.ndarray, dt: float) -> np.ndarray:
        """Real-time N-1 thruster fault detector driven strictly by ESC eRPM telemetry."""
        if not self.motor_telem_observable:
            return self.health_est.copy()
        n = min(self.n_t, len(u_cmd_norm), len(esc_erpm))
        for i in range(n):
            cmd_mag = abs(float(u_cmd_norm[i]))
            rpm_mag = abs(float(esc_erpm[i]))
            if self.health_est[i] < 0.5:
                self.probe_timers[i] += dt
                if rpm_mag > 260.0:
                    self.health_est[i] = 1.0
                    self.fault_timers[i] = 0.0
                    self.probe_timers[i] = 0.0
            else:
                self.probe_timers[i] = 0.0
                if cmd_mag > 0.12 and rpm_mag < 180.0:
                    self.fault_timers[i] += dt
                    if self.fault_timers[i] >= 0.18:
                        self.health_est[i] = 0.0
                else:
                    self.fault_timers[i] = max(0.0, self.fault_timers[i] - 2.0 * dt)
        return self.health_est.copy()

    def update(
        self,
        sens: SensorPacket,
        u_cmd_norm: np.ndarray,
        pos_ned_ext: Optional[np.ndarray],
        dt: float,
    ) -> EstimatedState:
        # 1. Gyro low-pass filter (~25 Hz)
        alpha_g = min(1.0, dt / 0.015)
        self.omega_filt += alpha_g * (sens.gyro_body - self.omega_filt)

        # 2. Mahony complementary quaternion AHRS with EKF3-style acceleration gating
        R_est = _quat_to_rotmat(self.q)
        acc_norm = float(np.linalg.norm(sens.accel_body))
        err_vec = np.zeros(3, dtype=np.float64)
        g_dev = abs(acc_norm - 9.80665)
        if acc_norm > 4.0 and g_dev < 3.5:
            w_acc = math.exp(-((g_dev / 0.85) ** 2))
            a_meas = sens.accel_body / acc_norm
            a_pred = R_est.T @ np.array([0.0, 0.0, -1.0])
            err_vec += _cross3(a_meas, a_pred) * (1.25 * w_acc)

        mag_norm = float(np.linalg.norm(sens.mag_body))
        if mag_norm > 0.2:
            m_meas = sens.mag_body / mag_norm
            m_world = R_est @ m_meas
            m_horiz = np.array([m_world[0], m_world[1], 0.0])
            mh_n = float(np.linalg.norm(m_horiz))
            if mh_n > 1e-4:
                yaw_corr_ned = _cross3(m_horiz / mh_n, np.array([1.0, 0.0, 0.0]))
                err_vec += (R_est.T @ yaw_corr_ned) * 0.9

        self.gyro_bias_est -= 0.03 * err_vec * dt
        omega_corr = sens.gyro_body - self.gyro_bias_est + err_vec
        self.q = _quat_normalize(self.q + _quat_deriv(self.q, omega_corr) * dt)

        # 3. Depth + vertical velocity observer (Bar30 + rotated accel prediction)
        R_est = _quat_to_rotmat(self.q)
        az_world = float((R_est @ sens.accel_body)[2]) + 9.80665
        az_world = float(np.clip(az_world, -6.0, 6.0))
        self.depth_est += self.vz_est * dt + 0.5 * az_world * dt * dt
        self.vz_est += az_world * dt

        if sens.depth_valid:
            innov = sens.depth_m - self.depth_est
            self.depth_est += 0.28 * innov
            self.vz_est += 0.75 * innov
            self.vz_est *= max(0.0, 1.0 - 0.15 * dt)
        else:
            # Sealed internal barometer reads ~0m constantly -> observer drifts!
            innov = sens.depth_m - self.depth_est
            self.depth_est += 0.08 * innov
            self.vz_est *= max(0.0, 1.0 - 0.4 * dt)

        # 4. Forward speed observer from mean ESC eRPM (works even without DVL)
        mean_rpm = float(np.mean(sens.esc_erpm)) if len(sens.esc_erpm) > 0 else 0.0
        v_pitch_cmd = (mean_rpm / 60.0) * self.prop_pitch_m
        u_rpm_target = 0.52 * v_pitch_cmd
        self.u_est += min(1.0, dt / 0.45) * (u_rpm_target - self.u_est)

        # 5. Real-time N-1 thruster fault detection via ESC eRPM
        self.update_fault_detector(u_cmd_norm, sens.esc_erpm, dt)

        return EstimatedState(
            quat=self.q.copy(),
            euler_rad=_quat_to_euler(self.q),
            omega_body=self.omega_filt.copy(),
            depth_m=float(self.depth_est),
            vz_ned=float(self.vz_est),
            u_est=float(self.u_est),
            depth_valid=sens.depth_valid,
            pos_ned_hint=pos_ned_ext.copy() if pos_ned_ext is not None else None,
            thruster_health_est=self.health_est.copy(),
        )


# ==============================================================================
# 3. Quaternion Cascaded ROV Controller & Prioritized Allocator
# ==============================================================================

@dataclass
class PilotCommand:
    mode: str = "ANGLE_HOLD"      # ANGLE_HOLD | STABILIZE | DEPTH_CRUISE | TRACK_HOLD | ACRO | MANUAL
    surge: float = 0.0            # [-1, +1] (may exceed 1.0 for overdrive test commands)
    pitch: float = 0.0            # [-1, +1] (+1 = nose up, -1 = nose down)
    yaw: float = 0.0              # [-1, +1] (+1 = starboard/right)
    roll: float = 0.0             # [-1, +1] (+1 = roll right)
    target_depth_m: float = 3.0
    target_pitch_rad: Optional[float] = None
    target_yaw_rad: Optional[float] = None
    target_track_y_m: float = 0.0


@dataclass
class ROVControllerConfig:
    # Cascaded Attitude (rad -> rad/s)
    kp_att_roll: float = 4.6
    kp_att_pitch: float = 5.2
    kp_att_yaw: float = 4.0

    # Angle-Hold stick slew rates (deg/s)
    angle_hold_pitch_dps: float = 68.0
    angle_hold_yaw_dps: float = 88.0
    angle_hold_max_pitch_deg: float = 75.0

    # Body-Rate PID (rad/s -> N*m)
    kp_rate_roll: float = 2.8
    kd_rate_roll: float = 0.14
    kp_rate_pitch: float = 9.2
    ki_rate_pitch: float = 14.0
    kd_rate_pitch: float = 0.52
    kp_rate_yaw: float = 8.4
    ki_rate_yaw: float = 10.0
    kd_rate_yaw: float = 0.46

    # Speed scheduling & feedforwards
    speed_sched_gain: float = 0.16
    enable_bg_feedforward: bool = True
    enable_tether_pitch_ff: bool = False
    enable_bank_to_turn: bool = False
    enable_cavitation_guard: bool = True

    # Outer Depth-Hold (reverse-safe pitch-to-depth)
    kp_depth: float = 0.72
    ki_depth: float = 0.14
    kd_depth_vz: float = 0.35
    max_dive_pitch_deg: float = 48.0

    # Outer ILOS Cross-Current Track Hold
    ilos_lookahead_m: float = 6.0
    ilos_ki: float = 0.16
    max_crab_deg: float = 55.0

    # Allocator & N-1 BG-safe roll cap
    n1_max_roll_deg: float = 18.0


class PrioritizedROVAllocator:
    """Priority-ordered thruster allocator (`Pitch & Yaw > Surge > Roll`) with BG-safe N-1 surge cap.

    For 4-thruster axial-quad ROVs (rank-4 on `[Fx, Tx, Ty, Tz]`):
      - Allocates `Pitch & Yaw` first, then `Surge`, shedding weak reaction-torque `Roll` first.
      - Under N-1 failure (3 healthy thrusters), solves exact 3x3 `[Fx, Ty, Tz]`, drops Roll so passive
        hydrostatic BG holds upright, and caps surge `|Fx| <= 0.85 * B * |r_cb_z| * sin(max_roll) / k_tau`
        to prevent same-spin reaction torque from rolling the vehicle inverted!
    For generic N-thruster ROVs (6-DOF vectored frames, 6/8 thrusters, etc.):
      - Uses weighted Moore-Penrose pseudoinverse prioritizing `[Ty, Tz, Fx, Fy, Fz]` over `Tx` under fault.
    """

    def __init__(self, sim: "FossenROVSimulator", cfg: ROVControllerConfig) -> None:
        self.sim = sim
        self.cfg = cfg
        self.B = sim.B.copy()
        self.n_t = sim.n_t
        self.B4 = self.B[[0, 3, 4, 5], :]  # [Fx, Tx, Ty, Tz]
        self._is_axial_quad = (
            self.n_t == 4
            and int(np.linalg.matrix_rank(self.B4, tol=1e-4)) == 4
            and float(np.linalg.norm(self.B[[1, 2], :])) < 1e-3
        )
        self.B4_inv = np.linalg.inv(self.B4) if self._is_axial_quad else np.linalg.pinv(self.B4, rcond=1e-3)
        self.k_tau = float(np.mean(sim.k_torque)) if len(sim.k_torque) else 0.020

    @staticmethod
    def _max_scale_box(base: np.ndarray, delta: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> float:
        alpha = 1.0
        for i in range(len(base)):
            d = float(delta[i])
            b = float(base[i])
            if d > 1e-9:
                alpha = min(alpha, max(0.0, (float(hi[i]) - b) / d))
            elif d < -1e-9:
                alpha = min(alpha, max(0.0, (float(lo[i]) - b) / d))
        return float(np.clip(alpha, 0.0, 1.0))

    def _max_power_thrust_sum(self, u_est: float, v_pack: float, depth_m: float) -> float:
        u_pos = max(0.0, u_est)
        v_eff = u_pos + self.sim.v_i0 * math.exp(-u_pos / max(self.sim.v_i0, 0.5))
        p_cap = max(32.0, v_pack) * self.sim.bus_current_limit_a * 0.98
        t_sum_bus = (self.sim.eta_tot * p_cap) / max(v_eff, 0.5)

        if self.cfg.enable_cavitation_guard and self.sim.prop_dia_m > 0.01:
            p_abs = 101325.0 + self.sim.rho * self.sim.g * max(0.0, depth_m)
            v_tip_safe = math.sqrt(max(10.0, (p_abs - 2500.0) / (0.5 * self.sim.rho * 0.38)))
            rpm_safe = (v_tip_safe * 60.0) / (math.pi * self.sim.prop_dia_m)
            frac_safe = min(1.0, rpm_safe / max(self.sim.max_loaded_rpm, 1.0))
            j_fac = max(0.20, 1.0 - u_pos / max(self.sim.v_pitch_max, 1.0))
            t_sum_cav = float(np.sum(self.sim.max_fwd)) * (frac_safe ** 2) * j_fac
            return min(t_sum_bus, t_sum_cav)
        return t_sum_bus

    def thrust_to_dshot(self, thrust_N: np.ndarray, *, u_est: float, v_pack: float) -> np.ndarray:
        """Invert asymmetric quadratic propeller curve + advance-ratio + ESC deadband."""
        v_scale = max(0.75, min(1.12, v_pack / max(self.sim.v_nom, 1.0)))
        u_pos = max(0.0, u_est)
        j_fwd = max(0.18, 1.0 - u_pos / max(self.sim.v_pitch_max, 1.0))
        db = self.sim.esc_deadband

        dshot = np.zeros(self.n_t, dtype=np.float64)
        for i in range(self.n_t):
            t_i = float(thrust_N[i])
            if abs(t_i) < 0.15:
                dshot[i] = 0.0
                continue
            if t_i > 0.0:
                denom = self.sim.max_fwd[i] * j_fwd * (v_scale ** 2)
                s = math.sqrt(min(1.0, t_i / max(denom, 1.0)))
                dshot[i] = db + (1.0 - db) * s
            else:
                denom = self.sim.max_rev[i] * (v_scale ** 2)
                s = math.sqrt(min(1.0, -t_i / max(denom, 1.0)))
                dshot[i] = -(db + (1.0 - db) * s)
        return np.clip(dshot, -1.0, 1.0)

    def allocate(
        self,
        wrench_in: np.ndarray,
        health_est: np.ndarray,
        *,
        u_est: float,
        depth_m: float,
        v_pack: float,
        bilge_leak: bool = False,
    ) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
        """Allocate `[Fx, Tx, Ty, Tz]` (len 4) or 6-DOF `[Fx, Fy, Fz, Tx, Ty, Tz]` -> `(thrust_N, dshot, diag)`."""
        if bilge_leak or self.n_t == 0:
            z = np.zeros(self.n_t, dtype=np.float64)
            return z, z, {"degraded": False, "healthy_count": 0, "roll_shed": 0.0, "surge_scale": 0.0, "saturated": False}

        w_arr = np.asarray(wrench_in, dtype=np.float64)
        if len(w_arr) == 6:
            fx, fy, fz, tx, ty, tz = [float(x) for x in w_arr]
        else:
            fx, tx, ty, tz = [float(x) for x in w_arr[:4]]
            fy, fz = 0.0, 0.0

        healthy_idx = [i for i in range(self.n_t) if i < len(health_est) and health_est[i] > 0.5]
        u_pos = max(0.0, u_est)
        j_fwd = max(0.18, 1.0 - u_pos / max(self.sim.v_pitch_max, 1.0))
        hi = self.sim.max_fwd * j_fwd
        lo = -self.sim.max_rev
        t_sum_lim = self._max_power_thrust_sum(u_est, v_pack, depth_m)

        diag: Dict[str, Any] = {
            "degraded": len(healthy_idx) < self.n_t,
            "healthy_count": len(healthy_idx),
            "roll_shed": 0.0,
            "surge_scale": 1.0,
            "saturated": False,
        }

        if self._is_axial_quad and len(healthy_idx) == 4:
            t_py = self.B4_inv[:, 2] * ty + self.B4_inv[:, 3] * tz
            t_fx = self.B4_inv[:, 0] * fx
            t_tx = self.B4_inv[:, 1] * tx

            # Priority 1: Pitch & Yaw
            a_py = self._max_scale_box(np.zeros(4), t_py, lo, hi)
            t1 = a_py * t_py

            # Priority 2: Surge (respect box + bus/cavitation total-thrust budget)
            a_fx_box = self._max_scale_box(t1, t_fx, lo, hi)
            rem_budget = max(0.0, t_sum_lim - float(np.sum(np.abs(t1))))
            fx_need = float(np.sum(np.abs(t_fx)))
            a_fx_pwr = min(1.0, rem_budget / fx_need) if fx_need > 1e-6 else 1.0
            a_fx = min(a_fx_box, a_fx_pwr)
            t12 = t1 + a_fx * t_fx

            # Priority 3: Roll (shed gracefully first so pitch/yaw/surge stay clean!)
            a_tx_box = self._max_scale_box(t12, t_tx, lo, hi)
            rem_budget2 = max(0.0, t_sum_lim - float(np.sum(np.abs(t12))))
            tx_need = float(np.sum(np.abs(t_tx)))
            a_tx_pwr = min(1.0, rem_budget2 / tx_need) if tx_need > 1e-6 else 1.0
            a_tx = min(a_tx_box, a_tx_pwr)
            t_des = t12 + a_tx * t_tx

            diag["surge_scale"] = round(a_fx, 2)
            diag["roll_shed"] = round(1.0 - a_tx, 2)
            diag["saturated"] = bool(a_py < 0.99 or a_fx < 0.99 or a_tx < 0.99)

        elif self._is_axial_quad and len(healthy_idx) == 3:
            # N-1 Degraded Mode: exact 3x3 solve for [Fx, Ty, Tz], actively drop Roll (BG holds upright),
            # and cap surge so remaining same-spin reaction torque stays within BG*sin(n1_max_roll_deg)!
            bg_now = float(self.sim.B_buoy * abs(self.sim.r_cb[2]))
            fx_bg_safe = 0.85 * (bg_now * math.sin(math.radians(self.cfg.n1_max_roll_deg))) / max(self.k_tau, 0.005)
            fx_clamped = float(np.clip(fx, -fx_bg_safe, fx_bg_safe))

            B3 = self.B[[0, 4, 5], :][:, healthy_idx]
            B3_inv = np.linalg.pinv(B3, rcond=1e-3)
            lo3 = lo[healthy_idx]
            hi3 = hi[healthy_idx]

            t_py3 = B3_inv[:, 1] * ty + B3_inv[:, 2] * tz
            t_fx3 = B3_inv[:, 0] * fx_clamped
            a_py = self._max_scale_box(np.zeros(3), t_py3, lo3, hi3)
            t1_3 = a_py * t_py3
            a_fx = self._max_scale_box(t1_3, t_fx3, lo3, hi3)
            t_keep = t1_3 + a_fx * t_fx3

            t_des = np.zeros(4, dtype=np.float64)
            for k, idx in enumerate(healthy_idx):
                t_des[idx] = t_keep[k]

            diag["roll_shed"] = 1.0
            diag["surge_scale"] = round(a_fx * (abs(fx_clamped) / max(abs(fx), 1e-6)) if abs(fx) > 1e-3 else 1.0, 2)
            diag["saturated"] = True
            diag["n1_fx_cap_N"] = round(fx_bg_safe, 1)

        elif self._is_axial_quad:
            # >= 2 thrusters lost on 4-thruster hull -> safe cutoff to passive buoyant ascent
            t_des = np.zeros(4, dtype=np.float64)
            diag["roll_shed"] = 1.0
            diag["surge_scale"] = 0.0
            diag["saturated"] = True

        else:
            # Generic N-thruster ROV (e.g. 6-DOF vectored 6/8-thruster frame)
            w6 = np.array([fx, fy, fz, tx, ty, tz], dtype=np.float64)
            weights = np.array([1.0, 1.0, 1.0, 0.1 if len(healthy_idx) < self.n_t else 0.5, 4.0, 4.0])
            W_mat = np.diag(weights)
            B_h = self.B[:, healthy_idx] if healthy_idx else np.zeros((6, 0))
            t_des = np.zeros(self.n_t, dtype=np.float64)
            if B_h.shape[1] > 0:
                t_h = np.linalg.pinv(W_mat @ B_h, rcond=1e-2) @ (W_mat @ w6)
                t_h = np.clip(t_h, lo[healthy_idx], hi[healthy_idx])
                for k, idx in enumerate(healthy_idx):
                    t_des[idx] = t_h[k]

        dshot = self.thrust_to_dshot(t_des, u_est=u_est, v_pack=v_pack)
        return t_des, dshot, diag


class ROVController:
    """Cascaded Quaternion Attitude/Rate PID + Outer Guidance (Reverse-Safe Depth Hold & ILOS Track)."""

    def __init__(self, sim: "FossenROVSimulator", cfg: Optional[ROVControllerConfig] = None) -> None:
        self.sim = sim
        self.cfg = cfg or ROVControllerConfig()
        self.allocator = PrioritizedROVAllocator(sim, self.cfg)
        self.reset()

    def reset(self, yaw_rad: float = 0.0, pitch_rad: float = 0.0) -> None:
        self.rate_int = np.zeros(3, dtype=np.float64)
        self.prev_omega = np.zeros(3, dtype=np.float64)
        self.depth_int = 0.0
        self.ilos_int = 0.0
        self.pitch_hold_rad = float(pitch_rad)
        self.yaw_hold_rad = float(yaw_rad)
        self._last_mode = "ANGLE_HOLD"
        self._last_yaw_cmd_nonzero = False

    def level_pitch(self) -> None:
        self.pitch_hold_rad = 0.0

    def compute_wrench(
        self,
        cmd: PilotCommand,
        est: EstimatedState,
        *,
        bilge_leak: bool = False,
        dt: float = 0.02,
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """Compute desired 6-DOF wrench `[Fx, Fy, Fz, Tx, Ty, Tz]` and controller diagnostics."""
        if bilge_leak:
            return np.zeros(6, dtype=np.float64), {
                "mode": "LEAK_CUTOFF",
                "bar30_warn": not est.depth_valid,
                "degraded": False,
            }

        mode = cmd.mode.upper()
        roll, pitch, yaw = est.euler_rad
        fx_full = float(np.sum(self.sim.max_fwd))

        if mode == "ANGLE_HOLD" and self._last_mode != "ANGLE_HOLD":
            max_p = math.radians(self.cfg.angle_hold_max_pitch_deg)
            self.pitch_hold_rad = float(np.clip(pitch, -max_p, max_p))
            self.yaw_hold_rad = yaw
        self._last_mode = mode

        if mode != "ANGLE_HOLD":
            if abs(cmd.yaw) > 0.03:
                self.yaw_hold_rad = yaw
                self._last_yaw_cmd_nonzero = True
            elif self._last_yaw_cmd_nonzero:
                self.yaw_hold_rad = yaw
                self._last_yaw_cmd_nonzero = False

        if mode == "MANUAL":
            w6 = np.array([cmd.surge * fx_full * 0.70, 0.0, 0.0, cmd.roll * 4.5, cmd.pitch * 12.0, cmd.yaw * 12.0])
            return w6, {"mode": mode, "theta_ref_deg": 0.0, "phi_ref_deg": 0.0, "yaw_ref_deg": round(math.degrees(yaw), 1), "bar30_warn": not est.depth_valid}

        if mode == "ACRO":
            omega_ref = np.array([
                cmd.roll * math.radians(120.0),
                cmd.pitch * math.radians(110.0),
                cmd.yaw * math.radians(120.0),
            ], dtype=np.float64)
            fx_des = cmd.surge * fx_full * 0.90
            tau_des = self._rate_loop(omega_ref, est, dt)
            w6 = np.array([fx_des, 0.0, 0.0, tau_des[0], tau_des[1], tau_des[2]], dtype=np.float64)
            return w6, {"mode": mode, "theta_ref_deg": round(math.degrees(pitch), 1), "phi_ref_deg": round(math.degrees(roll), 1), "yaw_ref_deg": round(math.degrees(yaw), 1), "bar30_warn": not est.depth_valid}

        phi_ref = 0.0
        theta_ref = 0.0
        yaw_ref: Optional[float] = cmd.target_yaw_rad
        q_ff = 0.0
        r_ff = 0.0
        fx_des = cmd.surge * fx_full * 0.92
        bar30_warn = False

        if mode in ("DEPTH_CRUISE", "TRACK_HOLD"):
            if est.depth_valid:
                z_err = cmd.target_depth_m - est.depth_m  # >0 dive deeper (+Z down)
                self.depth_int = float(np.clip(self.depth_int + z_err * dt, -5.0, 5.0))

                # Reverse-safe sign handling: backing up (u < 0) needs nose-UP pitch to dive!
                flow_sign = -1.0 if (cmd.surge < -0.08 and est.u_est < -0.10) else 1.0

                vz_ref = float(np.clip(self.cfg.kp_depth * z_err + self.cfg.ki_depth * self.depth_int, -1.8, 1.8))
                v_denom = max(abs(est.u_est), 0.90)
                vz_cmd = vz_ref + self.cfg.kd_depth_vz * (vz_ref - est.vz_ned)
                max_pit = math.radians(self.cfg.max_dive_pitch_deg)
                theta_ref = float(np.clip(-flow_sign * math.atan2(vz_cmd, v_denom), -max_pit, max_pit))

                net_buoy = float(self.sim.B_buoy - self.sim.W_grav)
                need_assist = abs(z_err) > 0.18 or (net_buoy > 1.5 and abs(cmd.surge) < 0.05)
                if flow_sign > 0.0 and need_assist:
                    min_surge = min(0.24, 0.06 + 0.07 * abs(z_err))
                    surge_eff = max(cmd.surge, min_surge)
                else:
                    surge_eff = cmd.surge
                fx_des = surge_eff * fx_full * 0.92
            else:
                # Strict anti-cheat: no wet depth sensor -> cannot close depth loop!
                bar30_warn = True
                theta_ref = 0.0
                fx_des = cmd.surge * fx_full * 0.92

            if mode == "TRACK_HOLD":
                if est.pos_ned_hint is not None:
                    ey = float(est.pos_ned_hint[1] - cmd.target_track_y_m)
                    self.ilos_int = float(np.clip(self.ilos_int + ey * dt, -14.0, 14.0))
                    crab = -math.atan2(ey + self.cfg.ilos_ki * self.ilos_int, self.cfg.ilos_lookahead_m)
                    max_crab = math.radians(self.cfg.max_crab_deg)
                    base_hdg = cmd.target_yaw_rad if cmd.target_yaw_rad is not None else 0.0
                    yaw_ref = _wrap_pi(base_hdg + float(np.clip(crab, -max_crab, max_crab)))
                    fx_des = max(fx_des, 0.28 * fx_full)
                elif yaw_ref is None:
                    yaw_ref = self.yaw_hold_rad
            elif yaw_ref is None:
                if abs(cmd.yaw) > 0.03:
                    r_ff = cmd.yaw * math.radians(105.0)
                    yaw_ref = None
                else:
                    yaw_ref = self.yaw_hold_rad

        elif mode == "ANGLE_HOLD":
            max_p = math.radians(self.cfg.angle_hold_max_pitch_deg)
            if cmd.target_pitch_rad is not None:
                self.pitch_hold_rad = float(np.clip(cmd.target_pitch_rad, -max_p, max_p))
            elif abs(cmd.pitch) > 0.03:
                self.pitch_hold_rad = float(np.clip(
                    self.pitch_hold_rad + cmd.pitch * math.radians(self.cfg.angle_hold_pitch_dps) * dt,
                    -max_p, max_p,
                ))

            if cmd.target_yaw_rad is not None:
                self.yaw_hold_rad = _wrap_pi(cmd.target_yaw_rad)
            elif abs(cmd.yaw) > 0.03:
                self.yaw_hold_rad = _wrap_pi(
                    self.yaw_hold_rad + cmd.yaw * math.radians(self.cfg.angle_hold_yaw_dps) * dt
                )

            theta_ref = self.pitch_hold_rad
            yaw_ref = self.yaw_hold_rad
            q_ff = cmd.pitch * math.radians(self.cfg.angle_hold_pitch_dps) if abs(cmd.pitch) > 0.03 else 0.0
            r_ff = cmd.yaw * math.radians(self.cfg.angle_hold_yaw_dps) if abs(cmd.yaw) > 0.03 else 0.0

            if self.cfg.enable_bank_to_turn and abs(cmd.roll) < 0.05:
                phi_ref = float(np.clip(0.22 * max(0.0, est.u_est) * r_ff, math.radians(-28.0), math.radians(28.0)))
            else:
                phi_ref = cmd.roll * math.radians(45.0)
            fx_des = cmd.surge * fx_full * 0.92

        else:
            # STABILIZE
            theta_ref = cmd.target_pitch_rad if cmd.target_pitch_rad is not None else cmd.pitch * math.radians(65.0)
            if abs(cmd.yaw) > 0.03:
                r_ff = cmd.yaw * math.radians(110.0)
                yaw_ref = None
            elif yaw_ref is None:
                yaw_ref = self.yaw_hold_rad

            if self.cfg.enable_bank_to_turn and abs(cmd.roll) < 0.05:
                phi_ref = float(np.clip(0.22 * max(0.0, est.u_est) * r_ff, math.radians(-28.0), math.radians(28.0)))
            else:
                phi_ref = cmd.roll * math.radians(45.0)

        # Inner Loop: Gimbal-lock-free Quaternion Attitude Error -> Cascaded Body-Rate PID
        yaw_target_for_q = yaw if yaw_ref is None else yaw_ref
        q_ref = _euler_to_quat(phi_ref, theta_ref, yaw_target_for_q)
        q_err = _quat_mul(_quat_conj(est.quat), q_ref)
        if q_err[0] < 0.0:
            q_err = -q_err
        e_rot = 2.0 * q_err[1:4]

        q_ff_eff = q_ff if mode == "ANGLE_HOLD" else 0.0
        r_ff_eff = r_ff if mode == "ANGLE_HOLD" else 0.0
        omega_ref = np.array([
            self.cfg.kp_att_roll * e_rot[0],
            self.cfg.kp_att_pitch * e_rot[1] + q_ff_eff,
            (self.cfg.kp_att_yaw * e_rot[2] + r_ff_eff) if yaw_ref is not None else r_ff,
        ], dtype=np.float64)
        omega_ref = np.clip(omega_ref, -math.radians(150.0), math.radians(150.0))

        tau_des = self._rate_loop(omega_ref, est, dt)
        w6 = np.array([fx_des, 0.0, 0.0, tau_des[0], tau_des[1], tau_des[2]], dtype=np.float64)
        diag = {
            "mode": mode,
            "theta_ref_deg": round(math.degrees(theta_ref), 1),
            "phi_ref_deg": round(math.degrees(phi_ref), 1),
            "yaw_ref_deg": round(math.degrees(yaw_target_for_q), 1),
            "bar30_warn": bar30_warn,
            "w_des": [round(float(x), 2) for x in (fx_des, tau_des[0], tau_des[1], tau_des[2])],
        }
        return w6, diag

    def compute(
        self,
        cmd: PilotCommand,
        est: EstimatedState,
        *,
        v_pack: float,
        bilge_leak: bool = False,
        probe_mask: Optional[np.ndarray] = None,
        dt: float = 0.02,
    ) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
        w6, c_diag = self.compute_wrench(cmd, est, bilge_leak=bilge_leak, dt=dt)
        t_des, dshot, a_diag = self.allocator.allocate(
            w6, est.thruster_health_est, u_est=est.u_est, depth_m=est.depth_m, v_pack=v_pack, bilge_leak=bilge_leak
        )

        # Brief spin-recovery probe on faulted motors so cleared faults auto-recover via eRPM!
        if probe_mask is not None and not bilge_leak:
            for i in range(min(len(dshot), len(probe_mask))):
                if probe_mask[i] > 0.5 and est.thruster_health_est[i] < 0.5:
                    dshot[i] = 0.18

        if a_diag.get("saturated"):
            self.rate_int *= max(0.0, 1.0 - 4.0 * dt)

        a_diag.update(c_diag)
        return t_des, dshot, a_diag

    def _rate_loop(self, omega_ref: np.ndarray, est: EstimatedState, dt: float) -> np.ndarray:
        omega = est.omega_body
        err = omega_ref - omega
        d_omega = (omega - self.prev_omega) / max(dt, 1e-4)
        self.prev_omega = omega.copy()

        # Speed-scheduled gain multiplier
        sched = 1.0 + self.cfg.speed_sched_gain * min(6.0, abs(est.u_est))

        self.rate_int[1] = float(np.clip(self.rate_int[1] + err[1] * dt, -2.0, 2.0))
        self.rate_int[2] = float(np.clip(self.rate_int[2] + err[2] * dt, -2.0, 2.0))

        tx = (self.cfg.kp_rate_roll * err[0]) - (self.cfg.kd_rate_roll * d_omega[0])
        ty = sched * (self.cfg.kp_rate_pitch * err[1] - self.cfg.kd_rate_pitch * d_omega[1]) + self.cfg.ki_rate_pitch * self.rate_int[1]
        tz = sched * (self.cfg.kp_rate_yaw * err[2] - self.cfg.kd_rate_yaw * d_omega[2]) + self.cfg.ki_rate_yaw * self.rate_int[2]

        # Hydrostatic BG feedforward: pre-cancel r_cb x f_b so sustained dives need zero integrator windup
        if self.cfg.enable_bg_feedforward:
            R_est = _quat_to_rotmat(est.quat)
            f_b_body = R_est.T @ np.array([0.0, 0.0, -self.sim.B_buoy])
            tau_bg = _cross3(self.sim.r_cb, f_b_body)
            tx -= float(tau_bg[0])
            ty -= float(tau_bg[1])

        return np.array([tx, ty, tz], dtype=np.float64)


# ==============================================================================
# 4. 6-DOF Fossen Hydrodynamic + Nonlinear Propulsion + Sensor Plant Kernel
# ==============================================================================

class FossenROVSimulator:
    """High-fidelity 6-DOF underwater vehicle physics engine + observer + quaternion autopilot."""

    def __init__(
        self,
        dyn: Dict[str, Any],
        force_plugins: Optional[List[Any]] = None,
        observable_states: Optional[Set[str]] = None,
        *,
        realistic_sensors: bool = False,
        seed: int = 42,
    ) -> None:
        self.dyn = dyn
        self.force_plugins: List[Any] = list(force_plugins or [])
        self.observable_states: Optional[Set[str]] = set(observable_states) if observable_states is not None else None
        self.realistic_sensors = bool(realistic_sensors)
        self.rng = np.random.default_rng(seed)

        self.rho = float(dyn["water_density_kg_m3"])
        self.g = float(dyn["gravity_m_s2"])
        self.m = float(dyn["mass_kg"])
        self.W_grav = float(dyn["weight_N"])
        self.B_buoy = float(dyn["buoyancy_N"])
        self.r_cb = np.array(dyn["r_cb_rel_cg_frd_m"], dtype=np.float64)

        I_rb = np.array(dyn["inertia_diag_kg_m2"], dtype=np.float64)
        M_rb = np.array([self.m, self.m, self.m, I_rb[0], I_rb[1], I_rb[2]], dtype=np.float64)
        M_a = np.array(dyn["added_mass_diag"], dtype=np.float64)
        self.M_rb_diag = M_rb
        self.M_a_diag = M_a
        self.M_diag = M_rb + M_a
        self.M_inv = 1.0 / self.M_diag

        self.D_lin = np.array(dyn["linear_drag_diag"], dtype=np.float64)
        self.D_quad = np.array(dyn["quad_drag_diag"], dtype=np.float64)

        # Slender-body / aft-shroud weathervane stabilization + hull normal lift
        # Overcomes added-mass Munk moment (M_a_trans - M_a_x) with ~32% static margin
        dims = dyn.get("hull_dims_m", {})
        self.hull_length = float(dims.get("length", 0.89))
        self.hull_width = float(dims.get("width", 0.335))
        self.hull_height = float(dims.get("height", 0.345))
        munk_p = max(0.0, float(self.M_a_diag[2] - self.M_a_diag[0]))
        munk_y = max(0.0, float(self.M_a_diag[1] - self.M_a_diag[0]))
        self.c_fin_pitch = munk_p * 1.32 + 2.2
        self.c_fin_yaw = munk_y * 1.32 + 2.2
        self.c_lift_y = 0.5 * self.rho * 0.24 * float(dims.get("side_area_m2", 0.185))
        self.c_lift_z = 0.5 * self.rho * 0.24 * float(dims.get("plan_area_m2", 0.175))

        self.B = np.array(dyn["allocation_B"], dtype=np.float64)
        self.n_t = self.B.shape[1]
        self.thrusters = dyn["thrusters"]
        self.max_fwd = np.array([t["max_fwd_N"] for t in self.thrusters], dtype=np.float64)
        self.max_rev = np.array([t["max_rev_N"] for t in self.thrusters], dtype=np.float64)
        self.k_torque = np.array([t.get("k_torque_m", 0.020) for t in self.thrusters], dtype=np.float64)
        self.tau_lag = np.array([t.get("tau_lag_s", 0.10) for t in self.thrusters], dtype=np.float64)
        self.tau_motor_s = float(np.mean(self.tau_lag)) if self.n_t > 0 else 0.10
        self.esc_deadband = 0.028

        # Propulsion & battery model
        prop = dyn.get("propulsion", {})
        self.eta_tot = float(prop.get("propulsive_eff", 0.52))
        self.v_pitch_max = float(prop.get("zero_thrust_pitch_speed_mps", 10.5))
        self.v_i0 = float(prop.get("bollard_induced_vel_mps", 2.1))
        self.prop_dia_m = float(prop.get("prop_dia_m", self.thrusters[0].get("prop_dia_m", 0.120) if self.thrusters else 0.120))
        pd_ratio = float(prop.get("prop_pitch_ratio", self.thrusters[0].get("prop_pitch_ratio", 1.05) if self.thrusters else 1.05))
        self.prop_pitch_m = self.prop_dia_m * pd_ratio
        self.max_loaded_rpm = float(prop.get("loaded_rpm", 4973.0))

        batt = dyn["battery"]
        self.v_nom = float(batt["nominal_v"])
        self.cap_ah = float(batt["capacity_ah"])
        self.esr = float(batt["esr_ohm"])
        self.p_avionics = float(batt["avionics_power_w"])
        self.bus_current_limit_a = float(batt.get("bus_current_limit_a", 95.0))

        # Onboard observer & upgraded quaternion controller
        self.bar30_installed = self.can_observe("water_depth_m")
        self.observer = ROVStateObserver(
            n_thrusters=self.n_t,
            prop_pitch_m=self.prop_pitch_m,
            max_rpm=self.max_loaded_rpm,
            motor_telem_observable=self.can_observe("motor_rpm_telem"),
        )
        self.ctrl_cfg = ROVControllerConfig()
        self.controller = ROVController(self, self.ctrl_cfg)

        self.reset()

    def can_observe(self, state_key: str) -> bool:
        """Return True iff the declared physical sensor suite can observe `state_key`."""
        if self.observable_states is None:
            return True
        return state_key in self.observable_states

    def reset(self, depth_m: float = 2.0, yaw_rad: float = 0.0, pos_xy: Tuple[float, float] = (0.0, 0.0)) -> None:
        self.t = 0.0
        self.pos = np.array([float(pos_xy[0]), float(pos_xy[1]), float(depth_m)], dtype=np.float64)
        self.quat = _euler_to_quat(0.0, 0.0, yaw_rad)
        self.nu = np.zeros(6, dtype=np.float64)
        self.thrust_act = np.zeros(self.n_t, dtype=np.float64)
        self.thrust_cmd = np.zeros(self.n_t, dtype=np.float64)
        self.rpm_act = np.zeros(self.n_t, dtype=np.float64)
        self.dshot_cmd = np.zeros(self.n_t, dtype=np.float64)
        self.cav_sigma = np.full(self.n_t, 9.9, dtype=np.float64)
        self.cav_factor = np.ones(self.n_t, dtype=np.float64)
        self.esc_current_a = np.zeros(self.n_t, dtype=np.float64)
        self.thruster_health = np.ones(self.n_t, dtype=np.float64)
        self.bilge_leak = False
        self.v_current_ned = np.zeros(3, dtype=np.float64)
        self.soc = 1.0
        self.ah_used = 0.0
        self.pack_v = self.v_nom * 1.08
        self.pack_a = self.p_avionics / self.pack_v
        self.pack_w = self.p_avionics
        self.last_accel_body = np.array([0.0, 0.0, -self.g], dtype=np.float64)
        self.last_ctrl_diag: Dict[str, Any] = {}
        self.gyro_bias_true = self.rng.normal(0.0, 0.004, size=3) if self.realistic_sensors else np.zeros(3)
        self._baro_timer = 0.0
        self._baro_held_m = float(depth_m)
        self.bar30_installed = self.can_observe("water_depth_m")
        self.observer.motor_telem_observable = self.can_observe("motor_rpm_telem")
        self.observer.reset(depth_m=depth_m, yaw_rad=yaw_rad)
        self.controller.reset(yaw_rad=yaw_rad, pitch_rad=0.0)
        for plugin in self.force_plugins:
            if hasattr(plugin, "reset"):
                plugin.reset(self.pos, _quat_to_rotmat(self.quat))

    def _dshot_to_target_rpm(self, u_norm: np.ndarray) -> np.ndarray:
        v_scale = max(0.75, min(1.12, self.pack_v / max(self.v_nom, 1.0)))
        rpm_max = self.max_loaded_rpm * v_scale
        out = np.zeros(self.n_t, dtype=np.float64)
        for i in range(self.n_t):
            u = float(np.clip(u_norm[i], -1.0, 1.0)) * self.thruster_health[i]
            if self.bilge_leak or abs(u) < self.esc_deadband:
                out[i] = 0.0
            else:
                s = math.copysign((abs(u) - self.esc_deadband) / (1.0 - self.esc_deadband), u)
                out[i] = s * rpm_max
        return out

    def _rpm_to_thrust_and_cavitation(
        self, rpm: np.ndarray, depth_m: float, u_fwd: float
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Quadratic propeller thrust with advance-ratio roll-off & depth-dependent cavitation loss."""
        thrust = np.zeros(self.n_t, dtype=np.float64)
        sigma_arr = np.full(self.n_t, 9.9, dtype=np.float64)
        cav_arr = np.ones(self.n_t, dtype=np.float64)

        p_abs = 101325.0 + self.rho * self.g * max(0.0, depth_m)
        p_vap = 2500.0
        rpm_ref = max(self.max_loaded_rpm, 100.0)

        for i in range(self.n_t):
            w_rpm = float(rpm[i])
            if abs(w_rpm) < 1e-2:
                continue
            frac = w_rpm / rpm_ref
            t_bol = (self.max_fwd[i] if w_rpm >= 0.0 else self.max_rev[i]) * frac * abs(frac)

            if w_rpm > 0.0 and u_fwd > 0.0:
                v_pitch_i = (w_rpm / 60.0) * self.prop_pitch_m
                j_fac = max(0.05, 1.0 - u_fwd / max(v_pitch_i, 0.8))
                t_bol *= j_fac

            v_tip = math.pi * self.prop_dia_m * abs(w_rpm) / 60.0
            if v_tip > 3.0:
                sigma = (p_abs - p_vap) / max(0.5 * self.rho * v_tip * v_tip, 1.0)
                sigma_arr[i] = min(9.9, sigma)
                if sigma < 0.40:
                    cav_loss = max(0.58, 1.0 - 0.95 * (0.40 - sigma))
                    cav_arr[i] = cav_loss
                    t_bol *= cav_loss

            thrust[i] = t_bol

        return thrust, sigma_arr, cav_arr

    def _body_accel(self, pos: np.ndarray, quat: np.ndarray, nu: np.ndarray, thrust: np.ndarray) -> np.ndarray:
        R = _quat_to_rotmat(quat)
        v_body = nu[:3]
        omega = nu[3:]

        # 1. Hydrostatics (surface submergence rolloff around z=0)
        subm = float(np.clip((pos[2] + 0.17) / 0.34, 0.0, 1.0))
        f_g = R[2, :] * self.W_grav
        f_b = R[2, :] * (-subm * self.B_buoy)
        tau_b = _cross3(self.r_cb, f_b)
        tau_hydro = np.concatenate([f_g + f_b, tau_b])

        # 2. Water-relative hydrodynamic drag + slender-body AoA lift/weathervane moments
        v_curr_body = R.T @ self.v_current_ned
        nu_rel = nu.copy()
        nu_rel[:3] -= v_curr_body
        tau_drag = -(self.D_lin * nu_rel + self.D_quad * np.abs(nu_rel) * nu_rel)
        u_r, v_r, w_r = nu_rel[0], nu_rel[1], nu_rel[2]
        tau_drag[1] += -self.c_lift_y * abs(u_r) * v_r
        tau_drag[2] += -self.c_lift_z * abs(u_r) * w_r
        tau_drag[4] += -self.c_fin_pitch * u_r * w_r
        tau_drag[5] += +self.c_fin_yaw * u_r * v_r

        # 3. Project-local external force plugins (e.g. dynamic tether)
        tau_ext = np.zeros(6, dtype=np.float64)
        for plugin in self.force_plugins:
            tau_ext += np.asarray(
                plugin.compute_body_wrench(pos, R, nu_rel, {"t": self.t, "v_current_ned": self.v_current_ned}),
                dtype=np.float64,
            )

        # 4. Exact Fossen 2011 Coriolis separation: C_RB(nu)*nu + C_A(nu_rel)*nu_rel
        p_rb_lin = self.M_rb_diag[:3] * v_body
        p_rb_ang = self.M_rb_diag[3:] * omega
        tau_cor_rb = np.concatenate([
            -_cross3(omega, p_rb_lin),
            -_cross3(omega, p_rb_ang),
        ])
        v_rel = nu_rel[:3]
        p_a_lin = self.M_a_diag[:3] * v_rel
        p_a_ang = self.M_a_diag[3:] * omega
        tau_cor_a = np.concatenate([
            -_cross3(omega, p_a_lin),
            -_cross3(omega, p_a_ang) - _cross3(v_rel, p_a_lin),
        ])
        tau_cor = tau_cor_rb + tau_cor_a

        # 5. Thruster wrench
        tau_thr = self.B @ thrust
        tau_tot = tau_thr + tau_hydro + tau_drag + tau_ext + tau_cor
        return self.M_inv * tau_tot

    def _estimate_state_for_autopilot(self) -> EstimatedState:
        """Construct EstimatedState for backward-compatible `compute_autopilot_wrench` callers."""
        R = _quat_to_rotmat(self.quat)
        v_ned = R @ self.nu[:3]
        has_pos = self.can_observe("position_xy_ned") or self.can_observe("velocity_xy_body")
        depth_ok = self.bar30_installed and self.can_observe("water_depth_m")
        return EstimatedState(
            quat=self.quat.copy(),
            euler_rad=_quat_to_euler(self.quat),
            omega_body=self.nu[3:].copy(),
            depth_m=float(self.pos[2]) if depth_ok else float(self._baro_held_m),
            vz_ned=float(v_ned[2]) if depth_ok else 0.0,
            u_est=float(self.nu[0]),
            depth_valid=depth_ok,
            pos_ned_hint=self.pos.copy() if has_pos else None,
            thruster_health_est=self.observer.health_est.copy(),
        )

    def allocate_wrench(self, wrench_des: np.ndarray) -> np.ndarray:
        """Prioritized thruster allocation (`Pitch & Yaw > Surge > Roll` + BG-safe N-1 surge cap)."""
        est = self._estimate_state_for_autopilot()
        t_des, _, a_diag = self.controller.allocator.allocate(
            wrench_des,
            est.thruster_health_est,
            u_est=est.u_est,
            depth_m=float(self.pos[2]),
            v_pack=self.pack_v,
            bilge_leak=self.bilge_leak,
        )
        self.last_ctrl_diag.update(a_diag)
        return t_des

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
        target_track_y_m: float = 0.0,
        dt: float = 0.02,
    ) -> np.ndarray:
        """Backward-compatible wrapper around the upgraded quaternion cascaded `ROVController`."""
        est = self._estimate_state_for_autopilot()
        p_cmd = PilotCommand(
            mode=mode,
            surge=surge_cmd,
            pitch=pitch_cmd,
            yaw=yaw_cmd,
            roll=roll_cmd,
            target_depth_m=float(target_depth_m) if target_depth_m is not None else float(est.depth_m),
            target_yaw_rad=target_yaw_rad,
            target_track_y_m=target_track_y_m,
        )
        w6, c_diag = self.controller.compute_wrench(p_cmd, est, bilge_leak=self.bilge_leak, dt=dt)
        self.last_ctrl_diag = c_diag
        return w6

    def _rk4_integrate_and_battery(self, dt: float, v_oc: float, p_each: np.ndarray) -> None:
        def deriv(pos_s: np.ndarray, q_s: np.ndarray, nu_s: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
            qn = _quat_normalize(q_s)
            Rm = _quat_to_rotmat(qn)
            return Rm @ nu_s[:3], _quat_deriv(qn, nu_s[3:]), self._body_accel(pos_s, qn, nu_s, self.thrust_act)

        k1_p, k1_q, k1_n = deriv(self.pos, self.quat, self.nu)
        k2_p, k2_q, k2_n = deriv(self.pos + 0.5 * dt * k1_p, self.quat + 0.5 * dt * k1_q, self.nu + 0.5 * dt * k1_n)
        k3_p, k3_q, k3_n = deriv(self.pos + 0.5 * dt * k2_p, self.quat + 0.5 * dt * k2_q, self.nu + 0.5 * dt * k2_n)
        k4_p, k4_q, k4_n = deriv(self.pos + dt * k3_p, self.quat + dt * k3_q, self.nu + dt * k3_n)

        self.pos += (dt / 6.0) * (k1_p + 2.0 * k2_p + 2.0 * k3_p + k4_p)
        self.quat = _quat_normalize(self.quat + (dt / 6.0) * (k1_q + 2.0 * k2_q + 2.0 * k3_q + k4_q))
        self.nu += (dt / 6.0) * (k1_n + 2.0 * k2_n + 2.0 * k3_n + k4_n)

        # Exact IMU specific force: (dv_body/dt + omega x v_body) - R^T * g_ned
        R_new = _quat_to_rotmat(self.quat)
        self.last_accel_body = k1_n[:3] + _cross3(self.nu[3:], self.nu[:3]) - (R_new[2, :] * self.g)

        # Water surface clamp (z >= -0.05 m) & deep floor clamp (z <= 25.0 m)
        if self.pos[2] < -0.05:
            self.pos[2] = -0.05
            v_w = R_new @ self.nu[:3]
            if v_w[2] < 0.0:
                v_w[2] = 0.0
                self.nu[:3] = R_new.T @ v_w

        # Battery & traction bus power flow
        i_motors = float(np.sum(self.esc_current_a))
        i_av = self.p_avionics / max(v_oc, 30.0)
        self.pack_a = min(self.bus_current_limit_a + i_av, i_motors + i_av)
        self.pack_v = max(30.0, v_oc - self.pack_a * self.esr)
        self.pack_w = self.pack_v * self.pack_a
        self.ah_used += self.pack_a * (dt / 3600.0)
        self.soc = float(np.clip(1.0 - self.ah_used / self.cap_ah, 0.0, 1.0))
        self.t += dt

    def step_dshot(
        self, dshot_norm_cmd: np.ndarray, dt: float = 0.02, *, skip_sensors: bool = False
    ) -> Optional[SensorPacket]:
        """Advance 6-DOF ROV physics using normalized bidirectional ESC/DShot commands in [-1, +1]."""
        self.dshot_cmd = np.clip(np.asarray(dshot_norm_cmd, dtype=np.float64), -1.0, 1.0)

        rpm_tgt = self._dshot_to_target_rpm(self.dshot_cmd)
        alpha = np.clip(dt / np.maximum(self.tau_lag, 1e-3), 0.0, 1.0)
        self.rpm_act += alpha * (rpm_tgt - self.rpm_act)
        self.rpm_act *= np.where(self.thruster_health > 0.5, 1.0, max(0.0, 1.0 - dt / 0.12))
        if self.bilge_leak:
            self.rpm_act *= max(0.0, 1.0 - dt / 0.10)

        u_fwd = max(0.0, float(self.nu[0]))
        thrust_raw, sigma_arr, cav_arr = self._rpm_to_thrust_and_cavitation(self.rpm_act, float(self.pos[2]), u_fwd)

        v_oc = self.v_nom * (0.90 + 0.18 * self.soc)
        v_eff = u_fwd + self.v_i0 * math.exp(-u_fwd / max(self.v_i0, 0.5))
        p_each = np.abs(thrust_raw) * v_eff / max(self.eta_tot, 0.1)
        p_tot_req = float(np.sum(p_each))
        p_cap = v_oc * self.bus_current_limit_a
        if p_tot_req > p_cap and p_tot_req > 1e-6:
            scale = p_cap / p_tot_req
            thrust_raw *= scale
            p_each *= scale
            self.rpm_act *= math.sqrt(scale)

        self.thrust_cmd = thrust_raw.copy()
        self.thrust_act = thrust_raw
        self.cav_sigma = sigma_arr
        self.cav_factor = cav_arr
        self.esc_current_a = p_each / max(v_oc, 30.0)

        self._rk4_integrate_and_battery(dt, v_oc, p_each)
        if skip_sensors:
            return None
        return self.read_sensors(dt)

    def step(self, thrust_cmd_N: np.ndarray, dt: float = 0.02) -> None:
        """Advance 6-DOF physics given desired thruster forces in Newtons (backward-compatible API)."""
        raw_cmd = np.asarray(thrust_cmd_N, dtype=np.float64)
        # Keep dshot_cmd equivalent for eRPM fault detector
        self.dshot_cmd = self.controller.allocator.thrust_to_dshot(
            raw_cmd, u_est=float(self.nu[0]), v_pack=self.pack_v
        )

        # Apply thruster health, leak cutoff, and advance-ratio forward-speed thrust roll-off
        u_fwd = max(0.0, float(self.nu[0]))
        j_factor = max(0.05, 1.0 - u_fwd / max(self.v_pitch_max, 1.0))
        fwd_cap = self.max_fwd * j_factor
        scaled_cmd = np.clip(raw_cmd, -self.max_rev, fwd_cap) * self.thruster_health
        if self.bilge_leak:
            scaled_cmd = np.zeros(self.n_t, dtype=np.float64)

        # Bus current limit
        v_oc = self.v_nom * (0.90 + 0.18 * self.soc)
        v_eff = u_fwd + self.v_i0 * math.exp(-u_fwd / max(self.v_i0, 0.5))
        p_each = np.abs(scaled_cmd) * v_eff / max(self.eta_tot, 0.1)
        p_req = float(np.sum(p_each))
        p_cap = v_oc * self.bus_current_limit_a
        if p_req > p_cap and p_req > 1e-6:
            scale = p_cap / p_req
            scaled_cmd = scaled_cmd * scale
            p_each = p_each * scale

        self.thrust_cmd = scaled_cmd
        alpha = np.clip(dt / np.maximum(self.tau_lag, 1e-3), 0.0, 1.0)
        self.thrust_act += alpha * (self.thrust_cmd - self.thrust_act)

        # Compute realistic propeller RPM & depth-dependent cavitation number from actual thrust
        p_abs = 101325.0 + self.rho * self.g * max(0.0, float(self.pos[2]))
        p_vap = 2500.0
        for i in range(self.n_t):
            ti = float(self.thrust_act[i])
            if abs(ti) < 1e-2:
                self.rpm_act[i] = 0.0
                self.cav_sigma[i] = 9.9
                self.cav_factor[i] = 1.0
                continue
            denom = (fwd_cap[i] if ti >= 0.0 else self.max_rev[i])
            frac = math.sqrt(min(1.2, abs(ti) / max(denom, 1.0)))
            rpm_i = math.copysign(frac * self.max_loaded_rpm, ti)
            self.rpm_act[i] = rpm_i
            v_tip = math.pi * self.prop_dia_m * abs(rpm_i) / 60.0
            if v_tip > 3.0:
                sigma = (p_abs - p_vap) / max(0.5 * self.rho * v_tip * v_tip, 1.0)
                self.cav_sigma[i] = min(9.9, sigma)
                if sigma < 0.40:
                    cav_loss = max(0.58, 1.0 - 0.95 * (0.40 - sigma))
                    self.cav_factor[i] = cav_loss
                    self.thrust_act[i] *= cav_loss
                else:
                    self.cav_factor[i] = 1.0
            else:
                self.cav_sigma[i] = 9.9
                self.cav_factor[i] = 1.0

        p_each_act = np.abs(self.thrust_act) * v_eff / max(self.eta_tot, 0.1)
        self.esc_current_a = p_each_act / max(v_oc, 30.0)

        # Update onboard eRPM N-1 fault detector (strictly respects motor_rpm_telem observability)
        self.observer.update_fault_detector(self.dshot_cmd, self.rpm_act, dt)

        self._rk4_integrate_and_battery(dt, v_oc, p_each_act)

    def read_sensors(self, dt: float) -> SensorPacket:
        """Synthesize noisy IMU, Bar30 depth sensor, compass, power monitor, and ESC eRPM telemetry."""
        R = _quat_to_rotmat(self.quat)
        mag_true = R.T @ np.array([1.0, 0.0, 0.0])

        self._baro_timer += dt
        if self._baro_timer >= 0.04:
            self._baro_timer = 0.0
            if self.bar30_installed:
                noise_z = float(self.rng.normal(0.0, 0.015)) if self.realistic_sensors else 0.0
                self._baro_held_m = max(0.0, float(self.pos[2]) + noise_z)
            else:
                self._baro_held_m = 0.05 + 0.02 * math.sin(0.2 * self.t)

        if self.realistic_sensors:
            rpm_frac = float(np.mean(np.abs(self.rpm_act))) / max(self.max_loaded_rpm, 1.0)
            vib_gyro = 0.018 * (rpm_frac ** 2) * math.sin(2.0 * math.pi * 18.0 * self.t)
            gyro_m = self.nu[3:] + self.gyro_bias_true + self.rng.normal(0.0, 0.006, size=3) + vib_gyro
            accel_m = self.last_accel_body + self.rng.normal(0.0, 0.08 + 0.15 * rpm_frac, size=3)
            mag_disturb = np.array([0.0, 0.0007 * self.pack_a, 0.0])
            mag_m = mag_true + mag_disturb + self.rng.normal(0.0, 0.012, size=3)
            erpm_m = self.rpm_act + self.rng.normal(0.0, 12.0, size=self.n_t) * (np.abs(self.rpm_act) > 50.0)
            curr_m = np.maximum(0.0, self.esc_current_a + self.rng.normal(0.0, 0.15, size=self.n_t))
        else:
            gyro_m = self.nu[3:].copy()
            accel_m = self.last_accel_body.copy()
            mag_m = mag_true.copy()
            erpm_m = self.rpm_act.copy()
            curr_m = self.esc_current_a.copy()

        return SensorPacket(
            t=self.t,
            gyro_body=gyro_m,
            accel_body=accel_m,
            mag_body=mag_m,
            depth_m=self._baro_held_m,
            depth_valid=self.bar30_installed,
            esc_erpm=erpm_m,
            esc_current_a=curr_m,
            pack_v=self.pack_v,
            pack_a=self.pack_a,
            bilge_leak_flag=self.bilge_leak,
        )

    def _synthetic_tether_nodes(self) -> List[List[float]]:
        """Build a clean 21-node catenary between surface anchor (0,0,0) and ROV aft point for 3D rendering."""
        for p in self.force_plugins:
            if hasattr(p, "nodes_pos"):
                return [[round(float(c), 3) for c in pt] for pt in p.nodes_pos]
        R = _quat_to_rotmat(self.quat)
        aft_ned = self.pos + R @ np.array([-0.55 * self.hull_length, 0.0, 0.0])
        nodes: List[List[float]] = []
        n_pts = 21
        dist = float(np.linalg.norm(aft_ned))
        sag = max(0.3, min(3.2, 0.18 * max(1.0, 18.0 - dist)))
        for i in range(n_pts):
            s = i / (n_pts - 1)
            pt = aft_ned * s
            pt[2] += sag * math.sin(math.pi * s)
            pt[2] = max(0.05, min(17.5, float(pt[2])))
            nodes.append([round(float(pt[0]), 3), round(float(pt[1]), 3), round(float(pt[2]), 3)])
        return nodes

    def telemetry_dict(
        self,
        est: Optional[EstimatedState] = None,
        ctrl_diag: Optional[Dict[str, Any]] = None,
        *,
        tether_enabled: bool = True,
    ) -> Dict[str, Any]:
        roll, pitch, yaw = _quat_to_euler(self.quat)
        speed = float(np.linalg.norm(self.nu[:3]))
        R = _quat_to_rotmat(self.quat)
        vel_ned = R @ self.nu[:3]
        has_tether_plugin = any("tether" in getattr(p, "name", "").lower() for p in self.force_plugins)
        teth_tension = 0.0
        for p in self.force_plugins:
            if hasattr(p, "last_tension_N"):
                teth_tension = float(p.last_tension_N)
                break
        out: Dict[str, Any] = {
            "t": round(self.t, 3),
            "pos_ned": [round(float(x), 3) for x in self.pos],
            "quat": [round(float(x), 5) for x in self.quat],
            "euler_deg": [round(math.degrees(roll), 2), round(math.degrees(pitch), 2), round(math.degrees(yaw), 2)],
            "vel_body": [round(float(x), 3) for x in self.nu[:3]],
            "vel_ned": [round(float(x), 3) for x in vel_ned],
            "omega_dps": [round(math.degrees(float(x)), 2) for x in self.nu[3:]],
            "speed_mps": round(speed, 2),
            "depth_m": round(float(self.pos[2]), 2),
            "thrusters_N": [round(float(x), 2) for x in self.thrust_act],
            "thrusters_rpm": [round(float(x), 0) for x in self.rpm_act],
            "dshot_cmd": [round(float(x), 3) for x in self.dshot_cmd],
            "cav_sigma": [round(float(x), 2) for x in self.cav_sigma],
            "cav_factor": [round(float(x), 2) for x in self.cav_factor],
            "thruster_health": [int(x > 0.5) for x in self.thruster_health],
            "bilge_leak": self.bilge_leak,
            "pack_v": round(self.pack_v, 2),
            "pack_a": round(self.pack_a, 1),
            "pack_w": round(self.pack_w, 0),
            "soc_pct": round(self.soc * 100.0, 1),
            "current_ned": [round(float(x), 2) for x in self.v_current_ned],
            "has_tether": has_tether_plugin,
            "tether_enabled": bool(tether_enabled),
            "tether_tension_N": round(teth_tension, 1),
            "tether_nodes": self._synthetic_tether_nodes() if tether_enabled else [],
            "bar30_installed": bool(self.bar30_installed),
            "realistic_sensors": bool(self.realistic_sensors),
            "net_buoyancy_N": round(float(self.B_buoy - self.W_grav), 2),
        }
        if est is not None:
            e_rl, e_pit, e_yw = est.euler_rad
            out["est"] = {
                "euler_deg": [round(math.degrees(e_rl), 2), round(math.degrees(e_pit), 2), round(math.degrees(e_yw), 2)],
                "depth_m": round(est.depth_m, 2),
                "u_est": round(est.u_est, 2),
                "health_est": [int(x > 0.5) for x in est.thruster_health_est],
            }
        if ctrl_diag is not None:
            out["ctrl"] = ctrl_diag
        return out


# ==============================================================================
# 5. Automated 6-Mission CDR Grader + Minimal Dark-Orange Dashboard & 3D GIF
# ==============================================================================

def _run_automated_missions(
    dyn: Dict[str, Any],
    out_dir: Path,
    force_plugins: Optional[List[Any]] = None,
    observable_states: Optional[Set[str]] = None,
) -> Tuple[Dict[str, Any], Path, Path]:
    dt = 0.02
    sim = FossenROVSimulator(dyn, force_plugins=force_plugins, observable_states=observable_states)

    # --- M1: Top-Speed Surge & Pack Sag (full throttle under bus current cap) ---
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

    # --- M4: 0.75 m/s (1.5 kt) Cross-Current ILOS Track Hold (only if DVL/position observable!) ---
    has_dvl = sim.can_observe("velocity_xy_body") or sim.can_observe("position_xy_ned")
    sim.reset(depth_m=8.0, yaw_rad=0.0)
    sim.v_current_ned = np.array([0.0, 0.75, 0.0])
    m4_t, m4_y, m4_yaw = [], [], []
    for _ in range(int(18.0 / dt)):
        m4_mode = "TRACK_HOLD" if has_dvl else "DEPTH_CRUISE"
        w = sim.compute_autopilot_wrench(mode=m4_mode, surge_cmd=0.28, target_depth_m=8.0, target_yaw_rad=0.0, target_track_y_m=0.0, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        _, _, yw = _quat_to_euler(sim.quat)
        m4_t.append(sim.t); m4_y.append(sim.pos[1]); m4_yaw.append(math.degrees(yw))
    m4_max_drift = max(abs(y) for y in m4_y)

    # --- M5: Single-Thruster-Out (T1 Killed @ 10m Depth) BG-Safe Recovery ---
    sim.reset(depth_m=10.0, yaw_rad=0.0)
    sim.thruster_health[0] = 0.0
    m5_t, m5_z, m5_roll = [], [], []
    m5_traj = []
    for _ in range(int(24.0 / dt)):
        w = sim.compute_autopilot_wrench(mode="DEPTH_CRUISE", surge_cmd=0.20, target_depth_m=0.2, target_yaw_rad=0.0, dt=dt)
        sim.step(sim.allocate_wrench(w), dt)
        rl, _, _ = _quat_to_euler(sim.quat)
        m5_t.append(sim.t); m5_z.append(sim.pos[2]); m5_roll.append(math.degrees(rl))
        if len(m5_t) % 10 == 0:
            m5_traj.append((sim.t, sim.pos.copy(), sim.quat.copy(), sim.thrust_act.copy(), "M5: T1-Out Recovery"))
    m5_surfaced = m5_z[-1] < 1.2
    m5_max_roll = max(abs(r) for r in m5_roll)

    # --- M6: Bilge-Leak Emergency Thruster Cutoff & Passive Upright Float-Up (90s window) ---
    sim.reset(depth_m=10.0, yaw_rad=0.0)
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

    # --- Render 6-Panel Minimal Dark-Orange Telemetry Dashboard PNG ---
    dash_path = out_dir / "rov_missions_dashboard.png"
    fig, axes = plt.subplots(2, 3, figsize=(14.0, 7.8), dpi=140)
    fig.patch.set_facecolor("#121212")
    for ax in axes.flat:
        ax.set_facecolor("#1a1a1a")
        ax.tick_params(colors="#b8b8b8", labelsize=8)
        for sp in ax.spines.values():
            sp.set_color("#333333")
        ax.grid(True, color="#2b2b2b", alpha=0.8)

    ax = axes[0, 0]
    ax.plot(m1_t, m1_u, color="#f26c1d", lw=2.0, label=f"Surge ({m1_vmax:.2f} m/s)")
    ax_r = ax.twinx()
    ax_r.plot(m1_t, m1_v, color="#e5b53a", lw=1.6, ls="--", label=f"Pack V (min {m1_vmin:.1f}V)")
    ax_r.tick_params(colors="#e5b53a", labelsize=8)
    ax.set_title("M1: Full-Throttle Surge & Bus Voltage Sag", color="#e6e6e6", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#b8b8b8"); ax.set_ylabel("Speed (m/s)", color="#f26c1d")

    ax = axes[0, 1]
    ax.plot(m2_t, m2_z, color="#4ec968", lw=2.2, label="Depth (m)")
    ax.axhline(12.0, color="#f15b5b", ls="--", lw=1.2, label="Target 12m")
    ax.invert_yaxis()
    ax.set_title(f"M2: Pitch-to-Dive 1m->12m (err={m2_final_err:.2f}m)", color="#e6e6e6", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#b8b8b8"); ax.set_ylabel("Depth (m)", color="#b8b8b8")
    ax.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5)

    ax = axes[0, 2]
    ax.plot(m3_t, m3_yaw, color="#f26c1d", lw=2.2, label="Yaw (deg)")
    ax.plot(m3_t, m3_roll, color="#38bdf8", lw=1.4, ls="--", label=f"Roll (max {m3_max_roll:.1f}°)")
    ax.axhline(90.0, color="#4ec968", ls=":", lw=1.2)
    ax.set_title(f"M3: 90° Turn Maneuver (err={m3_final_err:.1f}°)", color="#e6e6e6", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#b8b8b8"); ax.set_ylabel("Angle (deg)", color="#b8b8b8")
    ax.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5)

    ax = axes[1, 0]
    ax.plot(m4_t, m4_y, color="#f26c1d", lw=2.2, label=f"Cross-track Y (max {m4_max_drift:.2f}m)")
    ax.axhline(0.0, color="#4ec968", ls=":", lw=1.2)
    ax.set_title("M4: 1.5 kt Cross-Current ILOS Crab Hold", color="#e6e6e6", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#b8b8b8"); ax.set_ylabel("Lateral Offset (m)", color="#b8b8b8")
    ax.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5)

    ax = axes[1, 1]
    ax.plot(m5_t, m5_z, color="#f15b5b", lw=2.2, label=f"Depth (end {m5_z[-1]:.2f}m)")
    ax.axhline(0.2, color="#4ec968", ls="--", lw=1.2, label="Surface Safe")
    ax.invert_yaxis()
    ax.set_title(f"M5: T1-Out BG-Safe Recovery (max roll {m5_max_roll:.0f}°)", color="#e6e6e6", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#b8b8b8"); ax.set_ylabel("Depth (m)", color="#b8b8b8")
    ax.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5)

    ax = axes[1, 2]
    ax.plot(m6_t, m6_z, color="#38bdf8", lw=2.2, label=f"Depth (surface {m6_surface_time:.1f}s)")
    ax.axhline(0.8, color="#4ec968", ls="--", lw=1.2)
    ax.invert_yaxis()
    ax.set_title(f"M6: Bilge-Leak Passive Float-Up (roll={m6_roll[-1]:.1f}°)", color="#e6e6e6", fontsize=9.5, fontweight="bold")
    ax.set_xlabel("Time (s)", color="#b8b8b8"); ax.set_ylabel("Depth (m)", color="#b8b8b8")
    ax.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5)

    fig.suptitle(
        f"{dyn['name']} — 6-DOF Fossen Closed-Loop Mission Suite (C_RB+C_A, Quaternion PID, Prioritized Allocator)",
        color="#f26c1d", fontsize=11.5, fontweight="bold",
    )
    fig.tight_layout(rect=[0, 0, 1, 0.95])
    fig.savefig(dash_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    # --- Render Animated 3D Mission Replay GIF (M2 Dive + M5 T1-Out Recovery) ---
    gif_path = out_dir / "rov_mission_replay.gif"
    seq = m2_traj[::3] + m5_traj[::3]
    frames: List[Image.Image] = []
    fig_g = plt.figure(figsize=(6.4, 4.6), dpi=100)
    fig_g.patch.set_facecolor("#121212")
    ax3 = fig_g.add_subplot(111, projection="3d")

    xs_all = [s[1][0] for s in seq]
    ys_all = [s[1][1] for s in seq]
    x_lo, x_hi = min(xs_all) - 2.0, max(xs_all) + 2.0
    y_lo, y_hi = min(ys_all) - 4.0, max(ys_all) + 4.0

    for idx, (ts, pos, quat, thr, lbl) in enumerate(seq):
        ax3.clear()
        ax3.set_facecolor("#1a1a1a")
        ax3.set_xlim(x_lo, x_hi)
        ax3.set_ylim(y_lo, y_hi)
        ax3.set_zlim(14.0, 0.0)
        ax3.set_xlabel("North X (m)", color="#b8b8b8", fontsize=8)
        ax3.set_ylabel("East Y (m)", color="#b8b8b8", fontsize=8)
        ax3.set_zlabel("Depth Z (m)", color="#b8b8b8", fontsize=8)
        ax3.tick_params(colors="#989898", labelsize=7)
        ax3.view_init(elev=20, azim=-55 + idx * 0.6)

        sub_seq = [s for s in seq[: idx + 1] if s[4] == lbl]
        tx = [s[1][0] for s in sub_seq]
        ty = [s[1][1] for s in sub_seq]
        tz = [s[1][2] for s in sub_seq]
        ax3.plot(tx, ty, tz, color="#f26c1d", lw=2.0, alpha=0.9)

        R = _quat_to_rotmat(quat)
        nose = pos + R @ np.array([1.2, 0.0, 0.0])
        tail = pos + R @ np.array([-1.0, 0.0, 0.0])
        port = pos + R @ np.array([0.0, -0.65, 0.0])
        stbd = pos + R @ np.array([0.0, 0.65, 0.0])
        top = pos + R @ np.array([0.0, 0.0, -0.55])
        ax3.plot([tail[0], nose[0]], [tail[1], nose[1]], [tail[2], nose[2]], color="#e6e6e6", lw=3.5)
        ax3.plot([port[0], stbd[0]], [port[1], stbd[1]], [port[2], stbd[2]], color="#f26c1d", lw=2.8)
        ax3.plot([pos[0], top[0]], [pos[1], top[1]], [pos[2], top[2]], color="#4ec968", lw=2.2)

        rl, pit, yw = _quat_to_euler(quat)
        ax3.set_title(
            f"{lbl}  |  t={ts:.1f}s  Z={pos[2]:.1f}m  Pitch={math.degrees(pit):+.0f}°  Roll={math.degrees(rl):+.0f}°",
            color="#e6e6e6", fontsize=9, fontweight="bold",
        )
        buf = io.BytesIO()
        fig_g.savefig(buf, format="png", facecolor=fig_g.get_facecolor())
        buf.seek(0)
        frames.append(Image.open(buf).convert("P", palette=Image.ADAPTIVE))
    plt.close(fig_g)
    if frames:
        frames[0].save(gif_path, save_all=True, append_images=frames[1:], duration=95, loop=0)

    return summary, dash_path, gif_path


@REGISTRY.register(
    solver_id="rov_control_sim",
    check_ids=["rov.closed_loop_missions"],
    tier=Tier.T2_HEAVY_SIM,
    description="Runs 6 automated 6-DOF closed-loop underwater missions (dive, turn, ILOS current, BG-safe N-1 fault, leak surface).",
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
        culprits.append(Culprit("M5_Thruster_Out", f"Failed to surface after T1 failure (ended at {summary['m5_thruster_out_final_depth_m']} m).", Status.FAIL))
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
            title="6-DOF Closed-Loop Mission Suite (Dive, Turn, ILOS Current, BG-Safe N-1, Leak)",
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
            confidence_note="RK4 50Hz Fossen 6-DOF (C_RB+C_A, cavitation, quaternion PID, eRPM N-1 allocator). Pilot live via `env-pilot`.",
            metrics=[
                Metric("M1 Top Speed", summary["m1_top_speed_mps"], "m/s", f">= {req_cruise:.1f} m/s", status=Status.PASS if m1_ok else Status.FAIL),
                Metric("M1 Pack Min Voltage", summary["m1_min_pack_v"], "V", ">= 38.0 V", status=Status.PASS if summary["m1_min_pack_v"] >= 38.0 else Status.FAIL),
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
# 6. Live Interactive 3D WebGL2 PC Pilot Cockpit + Lockstep SITL & MAVLink Bridge
# ==============================================================================

def launch_live_pilot(
    design: DesignIR,
    out_dir: Path,
    *,
    port: int = 8765,
    ardupilot_udp_port: int = 0,
    mavlink_endpoint: str = "",
    sitl_primary: bool = False,
    open_browser: bool = True,
) -> None:
    """Launch real-time 50 Hz GPU WebGL2 underwater pilot cockpit + lockstep SITL & MAVLink bridge.

    Serves zero-dependency `pilot_ui.html` over HTTP on `port` and streams live 6-DOF telemetry over
    WebSocket on `port + 1`. Supports optional ArduPilot JSON lockstep UDP physics (`--ardupilot-udp 9002`)
    with realistic ESC boot-neutral arming gate AND pure-Python MAVLink v2 RC/Arm/Param/STATUSTEXT bridge.
    """
    from solvers.mavlink_sitl_bridge import MavlinkSitlBridge

    dyn = build_dynamics_model(design)
    plugins = load_project_force_plugins(design)
    sw_audit = audit_software_observability(design)
    obs_states = sw_audit["observable_states"] if sw_audit.get("configured") else None
    sim = FossenROVSimulator(dyn, force_plugins=plugins, observable_states=obs_states, realistic_sensors=True)
    sim.reset(depth_m=3.5, yaw_rad=0.0)

    ui_html_path = Path(__file__).resolve().parent / "pilot_ui.html"
    ws_port = port + 1
    max_t_display = max(float(np.max(sim.max_fwd)) if sim.n_t > 0 else 100.0, 50.0)
    plant_lock = threading.Lock()
    stop_event = threading.Event()

    sitl_configured = bool(sitl_primary or ardupilot_udp_port > 0)
    if sitl_configured and ardupilot_udp_port <= 0:
        ardupilot_udp_port = 9002
    if sitl_configured and not mavlink_endpoint:
        mavlink_endpoint = "udp:0.0.0.0:14550"

    # Optional project-provided pre-baked WebGL CAD mesh paths (strictly optional)
    vis_cfg = (design.fluids or {}).get("cockpit_meshes", {})
    hull_bin = design.resolve_path(vis_cfg["hull_bin"]) if "hull_bin" in vis_cfg else None
    prop_bin = design.resolve_path(vis_cfg["prop_bin"]) if "prop_bin" in vis_cfg else None

    cmd_state: Dict[str, Any] = {
        "mode": "ANGLE_HOLD",
        "surge": 0.0,
        "pitch": 0.0,
        "yaw": 0.0,
        "roll": 0.0,
        "target_depth": 3.5,
        "target_yaw_rad": None,
        "target_track_y": 0.0,
        "level_pitch_until": 0.0,
        "backend": "sitl" if sitl_configured else "surrogate",
        "scenario": "FREE_PILOT",
        "scenario_t0": 0.0,
        "paused": False,
        "tether_enabled": True,
    }

    sitl_state: Dict[str, Any] = {
        "last_pkt_t": 0.0,
        "hz": 0.0,
        "pwms": [1500] * max(4, sim.n_t),
        "frames": 0,
        "timestamp_s": 0.0,
        "last_frame_count": -1,
        "esc_neutral_streak": 0,
        "esc_armed_ready": False,
    }

    mav_bridge: Optional[MavlinkSitlBridge] = None
    if mavlink_endpoint:
        mav_bridge = MavlinkSitlBridge(mavlink_endpoint)
        mav_bridge.start()

    udp_sock_holder: Dict[str, Optional[socket.socket]] = {"sock": None}
    if ardupilot_udp_port > 0:
        def _ardupilot_udp_loop() -> None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", ardupilot_udp_port))
            sock.settimeout(0.25)
            udp_sock_holder["sock"] = sock
            print(f"[ArduSub SITL Lockstep] Listening JSON UDP on 0.0.0.0:{ardupilot_udp_port}")
            hz_window_t0 = time.monotonic()
            hz_window_n = 0

            while not stop_event.is_set():
                try:
                    pkt, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if len(pkt) < 40:
                    continue
                magic, frame_rate, frame_count = struct.unpack_from("<HHI", pkt, 0)
                if magic == 18458 and len(pkt) >= 40:
                    pwms = struct.unpack_from("<16H", pkt, 8)
                elif magic == 29569 and len(pkt) >= 72:
                    pwms = struct.unpack_from("<32H", pkt, 8)
                else:
                    continue

                rate_hz = max(50, min(2000, int(frame_rate) if frame_rate > 0 else 400))
                dt_sitl = 1.0 / float(rate_hz)

                prev_fc = sitl_state["last_frame_count"]
                if prev_fc >= 0 and frame_count < prev_fc and frame_count < 15:
                    sitl_state["timestamp_s"] = 0.0
                    sitl_state["esc_neutral_streak"] = 0
                    sitl_state["esc_armed_ready"] = False
                sitl_state["last_frame_count"] = int(frame_count)

                # Realistic 3D ESC boot-neutral arming gate (>=10 consecutive 1460..1540 us neutral frames)
                raw_ch = [int(x) for x in pwms[: sim.n_t]]
                all_neutral = all(1460 <= p <= 1540 for p in raw_ch)
                if not sitl_state["esc_armed_ready"]:
                    if all_neutral:
                        sitl_state["esc_neutral_streak"] += 1
                        if sitl_state["esc_neutral_streak"] >= 10:
                            sitl_state["esc_armed_ready"] = True
                            print(f"[ESC Boot Gate] 1500us neutral lock acquired -> motors ready (PWM={raw_ch})")
                    else:
                        sitl_state["esc_neutral_streak"] = 0

                dshot = np.zeros(sim.n_t, dtype=np.float64)
                if sitl_state["esc_armed_ready"]:
                    for i, p_us in enumerate(raw_ch):
                        if 900 <= p_us <= 2200:
                            dshot[i] = float(np.clip((p_us - 1500.0) / 400.0, -1.0, 1.0))

                with plant_lock:
                    if cmd_state["backend"] == "sitl" and not cmd_state["paused"]:
                        sim.step_dshot(dshot, dt_sitl, skip_sensors=True)
                    sitl_state["timestamp_s"] += dt_sitl
                    ts_out = sitl_state["timestamp_s"]
                    rl, pit, yw = _quat_to_euler(sim.quat)
                    Rm = _quat_to_rotmat(sim.quat)
                    vel_ned = (Rm @ sim.nu[:3]).tolist()
                    pos_out = sim.pos.tolist() if sim.bar30_installed else [float(sim.pos[0]), float(sim.pos[1]), 0.05]
                    gyro_out = sim.nu[3:].tolist()
                    accel_out = sim.last_accel_body.tolist()

                now_m = time.monotonic()
                sitl_state["last_pkt_t"] = now_m
                sitl_state["pwms"] = raw_ch
                sitl_state["frames"] += 1
                hz_window_n += 1
                if now_m - hz_window_t0 >= 0.5:
                    sitl_state["hz"] = round(hz_window_n / max(now_m - hz_window_t0, 1e-3), 1)
                    hz_window_t0 = now_m
                    hz_window_n = 0

                reply = {
                    "timestamp": round(ts_out, 6),
                    "imu": {"gyro": gyro_out, "accel_body": accel_out},
                    "position": pos_out,
                    "attitude": [rl, pit, yw],
                    "velocity": vel_ned,
                }
                try:
                    sock.sendto(("\n" + json.dumps(reply) + "\n").encode("utf-8"), addr)
                except OSError:
                    pass

        threading.Thread(target=_ardupilot_udp_loop, name="sitl-json-lockstep", daemon=True).start()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                html = (
                    ui_html_path.read_text(encoding="utf-8")
                    .replace("__WS_PORT__", str(ws_port))
                    .replace("__ROV_NAME__", design.name)
                    .replace("__MAX_THRUST_N__", f"{max_t_display:.1f}")
                )
                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/dynamics.json":
                body = json.dumps(dyn).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/mesh/hull.bin" and hull_bin and hull_bin.exists():
                body = hull_bin.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/mesh/prop.bin" and prop_bin and prop_bin.exists():
                body = prop_bin.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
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
    print(f"\n=== Live 3D WebGL2 ROV Pilot Cockpit: {design.name} ===")
    print(f"  Cockpit URL : {url}")
    print(f"  WebSocket   : ws://127.0.0.1:{ws_port}")
    if sitl_configured:
        print(f"  SITL Bridge : Lockstep UDP 0.0.0.0:{ardupilot_udp_port} | MAVLink {mavlink_endpoint}")
    print("  Controls    : W/S surge | A/D yaw | Up/Down pitch | Q/E roll | X level | M arm | 1-6 modes | C cam")
    print("  Press Ctrl+C to stop.\n")

    if open_browser:
        webbrowser.open(url)

    def _reset_all(depth: float = 3.5, yaw: float = 0.0, pos_xy: Tuple[float, float] = (0.0, 0.0)) -> None:
        with plant_lock:
            sim.reset(depth_m=depth, yaw_rad=yaw, pos_xy=pos_xy)
        cmd_state["target_depth"] = depth
        cmd_state["target_yaw_rad"] = None
        cmd_state["scenario"] = "FREE_PILOT"

    def _start_scenario(name: str) -> None:
        if name == "DIVE_12M":
            _reset_all(depth=1.5, yaw=0.0)
            cmd_state.update({"mode": "DEPTH_CRUISE", "surge": 0.35, "target_depth": 12.0, "target_yaw_rad": 0.0, "scenario": name})
        elif name == "CROSS_CURRENT":
            _reset_all(depth=8.0, yaw=0.0)
            with plant_lock:
                sim.v_current_ned = np.array([0.0, 0.75, 0.0])
            cmd_state.update({"mode": "TRACK_HOLD", "surge": 0.36, "target_depth": 8.0, "target_yaw_rad": 0.0, "target_track_y": 0.0, "scenario": name})
        elif name == "T1_FAULT":
            _reset_all(depth=11.0, yaw=0.0)
            with plant_lock:
                sim.thruster_health[0] = 0.0
            cmd_state.update({"mode": "DEPTH_CRUISE", "surge": 0.35, "target_depth": 1.0, "target_yaw_rad": 0.0, "scenario": name})
        elif name == "REVERSE_DIVE":
            _reset_all(depth=5.0, yaw=0.0)
            cmd_state.update({"mode": "DEPTH_CRUISE", "surge": -0.28, "target_depth": 9.0, "target_yaw_rad": 0.0, "scenario": name})
        elif name == "HOOP_RUN":
            _reset_all(depth=4.0, yaw=0.0, pos_xy=(-2.0, 0.0))
            cmd_state.update({"mode": "DEPTH_CRUISE", "surge": 0.42, "target_depth": 4.0, "target_yaw_rad": 0.0, "scenario": name})
        else:
            cmd_state["scenario"] = "FREE_PILOT"
        cmd_state["scenario_t0"] = sim.t

    async def _ws_main() -> None:
        clients: set[Any] = set()
        last_dshot = np.zeros(sim.n_t, dtype=np.float64)

        async def _handler(ws: Any) -> None:
            clients.add(ws)
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                        mtype = msg.get("type")
                        if mtype == "controls":
                            has_in = any(abs(float(msg.get(k, 0.0))) > 0.02 for k in ("surge", "pitch", "yaw", "roll"))
                            if has_in:
                                cmd_state["scenario"] = "FREE_PILOT"
                                cmd_state["target_yaw_rad"] = None
                            if cmd_state["scenario"] == "FREE_PILOT":
                                cmd_state["surge"] = float(msg.get("surge", 0.0))
                                cmd_state["pitch"] = float(msg.get("pitch", 0.0))
                                cmd_state["yaw"] = float(msg.get("yaw", 0.0))
                                cmd_state["roll"] = float(msg.get("roll", 0.0))
                                if "mode" in msg:
                                    cmd_state["mode"] = str(msg["mode"])
                                if "target_depth" in msg:
                                    cmd_state["target_depth"] = float(msg["target_depth"])
                        elif mtype == "set_mode":
                            cmd_state["mode"] = str(msg.get("mode", "ANGLE_HOLD"))
                            cmd_state["scenario"] = "FREE_PILOT"
                            cmd_state["target_yaw_rad"] = None
                        elif mtype == "level_pitch":
                            sim.controller.level_pitch()
                            cmd_state["level_pitch_until"] = time.monotonic() + 0.30
                        elif mtype == "arm":
                            if mav_bridge is not None:
                                want_arm = bool(msg.get("arm", True))
                                if want_arm:
                                    mav_bridge.send_set_mode(19)
                                mav_bridge.send_arm(want_arm, force=True)
                        elif mtype == "set_backend":
                            want_be = str(msg.get("backend", "sitl")).lower()
                            if want_be in ("sitl", "surrogate"):
                                cmd_state["backend"] = want_be
                        elif mtype == "scenario":
                            _start_scenario(str(msg.get("name", "FREE_PILOT")))
                        elif mtype == "fault":
                            with plant_lock:
                                if "toggle_thruster" in msg:
                                    idx = int(msg["toggle_thruster"])
                                    if 0 <= idx < sim.n_t:
                                        new_ok = 0.0 if sim.thruster_health[idx] > 0.5 else 1.0
                                        sim.thruster_health[idx] = new_ok
                                        if new_ok > 0.5:
                                            sim.observer.clear_thruster_fault(idx)
                                if "bilge_leak" in msg:
                                    sim.bilge_leak = bool(msg["bilge_leak"])
                                if "current_mps" in msg:
                                    sim.v_current_ned = np.array([0.0, float(msg["current_mps"]), 0.0])
                                if "bar30_installed" in msg:
                                    sim.bar30_installed = bool(msg["bar30_installed"])
                                if "realistic_sensors" in msg:
                                    sim.realistic_sensors = bool(msg["realistic_sensors"])
                                if "tether_enabled" in msg:
                                    cmd_state["tether_enabled"] = bool(msg["tether_enabled"])
                                if "paused" in msg:
                                    cmd_state["paused"] = bool(msg["paused"])
                            if msg.get("reset"):
                                _reset_all(depth=3.5, yaw=0.0)
                                last_dshot[:] = 0.0
                        elif mtype == "tuning":
                            cfg = sim.ctrl_cfg
                            for bkey in ("enable_cavitation_guard", "enable_bank_to_turn", "enable_bg_feedforward", "enable_tether_pitch_ff"):
                                if bkey in msg:
                                    setattr(cfg, bkey, bool(msg[bkey]))
                            if "kp_att_pitch" in msg:
                                cfg.kp_att_pitch = float(msg["kp_att_pitch"])
                                cfg.kp_att_yaw = cfg.kp_att_pitch * 0.80
                            if "kp_rate_pitch" in msg:
                                cfg.kp_rate_pitch = float(msg["kp_rate_pitch"])
                                cfg.kp_rate_yaw = cfg.kp_rate_pitch * 0.92
                            if "kp_depth" in msg:
                                cfg.kp_depth = float(msg["kp_depth"])
                            if "speed_sched_gain" in msg:
                                cfg.speed_sched_gain = float(msg["speed_sched_gain"])
                    except Exception:
                        traceback.print_exc()
            except websockets.exceptions.ConnectionClosed:
                pass
            finally:
                clients.discard(ws)

        async def _physics_loop() -> None:
            nonlocal last_dshot
            dt = 1.0 / 50.0
            with plant_lock:
                sens = sim.read_sensors(dt)
            loop_tick = 0
            while not stop_event.is_set():
                t0 = time.perf_counter()
                now_m = time.monotonic()
                loop_tick += 1

                sitl_live = (ardupilot_udp_port > 0) and ((now_m - sitl_state["last_pkt_t"]) < 1.0)
                mav_snap = mav_bridge.status_snapshot() if mav_bridge is not None else {
                    "mavlink_connected": False, "armed": False, "ardusub_mode": "N/A",
                    "lua_mode": None, "lua_theta_ref_deg": None, "lua_yaw_ref_deg": None,
                    "lua_roll_shed": 0.0, "lua_healthy_count": sim.n_t, "messages": [],
                }

                if mav_bridge is not None and cmd_state["backend"] == "sitl" and (loop_tick % 2 == 0):
                    with plant_lock:
                        h_list = [int(x > 0.5) for x in sim.thruster_health]
                        leak_now = bool(sim.bilge_leak)
                    mav_bridge.send_rc_override(
                        roll=cmd_state["roll"], pitch=cmd_state["pitch"], yaw=cmd_state["yaw"],
                        surge=cmd_state["surge"], flight_mode=cmd_state["mode"],
                        level_pitch_pulse=(now_m < cmd_state["level_pitch_until"]),
                        target_depth_m=cmd_state["target_depth"],
                        cav_guard=sim.ctrl_cfg.enable_cavitation_guard,
                        bg_ff=sim.ctrl_cfg.enable_bg_feedforward,
                        teth_ff=sim.ctrl_cfg.enable_tether_pitch_ff and cmd_state["tether_enabled"],
                        bank_turn=sim.ctrl_cfg.enable_bank_to_turn,
                        bilge_leak=leak_now, thruster_health=h_list,
                    )

                if cmd_state["backend"] == "sitl":
                    with plant_lock:
                        sens = sim.read_sensors(dt)
                        est = sim.observer.update(sens, sim.dshot_cmd, sim.pos, dt if sitl_live else 1e-4)
                    _, pit_now, yw_now = est.euler_rad
                    c_diag = {
                        "mode": mav_snap["lua_mode"] or cmd_state["mode"],
                        "theta_ref_deg": round(float(mav_snap["lua_theta_ref_deg"]), 1) if mav_snap["lua_theta_ref_deg"] is not None else round(math.degrees(pit_now), 1),
                        "yaw_ref_deg": round(float(mav_snap["lua_yaw_ref_deg"]), 1) if mav_snap["lua_yaw_ref_deg"] is not None else round(math.degrees(yw_now), 1),
                        "phi_ref_deg": 0.0,
                        "roll_shed": round(float(mav_snap["lua_roll_shed"]), 2),
                        "healthy_count": int(mav_snap["lua_healthy_count"]),
                        "degraded": int(mav_snap["lua_healthy_count"]) < sim.n_t,
                        "bar30_warn": not est.depth_valid,
                    }
                else:
                    if not cmd_state["paused"]:
                        with plant_lock:
                            pos_hint = sim.pos.copy() if (cmd_state["scenario"] == "CROSS_CURRENT" or sim.can_observe("position_xy_ned") or sim.can_observe("velocity_xy_body")) else None
                            est = sim.observer.update(sens, last_dshot, pos_hint, dt)
                            if cmd_state["scenario"] == "HOOP_RUN":
                                hoops = [(8.0, 0.0, 4.5), (17.0, 4.0, 8.5), (26.0, -2.0, 12.0), (16.0, -11.0, 6.5)]
                                best_hp = hoops[int((sim.t - cmd_state["scenario_t0"]) / 7.5) % len(hoops)]
                                cmd_state["target_yaw_rad"] = math.atan2(best_hp[1] - float(sim.pos[1]), best_hp[0] - float(sim.pos[0]))
                                cmd_state["target_depth"] = best_hp[2]
                            p_cmd = PilotCommand(
                                mode=cmd_state["mode"], surge=cmd_state["surge"], pitch=cmd_state["pitch"],
                                yaw=cmd_state["yaw"], roll=cmd_state["roll"],
                                target_depth_m=cmd_state["target_depth"],
                                target_yaw_rad=cmd_state["target_yaw_rad"],
                                target_track_y_m=cmd_state["target_track_y"],
                            )
                            _, dshot, c_diag = sim.controller.compute(
                                p_cmd, est, v_pack=sens.pack_v, bilge_leak=sens.bilge_leak_flag,
                                probe_mask=sim.observer.get_recovery_probe_mask(), dt=dt,
                            )
                            sens_next = sim.step_dshot(dshot, dt)
                            if sens_next is not None:
                                sens = sens_next
                            last_dshot = dshot
                    else:
                        with plant_lock:
                            est = sim.observer.update(sens, last_dshot, None, 1e-4)
                        c_diag = {"mode": cmd_state["mode"], "paused": True, "bar30_warn": not est.depth_valid}

                if clients:
                    with plant_lock:
                        payload = sim.telemetry_dict(est=est, ctrl_diag=c_diag, tether_enabled=cmd_state["tether_enabled"])
                    payload.update({
                        "mode": cmd_state["mode"],
                        "target_depth": round(float(cmd_state["target_depth"]), 2),
                        "ardupilot_active": bool(sitl_live and cmd_state["backend"] == "sitl"),
                        "sitl_configured": sitl_configured,
                        "backend": cmd_state["backend"],
                        "sitl_connected": bool(sitl_live),
                        "sitl_udp_port": ardupilot_udp_port,
                        "sitl_hz": sitl_state["hz"] if sitl_live else 0.0,
                        "sitl_pwms": sitl_state["pwms"],
                        "esc_armed_ready": bool(sitl_state["esc_armed_ready"]),
                        "mavlink_connected": bool(mav_snap["mavlink_connected"]),
                        "sitl_armed": bool(mav_snap["armed"]),
                        "sitl_ardusub_mode": mav_snap["ardusub_mode"],
                        "ardusub_messages": mav_snap["messages"],
                        "scenario": cmd_state["scenario"],
                        "paused": cmd_state["paused"],
                        "tuning": {
                            "enable_cavitation_guard": sim.ctrl_cfg.enable_cavitation_guard,
                            "enable_bank_to_turn": sim.ctrl_cfg.enable_bank_to_turn,
                            "enable_bg_feedforward": sim.ctrl_cfg.enable_bg_feedforward,
                            "enable_tether_pitch_ff": sim.ctrl_cfg.enable_tether_pitch_ff,
                            "kp_att_pitch": sim.ctrl_cfg.kp_att_pitch,
                            "kp_rate_pitch": sim.ctrl_cfg.kp_rate_pitch,
                            "kp_depth": sim.ctrl_cfg.kp_depth,
                            "speed_sched_gain": sim.ctrl_cfg.speed_sched_gain,
                        },
                    })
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
        stop_event.set()
        if mav_bridge is not None:
            mav_bridge.stop()
        if udp_sock_holder["sock"] is not None:
            try:
                udp_sock_holder["sock"].close()
            except OSError:
                pass
        httpd.shutdown()
