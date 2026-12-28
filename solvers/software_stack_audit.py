"""Electronics, Firmware & Sensor Observability Compatibility Gate (`solvers.software_stack_audit`).

Tier-0 Gate-1 CDR check ensuring BEFORE ordering parts (and BEFORE running closed-loop simulations):
  1. Controller <-> Firmware target & version compatibility (no unsupported ports!).
  2. Supply voltage, logic-level (3.3 V vs 5 V), bus protocol, I2C bus count & address uniqueness,
     and hull penetrator budget compatibility.
  3. Peripheral <-> Firmware driver support & caveats (INA238, Bar30/MS5837, AM32 DShot3D, etc.).
  4. Control-Mode <-> Physical Sensor Observability (forbids simulators from "cheating" with
     unobservable ground-truth states like water depth without a wet depth sensor!).
  5. Actuation Kinematics <-> Stock Firmware Frame Dev-Burden grading (`STOCK_CONFIG`,
     `CUSTOM_MIXER`, `CUSTOM_FLIGHT_MODE`, `CUSTOM_KINEMATICS`, `UNSUPPORTED_PORT`) + simulation fidelity tagging.
"""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import textwrap
from typing import Any, Dict, List, Optional, Set, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.fast_yaml import load_yaml_file
from env_core.plot_style import apply_veriment_plot_style
from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier


ENV_ROOT = Path(__file__).resolve().parent.parent
COMPAT_DB_PATH = ENV_ROOT / "library" / "software_stacks" / "compatibility_db.yaml"

_NO_COMPANION_TOKENS = {"", "none", "false", "null", "n/a", "na", "off"}
_COMPANION_BUSES_FALLBACK = {"usb", "ethernet", "i2c", "uart", "spi", "gpio", "csi"}
_COMPANION_NATIVE_BUSES = {"csi", "ethernet", "usb"}
_LOGIC_EXEMPT_BUSES = {"usb", "ethernet", "can", "csi", "rs485"}


