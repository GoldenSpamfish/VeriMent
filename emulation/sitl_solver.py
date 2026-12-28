"""Generic Tier-2 Firmware & Hardware Emulation Solver (`emulation.sitl_solver` -> `sw.firmware_sitl`).

Reads `software.emulation` (or `software.sitl`) from `system.yaml` and dispatches to:
  - `mcu_sim`: Runs closed-loop Python `VirtualMCUBus` reference controller emulation against
    a project-supplied `plant_plugin` or `GenericMechatronicPlant` (Tier-1 Python reference harness).
  - `renode` / `simulavr` / `klipper_sim` / `arduino_sim`: Ingests verified, fresh emulator reports
    with `lockstep_frames > 0`, or returns honest `Status.UNVERIFIED` when no compiled emulator run
    exists (never substitutes a Python mock for compiled firmware!).
  - `ardupilot` (`Copter`, `Plane`, `Rover`, `Sub`, `Heli`) / `px4`: Ingests verified, fresh SITL
    reports (`lockstep_frames > 0`) or returns `Status.UNVERIFIED` with actionable launch instructions.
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


EXTERNAL_MCU_TARGETS = frozenset({"renode", "simulavr", "klipper_sim", "arduino_sim"})


def _backend_for_target(target: str) -> str:
    if target == "mcu_sim":
        return "host-native (python-ref-mcu)"
    if target in EXTERNAL_MCU_TARGETS:
        return f"{target}-emulator"
    return "docker-sitl"


def _result_to_grade_card(res: EmulationResult, elapsed_s: float) -> GradeCard:
    return GradeCard(
        check_id="sw.firmware_sitl",
        title=f"Firmware-in-the-Loop / Emulation Verification ({res.target})",
        discipline="software",
        tier=Tier.T1_LIVE_GEOM if res.target == "mcu_sim" else Tier.T2_HEAVY_SIM,
        status=Status.PASS if res.passed else Status.FAIL,
        summary=res.summary,
        solver=f"emulation.{res.target}",
        backend=_backend_for_target(res.target),
        margin=1.0 if res.passed else -1.0,
        elapsed_s=elapsed_s,
        metrics=res.metrics,
        culprits=res.culprits,
        artifacts=[ArtifactRef(lbl, path, kind) for lbl, path, kind in res.artifacts],
        raw=res.raw,
    )


def _find_stale_sources(design: DesignIR, ecfg: Dict[str, Any], report_mtime: float) -> List[str]:
    """Return any configured firmware/plant/manifest files newer than `report_mtime`."""
    candidates: List[Path] = []
    if design.manifest_path and Path(design.manifest_path).exists():
        candidates.append(Path(design.manifest_path))
    for key in ("plant_plugin", "parm_file", "firmware_binary", "elf_path", "hex_path"):
        val = ecfg.get(key)
        if val:
            p = design.resolve_path(str(val))
            if p.exists():
                candidates.append(p)
    for list_key in ("firmware_sources", "lua_scripts"):
        for item in (ecfg.get(list_key) or []):
            p = design.resolve_path(str(item))
            if p.is_file():
                candidates.append(p)
            elif p.is_dir():
                for child in p.rglob("*"):
                    if child.is_file():
                        candidates.append(child)

    stale: List[str] = []
    for p in candidates:
        try:
            if p.stat().st_mtime > report_mtime + 1.0:
                stale.append(p.name)
        except OSError:
            continue
    return sorted(set(stale))


def run_generic_emulation(design: DesignIR, out_dir: Path) -> GradeCard:
    """Execute or ingest configured `software.emulation` / `software.sitl` verification."""
    t0 = time.perf_counter()
    sw = design.software or {}
    ecfg = dict(sw.get("emulation") or sw.get("sitl") or {})
    target = str(ecfg.get("target") or "mcu_sim").strip().lower()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Explicit Python Reference Virtual-MCU Simulation (`target: mcu_sim` ONLY)
    if target == "mcu_sim":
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
        res.summary = f"[Tier-1 Python Reference Controller] {res.summary}"
        rep_path = out_dir / "mcu_sim_report.json"
        payload = {
            "passed": res.passed,
            "target": res.target,
            "firmware_version": res.firmware_version,
            "lockstep_frames": res.lockstep_frames,
            "phases_completed": res.phases_completed,
            "summary": res.summary,
            "report_path": str(rep_path),
            **res.raw,
        }
        payload_txt = json.dumps(payload, indent=2)
        rep_path.write_text(payload_txt, encoding="utf-8")
        # Legacy alias for mcu_sim consumers (external compiled targets read `<target>_report.json` and enforce target matching)
        (out_dir / "emulation_report.json").write_text(payload_txt, encoding="utf-8")
        return _result_to_grade_card(res, time.perf_counter() - t0)

    # 2. Compiled / External Emulators (renode, simulavr, klipper_sim, arduino_sim, ardupilot, px4)
    #    NEVER substitute the Python mock controller for a compiled firmware target!
    rep_rel = ecfg.get("report_json")
    if rep_rel:
        rep_path = design.resolve_path(str(rep_rel))
    else:
        default_name = f"{target}_report.json" if target in EXTERNAL_MCU_TARGETS else "sitl_report.json"
        rep_path = out_dir / default_name

    backend = _backend_for_target(target)
    if rep_path.exists():
        data = json.loads(rep_path.read_text(encoding="utf-8"))
        data.setdefault("report_path", str(rep_path))
        ok = bool(data.get("passed", data.get("pass", False)))
        lockstep_frames = int(data.get("lockstep_frames", 0) or 0)
        stale_sources = _find_stale_sources(design, ecfg, rep_path.stat().st_mtime)

        culprits: List[Culprit] = []
        status = Status.PASS if ok else Status.FAIL
        summary = str(data.get("summary") or f"Ingested {target} SITL report ({rep_path.name}).")

        rep_target = str(data.get("target") or "").strip().lower()
        fw_ver_l = str(data.get("firmware_version") or "").strip().lower()
        legacy_sitl_target_ok = (
            not rep_target
            and target not in EXTERNAL_MCU_TARGETS
            and (
                (target == "ardupilot" and any(tok in fw_ver_l for tok in ("ardupilot", "arducopter", "ardusub", "arduplane", "ardurover")))
                or (target == "px4" and "px4" in fw_ver_l)
            )
        )
        if rep_target != target and not legacy_sitl_target_ok:
            status = Status.FAIL
            culprits.append(
                Culprit(
                    "SITL_Target_Mismatch",
                    f"Report `{rep_path.name}` declares target={rep_target!r}, which does not match configured target `{target}`!",
                    Status.FAIL,
                    suggested_fix=f"Run the real `{target}` emulator/SITL so its report records `\"target\": \"{target}\"` (do not substitute another target's report).",
                )
            )
            summary = f"Rejected `{rep_path.name}`: report target {rep_target!r} does not match configured `{target}`."
        elif lockstep_frames <= 0:
            status = Status.FAIL
            culprits.append(
                Culprit(
                    "SITL_Zero_Frames",
                    f"Report `{rep_path.name}` recorded lockstep_frames={lockstep_frames}; at least 1 closed-loop frame is required.",
                    Status.FAIL,
                    suggested_fix=f"Re-run `{target}` firmware lockstep so real simulation frames are logged.",
                )
            )
            summary = f"Rejected `{rep_path.name}`: lockstep_frames={lockstep_frames} (no closed-loop firmware steps verified)."
        elif stale_sources and status == Status.PASS:
            status = Status.WARN
            culprits.append(
                Culprit(
                    "SITL_Report_Stale",
                    f"Report `{rep_path.name}` predates newer source file(s): {', '.join(stale_sources[:5])}.",
                    Status.WARN,
                    suggested_fix=f"Re-run `{target}` emulation/SITL after editing manifest, plant, or firmware sources.",
                )
            )
            summary = f"Stale `{target}` report ({rep_path.name}) — newer source(s): {', '.join(stale_sources[:5])}."

        return GradeCard(
            check_id="sw.firmware_sitl",
            title=f"Firmware-in-the-Loop SITL ({target})",
            discipline="software",
            tier=Tier.T2_HEAVY_SIM,
            status=status,
            summary=summary,
            solver=f"emulation.{target}",
            backend=backend,
            margin=1.0 if status == Status.PASS else (-1.0 if status == Status.FAIL else 0.0),
            elapsed_s=time.perf_counter() - t0,
            metrics=[
                Metric("Firmware", str(data.get("firmware_version", target))),
                Metric("Lockstep Frames", lockstep_frames, "frames", "> 0", float(lockstep_frames), Status.PASS if lockstep_frames > 0 else Status.FAIL),
            ],
            culprits=culprits,
            raw=data,
        )

    if target in EXTERNAL_MCU_TARGETS:
        unverified_msg = (
            f"External emulator target `{target}` has no executed firmware report (`{rep_path.name}`). "
            f"Run the real `{target}` emulator and point `software.emulation.report_json` to its output, "
            f"or set `target: mcu_sim` to run Veriment's Tier-1 Python reference controller."
        )
    else:
        unverified_msg = (
            f"Emulation target `{target}` configured — run `env-sitl system.yaml` (or register a "
            f"project-local SITL plugin in `project.solver_plugins`) to execute compiled firmware lockstep."
        )

    return GradeCard(
        check_id="sw.firmware_sitl",
        title=f"Firmware-in-the-Loop SITL ({target})",
        discipline="software",
        tier=Tier.T2_HEAVY_SIM,
        status=Status.UNVERIFIED,
        summary=unverified_msg,
        solver=f"emulation.{target}",
        backend=backend,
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
