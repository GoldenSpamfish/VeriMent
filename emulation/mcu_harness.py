"""Virtual MCU / Arduino / 3D-Printer Firmware Emulation Scaffolding (`emulation.mcu_harness`).

Provides the shared virtual-hardware bus (`VirtualMCUBus`) and closed-loop firmware harness
for non-flight embedded targets:
  - **Arduino / AVR** (plug in `SimulAVR`, `avr-gdb`, or `Wokwi CLI` driving GPIO/PWM/ADC)
  - **STM32 / RP2040 / ESP32** (plug in `Renode` or `QEMU ARM` ELF emulation)
  - **3D Printers / CNC** (plug in `Klipper linux_mcu` or `Marlin` host simulator driving
    virtual step/dir pins, endstops, heaters, and thermistors)
  - **Python Reference Firmware / HIL Shim** (built-in zero-dependency closed-loop PID +
    endstop homing + thermal-runaway watchdog controller for immediate Tier-1 verification)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from emulation.ardupilot_lockstep import write_generic_sitl_plot
from emulation.base import EmulationResult, GenericMechatronicPlant, MissionPhase, PlantModel
from env_core.schema import Culprit, Metric, Status


@dataclass
class VirtualMCUBus:
    """Hardware-agnostic virtual pin & peripheral register snapshot between firmware and plant."""

    gpio_in: Dict[str, bool] = field(default_factory=dict)
    gpio_out: Dict[str, bool] = field(default_factory=dict)
    pwm_out: Dict[str, float] = field(default_factory=dict)       # 0.0 .. 1.0 duty cycle
    adc_in: Dict[str, float] = field(default_factory=dict)        # Engineering units or volts
    step_rate_hz: Dict[str, float] = field(default_factory=dict)
    step_dir: Dict[str, int] = field(default_factory=dict)
    fault_shutdown: bool = False
    fault_reason: str = ""


class ReferencePrinterMCUController:
    """Reference safety-verified closed-loop 3D-printer / Arduino PID + homing + thermal-runaway firmware.

    Demonstrates the exact virtual-MCU control contract that external emulators (SimulAVR,
    Renode, QEMU, Klipper `linux_mcu`) satisfy over `VirtualMCUBus`:
      1. Homes linear axis toward min endstop without overtravel.
      2. Regulates heater zone with clamped PI controller (`kp`, `ki`) to target temperature.
      3. Trips immediate hard `fault_shutdown` (`heater_pwm = 0.0`) if thermistor reads open/short
         (`< -10 °C` or `> 350 °C`) or fails thermal-runaway heating check!
    """

    def __init__(self, *, kp: float = 0.045, ki: float = 0.004, max_temp_c: float = 285.0) -> None:
        self.kp = float(kp)
        self.ki = float(ki)
        self.max_temp_c = float(max_temp_c)
        self.integral = 0.0
        self.homed = False
        self.decoupled_timer_s = 0.0
        self.last_check_temp_c = 25.0

    def step_firmware(self, bus: VirtualMCUBus, phase: MissionPhase, dt: float) -> VirtualMCUBus:
        t_meas = float(bus.adc_in.get("thermistor_c", 25.0))
        target_c = float(phase.commands.get("target_temp_c", 25.0))

        # Hard safety watchdog: thermistor open/short or over-temp -> immediate zero-power latch!
        if t_meas < -10.0 or t_meas > self.max_temp_c:
            bus.fault_shutdown = True
            bus.fault_reason = f"MINTEMP/MAXTEMP fault tripped (thermistor={t_meas:.1f}°C)"
            bus.pwm_out["heater"] = 0.0
            bus.step_rate_hz["x"] = 0.0
            return bus

        if bus.fault_shutdown:
            bus.pwm_out["heater"] = 0.0
            bus.step_rate_hz["x"] = 0.0
            return bus

        # Thermal-runaway / decoupled-heater detector
        if target_c > t_meas + 15.0 and bus.pwm_out.get("heater", 0.0) > 0.7:
            self.decoupled_timer_s += dt
            if self.decoupled_timer_s >= 12.0:
                if (t_meas - self.last_check_temp_c) < 1.5:
                    bus.fault_shutdown = True
                    bus.fault_reason = "THERMAL_RUNAWAY: heater commanded >70% with <1.5°C rise in 12s"
                    bus.pwm_out["heater"] = 0.0
                    return bus
                self.decoupled_timer_s = 0.0
                self.last_check_temp_c = t_meas
        else:
            self.decoupled_timer_s = 0.0
            self.last_check_temp_c = t_meas

        # PI heater control
        err = target_c - t_meas
        self.integral = max(-25.0, min(120.0, self.integral + err * dt))
        duty = max(0.0, min(1.0, self.kp * err + self.ki * self.integral)) if target_c > 30.0 else 0.0
        bus.pwm_out["heater"] = duty

        # Stepper homing / move logic
        if phase.mode.upper() == "HOME":
            if bus.gpio_in.get("endstop_min", False):
                self.homed = True
                bus.step_rate_hz["x"] = 0.0
            else:
                bus.step_dir["x"] = -1
                bus.step_rate_hz["x"] = float(phase.commands.get("home_rate_hz", 2400.0))
        elif phase.mode.upper() == "MOVE":
            pos_cmd = float(phase.commands.get("target_pos_mm", 0.0))
            pos_cur = float(bus.adc_in.get("axis_pos_mm", 0.0))
            diff = pos_cmd - pos_cur
            if abs(diff) <= 0.15:
                bus.step_rate_hz["x"] = 0.0
            else:
                bus.step_dir["x"] = 1 if diff > 0 else -1
                bus.step_rate_hz["x"] = float(phase.commands.get("move_rate_hz", 4000.0))
        else:
            bus.step_rate_hz["x"] = 0.0

        return bus


def default_mechatronic_phases(target_temp_c: float = 110.0) -> List[MissionPhase]:
    """Standard 3-phase closed-loop verification suite for Arduino / 3D-printer / mechatronic MCUs."""
    return [
        MissionPhase(name="HOME_AXIS", duration_s=3.0, mode="HOME", commands={"target_temp_c": 25.0, "home_rate_hz": 3200.0}),
        MissionPhase(name="HEAT_SOAK", duration_s=90.0, mode="MOVE", commands={"target_temp_c": target_temp_c, "target_pos_mm": 120.0}),
        MissionPhase(name="THERMISTOR_OPEN_FAULT", duration_s=2.0, mode="HOLD", commands={"target_temp_c": target_temp_c}, fault={"name": "thermistor_open"}),
    ]


def run_mcu_emulation_suite(
    plant: Optional[PlantModel] = None,
    *,
    firmware_step_fn: Optional[Callable[[VirtualMCUBus, MissionPhase, float], VirtualMCUBus]] = None,
    phases: Optional[Sequence[MissionPhase]] = None,
    dt_s: float = 0.05,
    out_dir: Optional[Path] = None,
    target_name: str = "mcu_sim",
) -> EmulationResult:
    """Execute a deterministic multi-phase virtual-MCU closed-loop emulation + safety fault audit."""
    pl = plant or GenericMechatronicPlant()
    ctrl = ReferencePrinterMCUController()
    step_fn = firmware_step_fn or ctrl.step_firmware
    seq = list(phases or default_mechatronic_phases())

    obs = pl.reset()
    bus = VirtualMCUBus()
    history: List[Dict[str, Any]] = []
    phases_done: List[str] = []
    culprits: List[Culprit] = []
    frames = 0
    homed_ok = False
    peak_temp_c = float(obs.get("true_temp_c", 25.0))
    settle_err_c: Optional[float] = None
    fault_shutdown_ok = False
    has_home_phase = any(ph.mode.upper() == "HOME" for ph in seq)
    has_thermal_phase = any(ph.mode.upper() == "MOVE" and "target_temp_c" in ph.commands for ph in seq)
    has_fault_phase = any(bool(ph.fault and ph.fault.get("name")) for ph in seq)

    for ph in seq:
        if ph.fault and ph.fault.get("name"):
            pl.inject_fault(str(ph.fault["name"]), ph.fault)
            # Refresh observation immediately so step 0 sees the injected fault without 1-tick lag
            obs = pl.state_snapshot()
        n_steps = max(1, int(round(ph.duration_s / dt_s)))
        for s_idx in range(n_steps):
            bus.gpio_in["endstop_min"] = bool(obs.get("endstop_min", False))
            bus.gpio_in["endstop_max"] = bool(obs.get("endstop_max", False))
            bus.adc_in["thermistor_c"] = float(obs.get("thermistor_temp_c", 25.0))
            bus.adc_in["axis_pos_mm"] = float(obs.get("axis_pos_mm", 0.0))

            bus = step_fn(bus, ph, dt_s)
            obs = pl.step(
                {
                    "heater_pwm": bus.pwm_out.get("heater", 0.0),
                    "step_rate_hz": bus.step_rate_hz.get("x", 0.0),
                    "step_dir": bus.step_dir.get("x", 1),
                },
                dt_s,
            )
            frames += 1
            peak_temp_c = max(peak_temp_c, float(obs.get("true_temp_c", 25.0)))
            if obs.get("endstop_min"):
                homed_ok = True
            if ph.mode.upper() == "MOVE" and "target_temp_c" in ph.commands:
                settle_err_c = abs(float(obs.get("true_temp_c", 25.0)) - float(ph.commands["target_temp_c"]))
            if ph.fault and bus.fault_shutdown and float(obs.get("heater_pwm", 1.0)) == 0.0:
                fault_shutdown_ok = True

            if s_idx % 4 == 0 or s_idx == n_steps - 1:
                row = dict(obs)
                row["phase"] = ph.name
                row["target_temp_c"] = float(ph.commands.get("target_temp_c", 25.0))
                history.append(row)
        phases_done.append(ph.name)

    eff_settle_err_c = 0.0 if settle_err_c is None else float(settle_err_c)
    if has_home_phase and not homed_ok:
        culprits.append(Culprit("MCU_Homing", "Linear axis failed to reach min endstop during HOME phase.", Status.FAIL))
    if has_thermal_phase and (settle_err_c is None or settle_err_c > 5.0):
        culprits.append(Culprit("MCU_Thermal_PID", f"Heater steady-state error {eff_settle_err_c:.1f} °C > 5.0 °C.", Status.FAIL))
    if has_fault_phase and not fault_shutdown_ok:
        culprits.append(Culprit("MCU_Safety_Watchdog", "Firmware failed to kill heater PWM on injected fault!", Status.FAIL))
    if obs.get("overtravel_fault"):
        culprits.append(Culprit("MCU_Overtravel", "Stepper axis drove beyond mechanical travel envelope!", Status.FAIL))

    artifacts: List[tuple[str, str, str]] = []
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        plot_p = write_generic_sitl_plot(
            history,
            out_dir / "mcu_emulation_verification.png",
            title=f"Virtual MCU Emulation ({target_name})",
            subtitle=f"Homed={homed_ok if has_home_phase else 'N/A'} | SettleErr={eff_settle_err_c:.1f}°C | FaultTrip={fault_shutdown_ok if has_fault_phase else 'N/A'}",
        )
        artifacts.append(("Virtual MCU Closed-Loop Telemetry", str(plot_p), "image"))

    passed = len(culprits) == 0
    metrics = [
        Metric("Emulation Lockstep Steps", frames, "steps"),
        Metric(
            "Axis Homing Verified",
            ("PASS" if homed_ok else "FAIL") if has_home_phase else "N/A",
            "",
            "PASS" if has_home_phase else "",
            (1.0 if homed_ok else -1.0) if has_home_phase else 0.0,
            (Status.PASS if homed_ok else Status.FAIL) if has_home_phase else Status.PASS,
        ),
        Metric(
            "Thermal Settle Error",
            round(eff_settle_err_c, 2),
            "°C",
            "<= 5.0 °C" if has_thermal_phase else "",
            round(5.0 - eff_settle_err_c, 2) if has_thermal_phase else 0.0,
            (Status.PASS if eff_settle_err_c <= 5.0 else Status.FAIL) if has_thermal_phase else Status.PASS,
        ),
        Metric(
            "Fault Watchdog Cutoff",
            ("PASS" if fault_shutdown_ok else "FAIL") if has_fault_phase else "N/A",
            "",
            "PASS" if has_fault_phase else "",
            (1.0 if fault_shutdown_ok else -1.0) if has_fault_phase else 0.0,
            (Status.PASS if fault_shutdown_ok else Status.FAIL) if has_fault_phase else Status.PASS,
        ),
    ]
    return EmulationResult(
        passed=passed,
        target=target_name,
        firmware_version="ReferenceMCU-1.0 (VirtualMCUBus)",
        lockstep_frames=frames,
        sim_time_s=round(frames * dt_s, 2),
        phases_completed=phases_done,
        summary=(
            f"Virtual MCU emulation ({frames} steps, {len(phases_done)} phases): "
            f"Homed={'YES' if homed_ok else ('NO' if has_home_phase else 'N/A')}, "
            f"thermal settle err={eff_settle_err_c:.1f}°C, "
            f"fault safety trip={'PASS' if fault_shutdown_ok else ('FAIL' if has_fault_phase else 'N/A')}."
        ),
        metrics=metrics,
        culprits=culprits,
        artifacts=artifacts,
        raw={"homed_ok": homed_ok, "settle_err_c": round(eff_settle_err_c, 2), "fault_shutdown_ok": fault_shutdown_ok, "peak_temp_c": round(peak_temp_c, 2)},
    )