def _deep_merge_compat(base: Dict[str, Any], ext: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (ext or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_compat(out[k], v)
        else:
            out[k] = v
    return out


def _should_skip_plots(design: Optional[DesignIR] = None, cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("VERIMENT_SKIP_PLOTS", "").strip().lower() in ("1", "true", "yes"):
        return True
    if cfg and cfg.get("_skip_plots"):
        return True
    if design is not None:
        if getattr(design, "_skip_plots", False):
            return True
        if isinstance(design.raw, dict) and design.raw.get("_skip_plots"):
            return True
    return False


def _file_sig(p: Path) -> Tuple[str, int, int]:
    try:
        st = p.stat()
        return (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(p), -1, -1)


@lru_cache(maxsize=32)
def _load_compat_db_cached(
    base_sig: Tuple[str, int, int],
    overlay_sigs: Tuple[Tuple[str, int, int], ...],
) -> Dict[str, Any]:
    base = load_yaml_file(COMPAT_DB_PATH, copy_result=False) or {}
    if not overlay_sigs:
        return base
    merged = base
    overlay_errors: List[Dict[str, str]] = []
    for yp_str, _mtime, _sz in overlay_sigs:
        yp = Path(yp_str)
        try:
            ext = load_yaml_file(yp, copy_result=False)
            if ext is None:
                continue
            if not isinstance(ext, dict):
                overlay_errors.append({
                    "path": str(yp),
                    "error": f"Expected YAML mapping at root, got {type(ext).__name__}",
                })
                continue
            merged = _deep_merge_compat(merged, ext)
        except Exception as exc:
            overlay_errors.append({
                "path": str(yp),
                "error": f"{type(exc).__name__}: {exc}",
            })
    if overlay_errors:
        if merged is base:
            merged = dict(base)
        merged["_overlay_errors"] = overlay_errors
    return merged


def load_compatibility_db(project_root: Optional[Path] = None) -> Dict[str, Any]:
    overlay_dirs: List[Path] = []
    try:
        from env_core.user_profile import get_personal_workspace_dir

        overlay_dirs.append(get_personal_workspace_dir() / "software_stacks")
    except Exception:
        pass
    if project_root is not None:
        overlay_dirs.append(Path(project_root) / "software_stacks")

    overlay_sigs: List[Tuple[str, int, int]] = []
    for sdir in overlay_dirs:
        if sdir.exists():
            for yp in sorted(sdir.glob("*.yaml")):
                overlay_sigs.append(_file_sig(yp))

    return _load_compat_db_cached(_file_sig(COMPAT_DB_PATH), tuple(overlay_sigs))


def _ver_tuple(v: str) -> Tuple[int, ...]:
    parts = []
    for tok in str(v).replace("-", ".").split("."):
        digits = "".join(ch for ch in tok if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts) if parts else (0,)


def _normalize_i2c_addr(raw: Any) -> Tuple[Optional[str], Optional[str]]:
    """Normalize unquoted YAML hex ints (`0x76` -> `118`) or strings (`"0x0E"`) to canonical `0x76`."""
    if raw is None or raw == "":
        return None, None
    if isinstance(raw, bool):
        return None, f"Invalid boolean I2C address {raw!r}."
    try:
        if isinstance(raw, int):
            addr_int = int(raw)
        elif isinstance(raw, float) and raw.is_integer():
            addr_int = int(raw)
        else:
            s = str(raw).strip().lower()
            if not s:
                return None, None
            addr_int = int(s, 0)
    except (ValueError, TypeError):
        return None, f"Unparseable I2C address {raw!r} (expected 7-bit hex like '0x76')."
    if not (0x03 <= addr_int <= 0x77):
        return None, f"I2C address 0x{addr_int:02x} is outside valid 7-bit device range [0x03, 0x77]."
    return f"0x{addr_int:02x}", None


def _normalize_companion_id(raw: Any) -> Optional[str]:
    if raw is None or raw is False:
        return None
    s = str(raw).strip()
    if s.lower() in _NO_COMPANION_TOKENS:
        return None
    return s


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
    companions_db = db.get("companions", {})
    firmwares = db.get("firmwares", {})
    peripherals_db = db.get("peripherals", {})
    modes_db = db.get("control_mode_observability", {})

    fc_id = sw.get("controller", "")
    fw_id = sw.get("firmware", "")
    fw_ver = str(sw.get("firmware_version", "0.0.0"))
    comp_id = _normalize_companion_id(sw.get("companion"))
    frame_type = sw.get("frame_type", "")
    sim_fidelity = sw.get("sim_fidelity", "PYTHON_SURROGATE")

    hard_failures: List[Culprit] = []
    warnings: List[Culprit] = []
    peripheral_results: List[Dict[str, Any]] = []
    observable_states: Set[str] = set()

    # Report any corrupt software_stacks/*.yaml overlay files instead of swallowing them silently
    for err in db.get("_overlay_errors", []) or []:
        ep = Path(err["path"]).name
        hard_failures.append(
            Culprit(
                entity=f"CorruptCompatOverlay:{ep}",
                message=f"Failed to parse software compatibility overlay `{ep}`: {err['error']}",
                severity=Status.FAIL,
                suggested_fix=f"Fix YAML syntax/schema in `{err['path']}`.",
            )
        )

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
                suggested_fix="Register the board specs & firmware support in Veriment/library/software_stacks/compatibility_db.yaml.",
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

    # Available buses separated cleanly across primary FC + secondary MCUs vs companion SBC
    fc_buses: Set[str] = set(fc.get("buses", [])) if fc else set()
    secondary_ctrls = list(sw.get("secondary_controllers") or [])
    secondary_specs: Dict[str, Dict[str, Any]] = {}
    secondary_fw_ids: Dict[str, str] = {}
    total_ctrl_current_ma = float(fc.get("current_ma", 0.0)) if fc else 0.0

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
        secondary_specs[sec_id] = sec_fc
        total_ctrl_current_ma += float(sec_fc.get("current_ma", 0.0))
        fc_buses.update(sec_fc.get("buses", []))

        # Allow heterogeneous secondary MCU firmware (falls back to primary fw_id if omitted)
        sec_fw_id = (
            str(sec.get("firmware", sec.get("firmware_id", ""))).strip()
            if isinstance(sec, dict)
            else ""
        ) or fw_id
        secondary_fw_ids[sec_id] = sec_fw_id
        sec_fw = firmwares.get(sec_fw_id)
        if sec_fw_id and sec_fw is None:
            hard_failures.append(
                Culprit(
                    entity=f"{sec_id} <-> {sec_fw_id}",
                    message=f"Unknown firmware stack {sec_fw_id!r} declared for secondary controller {sec_id}.",
                    severity=Status.FAIL,
                )
            )
        elif sec_fw is not None:
            stgt = sec_fc.get("firmware_targets", {}).get(sec_fw_id, {})
            if not stgt.get("supported", False):
                hard_failures.append(
                    Culprit(
                        entity=f"{sec_id} <-> {sec_fw_id}",
                        message=f"Secondary MCU {sec_fc['name']} has NO official {sec_fw['name']} target!",
                        severity=Status.FAIL,
                        suggested_fix=f"Choose a {sec_fw_id}-compatible secondary MCU or declare its own `firmware:` stack.",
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

    comp_spec = companions_db.get(comp_id) or controllers.get(comp_id) if comp_id else None
    comp_buses: Set[str] = set()
    if comp_id:
        if comp_spec is not None:
            comp_buses = set(comp_spec.get("buses", []))
            total_ctrl_current_ma += float(comp_spec.get("current_ma", 0.0))
        else:
            comp_buses = set(_COMPANION_BUSES_FALLBACK)

    # 3. Onboard + Declared External Peripherals Compatibility, Deduplication, I2C, Logic-V & Penetrator Budget
    declared_periphs = list(sw.get("peripherals", []))
    onboard_ids = list(fc.get("onboard_sensors", [])) if fc else []
    all_entries: List[Dict[str, Any]] = [{"id": oid, "onboard": True} for oid in onboard_ids]
    onboard_index_by_id: Dict[str, int] = {oid: idx for idx, oid in enumerate(onboard_ids)}

    for p in declared_periphs:
        if isinstance(p, str):
            entry: Dict[str, Any] = {"id": p, "onboard": False}
        else:
            entry = dict(p)
            entry.setdefault("onboard", False)
        pid = entry.get("id", "")
        if pid in onboard_index_by_id and not entry.get("external", False):
            # Merge declared overrides onto matching onboard sensor unless explicitly routed to a distinct I2C bus/addr
            ob_idx = onboard_index_by_id[pid]
            pmeta_ob = peripherals_db.get(pid) or {}
            ob_bus = int(all_entries[ob_idx].get("i2c_bus", 1))
            ob_addr, _ = _normalize_i2c_addr(all_entries[ob_idx].get("i2c_addr", pmeta_ob.get("i2c_addr_default", pmeta_ob.get("i2c_addr", ""))))
            dec_bus = int(entry.get("i2c_bus", ob_bus))
            dec_addr, _ = _normalize_i2c_addr(entry.get("i2c_addr", ob_addr))
            is_distinct_i2c = (pmeta_ob.get("bus") == "i2c") and ((dec_bus != ob_bus) or (dec_addr is not None and ob_addr is not None and dec_addr != ob_addr))
            if not is_distinct_i2c:
                merged = dict(all_entries[ob_idx])
                merged.update(entry)
                merged["onboard"] = True
                all_entries[ob_idx] = merged
                continue
        all_entries.append(entry)

    seen_i2c: Dict[Tuple[str, int, str], str] = {}
    wet_penetrators_needed = int(sw.get("fixed_wet_penetrators", 0))
    total_periph_current_ma = 0.0
    fc_i2c_buses = int(fc.get("i2c_buses", 1)) if fc else 1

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
        qty = max(1, int(entry.get("qty", 1)))
        total_periph_current_ma += float(pmeta.get("current_ma", 0.0)) * qty

        # Resolve host controller for this peripheral (primary FC, secondary MCU, or companion SBC)
        host_req = str(entry.get("host", "")).strip().lower()
        ctrl_override = str(entry.get("controller", "")).strip()
        on_companion = False
        host_spec: Optional[Dict[str, Any]] = fc
        host_label = fc_id or "controller"
        host_fw_id = fw_id

        if ctrl_override and ctrl_override in secondary_specs:
            host_spec = secondary_specs[ctrl_override]
            host_label = ctrl_override
            host_fw_id = secondary_fw_ids.get(ctrl_override, fw_id)
        elif host_req == "companion" and comp_id:
            on_companion = True
            host_spec = comp_spec
            host_label = comp_id
        elif (
            not entry.get("onboard")
            and comp_id
            and p_bus not in fc_buses
            and p_bus in comp_buses
            and (pmeta.get("companion_capable", False) or p_bus in _COMPANION_NATIVE_BUSES)
        ):
            on_companion = True
            host_spec = comp_spec
            host_label = comp_id

        # Bus availability check (separating FC vs companion buses)
        if not entry.get("onboard") and p_bus:
            if on_companion:
                bus_ok = p_bus in comp_buses
                shown_buses = sorted(comp_buses)
            elif ctrl_override and ctrl_override in secondary_specs:
                sec_buses = set(secondary_specs[ctrl_override].get("buses", []))
                bus_ok = p_bus in sec_buses
                shown_buses = sorted(sec_buses)
            else:
                bus_ok = p_bus in fc_buses
                if not bus_ok and comp_id and (pmeta.get("companion_capable", False) or p_bus in _COMPANION_NATIVE_BUSES):
                    bus_ok = p_bus in comp_buses
                shown_buses = sorted(fc_buses | (comp_buses & _COMPANION_NATIVE_BUSES))
            if not bus_ok:
                p_status = "FAIL"
                msg = f"{pmeta['name']} requires bus '{p_bus}', which is NOT available on {host_label} (buses={shown_buses})."
                notes.append(msg)
                hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix=f"Switch to a '{p_bus}'-capable controller or change peripheral interface."))

        # Logic-level voltage compatibility check (3.3V vs 5V)
        if not entry.get("onboard") and not entry.get("level_shifter", False) and p_bus not in _LOGIC_EXEMPT_BUSES:
            ctrl_logic_v = host_spec.get("logic_v") if isinstance(host_spec, dict) else None
            p_logic_v = entry.get("logic_v", pmeta.get("logic_v"))
            p_lv_min = entry.get("logic_v_min", pmeta.get("logic_v_min"))
            p_lv_max = entry.get("logic_v_max", pmeta.get("logic_v_max"))
            if ctrl_logic_v is not None and p_logic_v is not None:
                c_lv = float(ctrl_logic_v)
                p_lv = float(p_logic_v)
                lo_v = float(p_lv_min) if p_lv_min is not None else p_lv - 0.35
                hi_v = float(p_lv_max) if p_lv_max is not None else p_lv + 0.35
                if c_lv > hi_v + 0.05 or c_lv < lo_v - 0.05:
                    p_status = "FAIL"
                    msg = (
                        f"Logic voltage mismatch: {host_label} operates at {c_lv:.1f} V logic, "
                        f"outside {pmeta['name']} supported logic range [{lo_v:.1f} V, {hi_v:.1f} V]!"
                    )
                    notes.append(msg)
                    hard_failures.append(
                        Culprit(
                            entity=f"{pid}_LogicVoltage",
                            message=msg,
                            severity=Status.FAIL,
                            suggested_fix="Insert a bidirectional logic level shifter (and set `level_shifter: true`) or select a voltage-matched peripheral.",
                        )
                    )

        # Driver compatibility with target firmware
        drv = pmeta.get("drivers", {}).get(host_fw_id, {})
        drv_st = drv.get("status", "unsupported")
        if drv_st == "unsupported":
            p_status = "FAIL"
            msg = f"{pmeta['name']} has NO supported driver in {host_fw_id}."
            notes.append(msg)
            hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix=f"Replace {pid} with a {host_fw_id}-supported equivalent or implement a custom driver."))
        elif drv_st == "warn":
            if p_status == "PASS":
                p_status = "WARN"
            msg = f"{pmeta['name']}: {drv.get('note', 'Driver caveat on target firmware.')}"
            notes.append(msg)
            warnings.append(Culprit(pid, msg, Status.WARN, suggested_fix="Validate protocol timing & fail-safe behavior on Gate-2 Bench HITL."))

        # I2C bus count validation, canonical hex normalization, and qty > 1 collision detection
        if p_bus == "i2c":
            i2c_bus_num = int(entry.get("i2c_bus", 1))
            if on_companion:
                max_i2c = int(comp_spec.get("i2c_buses", 2)) if comp_spec else 2
            elif ctrl_override and ctrl_override in secondary_specs:
                max_i2c = int(secondary_specs[ctrl_override].get("i2c_buses", 1))
            else:
                max_i2c = max([fc_i2c_buses] + [int(s.get("i2c_buses", 1)) for s in secondary_specs.values()])

            if i2c_bus_num < 1 or i2c_bus_num > max_i2c:
                p_status = "FAIL"
                msg = f"Invalid I2C bus index {i2c_bus_num} for {pid}: {host_label} only provides {max_i2c} I2C bus(es) (valid: 1..{max_i2c})!"
                notes.append(msg)
                hard_failures.append(
                    Culprit(
                        entity=f"{pid}_I2C_Bus",
                        message=msg,
                        severity=Status.FAIL,
                        suggested_fix=f"Assign `i2c_bus` within 1..{max_i2c}, add an I2C mux (e.g. TCA9548A), or attach to a controller with more I2C buses.",
                    )
                )

            raw_addrs = entry.get("i2c_addrs")
            if isinstance(raw_addrs, list) and raw_addrs:
                addr_candidates = list(raw_addrs)
                if len(addr_candidates) < qty and not entry.get("i2c_mux"):
                    p_status = "FAIL"
                    msg = f"{pid} declares qty={qty} on I2C bus {i2c_bus_num}, but only {len(addr_candidates)} address(es) in `i2c_addrs`!"
                    notes.append(msg)
                    hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix="Provide distinct `i2c_addrs` for each device or add an I2C mux (`i2c_mux: true`)."))
            else:
                raw_single = entry.get("i2c_addr", pmeta.get("i2c_addr_default", pmeta.get("i2c_addr", "")))
                addr_candidates = [raw_single] * qty

            mux_scope = str(entry.get("i2c_mux_channel", entry.get("mux_channel", "")))
            bus_domain = f"{host_label}:{mux_scope}"
            for inst_idx, raw_a in enumerate(addr_candidates):
                addr_norm, addr_err = _normalize_i2c_addr(raw_a)
                if addr_err:
                    p_status = "FAIL"
                    notes.append(addr_err)
                    hard_failures.append(Culprit(pid, f"{pid}: {addr_err}", Status.FAIL, suggested_fix="Specify a valid 7-bit I2C address in [0x03, 0x77]."))
                    continue
                if addr_norm:
                    if entry.get("i2c_mux") and not mux_scope and inst_idx > 0:
                        # Explicit mux declared without individual channel numbers
                        continue
                    key = (bus_domain, i2c_bus_num, addr_norm)
                    if key in seen_i2c:
                        p_status = "FAIL"
                        other = seen_i2c[key]
                        if other == pid:
                            msg = f"I2C address collision on bus {i2c_bus_num} @ {addr_norm}: {qty}x {pid} share the same address without distinct `i2c_addrs` or an I2C mux!"
                        else:
                            msg = f"I2C address collision on bus {i2c_bus_num} @ {addr_norm}: both {other} and {pid} share this address!"
                        notes.append(msg)
                        hard_failures.append(Culprit(pid, msg, Status.FAIL, suggested_fix="Change A0/A1 address jumpers, specify `i2c_addrs`, add an I2C mux, or move one sensor to I2C bus 2."))
                    else:
                        seen_i2c[key] = pid

        # Count required wet penetrators (for subsea hulls)
        if pmeta.get("requires_wet_penetrator", False) and not entry.get("onboard"):
            wet_penetrators_needed += qty

        # Domain-aware observable states (e.g. DPS310 measures baro_altitude_m on drones vs enclosure_internal_pressure on ROVs)
        obs_by_dom = pmeta.get("observes_by_domain")
        if isinstance(obs_by_dom, dict) and design.domain in obs_by_dom:
            obs_list = list(obs_by_dom[design.domain] or [])
        else:
            obs_list = list(pmeta.get("observes", []) or [])

        # Only add states to observable_states if the peripheral is actually compatible!
        if p_status != "FAIL":
            for st_name in obs_list:
                observable_states.add(st_name)

        peripheral_results.append({
            "id": pid,
            "name": pmeta["name"],
            "bus": p_bus,
            "onboard": bool(entry.get("onboard", False)),
            "observes": obs_list,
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
            needs_rov_custom_mode = False
            needs_printer_kinematics = False
            if design.domain == "rov" and "depth_hold" in req_modes and not fw.get("stock_pitch_to_dive_mode", False):
                thrusters = (design.fluids or {}).get("thrusters", [])
                has_vertical_thrusters = any(abs(float(t.get("dir", [1, 0, 0])[2])) > 0.25 for t in thrusters)
                if not has_vertical_thrusters:
                    needs_rov_custom_mode = True
            if design.domain == "multi_axis_printer" and not fw.get("stock_multiaxis_5dof", False):
                needs_printer_kinematics = True

            if needs_printer_kinematics:
                dev_burden = "CUSTOM_KINEMATICS"
                warnings.append(
                    Culprit(
                        entity=f"Frame:{frame_type} on {fw_id}",
                        message=(
                            f"DEV BURDEN = CUSTOM_KINEMATICS: '{frame_type}' is NOT a stock {fw['name']} frame "
                            f"({sorted(stock_frames)}), and {fw['name']} lacks stock 5-DOF simultaneous kinematics. "
                            f"Requires a custom multi-axis kinematics module."
                        ),
                        severity=Status.MARGINAL,
                        suggested_fix=(
                            f"Implement & verify custom multi-axis kinematics for {fw['name']} "
                            f"(e.g. Klipper custom kinematics module + collision-free inverse kinematics test) before printing."
                        ),
                    )
                )
            elif needs_rov_custom_mode:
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
        "total_controller_current_ma": round(total_ctrl_current_ma, 1),
        "total_peripheral_current_ma": round(total_periph_current_ma, 1),
        "hard_failures": hard_failures,
        "warnings": warnings,
    }


def _render_single_status_chart(
    out_png: Path,
    *,
    title: str,
    labels: List[str],
    statuses: List[str],
    annotations: List[str],
    empty_note: str,
) -> None:
    """Render a clean single-chart Veriment light-theme status matrix PNG with zero text clipping."""
    n_rows = max(len(labels), 1)
    fig_h = max(3.6, 0.50 * n_rows + 1.45)
    fig, ax = plt.subplots(figsize=(7.6, fig_h), dpi=100)
    pal = apply_veriment_plot_style(
        fig,
        ax,
        theme="light",
        title=title,
        grid_axis="x",
        despine_top_right=True,
    )
    ax.grid(False)

    status_colors = {
        "PASS": pal["tertiary"],
        "WARN": "#D97706",
        "FAIL": "#DC2626",
    }

    if labels:
        y = np.arange(len(labels))
        cols = [status_colors.get(s, pal["bar_muted"]) for s in statuses]
        ax.barh(y, [0.22] * len(labels), color=cols, height=0.58, edgecolor="none")
        ax.set_yticks(y)
        ax.set_yticklabels(labels, fontsize=9.2, color=pal["fg"])
        ax.invert_yaxis()
        ax.set_xlim(0.0, 1.85)
        ax.set_xticks([])
        for i, (st, ann) in enumerate(zip(statuses, annotations)):
            ax.text(0.11, i, st, va="center", ha="center", color="#FFFFFF", fontsize=8.4, fontweight="bold")
            wrapped = textwrap.shorten(ann, width=62, placeholder="...")
            ax.text(0.26, i, wrapped, va="center", ha="left", color=pal["fg"], fontsize=8.6)
    else:
        ax.text(0.5, 0.5, empty_note, ha="center", va="center", color=pal["muted"], fontsize=10.0, transform=ax.transAxes)
        ax.set_xticks([])
        ax.set_yticks([])

    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=100, facecolor=pal["fig_bg"], pil_kwargs={"compress_level": 1})
    plt.close(fig)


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
                        suggested_fix="Add a `software:` block to system.yaml so Veriment verifies BOM compatibility and prevents unobservable simulator states.",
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
    elif any(w.severity == Status.MARGINAL for w in warns) or res["dev_burden"] in ("CUSTOM_FLIGHT_MODE", "CUSTOM_KINEMATICS", "UNSUPPORTED_PORT"):
        overall = Status.MARGINAL
    elif warns:
        overall = Status.WARN
    else:
        overall = Status.PASS

    # Strictly 1 chart per image using Veriment plot_style (light default, zero clipping)
    artifacts: List[ArtifactRef] = []
    if not _should_skip_plots(design, design.software):
        plot_path = out_dir / "software_compatibility_matrix.png"
        _render_single_status_chart(
            plot_path,
            title=f"BOM Hardware <-> {res['firmware_id'].upper()} Driver & Bus Audit",
            labels=[f"{p['id']} [{p.get('bus', '?')}]" for p in periph_results],
            statuses=[p["status"] for p in periph_results],
            annotations=[
                (", ".join(p.get("observes") or []) or "actuator / comm")
                if p["status"] != "FAIL"
                else (p.get("note") or "Incompatible")
                for p in periph_results
            ],
            empty_note="No peripherals declared",
        )
        artifacts.append(ArtifactRef("BOM Hardware & Driver Compatibility", str(plot_path), "image"))
        if mode_results:
            obs_plot_path = out_dir / "software_observability_matrix.png"
            m_keys = list(mode_results.keys())
            _render_single_status_chart(
                obs_plot_path,
                title=f"Sensor Observability ({n_modes_obs}/{n_modes}) — {res['dev_burden']}",
                labels=m_keys,
                statuses=[mode_results[k]["status"] for k in m_keys],
                annotations=[
                    "OBSERVABLE" if mode_results[k]["observable"] else f"MISSING: {', '.join(mode_results[k]['missing_states'])}"
                    for k in m_keys
                ],
                empty_note="No closed-loop modes declared",
            )
            artifacts.append(ArtifactRef("Control-Mode Sensor Observability", str(obs_plot_path), "image"))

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
            artifacts=artifacts,
            raw={
                "observable_states": sorted(res["observable_states"]),
                "dev_burden": res["dev_burden"],
                "sim_fidelity": res["sim_fidelity"],
                "mode_results": mode_results,
                "total_controller_current_ma": res["total_controller_current_ma"],
                "total_peripheral_current_ma": res["total_peripheral_current_ma"],
            },
        )
    ]
