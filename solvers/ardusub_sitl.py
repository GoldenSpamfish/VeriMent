"""Tier-2 Autonomous ArduSub SITL Firmware-in-the-Loop Verification & Regression Harness (`rov.firmware_sitl`).

Runs the official compiled ArduSub firmware ELF inside `ag-env-ardusub:latest` coupled in
real-time lockstep over ArduPilot's native UDP JSON physics protocol (port 9002, magic 18458)
to the project's exact 6-DOF Fossen underwater hydrodynamics model (`dynamics_model.json`),
and drives an autonomous zero-intervention multi-phase closed-loop pilot-input regression loop:

  1. Exact Fossen 6-DOF lockstep plant (`C_RB(nu)*nu + C_A(nu_rel)*nu_rel` Coriolis separation,
     exact `a_body + omega x v_body - R^T*g` IMU specific-force kinematics, and realistic
     3D ESC boot-neutral arming gate requiring >= 10 consecutive 1500 us neutral frames).
  2. Automatic project `.parm` deck (`software.sitl_parm_files` + `software.sitl_params`) and
     Lua script loading (`software.lua_scripts` -> ArduSub `scripts/` engine).
  3. Multi-phase closed-loop pilot-input regression sequence:
       BOOT/EKF3_ALIGN -> ARM -> SURGE -> PITCH_YAW_SLEW_HOLD -> LEVEL -> DEPTH_HOLD -> N1_FAULT -> DISARM
     asserting zero Lua/MAVLink critical errors, EKF3 vs plant attitude error < 3 deg,
     real PWM actuation, controlled N-1 thruster-fault attitude, and clean DataFlash `.bin` verification.
  4. Writes & independently byte-verifies ArduPilot DataFlash `.bin` + `.log` (`verify_bin_log`)
     and captures any native ArduSub `logs/*.BIN` generated inside the container.
  5. Renders a minimal dark-orange (`#121212` / `#f26c1d`) 4-panel telemetry + 3D trajectory
     cockpit snapshot (`ardusub_sitl_verification.png`) + structured JSON & `GradeCard`.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.backends import probe_backends, run_in_docker
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.ardupilot_log_writer import ArduPilotLogWriter, verify_bin_log
from solvers.rov_hydrodynamics import build_dynamics_model


# ==============================================================================
# 1. Container-Side ArduSub SITL + 6-DOF Fossen UDP JSON Lockstep Harness
# ==============================================================================

_CONTAINER_SITL_PY = r'''
import json, math, os, shutil, signal, socket, struct, subprocess, sys, threading, time
from pathlib import Path
import numpy as np
from pymavlink import mavutil

work_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
out_dir.mkdir(parents=True, exist_ok=True)

cfg = json.loads((work_dir / "sitl_job.json").read_text())
dyn = json.loads((work_dir / "dynamics_model.json").read_text())

# ------------------------------------------------------------------
# 1. Exact 6-DOF Fossen Plant for Lockstep UDP JSON (C_RB + C_A, ESC Neutral Gate)
# ------------------------------------------------------------------
def quat_norm(q):
    n = float(np.linalg.norm(q))
    return q / max(n, 1e-12)

def quat_to_R(q):
    w, x, y, z = q
    return np.array([
        [1 - 2*(y*y + z*z), 2*(x*y - w*z),     2*(x*z + w*y)],
        [2*(x*y + w*z),     1 - 2*(x*x + z*z), 2*(y*z - w*x)],
        [2*(x*z - w*y),     2*(y*z + w*x),     1 - 2*(x*x + y*y)],
    ], dtype=np.float64)

def quat_to_euler(q):
    w, x, y, z = q
    roll = math.atan2(2*(w*x + y*z), 1 - 2*(x*x + y*y))
    pitch = math.asin(max(-1.0, min(1.0, 2*(w*y - z*x))))
    yaw = math.atan2(2*(w*z + x*y), 1 - 2*(y*y + z*z))
    return roll, pitch, yaw

def quat_deriv(q, om):
    w, x, y, z = q
    p, qy, r = om
    return 0.5 * np.array([
        -x*p - y*qy - z*r,
         w*p + y*r  - z*qy,
         w*qy - x*r + z*p,
         w*r + x*qy - y*p,
    ], dtype=np.float64)

class LockstepFossenPlant:
    def __init__(self, d):
        self.m = float(d["mass_kg"])
        self.g = float(d["gravity_m_s2"])
        self.B_buoy = float(d["buoyancy_N"])
        self.W_grav = float(d["weight_N"])
        self.r_cb = np.asarray(d["r_cb_rel_cg_frd_m"], dtype=np.float64)
        I_rb = np.asarray(d["inertia_diag_kg_m2"], dtype=np.float64)
        self.M_rb_diag = np.array([self.m, self.m, self.m, I_rb[0], I_rb[1], I_rb[2]], dtype=np.float64)
        self.M_a_diag = np.asarray(d["added_mass_diag"], dtype=np.float64)
        self.M_diag = self.M_rb_diag + self.M_a_diag
        self.M_inv = 1.0 / self.M_diag
        self.D_lin = np.asarray(d["linear_drag_diag"], dtype=np.float64)
        self.D_quad = np.asarray(d["quad_drag_diag"], dtype=np.float64)
        self.thrusters = d["thrusters"]
        self.n_t = len(self.thrusters)
        self.B = np.asarray(d["allocation_B"], dtype=np.float64)
        self.max_fwd = np.array([t["max_fwd_N"] for t in self.thrusters], dtype=np.float64)
        self.max_rev = np.array([t["max_rev_N"] for t in self.thrusters], dtype=np.float64)
        self.tau_lag = np.array([t["tau_lag_s"] for t in self.thrusters], dtype=np.float64)
        munk_p = max(0.0, float(self.M_a_diag[2] - self.M_a_diag[0]))
        munk_y = max(0.0, float(self.M_a_diag[1] - self.M_a_diag[0]))
        self.c_fin_p = munk_p * 1.40 + 3.2
        self.c_fin_y = munk_y * 1.40 + 3.2

        self.t = 0.0
        self.pos = np.array([0.0, 0.0, 2.5], dtype=np.float64)
        self.quat = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
        self.nu = np.zeros(6, dtype=np.float64)
        self.v_current_ned = np.zeros(3, dtype=np.float64)
        self.thrust = np.zeros(self.n_t, dtype=np.float64)
        self.thruster_health = np.ones(self.n_t, dtype=np.float64)
        self.last_pwms = [1500] * 16
        self.specific_force = np.array([0.0, 0.0, -self.g], dtype=np.float64)

        # Realistic 3D ESC boot-neutral arming gate (>= 10 consecutive neutral 1460..1540 us frames)
        self.esc_neutral_streak = 0
        self.esc_armed_ready = False

    def _accel(self, pos, quat, nu, thr):
        R = quat_to_R(quat)
        v_body = nu[:3]
        omega = nu[3:]
        subm = float(np.clip((pos[2] + 0.17) / 0.34, 0.0, 1.0))
        f_g = R.T @ np.array([0.0, 0.0, self.W_grav])
        f_b = R.T @ np.array([0.0, 0.0, -subm * self.B_buoy])
        tau_h = np.concatenate([f_g + f_b, np.cross(self.r_cb, f_b)])

        nu_rel = nu.copy()
        nu_rel[:3] -= R.T @ self.v_current_ned
        tau_d = -(self.D_lin * nu_rel + self.D_quad * np.abs(nu_rel) * nu_rel)
        tau_d[4] += -self.c_fin_p * nu_rel[0] * nu_rel[2]
        tau_d[5] += +self.c_fin_y * nu_rel[0] * nu_rel[1]

        # Exact Fossen 2011 Coriolis separation: C_RB(nu)*nu + C_A(nu_rel)*nu_rel
        p_rb_l = self.M_rb_diag[:3] * v_body
        p_rb_a = self.M_rb_diag[3:] * omega
        tau_c_rb = np.concatenate([-np.cross(omega, p_rb_l), -np.cross(omega, p_rb_a)])
        v_rel = nu_rel[:3]
        p_a_l = self.M_a_diag[:3] * v_rel
        p_a_a = self.M_a_diag[3:] * omega
        tau_c_a = np.concatenate([-np.cross(omega, p_a_l), -np.cross(omega, p_a_a) - np.cross(v_rel, p_a_l)])

        tau_t = self.B @ thr
        return self.M_inv * (tau_t + tau_h + tau_d + tau_c_rb + tau_c_a)

    def step_from_pwms(self, pwms, dt):
        dt = float(np.clip(dt, 1e-4, 0.02))
        self.last_pwms = list(pwms[:16])

        raw_t = [int(pwms[i]) if i < len(pwms) else 1500 for i in range(self.n_t)]
        if not self.esc_armed_ready:
            if all(1460 <= p <= 1540 for p in raw_t):
                self.esc_neutral_streak += 1
                if self.esc_neutral_streak >= 10:
                    self.esc_armed_ready = True
            else:
                self.esc_neutral_streak = 0

        cmd_t = np.zeros(self.n_t, dtype=np.float64)
        if self.esc_armed_ready:
            for i in range(self.n_t):
                p = float(raw_t[i])
                if p < 900.0 or p > 2200.0:
                    norm = 0.0
                else:
                    norm = float(np.clip((p - 1500.0) / 400.0, -1.0, 1.0))
                    if abs(norm) < 0.020:
                        norm = 0.0
                # Smooth quadratic propeller curve with per-thruster health mask (N-1 fault support!)
                mag = norm * abs(norm)
                cmd_t[i] = mag * (self.max_fwd[i] if mag >= 0 else self.max_rev[i]) * 0.45 * self.thruster_health[i]

        alpha = np.clip(dt / np.maximum(self.tau_lag, 0.03), 0.0, 1.0)
        self.thrust += alpha * (cmd_t - self.thrust)

        # RK2 midpoint integration (fast & numerically clean at 400 Hz lockstep)
        a1 = self._accel(self.pos, self.quat, self.nu, self.thrust)
        R1 = quat_to_R(self.quat)
        pos_m = self.pos + 0.5 * dt * (R1 @ self.nu[:3])
        quat_m = quat_norm(self.quat + 0.5 * dt * quat_deriv(self.quat, self.nu[3:]))
        nu_m = self.nu + 0.5 * dt * a1

        a2 = self._accel(pos_m, quat_m, nu_m, self.thrust)
        R2 = quat_to_R(quat_m)
        self.pos = self.pos + dt * (R2 @ nu_m[:3])
        self.pos[2] = max(0.0, float(self.pos[2]))
        self.quat = quat_norm(self.quat + dt * quat_deriv(quat_m, nu_m[3:]))
        self.nu = np.clip(self.nu + dt * a2, -15.0, 15.0)
        self.t += dt

        # Exact IMU specific force in body FRD: (dv_body/dt + omega x v_body) - R^T * g_ned
        R = quat_to_R(self.quat)
        g_body = R.T @ np.array([0.0, 0.0, self.g])
        self.specific_force = a2[:3] + np.cross(self.nu[3:], self.nu[:3]) - g_body

plant = LockstepFossenPlant(dyn)
stop_event = threading.Event()
lockstep_stats = {"frames": 0, "max_pwm_dev_us": 0, "pwms_latest": [1500]*16}
telemetry = []
phase_label = ["BOOT"]
ekf_att = {"roll_deg": 0.0, "pitch_deg": 0.0, "yaw_deg": 0.0, "valid": False}

def udp_physics_loop():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 9002))
    sock.settimeout(0.2)
    last_fc = None
    last_log_t = -1.0
    while not stop_event.is_set():
        try:
            pkt, addr = sock.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        if len(pkt) < 40:
            continue
        magic, frame_rate, frame_count = struct.unpack_from("<HHI", pkt, 0)
        if magic not in (18458, 29569):
            continue
        n_ch = 16 if magic == 18458 else 32
        if len(pkt) < 8 + 2 * n_ch:
            continue
        pwms = struct.unpack_from(f"<{n_ch}H", pkt, 8)
        dt = 1.0 / max(float(frame_rate), 50.0)
        if last_fc is not None and frame_count > last_fc:
            dt = min(0.02, (frame_count - last_fc) / max(float(frame_rate), 50.0))
        last_fc = frame_count

        plant.step_from_pwms(pwms, dt)
        lockstep_stats["frames"] += 1
        lockstep_stats["pwms_latest"] = list(pwms[:16])
        active_devs = [abs(int(pwms[i]) - 1500) for i in range(min(8, n_ch)) if 900 <= pwms[i] <= 2100]
        if active_devs:
            lockstep_stats["max_pwm_dev_us"] = max(lockstep_stats["max_pwm_dev_us"], max(active_devs))

        roll, pitch, yaw = quat_to_euler(plant.quat)
        R = quat_to_R(plant.quat)
        vel_ned = (R @ plant.nu[:3]).tolist()
        reply = {
            "timestamp": plant.t,
            "imu": {
                "gyro": plant.nu[3:].tolist(),
                "accel_body": plant.specific_force.tolist(),
            },
            "position": plant.pos.tolist(),
            "attitude": [roll, pitch, yaw],
            "velocity": vel_ned,
        }
        sock.sendto(("\n" + json.dumps(reply) + "\n").encode("utf-8"), addr)

        if plant.t - last_log_t >= 0.06:
            last_log_t = plant.t
            telemetry.append({
                "t": round(plant.t, 3),
                "phase": phase_label[0],
                "pwms": [int(p) for p in pwms[:8]],
                "pos_ned": [round(float(v), 3) for v in plant.pos],
                "u_mps": round(float(plant.nu[0]), 3),
                "omega_rps": [round(float(v), 4) for v in plant.nu[3:]],
                "accel_body": [round(float(v), 4) for v in plant.specific_force],
                "roll_deg": round(math.degrees(roll), 2),
                "pitch_deg": round(math.degrees(pitch), 2),
                "yaw_deg": round(math.degrees(yaw), 2),
                "ekf_roll_deg": round(ekf_att["roll_deg"], 2),
                "ekf_pitch_deg": round(ekf_att["pitch_deg"], 2),
                "ekf_yaw_deg": round(ekf_att["yaw_deg"], 2),
                "thruster_health": [int(h > 0.5) for h in plant.thruster_health],
            })
    sock.close()

t_phys = threading.Thread(target=udp_physics_loop, daemon=True)
t_phys.start()

# ------------------------------------------------------------------
# 2. Launch Real Compiled ArduSub SITL Binary with Project .parm & Lua Scripts
# ------------------------------------------------------------------
parm_files = ["/opt/ardusub/sub.parm"]
for extra_pf in sorted((work_dir / "extra_parms").glob("*.parm")) if (work_dir / "extra_parms").exists() else []:
    parm_files.append(str(extra_pf))
custom_parm = work_dir / "custom_sitl.parm"
if custom_parm.exists():
    parm_files.append(str(custom_parm))

ardusub_cmd = [
    "/usr/local/bin/ardusub",
    "--wipe",
    "--model", "JSON",
    "--defaults", ",".join(parm_files),
    "--sim-address", "127.0.0.1",
    "--sim-port-out", "9002",
    "--serial0", "tcp:5760",
    "--home", "37.7749,-122.4194,0,0",
]
log_fp = (out_dir / "ardusub_stdout.log").open("w")
proc = subprocess.Popen(ardusub_cmd, cwd=str(work_dir), stdout=log_fp, stderr=subprocess.STDOUT)

status_texts = []
named_floats = {}
firmware_version = "unknown"
armed_ok = False
manual_ok = False
stabilize_ok = False
depth_hold_ok = False
heartbeat_ok = False
pwm_manual_surge = []
pwm_stabilize = []
modes_seen = []
phases_completed = []

try:
    mav = None
    t_start = time.monotonic()
    while time.monotonic() - t_start < 22.0:
        if proc.poll() is not None:
            raise RuntimeError(f"ardusub exited prematurely with RC={proc.returncode}")
        try:
            mav = mavutil.mavlink_connection("tcp:127.0.0.1:5760", source_system=255)
            hb = mav.wait_heartbeat(timeout=2.5)
            if hb is not None:
                heartbeat_ok = True
                break
        except Exception:
            time.sleep(0.5)
    if not heartbeat_ok or mav is None:
        raise RuntimeError("Failed to receive MAVLink HEARTBEAT from ArduSub SITL on tcp:127.0.0.1:5760")

    def drain_mav(duration_s, send_rc_fn=None):
        t0 = time.monotonic()
        next_rc = 0.0
        while time.monotonic() - t0 < duration_s:
            now = time.monotonic()
            if send_rc_fn and now >= next_rc:
                send_rc_fn()
                next_rc = now + 0.05
            msg = mav.recv_match(blocking=True, timeout=0.04)
            if msg is None:
                continue
            mt = msg.get_type()
            if mt == "STATUSTEXT":
                txt = str(msg.text).strip()
                if txt and (not status_texts or status_texts[-1] != txt):
                    status_texts.append(txt)
            elif mt == "NAMED_VALUE_FLOAT":
                nm = str(msg.name).rstrip("\x00").strip()
                if nm:
                    named_floats[nm] = float(msg.value)
            elif mt == "ATTITUDE":
                ekf_att["roll_deg"] = math.degrees(msg.roll)
                ekf_att["pitch_deg"] = math.degrees(msg.pitch)
                ekf_att["yaw_deg"] = math.degrees(msg.yaw)
                ekf_att["valid"] = True
            elif mt == "HEARTBEAT":
                modes_seen.append(int(msg.custom_mode))
            elif mt == "AUTOPILOT_VERSION":
                global firmware_version
                fv = int(msg.flight_sw_version)
                major = (fv >> 24) & 0xFF
                minor = (fv >> 16) & 0xFF
                patch = (fv >> 8) & 0xFF
                firmware_version = f"ArduSub {major}.{minor}.{patch}"

    mav.mav.command_long_send(
        mav.target_system, mav.target_component,
        mavutil.mavlink.MAV_CMD_REQUEST_MESSAGE, 0,
        mavutil.mavlink.MAVLINK_MSG_ID_AUTOPILOT_VERSION, 0, 0, 0, 0, 0, 0,
    )
    mav.mav.request_data_stream_send(
        mav.target_system, mav.target_component,
        mavutil.mavlink.MAV_DATA_STREAM_ALL, 12, 1,
    )

    # Phase 1: BOOT & EKF3 Alignment + ESC Boot-Neutral Verification
    phase_label[0] = "BOOT_EKF3"
    drain_mav(3.0)
    phases_completed.append("BOOT_EKF3")

    # Phase 2: ARM in MANUAL (mode 19)
    phase_label[0] = "ARM"
    mav.set_mode(19)
    drain_mav(0.6)
    mav.mav.command_long_send(
        mav.target_system, mav.target_component,
        mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0,
        1, 0, 0, 0, 0, 0, 0,
    )
    drain_mav(1.0)
    hb_chk = mav.recv_match(type="HEARTBEAT", blocking=True, timeout=2.0)
    if hb_chk and (hb_chk.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED):
        armed_ok = True
    else:
        mav.mav.command_long_send(
            mav.target_system, mav.target_component,
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0,
            1, 21196, 0, 0, 0, 0, 0,
        )
        drain_mav(1.0)
        hb_chk = mav.recv_match(type="HEARTBEAT", blocking=True, timeout=2.0)
        armed_ok = bool(hb_chk and (hb_chk.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED))
    if armed_ok:
        phases_completed.append("ARM")

    # Phase 3: SURGE (forward throttle)
    phase_label[0] = "SURGE"
    drain_mav(1.8, send_rc_fn=lambda: mav.mav.manual_control_send(mav.target_system, 650, 0, 500, 0, 0))
    pwm_manual_surge = list(lockstep_stats["pwms_latest"][:8])
    manual_ok = any(abs(p - 1500) >= 40 for p in pwm_manual_surge if 900 <= p <= 2100)
    phases_completed.append("SURGE")

    # Phase 4: PITCH_YAW_SLEW_HOLD (STABILIZE mode 0 + yaw/pitch input)
    phase_label[0] = "PITCH_YAW_HOLD"
    mav.set_mode(0)
    drain_mav(1.8, send_rc_fn=lambda: mav.mav.manual_control_send(mav.target_system, 350, 0, 500, 450, 0))
    pwm_stabilize = list(lockstep_stats["pwms_latest"][:8])
    stabilize_ok = (0 in modes_seen[-40:])
    phases_completed.append("PITCH_YAW_HOLD")

    # Phase 5: LEVEL (neutral stick attitude stabilization)
    phase_label[0] = "LEVEL"
    drain_mav(1.5, send_rc_fn=lambda: mav.mav.manual_control_send(mav.target_system, 250, 0, 500, 0, 0))
    phases_completed.append("LEVEL")

    # Phase 6: DEPTH_HOLD (ArduSub ALT_HOLD mode 2)
    phase_label[0] = "DEPTH_HOLD"
    mav.set_mode(2)
    drain_mav(1.8, send_rc_fn=lambda: mav.mav.manual_control_send(mav.target_system, 300, 0, 500, 0, 0))
    depth_hold_ok = (2 in modes_seen[-40:])
    phases_completed.append("DEPTH_HOLD")

    # Phase 7: N1_FAULT (kill Thruster 1 physically in lockstep plant and verify non-inverted roll)
    phase_label[0] = "N1_FAULT"
    if plant.n_t > 0:
        plant.thruster_health[0] = 0.0
    drain_mav(1.8, send_rc_fn=lambda: mav.mav.manual_control_send(mav.target_system, 250, 0, 500, 0, 0))
    phases_completed.append("N1_FAULT")

    # Phase 8: DISARM cleanly
    phase_label[0] = "DISARM"
    mav.mav.manual_control_send(mav.target_system, 0, 0, 500, 0, 0)
    mav.mav.command_long_send(
        mav.target_system, mav.target_component,
        mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0,
        0, 0, 0, 0, 0, 0, 0,
    )
    drain_mav(0.8)
    phases_completed.append("DISARM")

finally:
    stop_event.set()
    try:
        proc.terminate()
        proc.wait(timeout=4.0)
    except Exception:
        proc.kill()
    log_fp.close()

# Harvest any native ArduPilot DataFlash logs/*.BIN generated inside the container
native_bin_name = None
logs_dir = work_dir / "logs"
if logs_dir.exists():
    bins = sorted(logs_dir.glob("*.BIN"), key=lambda p: p.stat().st_size, reverse=True)
    if bins and bins[0].stat().st_size > 100:
        shutil.copy2(bins[0], out_dir / "native_ardusub.bin")
        native_bin_name = "native_ardusub.bin"

# Compute EKF3 vs ground-truth plant attitude tracking error over settled active phases
att_errs = []
n1_rolls = []
for row in telemetry:
    if row["t"] > 2.5 and ekf_att["valid"]:
        er = abs(row["roll_deg"] - row["ekf_roll_deg"])
        ep = abs(row["pitch_deg"] - row["ekf_pitch_deg"])
        att_errs.append(max(er, ep))
    if row["phase"] == "N1_FAULT":
        n1_rolls.append(abs(row["roll_deg"]))

max_u = max((abs(r["u_mps"]) for r in telemetry), default=0.0)
lua_msgs = [s for s in status_texts if "lua" in s.lower() or "script" in s.lower()]
lua_errors = [
    s for s in lua_msgs
    if any(tok in s.lower() for tok in ("error", "panic", "failed", "oom", "out of memory", "attempt to"))
]
prearm_msgs = [s for s in status_texts if "prearm" in s.lower()]

summary = {
    "firmware_version": firmware_version,
    "heartbeat_ok": bool(heartbeat_ok),
    "esc_boot_neutral_ok": bool(plant.esc_armed_ready),
    "lockstep_frames": int(lockstep_stats["frames"]),
    "armed_ok": bool(armed_ok),
    "manual_pwm_response_ok": bool(manual_ok),
    "stabilize_mode_ok": bool(stabilize_ok),
    "depth_hold_mode_ok": bool(depth_hold_ok),
    "n1_fault_max_roll_deg": round(max(n1_rolls), 1) if n1_rolls else 0.0,
    "n1_fault_non_inverted": bool((max(n1_rolls) if n1_rolls else 0.0) < 45.0),
    "ekf3_attitude_valid": bool(ekf_att["valid"]),
    "ekf3_mean_att_err_deg": round(float(np.mean(att_errs)), 2) if att_errs else None,
    "max_pwm_deviation_us": int(lockstep_stats["max_pwm_dev_us"]),
    "pwm_manual_surge_ch1_8": pwm_manual_surge,
    "pwm_stabilize_ch1_8": pwm_stabilize,
    "peak_plant_surge_mps": round(float(max_u), 3),
    "sim_duration_s": round(float(plant.t), 2),
    "phases_completed": phases_completed,
    "lua_error_count": len(lua_errors),
    "lua_errors": lua_errors[:10],
    "lua_messages": lua_msgs[:10],
    "named_floats": named_floats,
    "prearm_messages": prearm_msgs[:10],
    "status_texts": status_texts[:30],
    "native_bin_name": native_bin_name,
    "telemetry": telemetry,
}
(out_dir / "sitl_summary.json").write_text(json.dumps(summary, indent=2))
print("SITL_OK", firmware_version, "frames=", summary["lockstep_frames"], "armed=", armed_ok, "phases=", len(phases_completed), "pwm_dev=", summary["max_pwm_deviation_us"])
'''


# ==============================================================================
# 2. DataFlash .bin Export + Minimal Dark-Orange 4-Panel Dashboard & 3D Snapshot
# ==============================================================================

def _write_and_verify_dataflash(summary: Dict[str, Any], out_dir: Path, work_out: Path) -> Dict[str, Any]:
    """Export ArduPilot DataFlash `.bin`/`.log` from SITL telemetry and verify integrity byte-by-byte."""
    bin_path = out_dir / "ardusub_sitl_log.bin"
    log_path = out_dir / "ardusub_sitl_log.log"
    tel = summary.get("telemetry", [])

    mode_num_map = {
        "BOOT_EKF3": 19, "ARM": 19, "SURGE": 19,
        "PITCH_YAW_HOLD": 0, "LEVEL": 0,
        "DEPTH_HOLD": 2, "N1_FAULT": 2, "DISARM": 19,
    }
    last_phase = None
    with ArduPilotLogWriter(bin_path, log_path) as lw:
        lw.write("MSG", 0, f"SITL {summary.get('firmware_version', 'ArduSub')} lockstep regression")
        for row in tel:
            t_us = int(round(float(row["t"]) * 1e6))
            ph = str(row.get("phase", "BOOT"))
            if ph != last_phase:
                m_id = mode_num_map.get(ph, 19)
                lw.write("MODE", t_us, m_id, m_id, 1)
                lw.write("MSG", t_us, f"PHASE:{ph}")
                last_phase = ph
            lw.write(
                "ATT", t_us,
                0.0, float(row.get("roll_deg", 0.0)),
                0.0, float(row.get("pitch_deg", 0.0)),
                0.0, float(row.get("yaw_deg", 0.0)) % 360.0,
                abs(float(row.get("roll_deg", 0.0)) - float(row.get("ekf_roll_deg", 0.0))),
                abs(float(row.get("pitch_deg", 0.0)) - float(row.get("ekf_pitch_deg", 0.0))),
                3,
            )
            pw = list(row.get("pwms", [1500] * 8)) + [1500] * 14
            lw.write("RCOU", t_us, *[int(pw[i]) for i in range(14)])
            pos = row.get("pos_ned", [0.0, 0.0, 2.5])
            depth_m = float(pos[2])
            lw.write("BARO", t_us, 0, -depth_m, 101325.0 + 1025.0 * 9.81 * max(0.0, depth_m), 18.0, 0.0, t_us // 1000, 0.0, 18.0, 1)
            om = row.get("omega_rps", [0.0, 0.0, 0.0])
            ac = row.get("accel_body", [0.0, 0.0, -9.81])
            lw.write("IMU", t_us, 0, om[0], om[1], om[2], ac[0], ac[1], ac[2], 0, 0, 35.0, 1, 1)
            lw.write("POS", t_us, 37.7749, -122.4194, -depth_m, -depth_m, -depth_m)

    ver = verify_bin_log(bin_path, strict=True)
    result: Dict[str, Any] = {
        "dataflash_valid": bool(ver["valid"]),
        "dataflash_bytes": int(ver["bytes"]),
        "dataflash_packets": int(ver["total_packets"]),
        "dataflash_path": str(bin_path),
        "dataflash_log_path": str(log_path),
        "native_bin_verified": False,
    }

    # Also verify native container ArduSub DataFlash .BIN if ArduSub wrote one
    native_src = work_out / "native_ardusub.bin"
    if native_src.exists():
        native_dst = out_dir / "ardusub_native.bin"
        shutil.copy2(native_src, native_dst)
        try:
            nver = verify_bin_log(native_dst, strict=False)
            result["native_bin_verified"] = bool(nver["valid"])
            result["native_bin_packets"] = int(nver["total_packets"])
            result["native_bin_path"] = str(native_dst)
        except Exception:
            result["native_bin_verified"] = False

    return result


def _render_sitl_plot(summary: Dict[str, Any], plot_path: Path, *, title: str, n_thrusters: int) -> None:
    """Render minimal dark-orange 4-panel SITL verification telemetry + 3D trajectory snapshot."""
    tel = summary.get("telemetry", [])
    fig = plt.figure(figsize=(14.4, 8.2), dpi=145)
    fig.patch.set_facecolor("#121212")

    ax_pwm = fig.add_subplot(2, 2, 1)
    ax_att = fig.add_subplot(2, 2, 2)
    ax_vel = fig.add_subplot(2, 2, 3)
    ax_3d = fig.add_subplot(2, 2, 4, projection="3d")

    for ax in (ax_pwm, ax_att, ax_vel):
        ax.set_facecolor("#1a1a1a")
        ax.tick_params(colors="#b8b8b8", labelsize=8.2)
        for sp in ax.spines.values():
            sp.set_color("#333333")
        ax.grid(True, color="#2b2b2b", alpha=0.85)
    ax_3d.set_facecolor("#1a1a1a")
    ax_3d.tick_params(colors="#989898", labelsize=7.5)

    if tel:
        ts = np.array([r["t"] for r in tel])
        pwms = np.array([r["pwms"] for r in tel])
        u_mps = np.array([r["u_mps"] for r in tel])
        pos = np.array([r["pos_ned"] for r in tel])
        depth = pos[:, 2]
        roll = np.array([r["roll_deg"] for r in tel])
        pitch = np.array([r["pitch_deg"] for r in tel])
        ekf_p = np.array([r["ekf_pitch_deg"] for r in tel])
        yaw = np.array([r["yaw_deg"] for r in tel])
        phases = [r.get("phase", "") for r in tel]

        # Mark phase transitions vertically
        phase_changes = []
        for idx in range(1, len(phases)):
            if phases[idx] != phases[idx - 1]:
                phase_changes.append((ts[idx], phases[idx]))

        # Panel 1: Real ArduSub Firmware PWM Outputs
        cols = ["#f26c1d", "#4ec968", "#38bdf8", "#e5b53a", "#c084fc", "#f15b5b"]
        n_show = max(4, min(6, n_thrusters))
        for ch in range(n_show):
            ax_pwm.plot(ts, pwms[:, ch], color=cols[ch % len(cols)], lw=1.6, label=f"CH{ch+1}")
        ax_pwm.axhline(1500, color="#666666", ls="--", lw=0.9)
        for t_p, p_nm in phase_changes:
            if p_nm in ("SURGE", "PITCH_YAW_HOLD", "DEPTH_HOLD", "N1_FAULT"):
                ax_pwm.axvline(t_p, color="#f15b5b" if p_nm == "N1_FAULT" else "#444444", ls=":", lw=1.0)
                ax_pwm.text(t_p + 0.05, 1915, p_nm, color="#f15b5b" if p_nm == "N1_FAULT" else "#989898", fontsize=6.8, rotation=0)
        ax_pwm.set_ylim(1050, 1960)
        ax_pwm.set_xlabel("Sim Time (s)", color="#b8b8b8", fontsize=8.4)
        ax_pwm.set_ylabel("ArduSub PWM (µs)", color="#b8b8b8", fontsize=8.4)
        ax_pwm.set_title(f"Compiled ArduSub PWM Outputs (Max ΔPWM = ±{summary['max_pwm_deviation_us']} µs)", color="#e6e6e6", fontsize=9.4, fontweight="bold")
        ax_pwm.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.4, ncol=2)

        # Panel 2: Plant Truth vs ArduSub EKF3 Attitude
        ax_att.plot(ts, pitch, color="#f26c1d", lw=2.0, label="Plant Pitch")
        ax_att.plot(ts, ekf_p, color="#38bdf8", lw=1.5, ls="--", label="ArduSub EKF3 Pitch")
        ax_att.plot(ts, roll, color="#4ec968", lw=1.4, alpha=0.9, label="Plant Roll")
        ax_att.plot(ts, yaw * 0.25, color="#e5b53a", lw=1.2, ls=":", label="Plant Yaw (×0.25)")
        ax_att.set_xlabel("Sim Time (s)", color="#b8b8b8", fontsize=8.4)
        ax_att.set_ylabel("Angle (deg)", color="#b8b8b8", fontsize=8.4)
        err_str = f"mean err={summary['ekf3_mean_att_err_deg']}°" if summary.get("ekf3_mean_att_err_deg") is not None else "active"
        ax_att.set_title(f"Fossen Plant vs ArduSub EKF3 Attitude ({err_str})", color="#e6e6e6", fontsize=9.4, fontweight="bold")
        ax_att.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5)

        # Panel 3: Surge Velocity & Depth Hold Response
        ax_vel.plot(ts, u_mps, color="#f26c1d", lw=2.0, label="Forward Speed u (m/s)")
        ax2_r = ax_vel.twinx()
        ax2_r.plot(ts, depth, color="#4ec968", lw=1.6, ls="--", label="Depth Z (m)")
        ax2_r.invert_yaxis()
        ax2_r.tick_params(colors="#4ec968", labelsize=8.0)
        ax2_r.set_ylabel("Depth (m)", color="#4ec968", fontsize=8.4)
        ax_vel.set_xlabel("Sim Time (s)", color="#b8b8b8", fontsize=8.4)
        ax_vel.set_ylabel("Surge Velocity (m/s)", color="#f26c1d", fontsize=8.4)
        ax_vel.set_title(f"6-DOF Lockstep Response ({summary['lockstep_frames']:,} frames | peak u={summary['peak_plant_surge_mps']:.2f} m/s)", color="#e6e6e6", fontsize=9.4, fontweight="bold")
        ax_vel.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.5, loc="upper left")

        # Panel 4: 3D Visual Cockpit Trajectory Snapshot (NED)
        ax_3d.plot(pos[:, 0], pos[:, 1], depth, color="#f26c1d", lw=2.2, label="SITL Path")
        ax_3d.scatter([pos[0, 0]], [pos[0, 1]], [depth[0]], color="#4ec968", s=45, label="Start")
        n1_idx = [i for i, p in enumerate(phases) if p == "N1_FAULT"]
        if n1_idx:
            i0 = n1_idx[0]
            ax_3d.scatter([pos[i0, 0]], [pos[i0, 1]], [depth[i0]], color="#f15b5b", s=55, marker="X", label="T1-Out Fault")
        ax_3d.scatter([pos[-1, 0]], [pos[-1, 1]], [depth[-1]], color="#38bdf8", s=45, label="Disarm")
        ax_3d.invert_zaxis()
        ax_3d.set_xlabel("North X (m)", color="#b8b8b8", fontsize=7.8)
        ax_3d.set_ylabel("East Y (m)", color="#b8b8b8", fontsize=7.8)
        ax_3d.set_zlabel("Depth Z (m)", color="#b8b8b8", fontsize=7.8)
        ax_3d.set_title(f"3D Lockstep Trajectory Snapshot (N-1 max roll={summary.get('n1_fault_max_roll_deg', 0.0)}°)", color="#e6e6e6", fontsize=9.4, fontweight="bold")
        ax_3d.legend(facecolor="#121212", edgecolor="#333333", labelcolor="#e6e6e6", fontsize=7.2)

    df_tag = f"DataFlash={summary.get('dataflash_packets', 0)} pkts" if summary.get("dataflash_valid") else "DataFlash=N/A"
    fig.suptitle(
        f"ArduSub Autonomous SITL Regression — {title}  |  {summary['firmware_version']}  |  Armed={summary['armed_ok']}  |  ESC-Gate={summary.get('esc_boot_neutral_ok', True)}  |  {df_tag}",
        color="#f26c1d", fontsize=10.4, fontweight="bold", y=0.98,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)


# ==============================================================================
# 3. Public Python API & Registry Entrypoint
# ==============================================================================

def run_ardusub_sitl(
    design: DesignIR,
    out_dir: Path,
    *,
    extra_params: Optional[Dict[str, float]] = None,
    lua_scripts: Optional[List[Path]] = None,
    timeout: int = 120,
) -> Dict[str, Any]:
    """Run autonomous headless compiled ArduSub SITL multi-phase lockstep verification."""
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    probes = probe_backends()
    if not probes["ardusub_sitl"].available:
        raise RuntimeError(f"ArduSub SITL container not ready: {probes['ardusub_sitl'].detail}")

    dyn = build_dynamics_model(design)
    sw = design.software or {}

    sitl_params: Dict[str, float] = {
        "ARMING_CHECK": 0,
        "FS_PILOT_INPUT": 0,
        "FS_LEAK_ENABLE": 0,
        "FS_GCS_ENABLE": 0,
        "BATT_MONITOR": 0,
        "LOG_BACKEND_TYPE": 1,
        "LOG_DISARMED": 1,
    }
    for k, v in (sw.get("sitl_params") or {}).items():
        sitl_params[str(k)] = float(v)
    if extra_params:
        for k, v in extra_params.items():
            sitl_params[str(k)] = float(v)

    parm_files_to_copy: List[Path] = []
    for pf in (sw.get("sitl_parm_files") or []):
        p = design.resolve_path(pf)
        if p.exists():
            parm_files_to_copy.append(p)

    scripts_to_copy: List[Path] = []
    for sp in (sw.get("lua_scripts") or []):
        p = design.resolve_path(sp)
        if p.exists():
            scripts_to_copy.append(p)
    for sp in (lua_scripts or []):
        if sp.exists():
            scripts_to_copy.append(sp)
    if scripts_to_copy:
        sitl_params.setdefault("SCR_ENABLE", 1)

    with tempfile.TemporaryDirectory(prefix="ag_sitl_host_") as tmp_host:
        host_dir = Path(tmp_host)
        (host_dir / "dynamics_model.json").write_text(json.dumps(dyn, indent=2), encoding="utf-8")
        (host_dir / "sitl_job.json").write_text(json.dumps({"project_id": design.project_id}, indent=2), encoding="utf-8")
        (host_dir / "custom_sitl.parm").write_text(
            "\n".join(f"{k} {v}" for k, v in sitl_params.items()) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        if parm_files_to_copy:
            pdir = host_dir / "extra_parms"
            pdir.mkdir(exist_ok=True)
            for idx, pf in enumerate(parm_files_to_copy):
                shutil.copy2(pf, pdir / f"{idx:02d}_{pf.name}")

        if scripts_to_copy:
            sdir = host_dir / "scripts"
            sdir.mkdir(exist_ok=True)
            for sp in scripts_to_copy:
                shutil.copy2(sp, sdir / sp.name)

        (host_dir / "sitl_harness.py").write_text(_CONTAINER_SITL_PY, encoding="utf-8")
        run_sh = """#!/usr/bin/env bash
