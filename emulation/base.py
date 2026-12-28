"""Domain-Agnostic Firmware & Hardware Emulation Base Contracts (`emulation.base`).

Provides the unified abstraction layer for Software-in-the-Loop (SITL) and Virtual-MCU
emulation across any hardware domain:
  - **ArduPilot SITL** (`Copter`, `Plane`, `Rover`, `Sub`, `Heli`) via UDP JSON lockstep (port 9002)
  - **PX4 SITL** via MAVLink lockstep (`HIL_SENSOR` / `HIL_ACTUATOR_CONTROLS`, TCP 4560)
  - **MCU / Arduino / 3D Printer Emulation** (`VirtualMCUBus` -> Python firmware shim,
    SimulAVR, Renode STM32/RP2040/ESP32, QEMU ARM, or Klipper `linux_mcu`)

Projects plug in domain-specific physics by subclassing `PlantModel` in `<project>/sim/*.py`
and referencing it in `system.yaml` (`software.emulation.plant_plugin`).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import importlib.util
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from env_core.schema import Culprit, DesignIR, Metric


@dataclass
class MissionPhase:
    """Declarative closed-loop test phase executed by any firmware or MCU emulator."""

    name: str
    duration_s: float
    mode: str = "MANUAL"
    commands: Dict[str, Any] = field(default_factory=dict)
    fault: Optional[Dict[str, Any]] = None
    assertions: Dict[str, Any] = field(default_factory=dict)


@dataclass
class EmulationResult:
    """Standardized result returned by ArduPilot, PX4, and MCU emulation harnesses."""

    passed: bool
    target: str                         # ardupilot | px4 | mcu_sim | klipper_sim
    firmware_version: str
    lockstep_frames: int
    sim_time_s: float
    phases_completed: List[str] = field(default_factory=list)
    summary: str = ""
    metrics: List[Metric] = field(default_factory=list)
    culprits: List[Culprit] = field(default_factory=list)
    artifacts: List[Tuple[str, str, str]] = field(default_factory=list)  # (label, path, kind)
    raw: Dict[str, Any] = field(default_factory=dict)


class PlantModel(ABC):
    """Domain-agnostic physical plant stepped in lockstep with real or emulated firmware."""

    @abstractmethod
    def reset(self) -> Dict[str, Any]:
        """Reset plant state to t=0 and return initial sensor observations."""

    @abstractmethod
    def step(self, actuators: Dict[str, Any], dt: float) -> Dict[str, Any]:
        """Advance physical state by `dt` seconds given actuator commands; return sensor dict."""

    @abstractmethod
    def state_snapshot(self) -> Dict[str, Any]:
        """Return ground-truth physical state dictionary for logging & assertion checks."""

    def inject_fault(self, fault_name: str, payload: Optional[Dict[str, Any]] = None) -> None:
        """Optional runtime fault injection (e.g., motor-out, thermistor-open, heater-stuck)."""
        return None


def _euler_zyx_to_rotmat(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """Aerospace ZYX body-to-NED rotation matrix R_b2n = Rz(yaw) @ Ry(pitch) @ Rx(roll)."""
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    return np.array(
        [
            [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr],
        ],
        dtype=np.float64,
    )


class Generic6DOFPlant(PlantModel):
    """Lightweight domain-agnostic 6-DOF rigid-body vehicle plant for ArduPilot/PX4 lockstep tests.

    Suitable as a baseline for quadcopters, rovers, fixed-wing craft, or custom robotics before
    a project provides its own high-fidelity `sim/plant.py` plugin.
    """

    def __init__(
        self,
        *,
        mass_kg: float = 2.0,
        inertia_diag: Tuple[float, float, float] = (0.04, 0.04, 0.07),
        max_thrust_n: float = 40.0,
        linear_drag: Tuple[float, float, float] = (0.4, 0.4, 0.8),
        gravity_m_s2: float = 9.80665,
        ground_z_ned_m: float = 0.0,
        bidirectional: bool = False,
    ) -> None:
        self.mass_kg = float(mass_kg)
        self.inertia = np.asarray(inertia_diag, dtype=np.float64)
        self.max_thrust_n = float(max_thrust_n)
        self.drag = np.asarray(linear_drag, dtype=np.float64)
        self.g = float(gravity_m_s2)
        self.ground_z = float(ground_z_ned_m)
        self.bidirectional = bool(bidirectional)
        self.reset()

    def reset(self) -> Dict[str, Any]:
        self.t = 0.0
        self.pos_ned = np.array([0.0, 0.0, self.ground_z], dtype=np.float64)
        self.vel_ned = np.zeros(3, dtype=np.float64)
        self.euler_rad = np.zeros(3, dtype=np.float64)  # roll, pitch, yaw
        self.gyro_rad_s = np.zeros(3, dtype=np.float64)
        self.accel_body = np.array([0.0, 0.0, -self.g], dtype=np.float64)
        self.motor_fault_idx: Optional[int] = None
        return self.sensor_frame()

    def inject_fault(self, fault_name: str, payload: Optional[Dict[str, Any]] = None) -> None:
        if fault_name == "motor_out" and payload:
            self.motor_fault_idx = int(payload.get("index", 0))

    def step(self, actuators: Dict[str, Any], dt: float) -> Dict[str, Any]:
        neutral_us = 1500.0 if self.bidirectional else 1000.0
        armed = actuators.get("armed", True)
        if armed is False:
            u = np.zeros(4, dtype=np.float64)
        else:
            pwms = list(actuators.get("pwm") or [neutral_us, neutral_us, neutral_us, neutral_us])
            if len(pwms) < 4:
                pwms = pwms + [neutral_us] * (4 - len(pwms))
            arr = np.asarray(pwms[:4], dtype=np.float64)
            if self.bidirectional:
                u = np.clip((arr - 1500.0) / 500.0, -1.0, 1.0)
            else:
                u = np.clip((arr - 1000.0) / 1000.0, 0.0, 1.0)
        if self.motor_fault_idx is not None and 0 <= self.motor_fault_idx < len(u):
            u[self.motor_fault_idx] = 0.0

        # Simple X-quad thrust & torque mapping (vertical lift along body -Z)
        thrust_n = float(np.mean(u)) * self.max_thrust_n
        tau_roll = (u[1] + u[2] - u[0] - u[3]) * 0.25 * self.max_thrust_n * 0.15
        tau_pitch = (u[0] + u[2] - u[1] - u[3]) * 0.25 * self.max_thrust_n * 0.15
        tau_yaw = (u[0] + u[1] - u[2] - u[3]) * 0.05 * self.max_thrust_n * 0.15
        tau = np.array([tau_roll, tau_pitch, tau_yaw], dtype=np.float64) - 0.18 * self.gyro_rad_s

        ang_acc = tau / np.maximum(self.inertia, 1e-4)
        self.gyro_rad_s += ang_acc * dt

        # ZYX Euler kinematics from body angular rates [p, q, r]
        r, p, y = float(self.euler_rad[0]), float(self.euler_rad[1]), float(self.euler_rad[2])
        cr, sr = math.cos(r), math.sin(r)
        cp = max(math.cos(p), 1e-3)
        tp = math.tan(p)
        wx, wy, wz = float(self.gyro_rad_s[0]), float(self.gyro_rad_s[1]), float(self.gyro_rad_s[2])
        r_dot = wx + wy * sr * tp + wz * cr * tp
        p_dot = wy * cr - wz * sr
        y_dot = (wy * sr + wz * cr) / cp
        self.euler_rad[0] = float(np.clip(r + r_dot * dt, -1.2, 1.2))
        self.euler_rad[1] = float(np.clip(p + p_dot * dt, -1.2, 1.2))
        y_new = y + y_dot * dt
        self.euler_rad[2] = float(math.atan2(math.sin(y_new), math.cos(y_new)))

        r_b2n = _euler_zyx_to_rotmat(
            float(self.euler_rad[0]), float(self.euler_rad[1]), float(self.euler_rad[2])
        )
        thrust_ned = r_b2n @ np.array([0.0, 0.0, -thrust_n], dtype=np.float64)
        gravity_ned = np.array([0.0, 0.0, self.mass_kg * self.g], dtype=np.float64)
        force_ned = thrust_ned + gravity_ned - self.drag * self.vel_ned
        acc_ned = force_ned / max(self.mass_kg, 1e-3)

        self.vel_ned += acc_ned * dt
        self.pos_ned += self.vel_ned * dt
        if self.pos_ned[2] > self.ground_z:
            self.pos_ned[2] = self.ground_z
            self.vel_ned[:] = 0.0
            self.gyro_rad_s[:] = 0.0
            self.euler_rad[:2] *= 0.85
            acc_ned = np.zeros(3, dtype=np.float64)
            r_b2n = _euler_zyx_to_rotmat(
                float(self.euler_rad[0]), float(self.euler_rad[1]), float(self.euler_rad[2])
            )

        # Specific force measured by body-fixed IMU accelerometer: R_n2b @ (acc_ned - g_ned)
        self.accel_body = r_b2n.T @ (acc_ned - np.array([0.0, 0.0, self.g], dtype=np.float64))
        self.t += dt
        return self.sensor_frame()

    def sensor_frame(self) -> Dict[str, Any]:
        return {
            "timestamp": round(self.t, 6),
            "imu": {
                "gyro": [float(x) for x in self.gyro_rad_s],
                "accel_body": [float(x) for x in self.accel_body],
            },
            "position": [float(x) for x in self.pos_ned],
            "attitude": [float(x) for x in self.euler_rad],
            "velocity": [float(x) for x in self.vel_ned],
        }

    def state_snapshot(self) -> Dict[str, Any]:
        return self.sensor_frame()


class GenericMechatronicPlant(PlantModel):
    """Domain-agnostic stepper-axis + thermal heater/thermistor plant for Arduino & 3D Printer emulation.

    Models:
      - Linear axis position/velocity (`x_mm`) driven by step pulses + dir pin, with endstop switches
      - Heated zone (`temp_c`, e.g., 3D printer hotend/bed or enclosure) with thermal capacitance,
        PWM heater duty cycle, ambient loss, and thermistor open/short fault injection
    """

    def __init__(
        self,
        *,
        axis_travel_mm: float = 250.0,
        steps_per_mm: float = 80.0,
        ambient_c: float = 25.0,
        heater_power_w: float = 60.0,
        thermal_cap_j_k: float = 35.0,
        thermal_loss_w_k: float = 0.22,
    ) -> None:
        self.axis_travel_mm = float(axis_travel_mm)
        self.steps_per_mm = float(steps_per_mm)
        self.ambient_c = float(ambient_c)
        self.heater_power_w = float(heater_power_w)
        self.thermal_cap_j_k = float(thermal_cap_j_k)
        self.thermal_loss_w_k = float(thermal_loss_w_k)
        self.reset()

    def reset(self) -> Dict[str, Any]:
        self.t = 0.0
        self.axis_pos_mm = 40.0
        self.temp_c = self.ambient_c
        self.heater_duty = 0.0
        self.thermistor_fault: Optional[str] = None
        self.overtravel_fault = False
        return self.state_snapshot()

    def inject_fault(self, fault_name: str, payload: Optional[Dict[str, Any]] = None) -> None:
        if fault_name in ("thermistor_open", "thermistor_short", "heater_decoupled"):
            self.thermistor_fault = fault_name

    def step(self, actuators: Dict[str, Any], dt: float) -> Dict[str, Any]:
        # Stepper motion from step_rate_hz or delta_steps + dir (+1/-1)
        step_dir = 1.0 if float(actuators.get("step_dir", 1.0)) >= 0 else -1.0
        if "delta_steps" in actuators:
            delta_mm = float(actuators["delta_steps"]) / max(self.steps_per_mm, 1e-3) * step_dir
        else:
            step_hz = float(actuators.get("step_rate_hz", 0.0))
            delta_mm = (step_hz * dt) / max(self.steps_per_mm, 1e-3) * step_dir

        new_pos = self.axis_pos_mm + delta_mm
        if new_pos < -0.5 or new_pos > self.axis_travel_mm + 0.5:
            self.overtravel_fault = True
        self.axis_pos_mm = float(np.clip(new_pos, 0.0, self.axis_travel_mm))

        # Thermal plant (first-order RC thermal mass)
        self.heater_duty = float(np.clip(actuators.get("heater_pwm", 0.0), 0.0, 1.0))
        q_in = 0.0 if self.thermistor_fault == "heater_decoupled" else (self.heater_duty * self.heater_power_w)
        q_loss = self.thermal_loss_w_k * (self.temp_c - self.ambient_c)
        self.temp_c += ((q_in - q_loss) / max(self.thermal_cap_j_k, 1e-3)) * dt
        self.t += dt
        return self.state_snapshot()

    def state_snapshot(self) -> Dict[str, Any]:
        reported_temp = self.temp_c
        if self.thermistor_fault == "thermistor_open":
            reported_temp = -273.0
        elif self.thermistor_fault == "thermistor_short":
            reported_temp = 999.0
        return {
            "t_s": round(self.t, 4),
            "axis_pos_mm": round(self.axis_pos_mm, 4),
            "endstop_min": self.axis_pos_mm <= 0.05,
            "endstop_max": self.axis_pos_mm >= self.axis_travel_mm - 0.05,
            "overtravel_fault": self.overtravel_fault,
            "true_temp_c": round(self.temp_c, 3),
            "thermistor_temp_c": round(reported_temp, 3),
            "heater_pwm": round(self.heater_duty, 4),
        }


def load_plant_plugin(design: DesignIR, plugin_rel: str) -> PlantModel:
    """Dynamically load a project-local `PlantModel` subclass or `build_plant(design)` factory."""
    fp = design.resolve_path(plugin_rel)
    if not fp.exists():
        raise FileNotFoundError(f"Emulation plant_plugin not found: {fp}")
    spec = importlib.util.spec_from_file_location(f"veriment_plant_{fp.stem}", str(fp))
    if not spec or not spec.loader:
        raise ImportError(f"Could not load plant plugin: {fp}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if hasattr(mod, "build_plant"):
        return mod.build_plant(design)
    for obj in vars(mod).values():
        if isinstance(obj, type) and issubclass(obj, PlantModel) and obj is not PlantModel:
            return obj()
    raise ValueError(f"No build_plant(design) or PlantModel subclass found in {fp}")
