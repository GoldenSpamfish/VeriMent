"""PX4 SITL MAVLink Lockstep Scaffolding (`emulation.px4_bridge`).

Provides the structural foundation for running PX4 Autopilot SITL (`px4_sitl_default`) in
lockstep over MAVLink v2 TCP (`port 4560`: `HIL_SENSOR` [msg 107], `HIL_GPS` [msg 113],
and `HIL_ACTUATOR_CONTROLS` [msg 93]) coupled to any Veriment `PlantModel`.

Uses Veriment's zero-dependency `emulation.mavlink_bridge` framing so PX4 targets share
identical telemetry, DataFlash/ULog artifact contracts, and `GradeCard` output with ArduPilot.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from typing import Any, Dict, List, Optional, Tuple

from emulation.base import PlantModel
from emulation.mavlink_bridge import pack_mavlink2


# Standard PX4 MAVLink Lockstep Message IDs + CRC Extras
MSG_HIL_ACTUATOR_CONTROLS = 93
CRC_HIL_ACTUATOR_CONTROLS = 47

MSG_HIL_SENSOR = 107
CRC_HIL_SENSOR = 108

MSG_HIL_GPS = 113
CRC_HIL_GPS = 124


@dataclass
class PX4Config:
    """Connection parameters for PX4 SITL MAVLink TCP lockstep."""

    host: str = "127.0.0.1"
    tcp_port: int = 4560
    dt_s: float = 0.004
    airframe: str = "iris"
    docker_image: str = "px4io/px4-dev-simulation-focal:latest"


def pack_hil_sensor(
    time_usec: int,
    accel_xyz: Tuple[float, float, float],
    gyro_xyz: Tuple[float, float, float],
    mag_xyz: Tuple[float, float, float] = (0.21, 0.0, 0.42),
    abs_pressure_hpa: float = 1013.25,
    pressure_alt_m: float = 0.0,
    temperature_c: float = 25.0,
    fields_updated: int = 0x1FFF,
) -> bytes:
    """Pack MAVLink `HIL_SENSOR` (ID 107) payload for PX4 lockstep step advancement."""
    return struct.pack(
        "<QfffffffffffffI",
        int(time_usec),
        float(accel_xyz[0]), float(accel_xyz[1]), float(accel_xyz[2]),
        float(gyro_xyz[0]), float(gyro_xyz[1]), float(gyro_xyz[2]),
        float(mag_xyz[0]), float(mag_xyz[1]), float(mag_xyz[2]),
        float(abs_pressure_hpa),
        0.0,  # diff_pressure
        float(pressure_alt_m),
        float(temperature_c),
        int(fields_updated),
    )


def unpack_hil_actuator_controls(payload: bytes) -> Optional[Dict[str, Any]]:
    """Decode PX4 `HIL_ACTUATOR_CONTROLS` (ID 93) -> normalized `[-1..+1]` controls & mode.

    Zero-pads MAVLink v2 wire payloads whose trailing zero bytes were truncated.
    """
    if not payload or len(payload) > 81:
        return None
    padded = payload.ljust(81, b"\x00")
    time_usec = struct.unpack_from("<Q", padded, 0)[0]
    flags = struct.unpack_from("<Q", padded, 8)[0]
    controls = list(struct.unpack_from("<16f", padded, 16))
    mode = padded[80]
    return {"time_usec": time_usec, "flags": flags, "controls": controls, "mode": mode}


class PX4LockstepBridge:
    """Encoder/decoder harness coupling any Veriment `PlantModel` to PX4 MAVLink lockstep."""

    def __init__(self, plant: PlantModel, cfg: Optional[PX4Config] = None) -> None:
        self.plant = plant
        self.cfg = cfg or PX4Config()
        self._seq = 0

    def build_sensor_frame(self, obs: Dict[str, Any]) -> bytes:
        t_us = int(round(float(obs.get("timestamp", 0.0)) * 1e6))
        imu = obs.get("imu") or {}
        accel = tuple(imu.get("accel_body", (0.0, 0.0, -9.80665)))
        gyro = tuple(imu.get("gyro", (0.0, 0.0, 0.0)))
        pos = obs.get("position") or (0.0, 0.0, 0.0)
        alt_m = -float(pos[2])
        payload = pack_hil_sensor(t_us, accel, gyro, pressure_alt_m=alt_m)
        frame = pack_mavlink2(MSG_HIL_SENSOR, payload, seq=self._seq, sysid=1, compid=1)
        self._seq = (self._seq + 1) & 0xFF
        return frame

    def step_from_actuator_payload(self, payload: bytes, dt_s: Optional[float] = None) -> Tuple[Dict[str, Any], bytes]:
        decoded = unpack_hil_actuator_controls(payload)
        if not decoded:
            raise ValueError("Malformed HIL_ACTUATOR_CONTROLS payload (empty or > 81 bytes)")
        # Map PX4 normalized [0..1] controls into standard [1000..2000] us PWM for generic PlantModel
        pwms = [int(round(1000.0 + max(0.0, min(1.0, c)) * 1000.0)) for c in decoded["controls"][:8]]
        obs = self.plant.step({"pwm": pwms, "controls": decoded["controls"]}, dt_s or self.cfg.dt_s)
        return obs, self.build_sensor_frame(obs)
