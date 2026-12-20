"""Electronics, Firmware & Sensor Observability Compatibility Gate (`solvers.software_stack_audit`).

Tier-0 Gate-1 CDR check ensuring BEFORE ordering parts (and BEFORE running closed-loop simulations):
  1. Controller <-> Firmware target & version compatibility (no unsupported ports!).
  2. Supply voltage, bus protocol, I2C address uniqueness & hull penetrator budget compatibility.
  3. Peripheral <-> Firmware driver support & caveats (INA238, Bar30/MS5837, AM32 DShot3D, etc.).
  4. Control-Mode <-> Physical Sensor Observability (forbids simulators from "cheating" with
     unobservable ground-truth states like water depth without a wet depth sensor!).
  5. Actuation Kinematics <-> Stock Firmware Frame Dev-Burden grading (`STOCK_CONFIG`,
     `CUSTOM_MIXER`, `CUSTOM_FLIGHT_MODE`, `UNSUPPORTED_PORT`) + simulation fidelity tagging.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import yaml

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


ENV_ROOT = Path(__file__).resolve().parent.parent
COMPAT_DB_PATH = ENV_ROOT / "library" / "software_stacks" / "compatibility_db.yaml"


def _deep_merge_compat(base: Dict[str, Any], ext: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (ext or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_compat(out[k], v)
        else:
            out[k] = v
    return out


def load_compatibility_db(project_root: Optional[Path] = None) -> Dict[str, Any]:
    base = yaml.safe_load(COMPAT_DB_PATH.read_text(encoding="utf-8")) or {}
    overlay_dirs: List[Path] = []
    try:
        from env_core.user_profile import get_personal_workspace_dir

        overlay_dirs.append(get_personal_workspace_dir() / "software_stacks")
    except Exception:
        pass
    if project_root is not None:
        overlay_dirs.append(Path(project_root) / "software_stacks")
    for sdir in overlay_dirs:
        if sdir.exists():
            for yp in sorted(sdir.glob("*.yaml")):
                try:
                    ext = yaml.safe_load(yp.read_text(encoding="utf-8")) or {}
                    if isinstance(ext, dict):
                        base = _deep_merge_compat(base, ext)
                except Exception:
                    pass
    return base


def _ver_tuple(v: str) -> Tuple[int, ...]:
    parts = []
    for tok in str(v).replace("-", ".").split("."):
        digits = "".join(ch for ch in tok if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts) if parts else (0,)


def audit_software_observability(design: DesignIR) -> Dict[str, Any]:
    """Evaluate hardware/firmware compatibility & exact observable physical states.

    Called BOTH by the Tier-0 Gate-1 check AND by physics simulators (`rov_control_sim.py`, etc.)
    so closed-loop simulations strictly enforce real physical sensor observability!
    """
    sw = design.software or {}
    if not sw:
        return {
            "configured": False,
            "observable_states": set(),
            "mode_results": {},
            "dev_burden": "UNSPECIFIED",
            "sim_fidelity": "PYTHON_SURROGATE",
            "hard_failures": [],
            "warnings": [],
            "peripheral_results": [],
        }

    db = load_compatibility_db(project_root=design.project_root)
    controllers = db.get("controllers", {})
    firmwares = db.get("firmwares", {})
    peripherals_db = db.get("peripherals", {})
    modes_db = db.get("control_mode_observability", {})

    fc_id = sw.get("controller", "")
    fw_id = sw.get("firmware", "")
    fw_ver = str(sw.get("firmware_version", "0.0.0"))
    comp_id = sw.get("companion")
    frame_type = sw.get("frame_type", "")
    sim_fidelity = sw.get("sim_fidelity", "PYTHON_SURROGATE")

    hard_failures: List[Culprit] = []
    warnings: List[Culprit] = []
    peripheral_results: List[Dict[str, Any]] = []
    observable_states: Set[str] = set()

    fc = controllers.get(fc_id)
    fw = firmwares.get(fw_id)

    # 1. Board <-> Firmware Target & Version Check
    dev_burden = "STOCK_CONFIG"
    target_name = "N/A"
    if fc is None:
        hard_failures.append(
            Culprit(
                entity=fc_id or "software.controller",
                message=f"Unknown controller {fc_id!r} — not present in library/software_stacks/compatibility_db.yaml.",
                severity=Status.FAIL,
                suggested_fix="Register the board specs & firmware support in Environment/library/software_stacks/compatibility_db.yaml.",
            )
        )
        dev_burden = "UNSUPPORTED_PORT"
    elif fw is None:
        hard_failures.append(
            Culprit(
                entity=fw_id or "software.firmware",
                message=f"Unknown firmware stack {fw_id!r}.",
                severity=Status.FAIL,
            )
        )
        dev_burden = "UNSUPPORTED_PORT"
    else:
        tgt = fc.get("firmware_targets", {}).get(fw_id, {})
        if not tgt.get("supported", False):
            dev_burden = "UNSUPPORTED_PORT"
            hard_failures.append(
                Culprit(
                    entity=f"{fc_id} <-> {fw_id}",
                    message=f"Incompatible controller/firmware pairing: {fc['name']} has NO official {fw['name']} target! {tgt.get('note', '')}",
                    severity=Status.FAIL,
                    suggested_fix=f"Switch firmware to a supported target on {fc_id} ({[k for k, v in fc.get('firmware_targets', {}).items() if v.get('supported')]}) or choose a compatible controller.",
                )
            )
        else:
            target_name = str(tgt.get("target_name", fc_id))
            min_v = str(tgt.get("min_version", "0.0"))
            if fw_ver != "0.0.0" and _ver_tuple(fw_ver) < _ver_tuple(min_v):
                hard_failures.append(
                    Culprit(
                        entity=f"{fw_id} v{fw_ver}",
                        message=f"Declared firmware version {fw_ver} is below minimum safe version {min_v} for {target_name}. {tgt.get('note', '')}",
                        severity=Status.FAIL,
                        suggested_fix=f"Upgrade declared firmware_version to >= {min_v}.",
                    )
                )

        # 2. Controller Supply Voltage Compatibility (catches 12S -> 8S-max FC mistakes!)
        if "controller_supply_v" in sw:
            vin = float(sw["controller_supply_v"])
            vmin = float(fc.get("vin_min_v", 0.0))
            vmax = float(fc.get("vin_max_v", 99.0))
            if vin < vmin or vin > vmax:
                hard_failures.append(
                    Culprit(
                        entity=f"{fc_id}_VIN",
                        message=f"Controller supply voltage {vin:.1f} V is outside {fc['name']} safe input range [{vmin:.1f} V, {vmax:.1f} V]!",
                        severity=Status.FAIL,
                        suggested_fix=f"Power {fc_id} through a regulated rail inside [{vmin:.1f}, {vmax:.1f}] V (and ensure VBAT pin is depinned if battery > {vmax:.1f} V).",
                    )
                )

    # Available buses across primary FC + optional secondary/multi-MCU controllers + companion SBC
    avail_buses: Set[str] = set(fc.get("buses", [])) if fc else set()
    secondary_ctrls = list(sw.get("secondary_controllers") or [])
    for sec in secondary_ctrls:
        sec_id = sec.get("controller", sec.get("id", "")) if isinstance(sec, dict) else str(sec)
        sec_fc = controllers.get(sec_id)
        if sec_fc is None:
            hard_failures.append(
                Culprit(
                    entity=f"secondary_controller:{sec_id}",
                    message=f"Unknown secondary controller {sec_id!r} — not present in compatibility_db.yaml.",
                    severity=Status.FAIL,
                    suggested_fix="Register the secondary MCU in library/software_stacks/compatibility_db.yaml.",
                )
            )
            continue
        avail_buses.update(sec_fc.get("buses", []))
        if fw is not None:
            stgt = sec_fc.get("firmware_targets", {}).get(fw_id, {})
            if not stgt.get("supported", False):
                hard_failures.append(
                    Culprit(
                        entity=f"{sec_id} <-> {fw_id}",
                        message=f"Secondary MCU {sec_fc['name']} has NO official {fw['name']} target!",
                        severity=Status.FAIL,
                        suggested_fix=f"Choose a {fw_id}-compatible secondary MCU (e.g. btt_skr_pico, btt_octopus_pro_h723).",
                    )
                )
        if isinstance(sec, dict) and "supply_v" in sec:
            sv = float(sec["supply_v"])
            if sv < float(sec_fc.get("vin_min_v", 0.0)) or sv > float(sec_fc.get("vin_max_v", 99.0)):
                hard_failures.append(
                    Culprit(
                        entity=f"{sec_id}_VIN",
                        message=f"Secondary MCU {sec_id} supply {sv:.1f} V outside [{sec_fc.get('vin_min_v')}, {sec_fc.get('vin_max_v')}] V!",
                        severity=Status.FAIL,
                    )
                )
    if comp_id:
        avail_buses.update(["usb", "ethernet", "i2c", "uart", "spi", "gpio", "csi"])

    # 3. Onboard + Declared External Peripherals Compatibility, I2C Collisions & Penetrator Budget
    declared_periphs = list(sw.get("peripherals", []))
    # Automatically include FC onboard sensors unless explicitly disabled
    onboard_ids = list(fc.get("onboard_sensors", [])) if fc else []
    all_entries: List[Dict[str, Any]] = [{"id": oid, "onboard": True} for oid in onboard_ids]
    for p in declared_periphs:
        if isinstance(p, str):
            all_entries.append({"id": p, "onboard": False})
        else:
            entry = dict(p)
            entry.setdefault("onboard", False)
            all_entries.append(entry)

    seen_i2c: Dict[Tuple[int, str], str] = {}
    wet_penetrators_needed = int(sw.get("fixed_wet_penetrators", 0))  # e.g. 4x motors + 1x vent plug
    for entry in all_entries:
        pid = entry["id"]
        pmeta = peripherals_db.get(pid)
        if pmeta is None:
            hard_failures.append(
                Culprit(
                    entity=pid,
                    message=f"Unknown peripheral {pid!r} in software.peripherals (not in compatibility_db.yaml).",
                    severity=Status.FAIL,
                    suggested_fix="Add verified bus/driver/observability entry to library/software_stacks/compatibility_db.yaml.",
                )
            )
            peripheral_results.append({
                "id": pid,
                "name": pid,
                "bus": "unknown",
                "observes": [],
                "status": "FAIL",
                "note": "Unknown part",
            })
            continue

        p_status = "PASS"
        notes: List[str] = []
        p_bus = pmeta.get("bus", "")
        if not entry.get("onboard") and p_bus and p_bus not in avail_buses:
            p_status = "FAIL"
            msg = f"{pmeta['name']} requires bus '{p_bus}', which is NOT available on {fc_id} (buses={sorted(avail_buses)})."
            notes.append(msg)
            hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix=f"Switch to a '{p_bus}'-capable controller or change peripheral interface."))

        # Driver compatibility with target firmware
        drv = pmeta.get("drivers", {}).get(fw_id, {})
        drv_st = drv.get("status", "unsupported")
        if drv_st == "unsupported":
            p_status = "FAIL"
            msg = f"{pmeta['name']} has NO supported driver in {fw_id}."
            notes.append(msg)
            hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix=f"Replace {pid} with a {fw_id}-supported equivalent or implement a custom driver."))
        elif drv_st == "warn":
            if p_status == "PASS":
                p_status = "WARN"
            msg = f"{pmeta['name']}: {drv.get('note', 'Driver caveat on target firmware.')}"
            notes.append(msg)
            warnings.append(Culprit(pid, msg, Status.WARN, suggested_fix="Validate protocol timing & fail-safe behavior on Gate-2 Bench HITL."))

        # I2C address collision check
        if p_bus == "i2c":
            i2c_bus_num = int(entry.get("i2c_bus", 1))
            addr = str(entry.get("i2c_addr", pmeta.get("i2c_addr_default", pmeta.get("i2c_addr", "")))).lower()
            if addr:
                key = (i2c_bus_num, addr)
                if key in seen_i2c:
                    p_status = "FAIL"
                    msg = f"I2C address collision on bus {i2c_bus_num} @ {addr}: both {seen_i2c[key]} and {pid} share this address!"
                    notes.append(msg)
                    hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix="Change A0/A1 address jumpers or move one sensor to I2C bus 2."))
                else:
                    seen_i2c[key] = pid

        # Count required wet penetrators (for subsea hulls)
        if pmeta.get("requires_wet_penetrator", False) and not entry.get("onboard"):
            wet_penetrators_needed += int(entry.get("qty", 1))

        # Only add states to observable_states if the peripheral is actually compatible!
        if p_status != "FAIL":
            for st_name in pmeta.get("observes", []):
                observable_states.add(st_name)

        peripheral_results.append({
            "id": pid,
            "name": pmeta["name"],
            "bus": p_bus,
            "onboard": bool(entry.get("onboard", False)),
            "observes": list(pmeta.get("observes", [])),
            "status": p_status,
            "note": "; ".join(notes) if notes else drv.get("note", "OK"),
        })

    # Hull wet penetrator budget check (crucial for subsea enclosures!)
    avail_pen = sw.get("available_wet_penetrators")
    penetrator_ok = True
    if avail_pen is not None:
        avail_pen_i = int(avail_pen)
        if wet_penetrators_needed > avail_pen_i:
            penetrator_ok = False
            hard_failures.append(
                Culprit(
                    entity="Hull_Penetrator_Budget",
                    message=f"Required wet hull penetrators ({wet_penetrators_needed}) exceed available endcap ports ({avail_pen_i})!",
                    severity=Status.FAIL,
                    suggested_fix=f"Upgrade endcap to >= {wet_penetrators_needed} ports (e.g. Blue Robotics 8/10-hole endcap) or combine compatible wet runs.",
                )
            )

    # 4. Control-Mode <-> Physical Sensor Observability Audit
    req_modes = list(sw.get("required_modes", []))
    custom_modes_map = {
        str(cm.get("id", "")): cm
        for cm in (sw.get("custom_modes") or [])
        if isinstance(cm, dict) and cm.get("id")
    }
    mode_results: Dict[str, Dict[str, Any]] = {}
    for mid in req_modes:
        mspec = modes_db.get(mid) or custom_modes_map.get(mid)
        if not mspec:
            warnings.append(Culprit(mid, f"Control mode {mid!r} has no observability rule in compatibility_db.yaml.", Status.WARN))
            mode_results[mid] = {"title": mid, "observable": True, "missing_states": [], "status": "WARN"}
            continue
        req_states = list(mspec.get("required_states", []) or [])
        missing = [s for s in req_states if s not in observable_states]
        is_obs = (len(missing) == 0)
        mode_results[mid] = {
            "title": mspec.get("title", mid),
            "required_states": req_states,
            "missing_states": missing,
            "observable": is_obs,
            "status": "PASS" if is_obs else "FAIL",
        }
        if not is_obs:
            hard_failures.append(
                Culprit(
                    entity=f"Mode:{mid}",
                    message=f"UNOBSERVABLE STATE for {mspec.get('title', mid)}: missing physical sensor for {missing}. Simulations MUST NOT use unobservable ground truth!",
                    severity=Status.FAIL,
                    suggested_fix=mspec.get("failure_hint", f"Add a supported sensor observing {missing}."),
                )
            )

    # 5. Actuation Kinematics <-> Stock Firmware Frame Dev-Burden Grading
    if dev_burden != "UNSUPPORTED_PORT" and fw is not None:
        stock_frames = set(fw.get("stock_frames", []))
        if frame_type and frame_type not in stock_frames:
            # Check if ROV needs custom pitch-to-dive mode in addition to custom mixer!
            needs_custom_mode = False
            if design.domain == "rov" and "depth_hold" in req_modes and not fw.get("stock_pitch_to_dive_mode", False):
                # Check if thrusters lack direct vertical heave authority
                thrusters = (design.fluids or {}).get("thrusters", [])
                has_vertical_thrusters = any(abs(float(t.get("dir", [1, 0, 0])[2])) > 0.25 for t in thrusters)
                if not has_vertical_thrusters:
                    needs_custom_mode = True
            if design.domain == "multi_axis_printer" and not fw.get("stock_multiaxis_5dof", False):
                needs_custom_mode = True

            if needs_custom_mode:
                dev_burden = "CUSTOM_FLIGHT_MODE"
                warnings.append(
                    Culprit(
                        entity=f"Frame:{frame_type} on {fw_id}",
                        message=(
                            f"DEV BURDEN = CUSTOM_FLIGHT_MODE: '{frame_type}' is NOT a stock {fw['name']} frame "
                            f"({sorted(stock_frames)}), AND lacks direct vertical heave thrusters for stock ALT_HOLD. "
                            f"Requires BOTH custom motor mixer AND custom pitch-to-dive depth control (Lua/C++)."
                        ),
                        severity=Status.MARGINAL,
                        suggested_fix="Implement & verify custom Lua/C++ pitch-to-dive controller in ArduSub SITL (WSL2) and Gate-2 Bench HITL before building.",
                    )
                )
            else:
                dev_burden = "CUSTOM_MIXER"
                warnings.append(
                    Culprit(
                        entity=f"Frame:{frame_type} on {fw_id}",
                        message=f"DEV BURDEN = CUSTOM_MIXER: '{frame_type}' is not in stock {fw['name']} frames ({sorted(stock_frames)}); requires custom motor matrix / kinematics config.",
                        severity=Status.WARN,
                        suggested_fix="Define & test custom motor matrix in firmware SITL before Gate-2 Bench HITL.",
                    )
                )

    # 6. Simulation Fidelity Tagging
    if sim_fidelity == "PYTHON_SURROGATE":
        warnings.append(
            Culprit(
                entity="Simulation_Fidelity",
                message=f"Closed-loop missions currently run on a PYTHON_SURROGATE autopilot rather than real {fw_id or 'target'} firmware SITL.",
                severity=Status.WARN,
                suggested_fix="Validate actual firmware binary via WSL2 SITL (ArduSub SITL / Renode) or Gate-2 Bench HITL (`env-pilot --ardupilot-udp 9002`).",
            )
        )

    return {
        "configured": True,
        "controller_id": fc_id,
        "controller_name": fc["name"] if fc else fc_id,
        "firmware_id": fw_id,
        "firmware_name": fw["name"] if fw else fw_id,
        "firmware_version": fw_ver,
        "target_name": target_name,
        "frame_type": frame_type,
        "dev_burden": dev_burden,
        "sim_fidelity": sim_fidelity,
        "observable_states": observable_states,
        "mode_results": mode_results,
        "peripheral_results": peripheral_results,
        "wet_penetrators_needed": wet_penetrators_needed,
        "available_wet_penetrators": avail_pen,
        "penetrator_ok": penetrator_ok,
        "hard_failures": hard_failures,
        "warnings": warnings,
    }


@REGISTRY.register(
    solver_id="software_stack_audit",
    check_ids=["sw.stack_compatibility_and_observability"],
    tier=Tier.T0_ANALYTICAL,
    description="Audits MCU/firmware targets, peripheral drivers, bus/voltage/penetrator budgets, sensor observability, and firmware dev burden.",
)
def run_software_stack_audit(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    res = audit_software_observability(design)
    if not res["configured"]:
        return [
            GradeCard(
                check_id="sw.stack_compatibility_and_observability",
                title="Electronics, Firmware & Sensor Observability Compatibility Gate",
                discipline="software",
                tier=Tier.T0_ANALYTICAL,
                status=Status.FAIL,
                summary="No `software:` hardware/firmware/sensor block declared in system.yaml — cannot verify BOM compatibility or sensor observability!",
                solver="env.software_stack_audit",
                margin=-1.0,
                culprits=[
                    Culprit(
                        entity="system.yaml:software",
                        message="Missing `software:` section declaring controller, firmware, peripherals/sensors, and required closed-loop modes.",
                        severity=Status.FAIL,
                        suggested_fix="Add a `software:` block to system.yaml so Environment verifies BOM compatibility and prevents unobservable simulator states.",
                    )
                ],
            )
        ]

    hard_fails: List[Culprit] = res["hard_failures"]
    warns: List[Culprit] = res["warnings"]
    mode_results: Dict[str, Dict[str, Any]] = res["mode_results"]
    periph_results: List[Dict[str, Any]] = res["peripheral_results"]

    n_modes = len(mode_results)
    n_modes_obs = sum(1 for m in mode_results.values() if m["observable"])
    n_periph_ok = sum(1 for p in periph_results if p["status"] != "FAIL")

    if hard_fails:
        overall = Status.FAIL
    elif any(w.severity == Status.MARGINAL for w in warns) or res["dev_burden"] in ("CUSTOM_FLIGHT_MODE", "UNSUPPORTED_PORT"):
        overall = Status.MARGINAL
    elif warns:
        overall = Status.WARN
    else:
        overall = Status.PASS

    # Render crisp 2-panel Compatibility & Observability Matrix PNG
    plot_path = out_dir / "software_compatibility_matrix.png"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, max(4.4, 0.42 * max(len(periph_results), len(mode_results), 5) + 1.4)), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    for ax in (ax1, ax2):
        ax.set_facecolor("#1e293b")
        ax.tick_params(colors="#cbd5e1", labelsize=8.2)
        for sp in ax.spines.values():
            sp.set_color("#334155")

    col_map = {"PASS": "#22c55e", "WARN": "#f59e0b", "FAIL": "#ef4444"}

    # Left panel: Peripherals & Driver Compatibility
    if periph_results:
        py = np.arange(len(periph_results))
        pcols = [col_map.get(p["status"], "#94a3b8") for p in periph_results]
        ax1.barh(py, [1.0] * len(periph_results), color=pcols, alpha=0.85, height=0.62)
        ax1.set_yticks(py)
        ax1.set_yticklabels([f"{p['id']} [{p.get('bus', '?')}]" for p in periph_results])
        ax1.invert_yaxis()
        ax1.set_xlim(0, 1.35)
        ax1.set_xticks([])
        for i, p in enumerate(periph_results):
            observes = p.get("observes") or []
            obs_str = ", ".join(observes[:2]) if observes else "actuator/comm"
            ax1.text(0.04, i, f"{p['status']}  |  {obs_str}", va="center", color="#0f172a", fontsize=8.0, fontweight="bold")
    ax1.set_title(f"BOM Hardware <-> {res['firmware_id'].upper()} Driver & Bus Audit", color="#f8fafc", fontsize=9.8, fontweight="bold")

    # Right panel: Control-Mode Sensor Observability
    m_keys = list(mode_results.keys())
    if m_keys:
        my = np.arange(len(m_keys))
        mcols = [col_map.get(mode_results[k]["status"], "#94a3b8") for k in m_keys]
        ax2.barh(my, [1.0] * len(m_keys), color=mcols, alpha=0.85, height=0.62)
        ax2.set_yticks(my)
        ax2.set_yticklabels(m_keys)
        ax2.invert_yaxis()
        ax2.set_xlim(0, 1.35)
        ax2.set_xticks([])
        for i, k in enumerate(m_keys):
            mr = mode_results[k]
            lbl = "OBSERVABLE" if mr["observable"] else f"MISSING: {', '.join(mr['missing_states'])}"
            ax2.text(0.04, i, lbl, va="center", color="#0f172a", fontsize=8.0, fontweight="bold")
    ax2.set_title(
        f"Sensor Observability ({n_modes_obs}/{n_modes})\nDev Burden: {res['dev_burden']}",
        color="#f8fafc", fontsize=9.4, fontweight="bold",
    )

    fig.tight_layout()
    fig.savefig(plot_path, facecolor=fig.get_facecolor())
    plt.close(fig)

    metrics = [
        Metric("Controller <-> Firmware Target", f"{res['controller_id']} -> {res['firmware_id']} ({res['target_name']})", "", "Supported",
               status=Status.FAIL if res["dev_burden"] == "UNSUPPORTED_PORT" else Status.PASS),
        Metric("Peripherals Compatible", f"{n_periph_ok}/{len(periph_results)}", "", "100%",
               status=Status.PASS if n_periph_ok == len(periph_results) else Status.FAIL),
        Metric("Control Modes Observable", f"{n_modes_obs}/{n_modes}", "", f"{n_modes}/{n_modes}",
               round((n_modes_obs - n_modes) / max(n_modes, 1), 2),
               Status.PASS if n_modes_obs == n_modes else Status.FAIL),
        Metric("Firmware Dev Burden", res["dev_burden"], "", "STOCK_CONFIG",
               status=Status.PASS if res["dev_burden"] == "STOCK_CONFIG" else (Status.FAIL if res["dev_burden"] == "UNSUPPORTED_PORT" else Status.MARGINAL)),
        Metric("Simulation Fidelity", res["sim_fidelity"], "", "FIRMWARE_SITL",
               status=Status.PASS if res["sim_fidelity"] == "FIRMWARE_SITL" else Status.WARN),
    ]
    if res["available_wet_penetrators"] is not None:
        metrics.append(
            Metric(
                "Hull Wet Penetrators Used / Avail",
                f"{res['wet_penetrators_needed']} / {res['available_wet_penetrators']}",
                "ports",
                f"<= {res['available_wet_penetrators']}",
                status=Status.PASS if res["penetrator_ok"] else Status.FAIL,
            )
        )

    return [
        GradeCard(
            check_id="sw.stack_compatibility_and_observability",
            title="Electronics, Firmware & Sensor Observability Compatibility Gate",
            discipline="software",
            tier=Tier.T0_ANALYTICAL,
            status=overall,
            summary=(
                f"{res['controller_id']} + {res['firmware_id']} v{res['firmware_version']} ({res['target_name']}): "
                f"{n_periph_ok}/{len(periph_results)} peripherals compatible, {n_modes_obs}/{n_modes} control modes physically observable, "
                f"dev burden={res['dev_burden']}, sim={res['sim_fidelity']} ({len(hard_fails)} FAIL, {len(warns)} WARN)."
            ),
            solver="env.software_stack_audit",
            margin=-float(len(hard_fails)) if hard_fails else (0.0 if warns else 1.0),
            confidence_note="Verified against library/software_stacks/compatibility_db.yaml; observability rules are strictly enforced inside physics simulators.",
            metrics=metrics,
            culprits=(hard_fails + warns),
            artifacts=[ArtifactRef("Electronics, Driver & Observability Matrix", str(plot_path), "image")],
            raw={
                "observable_states": sorted(res["observable_states"]),
                "dev_burden": res["dev_burden"],
                "sim_fidelity": res["sim_fidelity"],
                "mode_results": mode_results,
            },
        )
    ]
