"""Generic Tier-2 Firmware & Hardware Emulation Solver (`emulation.sitl_solver` -> `sw.firmware_sitl`).

Reads `software.emulation` (or `software.sitl`) from `system.yaml` and dispatches to:
  - `mcu_sim` / `klipper_sim` / `arduino_sim`: Runs closed-loop `VirtualMCUBus` emulation against
    a project-supplied `plant_plugin` or `GenericMechatronicPlant` (runs natively everywhere!)
  - `ardupilot` (`Copter`, `Plane`, `Rover`, `Sub`, `Heli`): Ingests verified SITL reports OR
    dispatches through `emulation.ardupilot_lockstep` / containerized ArduPilot SITL
  - `px4`: Dispatches through `emulation.px4_bridge` MAVLink lockstep scaffolding
"""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, Dict, List

from emulation.base import (
    EmulationResult,
    GenericMechatronicPlant,
    load_plant_plugin,
)
from emulation.mcu_harness import run_mcu_emulation_suite
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


def _result_to_grade_card(res: EmulationResult, elapsed_s: float) -> GradeCard:
    return GradeCard(
        check_id="sw.firmware_sitl",
        title=f"Firmware-in-the-Loop / Emulation Verification ({res.target})",
        discipline="software",
        tier=Tier.T2_HEAVY_SIM,
        status=Status.PASS if res.passed else Status.FAIL,
        summary=res.summary,
        solver=f"emulation.{res.target}",
        backend="host-native" if res.target in ("mcu_sim", "klipper_sim", "arduino_sim") else "docker-sitl",
        margin=1.0 if res.passed else -1.0,
        elapsed_s=elapsed_s,
        metrics=res.metrics,
        culprits=res.culprits,
        artifacts=[ArtifactRef(lbl, path, kind) for lbl, path, kind in res.artifacts],
        raw=res.raw,
    )


def run_generic_emulation(design: DesignIR, out_dir: Path) -> GradeCard:
    """Execute or ingest configured `software.emulation` / `software.sitl` verification."""
    t0 = time.perf_counter()
    sw = design.software or {}
    ecfg = dict(sw.get("emulation") or sw.get("sitl") or {})
    target = str(ecfg.get("target") or "mcu_sim").strip().lower()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Native Virtual-MCU / 3D-Printer / Arduino Closed-Loop Emulation
    if target in ("mcu_sim", "klipper_sim", "arduino_sim", "renode", "simulavr"):
        plant = None
        if ecfg.get("plant_plugin"):
            plant = load_plant_plugin(design, str(ecfg["plant_plugin"]))
        else:
            plant = GenericMechatronicPlant(
                axis_travel_mm=float(ecfg.get("axis_travel_mm", 250.0)),
                heater_power_w=float(ecfg.get("heater_power_w", 60.0)),
                ambient_c=float(ecfg.get("ambient_c", 25.0)),
            )
        res = run_mcu_emulation_suite(plant=plant, out_dir=out_dir, target_name=target)
        rep_path = out_dir / "emulation_report.json"
        rep_path.write_text(
            json.dumps(
                {
                    "passed": res.passed,
                    "target": res.target,
                    "firmware_version": res.firmware_version,
                    "lockstep_frames": res.lockstep_frames,
                    "phases_completed": res.phases_completed,
                    "summary": res.summary,
                    "report_path": str(rep_path),
                    **res.raw,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return _result_to_grade_card(res, time.perf_counter() - t0)

    # 2. ArduPilot / PX4 SITL report ingestion (or explicit runner prompt if unrun)
    rep_rel = ecfg.get("report_json")
    rep_path = design.resolve_path(rep_rel) if rep_rel else (out_dir / "sitl_report.json")
    if rep_path.exists():
        data = json.loads(rep_path.read_text(encoding="utf-8"))
        data.setdefault("report_path", str(rep_path))
        ok = bool(data.get("passed", data.get("pass", False)))
        return GradeCard(
            check_id="sw.firmware_sitl",
            title=f"Firmware-in-the-Loop SITL ({target})",
            discipline="software",
            tier=Tier.T2_HEAVY_SIM,
            status=Status.PASS if ok else Status.FAIL,
            summary=str(data.get("summary") or f"Ingested {target} SITL report ({rep_path.name})."),
            solver=f"emulation.{target}",
            backend="docker-sitl",
            margin=1.0 if ok else -1.0,
            elapsed_s=time.perf_counter() - t0,
            metrics=[
                Metric("Firmware", str(data.get("firmware_version", target))),
                Metric("Lockstep Frames", int(data.get("lockstep_frames", 0))),
            ],
            raw=data,
        )

    return GradeCard(
        check_id="sw.firmware_sitl",
        title=f"Firmware-in-the-Loop SITL ({target})",
        discipline="software",
        tier=Tier.T2_HEAVY_SIM,
        status=Status.UNVERIFIED,
        summary=(
            f"Emulation target `{target}` configured — run `env-sitl system.yaml` (or register a "
            f"project-local SITL plugin in `project.solver_plugins`) to execute compiled firmware lockstep."
        ),
        solver=f"emulation.{target}",
        backend="docker-sitl",
        elapsed_s=time.perf_counter() - t0,
    )


@REGISTRY.register(
    solver_id="firmware_emulation",
    check_ids=["sw.firmware_sitl"],
    tier=Tier.T2_HEAVY_SIM,
    description="Domain-agnostic firmware-in-the-loop & virtual-MCU emulation harness (ArduPilot, PX4, Arduino/Klipper/Renode).",
)
def run_firmware_emulation_solver(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    sw = design.software or {}
    if not (sw.get("emulation") or sw.get("sitl")):
        return []
    return [run_generic_emulation(design, out_dir)]
