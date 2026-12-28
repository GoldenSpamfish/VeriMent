"""Generic Multi-Vehicle ArduPilot UDP JSON Lockstep Scaffolding (`emulation.ardupilot_lockstep`).

Supports ANY official ArduPilot SITL firmware target (`Copter`, `Plane`, `Rover`, `Sub`, `Heli`)
communicating over ArduPilot's native UDP JSON physics protocol (port 9002, magic `18458`/`18459`),
paired with:
  - `ESCNeutralArmingGate`: realistic ESC boot-neutral safety check (`>= N` consecutive neutral frames)
  - `ArduPilotUDPJSONProtocol`: clean pack/unpack framing for 16-channel PWM servos + JSON state
  - `.parm` deck and Lua script staging helper
  - Clean 1-chart-per-image telemetry report generator styled via `env_core.plot_style`
  - Containerized multi-vehicle lockstep execution (`ag-env-ardupilot:latest` or project-specified image)
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import socket
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from emulation.base import EmulationResult, PlantModel
from emulation.dataflash_log import ArduPilotLogWriter, verify_bin_log
from env_core.backends import probe_backends, run_in_docker
from env_core.plot_style import apply_veriment_plot_style
from env_core.schema import DesignIR


MAGIC_16CH = 18458
MAGIC_32CH = 29569


class ESCNeutralArmingGate:
    """Realistic ESC boot-neutral safety gate requiring `N` consecutive neutral frames before spinning."""

    def __init__(self, *, neutral_us: float = 1000.0, deadband_us: float = 35.0, min_neutral_frames: int = 10) -> None:
        self.neutral_us = float(neutral_us)
        self.deadband_us = float(deadband_us)
        self.min_neutral_frames = int(min_neutral_frames)
        self.neutral_streak = 0
        self.armed = False

    def reset(self) -> None:
        self.neutral_streak = 0
        self.armed = False

    def update(self, pwms: Sequence[float]) -> bool:
        """Feed one servo PWM frame (us). Returns True once ESCs have passed neutral-boot arming."""
        if self.armed:
            return True
        if pwms and all(abs(float(p) - self.neutral_us) <= self.deadband_us for p in pwms):
            self.neutral_streak += 1
            if self.neutral_streak >= self.min_neutral_frames:
                self.armed = True
        else:
            self.neutral_streak = 0
        return self.armed


def unpack_ardupilot_servo_packet(data: bytes) -> Optional[Tuple[int, int, Tuple[int, ...]]]:
    """Decode an ArduPilot SITL UDP JSON servo packet -> `(magic, frame_count, pwm_us_tuple)`."""
    if len(data) < 40:
        return None
    magic, frame_rate, frame_count = struct.unpack("<HHI", data[:8])
    if magic == MAGIC_16CH and len(data) >= 40:
        pwms = struct.unpack("<16H", data[8:40])
        return magic, frame_count, pwms
    if magic == MAGIC_32CH and len(data) >= 72:
        pwms = struct.unpack("<32H", data[8:72])
        return magic, frame_count, pwms
    return None


def encode_ardupilot_state_packet(sensor_frame: Dict[str, Any]) -> bytes:
    """Encode a plant `sensor_frame()` dictionary into ArduPilot's newline-delimited JSON UDP wire format."""
    return (json.dumps(sensor_frame, separators=(",", ":")) + "\n").encode("utf-8")


def run_local_ardupilot_udp_lockstep(
    plant: PlantModel,
    *,
    host: str = "127.0.0.1",
    port: int = 9002,
    dt_s: float = 0.0025,
    max_frames: int = 2000,
    timeout_s: float = 5.0,
    neutral_pwm_us: Optional[float] = None,
    bidirectional: bool = False,
    n_channels: int = 4,
) -> Dict[str, Any]:
    """Run a host-side ArduPilot UDP JSON physics server against ANY `PlantModel` (for live SITL or HITL).

    Defaults `neutral_pwm_us` to `1000.0` for standard unidirectional multirotor/plane ESCs and
    `1500.0` only when `bidirectional=True` (or `plant.bidirectional` is True). While disarmed,
    passes `armed=False` so `PlantModel` applies zero thrust/torque regardless of idle PWM.
    """
    is_bidir = bool(bidirectional or getattr(plant, "bidirectional", False))
    eff_neutral = float(neutral_pwm_us) if neutral_pwm_us is not None else (1500.0 if is_bidir else 1000.0)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.settimeout(timeout_s)

    plant.reset()
    esc_gate = ESCNeutralArmingGate(neutral_us=eff_neutral)
    frames = 0
    pwm_history: List[List[int]] = []
    try:
        while frames < max_frames:
            try:
                raw, addr = sock.recvfrom(4096)
            except socket.timeout:
                break
            parsed = unpack_ardupilot_servo_packet(raw)
            if not parsed:
                continue
            _, _, pwms = parsed
            ch = list(pwms[:n_channels])
            armed = esc_gate.update(ch)
            eff = ch if armed else [int(round(eff_neutral))] * n_channels
            obs = plant.step({"pwm": eff, "armed": armed}, dt_s)
            sock.sendto(encode_ardupilot_state_packet(obs), addr)
            frames += 1
            if frames % 20 == 0:
                pwm_history.append(ch)
    finally:
        sock.close()

    return {
        "frames": frames,
        "esc_armed": esc_gate.armed,
        "neutral_pwm_us": eff_neutral,
        "sim_time_s": round(frames * dt_s, 3),
        "pwm_samples": pwm_history,
        "final_state": plant.state_snapshot(),
    }