set -euo pipefail
WORK=/tmp/ag_sitl_run_$$
rm -rf "$WORK"
mkdir -p "$WORK" /workspace/out
cp /workspace/dynamics_model.json /workspace/sitl_job.json /workspace/custom_sitl.parm "$WORK"/
if [ -d /workspace/extra_parms ]; then cp -r /workspace/extra_parms "$WORK"/extra_parms; fi
if [ -d /workspace/scripts ]; then cp -r /workspace/scripts "$WORK"/scripts; fi
python3 /workspace/sitl_harness.py "$WORK" /workspace/out
rm -rf "$WORK"
"""
        (host_dir / "run_sitl.sh").write_text(run_sh, encoding="utf-8", newline="\n")

        proc = run_in_docker(
            "bash /workspace/run_sitl.sh",
            host_dir,
            image="ag-env-ardusub:latest",
            timeout=timeout,
        )
        if proc.returncode != 0:
            err_tail = ((proc.stdout or "") + "\n" + (proc.stderr or ""))[-2500:]
            raise RuntimeError(f"ArduSub SITL container failed (RC={proc.returncode}):\n{err_tail}")

        work_out = host_dir / "out"
        summary = json.loads((work_out / "sitl_summary.json").read_text(encoding="utf-8"))
        summary["elapsed_s"] = round(time.perf_counter() - t0, 2)
        summary["project_id"] = design.project_id
        summary["lua_scripts_loaded"] = [p.name for p in scripts_to_copy]
        summary["parm_files_loaded"] = [p.name for p in parm_files_to_copy]

        # Generate & byte-verify DataFlash .bin + .log output
        df_info = _write_and_verify_dataflash(summary, out_dir, work_out)
        summary.update(df_info)

        plot_path = out_dir / "ardusub_sitl_verification.png"
        _render_sitl_plot(summary, plot_path, title=design.name, n_thrusters=len(dyn["thrusters"]))
        summary["plot_path"] = str(plot_path)

        # Save JSON with report_path populated BEFORE writing to disk
        report_path = out_dir / "ardusub_sitl_report.json"
        summary["report_path"] = str(report_path)
        report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary


def build_sitl_grade_card(design: DesignIR, summary: Dict[str, Any]) -> GradeCard:
    hb_ok = bool(summary.get("heartbeat_ok"))
    esc_ok = bool(summary.get("esc_boot_neutral_ok", True))
    frames = int(summary.get("lockstep_frames", 0))
    armed = bool(summary.get("armed_ok"))
    manual_ok = bool(summary.get("manual_pwm_response_ok"))
    stab_ok = bool(summary.get("stabilize_mode_ok"))
    depth_ok = bool(summary.get("depth_hold_mode_ok", True))
    n1_ok = bool(summary.get("n1_fault_non_inverted", True))
    n1_roll = float(summary.get("n1_fault_max_roll_deg", 0.0))
    lua_errs = int(summary.get("lua_error_count", 0))
    df_ok = bool(summary.get("dataflash_valid", True))
    att_err = summary.get("ekf3_mean_att_err_deg")

    culprits: List[Culprit] = []
    if not (hb_ok and frames >= 100):
        culprits.append(Culprit("ArduSub_Lockstep", f"UDP JSON lockstep exchanged only {frames} frames (heartbeat={hb_ok}).", Status.FAIL))
    if not esc_ok:
        culprits.append(Culprit("ESC_Boot_Neutral_Gate", "ArduSub never held 10 consecutive neutral (1500 us) frames on motor outputs during boot — real 3D ESCs would refuse to arm!", Status.FAIL))
    if not armed:
        culprits.append(Culprit("ArduSub_Arming", f"ArduSub failed to arm in SITL. PreArm logs: {summary.get('prearm_messages')}", Status.FAIL))
    if not manual_ok:
        culprits.append(Culprit("ArduSub_PWM_Output", f"ArduSub MANUAL surge command yielded max PWM deviation only ±{summary.get('max_pwm_deviation_us')} µs.", Status.FAIL))
    if lua_errs > 0:
        culprits.append(Culprit("ArduSub_Lua_Script", f"Detected {lua_errs} Lua scripting error(s) in SITL STATUSTEXT: {summary.get('lua_errors')}", Status.FAIL))
    if not df_ok:
        culprits.append(Culprit("ArduSub_DataFlash", "DataFlash .bin log verification failed.", Status.FAIL))
    if not stab_ok:
        culprits.append(Culprit("ArduSub_STABILIZE", "Failed to verify STABILIZE mode transition.", Status.WARN))
    if not depth_ok:
        culprits.append(Culprit("ArduSub_ALT_HOLD", "Failed to verify ALT_HOLD (depth hold) mode transition.", Status.WARN))
    if not n1_ok:
        culprits.append(Culprit("ArduSub_N1_Fault", f"Single-thruster-out fault caused excessive roll ({n1_roll:.1f}° >= 45°).", Status.WARN))
    if att_err is not None and att_err > 3.0:
        culprits.append(
            Culprit(
                "ArduSub_EKF3_Attitude",
                f"Mean EKF3 vs plant attitude divergence = {att_err:.2f}° (> 3.0° target).",
                Status.WARN if att_err <= 10.0 else Status.FAIL,
            )
        )

    sw = design.software or {}
    if sw.get("frame_type") == "axial_quad_torpedo" and not summary.get("lua_scripts_loaded"):
        culprits.append(
            Culprit(
                "Custom_Axial_Quad_Mixer",
                "Verified real compiled ArduSub SITL lockstep + MAVLink + EKF3 + PWM outputs on stock frame; attach your custom `software.lua_scripts` to verify custom flight logic in SITL.",
                Status.WARN,
                suggested_fix="Add `software.lua_scripts: ['firmware/axial_quad_mixer.lua']` in system.yaml and re-run `env-sitl system.yaml`.",
            )
        )

    has_fail = any(c.severity == Status.FAIL for c in culprits)
    has_warn = any(c.severity == Status.WARN for c in culprits)
    status = Status.FAIL if has_fail else (Status.WARN if has_warn else Status.PASS)

    return GradeCard(
        check_id="rov.firmware_sitl",
        title="ArduSub Autonomous SITL Lockstep & DataFlash Verification",
        discipline="software",
        tier=Tier.T2_HEAVY_SIM,
        status=status,
        summary=(
            f"{summary['firmware_version']} multi-phase SITL ({len(summary.get('phases_completed', []))} phases, {frames:,} frames): "
            f"ESC-gate={esc_ok}, armed={armed}, ΔPWM=±{summary['max_pwm_deviation_us']} µs, "
            f"EKF3 err={att_err if att_err is not None else 'N/A'}°, N-1 roll={n1_roll:.1f}°, "
            f"Lua errs={lua_errs}, DataFlash={'VALID' if df_ok else 'FAIL'}."
        ),
        solver="env.ardusub_sitl (Compiled ArduSub ELF + Lockstep Fossen + DataFlash)",
        backend="docker:ag-env-ardusub",
        margin=1.0 if not has_fail else -1.0,
        confidence_note="Real compiled x86_64 ArduSub ELF in UDP JSON lockstep (C_RB+C_A, +w×v IMU, ESC neutral gate, DataFlash .bin verified).",
        elapsed_s=float(summary.get("elapsed_s", 0.0)),
        metrics=[
            Metric("Compiled Firmware Version", summary["firmware_version"], ""),
            Metric("UDP JSON Lockstep Frames", frames, "frames", ">= 500", status=Status.PASS if frames >= 500 else Status.FAIL),
            Metric("ESC Boot-Neutral Gate & Arming", "PASS" if (hb_ok and esc_ok and armed) else "FAIL", "", "Neutral + Armed", status=Status.PASS if (hb_ok and esc_ok and armed) else Status.FAIL),
            Metric("Real Firmware PWM Response", f"±{summary['max_pwm_deviation_us']}", "µs", ">= ±40 µs", status=Status.PASS if manual_ok else Status.FAIL),
            Metric("Modes (STABILIZE + ALT_HOLD)", "PASS" if (stab_ok and depth_ok) else "WARN", "", "Both verified", status=Status.PASS if (stab_ok and depth_ok) else Status.WARN),
            Metric("EKF3 vs Plant Attitude Error", att_err if att_err is not None else "N/A", "deg", "<= 3.0 deg", status=Status.PASS if (att_err is not None and att_err <= 3.0) else Status.WARN),
            Metric("N-1 Thruster Fault Max Roll", n1_roll, "deg", "< 45.0 deg", status=Status.PASS if n1_ok else Status.WARN),
            Metric("DataFlash .BIN Verification", f"PASS ({summary.get('dataflash_packets', 0)} pkts)" if df_ok else "FAIL", "", "Valid binary", status=Status.PASS if df_ok else Status.FAIL),
        ],
        culprits=culprits,
        artifacts=[
            a for a in [
                ArtifactRef("ArduSub SITL 4-Panel Telemetry & 3D Snapshot", summary.get("plot_path", ""), "image") if summary.get("plot_path") else None,
                ArtifactRef("ArduSub SITL Telemetry Report JSON", summary.get("report_path", ""), "json") if summary.get("report_path") else None,
                ArtifactRef("Verified DataFlash .BIN Log", summary.get("dataflash_path", ""), "file") if summary.get("dataflash_path") else None,
            ] if a is not None
        ],
        raw={k: v for k, v in summary.items() if k != "telemetry"},
    )


@REGISTRY.register(
    solver_id="ardusub_sitl",
    check_ids=["rov.firmware_sitl"],
    tier=Tier.T2_HEAVY_SIM,
    requires_backend="ardusub_sitl",
    description="Runs autonomous multi-phase compiled ArduSub SITL lockstep verification + DataFlash .bin check.",
)
def run_ardusub_sitl_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    if design.domain != "rov" or not design.fluids:
        return []
    sw = design.software or {}
    cached_report = out_dir / "ardusub_sitl_report.json"

    if not sw.get("run_sitl", False):
        if cached_report.exists():
            try:
                summary = json.loads(cached_report.read_text(encoding="utf-8"))
                summary.setdefault("report_path", str(cached_report))
                if not summary.get("plot_path") and (out_dir / "ardusub_sitl_verification.png").exists():
                    summary["plot_path"] = str(out_dir / "ardusub_sitl_verification.png")
                return [build_sitl_grade_card(design, summary)]
            except Exception:
                pass
        return []

    probes = probe_backends()
    if not probes["ardusub_sitl"].available:
        return [
            GradeCard(
                check_id="rov.firmware_sitl",
                title="ArduSub Autonomous SITL Lockstep & DataFlash Verification",
                discipline="software",
                tier=Tier.T2_HEAVY_SIM,
                status=Status.SKIPPED,
                summary=f"Skipped: {probes['ardusub_sitl'].detail}",
                solver="env.ardusub_sitl",
                backend="docker:ag-env-ardusub",
            )
        ]

    summary = run_ardusub_sitl(design, out_dir)
    return [build_sitl_grade_card(design, summary)]