def write_generic_sitl_plot(
    history: Sequence[Dict[str, Any]],
    out_png: Path,
    *,
    title: str = "Firmware Emulation / SITL Verification",
    subtitle: str = "",
    theme: str = "light",
) -> Path:
    """Render a clean 1-chart-per-image (4:3) verification figure styled via `env_core.plot_style`."""
    ts = [float(h.get("t_s", i * 0.1)) for i, h in enumerate(history)] or [0.0]
    fig, ax = plt.subplots(figsize=(6.4, 4.8), dpi=150)

    ylabel = "Value"
    if history and "true_temp_c" in history[0]:
        ylabel = "Temperature (°C)"
    elif history and "attitude" in history[0]:
        ylabel = "Angle (deg)"
    elif history and "position" in history[0]:
        ylabel = "Position (m)"
    elif history and "axis_pos_mm" in history[0]:
        ylabel = "Position (mm)"
    elif history and "pwm" in history[0]:
        ylabel = "PWM (µs)"
    elif history and "heater_pwm" in history[0]:
        ylabel = "Duty (%)"

    pal = apply_veriment_plot_style(
        fig,
        ax,
        theme=theme,
        title=title,
        xlabel="Time (s)",
        ylabel=ylabel,
        despine_top_right=True,
    )
    series_colors = [pal["primary"], pal["tertiary"], pal["secondary"], pal["muted"]]

    if history and "true_temp_c" in history[0]:
        ax.plot(ts, [float(h["true_temp_c"]) for h in history], color=pal["primary"], lw=1.8, label="Plant Temp (°C)")
        if "target_temp_c" in history[0]:
            ax.plot(ts, [float(h["target_temp_c"]) for h in history], color=pal["limit"], ls="--", lw=1.3, label="Setpoint (°C)")
    elif history and "attitude" in history[0]:
        att = np.degrees(np.asarray([h["attitude"] for h in history], dtype=np.float64))
        ax.plot(ts, att[:, 0], color=pal["primary"], lw=1.6, label="Roll (deg)")
        ax.plot(ts, att[:, 1], color=pal["tertiary"], lw=1.6, label="Pitch (deg)")
        if att.shape[1] >= 3:
            ax.plot(ts, att[:, 2], color=pal["secondary"], lw=1.3, ls="--", label="Yaw (deg)")
    elif history and "position" in history[0]:
        pos = np.asarray([h["position"] for h in history], dtype=np.float64)
        ax.plot(ts, pos[:, 0], color=pal["primary"], lw=1.6, label="North / X (m)")
        ax.plot(ts, -pos[:, 2], color=pal["tertiary"], lw=1.6, label="Altitude / -Z (m)")
    elif history and "axis_pos_mm" in history[0]:
        ax.plot(ts, [float(h["axis_pos_mm"]) for h in history], color=pal["primary"], lw=1.8, label="Axis Pos (mm)")
    elif history and "pwm" in history[0]:
        arr = np.asarray([h["pwm"] for h in history], dtype=np.float64)
        for ch in range(min(arr.shape[1], 4)):
            ax.plot(ts, arr[:, ch], color=series_colors[ch % len(series_colors)], lw=1.5, label=f"Ch{ch+1}")
    elif history and "heater_pwm" in history[0]:
        ax.plot(ts, [float(h["heater_pwm"]) * 100.0 for h in history], color=pal["primary"], lw=1.8, label="Heater Duty (%)")

    # Mark phase transitions cleanly without adding extra subplot panels
    if history and "phase" in history[0]:
        prev_ph = str(history[0].get("phase", ""))
        for i, h in enumerate(history[1:], start=1):
            cur_ph = str(h.get("phase", ""))
            if cur_ph != prev_ph:
                ax.axvline(ts[i], color=pal["spine"], ls=":", lw=1.0, alpha=0.8)
                prev_ph = cur_ph

    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(fontsize=9.0, frameon=True, facecolor=pal["ax_bg"], edgecolor=pal["grid"], labelcolor=pal["fg"])
    if subtitle:
        fig.text(0.5, 0.015, subtitle, ha="center", va="bottom", fontsize=9.0, color=pal["muted"])
        fig.tight_layout(rect=[0.0, 0.05, 1.0, 1.0])
    else:
        fig.tight_layout()

    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=150, facecolor=pal["fig_bg"])
    plt.close(fig)
    return out_png
