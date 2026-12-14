"""Interactive Requirements Viewer, Editor & Lockfile Studio (`env-reqs`).

Provides both:
  1. A polished local web UI (`http://127.0.0.1:8775/`) unifying every project requirement,
     thermal/tolerance/physics guardrail, required control mode, power-rail limit, domain CDR
     checklist, hard safety floors, latest simulated performance, and `requirements.lock.json` status.
  2. A clean terminal summary table (`env-reqs.exe system.yaml --cli`).
  3. A comment-preserving YAML patcher with automatic `.reqs_backups/` snapshots before every write.
"""

from __future__ import annotations

from datetime import datetime, timezone
import http.server
import json
from pathlib import Path
import re
import shutil
import socket
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import webbrowser
import yaml

from env_core.coverage import load_design_blueprint
from env_core.requirements_lock import (
    LOCK_FILENAME,
    _NUMERIC_DIRECTIONS,
    _PROCESS_MAX_HDT_C,
    _extract_retention_declared_joints,
    _flatten_locked_numbers,
    evaluate_requirements_integrity,
    extract_lock_snapshot,
    write_requirements_lock,
)
from env_core.schema import DesignIR
from solvers.retention_joint_proof import audit_project_declared_joints, verify_declared_joints_against_meshes
from solvers.software_stack_audit import audit_software_observability, load_compatibility_db


# ==============================================================================
# 1. Human-Friendly Requirement Metadata Catalog (Project-Agnostic)
# ==============================================================================

CATEGORY_CATALOG: List[Dict[str, str]] = [
    {"id": "mission", "label": "Mission & Performance"},
    {"id": "structures", "label": "Hull & Structures"},
    {"id": "thermal", "label": "Thermal & Environment"},
    {"id": "propulsion", "label": "Propulsion & Hydro"},
    {"id": "manufacturing", "label": "DFM & Tolerances"},
    {"id": "electrical", "label": "Power & Electronics"},
    {"id": "other", "label": "General / Other"},
]

FIELD_CATALOG: List[Dict[str, Any]] = [
    # Group: Hull & Structures / Mission
    {
        "path": "requirements.target_depth_m",
        "group": "structures",
        "default_parent": None,
        "label": "Rated Operating Depth",
        "unit": "m",
        "step": 1.0,
        "min_floor": 1.0,
        "max_ceil": None,
        "domains": ["rov"],
        "help": "Design seawater depth used for external pressure hull buckling, dome collapse, and foam crush.",
    },
    {
        "path": "requirements.min_hull_depth_sf",
        "group": "structures",
        "default_parent": "requirements.target_depth_m",
        "label": "Minimum Hull Collapse Safety Factor",
        "unit": "x",
        "step": 0.1,
        "min_floor": 2.0,
        "max_ceil": None,
        "domains": ["rov"],
        "help": "Hard subsea floor >= 2.0x (collapse depth must be at least 2.0x rated operating depth).",
    },
    {
        "path": "requirements.min_bg_z_mm",
        "group": "mission",
        "default_parent": None,
        "label": "Min Metacentric Righting Height (BG_z)",
        "unit": "mm",
        "step": 0.5,
        "min_floor": 8.0,
        "max_ceil": None,
        "domains": ["rov"],
        "help": "Vertical height of Center of Buoyancy above Center of Gravity. Higher = stronger passive upright stability.",
    },
    {
        "path": "requirements.min_cruise_speed_mps",
        "group": "propulsion",
        "default_parent": None,
        "label": "Minimum Cruise Speed",
        "unit": "m/s",
        "step": 0.1,
        "min_floor": 0.2,
        "max_ceil": None,
        "domains": ["rov"],
        "help": "Target sustained cruise speed against hull + tether drag (1.5 m/s ≈ 2.9 knots).",
    },
    {
        "path": "requirements.min_mission_endurance_min",
        "group": "mission",
        "default_parent": None,
        "label": "Minimum Cruise Endurance",
        "unit": "min",
        "step": 5.0,
        "min_floor": 5.0,
        "max_ceil": None,
        "domains": ["rov"],
        "help": "Required battery runtime at cruise speed using 80% usable depth of discharge.",
    },
    {
        "path": "requirements.min_tolerance_yield_pct",
        "group": "manufacturing",
        "default_parent": None,
        "label": "Min Monte Carlo Assembly Yield",
        "unit": "%",
        "step": 0.5,
        "min_floor": 90.0,
        "max_ceil": 100.0,
        "domains": None,
        "help": "Percentage of tolerance-perturbed assemblies that must fit & move without binding (hard floor >= 90%).",
    },
    # Group: Thermal Environment & Ceilings
    {
        "path": "thermal.max_internal_air_c",
        "group": "thermal",
        "default_parent": None,
        "label": "Max Sealed Internal Air Temp",
        "unit": "°C",
        "step": 1.0,
        "min_floor": 35.0,
        "max_ceil": 68.0,
        "domains": None,
        "help": "Hard safety cap <= 68 °C (LiPo packs and sealed avionics degrade rapidly above 60 °C).",
    },
    {
        "path": "thermal.max_hotspot_ic_c",
        "group": "thermal",
        "default_parent": "thermal.max_internal_air_c",
        "label": "Max Hottest IC / CPU Temp",
        "unit": "°C",
        "step": 1.0,
        "min_floor": 50.0,
        "max_ceil": 85.0,
        "domains": None,
        "help": "Hard cap <= 85 °C (Raspberry Pi 5 begins thermal throttling at 80 °C).",
    },
    {
        "path": "thermal.sled_hdt_c",
        "group": "thermal",
        "default_parent": "thermal.max_internal_air_c",
        "label": "Internal Sled Material HDT",
        "unit": "°C",
        "step": 1.0,
        "min_floor": 45.0,
        "max_ceil": 110.0,
        "domains": None,
        "help": "Heat deflection temperature of printed sled (Bambu ASA <= 95 °C, PETG <= 69 °C, PLA-CF <= 60 °C).",
    },
    {
        "path": "thermal.water_ambient_c",
        "group": "thermal",
        "default_parent": "thermal.max_internal_air_c",
        "label": "Ambient Operating Water Temp",
        "unit": "°C",
        "step": 1.0,
        "min_floor": 0.0,
        "max_ceil": 45.0,
        "domains": ["rov"],
        "help": "Nominal operating water temperature (Adversarial Stress Suite automatically adds +10 °C on top).",
    },
    {
        "path": "thermal.bench_air_ambient_c",
        "group": "thermal",
        "default_parent": "thermal.max_internal_air_c",
        "label": "Ambient Bench Test Air Temp",
        "unit": "°C",
        "step": 1.0,
        "min_floor": 10.0,
        "max_ceil": 45.0,
        "domains": None,
        "help": "Room/garage ambient air temperature during sealed dry bench testing.",
    },
    # Group: Derived Physics & Tolerance Guardrails
    {
        "path": "tolerance.target_yield_pct",
        "group": "manufacturing",
        "default_parent": "requirements.min_tolerance_yield_pct",
        "label": "Tolerance Solver Target Yield",
        "unit": "%",
        "step": 0.5,
        "min_floor": 90.0,
        "max_ceil": 100.0,
        "domains": None,
        "help": "Must stay >= Minimum Monte Carlo Assembly Yield.",
    },
    {
        "path": "tolerance.n_samples",
        "group": "manufacturing",
        "default_parent": "requirements.min_tolerance_yield_pct",
        "label": "Monte Carlo LHS Trial Count",
        "unit": "trials",
        "step": 32,
        "is_int": True,
        "min_floor": 64,
        "max_ceil": 4096,
        "domains": None,
        "help": "Hard floor >= 64 samples (128-256 recommended for stable p95 tails).",
    },
    {
        "path": "fluids.pressure_hull.cyl_knockdown",
        "group": "structures",
        "default_parent": "requirements.target_depth_m",
        "label": "Cylinder Buckling Knockdown Factor",
        "unit": "ratio",
        "step": 0.05,
        "min_floor": 0.40,
        "max_ceil": 0.85,
        "domains": ["rov"],
        "help": "Real-world out-of-roundness knockdown on ideal buckling theory (hard ceiling <= 0.85; 0.75 standard).",
    },
    {
        "path": "fluids.propulsion.propulsive_eff",
        "group": "propulsion",
        "default_parent": "requirements.min_cruise_speed_mps",
        "label": "Propulsive Efficiency (η_total)",
        "unit": "ratio",
        "step": 0.02,
        "min_floor": 0.25,
        "max_ceil": 0.72,
        "domains": ["rov"],
        "help": "Combined motor × ESC × shrouded-prop efficiency (hard ceiling <= 0.72; ~0.52 typical).",
    },
    {
        "path": "mechanical.calculix.min_safety_factor",
        "group": "structures",
        "default_parent": None,
        "label": "CalculiX FEA Min Stress Safety Factor",
        "unit": "x",
        "step": 0.1,
        "min_floor": 1.5,
        "max_ceil": None,
        "domains": None,
        "help": "Required Von Mises p99 & FDM Z-peel safety factor under peak static load.",
    },
    {
        "path": "mechanical.calculix.max_deflection_mm",
        "group": "structures",
        "default_parent": "mechanical.calculix.min_safety_factor",
        "label": "CalculiX FEA Max Deflection",
        "unit": "mm",
        "step": 0.1,
        "min_floor": 0.05,
        "max_ceil": None,
        "domains": None,
        "help": "Maximum allowable structural deflection under peak static load.",
    },
    {
        "path": "mechanical.calculix.min_first_mode_hz",
        "group": "structures",
        "default_parent": "mechanical.calculix.min_safety_factor",
        "label": "CalculiX FEA Min 1st Modal Freq (f₁)",
        "unit": "Hz",
        "step": 10.0,
        "min_floor": 20.0,
        "max_ceil": None,
        "domains": None,
        "help": "Minimum structural natural frequency to avoid propeller/stepper resonance.",
    },
]


# Built-in Optimization Target Presets (user can also add arbitrary custom targets!)
OPTIMIZATION_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "hull_drag_cda",
        "name": "Hull Effective Drag Area (Cd·A)",
        "direction": "minimize",
        "unit": "cm²",
        "reference": 200.0,
        "priority": "high",
        "metric_key": "cfd_cda_cm2",
        "notes": "Push OpenFOAM RANS Cd·A as low as possible via fairing, airfoil shrouds, and aft spinners.",
    },
    {
        "id": "top_speed_tethered",
        "name": "Top Speed (Tethered)",
        "direction": "maximize",
        "unit": "m/s",
        "reference": 5.0,
        "priority": "high",
        "metric_key": "top_speed_tethered_mps",
        "notes": "Maximize sustained forward speed with tether drag included.",
    },
    {
        "id": "cruise_endurance",
        "name": "Cruise Mission Endurance (80% DoD)",
        "direction": "maximize",
        "unit": "min",
        "reference": 45.0,
        "priority": "medium",
        "metric_key": "cruise_endurance_min",
        "notes": "Maximize runtime at cruise speed without adding excess battery mass.",
    },
    {
        "id": "dry_mass",
        "name": "Trimmed Dry Mass",
        "direction": "minimize",
        "unit": "kg",
        "reference": 15.0,
        "priority": "medium",
        "metric_key": "dry_mass_kg",
        "notes": "Keep vehicle light for one-person deployment and higher acceleration.",
    },
    {
        "id": "stator_first_mode",
        "name": "Stator 1st Modal Frequency (f₁)",
        "direction": "maximize",
        "unit": "Hz",
        "reference": 300.0,
        "priority": "medium",
        "metric_key": "fea_first_mode_hz",
        "notes": "Push dry-air structural mode well above wet propeller blade-pass frequency.",
    },
    {
        "id": "bom_total_cost",
        "name": "Total Build BOM Cost",
        "direction": "minimize",
        "unit": "USD",
        "reference": 3000.0,
        "priority": "low",
        "metric_key": "bom_total_usd",
        "notes": "Total Gate 2 + Gate 3 estimated hardware spend.",
    },
    {
        "id": "submerged_ic_temp",
        "name": "Submerged Hottest IC Temp (60 min)",
        "direction": "minimize",
        "unit": "°C",
        "reference": 65.0,
        "priority": "low",
        "metric_key": "thermal_sub_ic_c",
        "notes": "Keep Raspberry Pi 5 / ESC well below 80 °C thermal throttle.",
    },
]


def _extract_numeric_telemetry(design: DesignIR, cards_by_id: Dict[str, Dict[str, Any]]) -> Dict[str, float]:
    """Extract live numeric KPI values from GradeCards + Tier-2 CFD/FEA reports + BOM staging."""
    vals: Dict[str, float] = {}
    out_dir = design.project_root / "reports" / "env_dossier"

    # BOM total cost from bom_staging
    bs = design.bom_staging or {}
    if bs:
        tot_usd = sum(float(v.get("estimated_cost_usd", 0.0)) for v in bs.values() if isinstance(v, dict))
        if tot_usd > 0:
            vals["bom_total_usd"] = round(tot_usd, 1)

    # Extract from GradeCards
    def _mval(cid: str, mname: str) -> Optional[float]:
        c = cards_by_id.get(cid)
        if not c:
            return None
        for m in c.get("metrics", []):
            if m.get("name") == mname and isinstance(m.get("value"), (int, float)):
                return float(m["value"])
        return None

    for k, cid, mn in (
        ("top_speed_tethered_mps", "rov.hydrodynamics_drag", "Top Speed (With Force Plugins)"),
        ("cruise_endurance_min", "rov.hydrodynamics_drag", "Cruise Endurance (80% DoD)"),
        ("dry_mass_kg", "rov.hydrostatics_trim", "Trimmed Dry Mass"),
        ("thermal_sub_ic_c", "elec.thermal_enclosure", "Submerged Hottest IC"),
        ("fea_first_mode_hz", "mech.fea_heavy_modal", "1st Natural Frequency f₁"),
    ):
        v = _mval(cid, mn)
        if v is not None:
            vals[k] = round(v, 3)

    # Also check fresh Tier-2 OpenFOAM & CalculiX reports (including tier2_early_tests!)
    cfd_cands = [out_dir / "openfoam_drag_report.json"]
    if (out_dir / "tier2_early_tests").exists():
        cfd_cands.extend(sorted((out_dir / "tier2_early_tests").rglob("openfoam_drag_report.json")))
    cfd_f = next((p for p in cfd_cands if p.exists()), None)
    if cfd_f:
        try:
            cd = json.loads(cfd_f.read_text(encoding="utf-8"))
            if "cda_m2" in cd:
                vals["cfd_cda_cm2"] = round(float(cd["cda_m2"]) * 1e4, 1)
            if "revised_v_max_tethered_mps" in cd:
                vals["top_speed_tethered_mps"] = round(float(cd["revised_v_max_tethered_mps"]), 2)
        except Exception:
            pass
    elif (design.fluids or {}).get("hull_dims_m"):
        hd = design.fluids["hull_dims_m"]
        if "cd_surge" in hd and "frontal_area_m2" in hd:
            vals["cfd_cda_cm2"] = round(float(hd["cd_surge"]) * float(hd["frontal_area_m2"]) * 1e4, 1)

    fea_cands = [out_dir / "calculix_fea_report.json"]
    if (out_dir / "tier2_early_tests").exists():
        fea_cands.extend(sorted((out_dir / "tier2_early_tests").rglob("calculix_fea_report.json")))
    fea_f = next((p for p in fea_cands if p.exists()), None)
    if fea_f and "fea_first_mode_hz" not in vals:
        try:
            fd = json.loads(fea_f.read_text(encoding="utf-8"))
            if fd.get("first_mode_hz") is not None:
                vals["fea_first_mode_hz"] = round(float(fd["first_mode_hz"]), 1)
        except Exception:
            pass
    return vals


def _get_nested(data: Dict[str, Any], dotted: str) -> Tuple[bool, Any]:
    cur: Any = data
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _extract_latest_measured(design: DesignIR) -> Tuple[Dict[str, str], Dict[str, Dict[str, Any]]]:
    """Read `<project_root>/reports/env_dossier/grade_cards.json` to display latest measured results beside targets."""
    cards_file = design.project_root / "reports" / "env_dossier" / "grade_cards.json"
    measured_by_path: Dict[str, str] = {}
    cards_by_id: Dict[str, Dict[str, Any]] = {}
    if not cards_file.exists():
        return measured_by_path, cards_by_id
    try:
        cards = json.loads(cards_file.read_text(encoding="utf-8"))
        for c in cards:
            cid = c.get("check_id", "")
            cards_by_id[cid] = c
            m_map = {m["name"]: m for m in c.get("metrics", [])}
            if cid == "rov.pressure_hull_buckling":
                if "Governing Collapse Depth" in m_map and "Depth Safety Factor" in m_map:
                    measured_by_path["requirements.target_depth_m"] = f"Collapse @ {m_map['Governing Collapse Depth']['value']} m"
                    measured_by_path["requirements.min_hull_depth_sf"] = f"{m_map['Depth Safety Factor']['value']}x ({c['status']})"
            elif cid == "rov.hydrostatics_trim":
                if "Metacentric Height BG_z" in m_map:
                    measured_by_path["requirements.min_bg_z_mm"] = f"{m_map['Metacentric Height BG_z']['value']} mm ({c['status']})"
            elif cid == "rov.hydrodynamics_drag":
                if "Top Speed (With Force Plugins)" in m_map:
                    measured_by_path["requirements.min_cruise_speed_mps"] = f"Max {m_map['Top Speed (With Force Plugins)']['value']} m/s"
                if "Cruise Endurance (80% DoD)" in m_map:
                    measured_by_path["requirements.min_mission_endurance_min"] = f"{m_map['Cruise Endurance (80% DoD)']['value']} min ({c['status']})"
            elif cid == "mech.tolerance_stackup":
                if "Worst Interface Yield" in m_map:
                    yv = f"{m_map['Worst Interface Yield']['value']}%"
                    measured_by_path["requirements.min_tolerance_yield_pct"] = f"{yv} ({c['status']})"
                    measured_by_path["tolerance.target_yield_pct"] = f"{yv} ({c['status']})"
            elif cid == "elec.thermal_enclosure":
                if "Submerged Air (60m)" in m_map:
                    measured_by_path["thermal.max_internal_air_c"] = f"{m_map['Submerged Air (60m)']['value']} °C sub"
                if "Submerged Hottest IC" in m_map:
                    measured_by_path["thermal.max_hotspot_ic_c"] = f"{m_map['Submerged Hottest IC']['value']} °C sub"
                if "Bench Air (60m)" in m_map:
                    measured_by_path["thermal.sled_hdt_c"] = f"Bench air {m_map['Bench Air (60m)']['value']} °C"
            elif cid == "mech.fea_heavy_modal":
                if "Safety Factor (p99)" in m_map:
                    measured_by_path["mechanical.calculix.min_safety_factor"] = f"{m_map['Safety Factor (p99)']['value']}x"
                if "Max Deflection u_max" in m_map:
                    measured_by_path["mechanical.calculix.max_deflection_mm"] = f"{m_map['Max Deflection u_max']['value']} mm"
                if "1st Natural Frequency f₁" in m_map:
                    measured_by_path["mechanical.calculix.min_first_mode_hz"] = f"{m_map['1st Natural Frequency f₁']['value']} Hz"
    except Exception:
        pass
    return measured_by_path, cards_by_id


# ==============================================================================
# 2. Comment-Preserving YAML Patcher (Never Destroys Human Comments!)
# ==============================================================================

def _format_yaml_scalar(val: Any, is_int: bool = False) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if is_int:
        return str(int(round(float(val))))
    if isinstance(val, float):
        # Clean compact float formatting (e.g. 40.0, 0.75, 1.5)
        s = f"{val:.6f}".rstrip("0")
        if s.endswith("."):
            s += "0"
        return s
    return str(val)


def _patch_scalar_in_yaml_lines(lines: List[str], dotted_path: str, new_val_str: str) -> Tuple[List[str], bool]:
    """Update a nested scalar key in YAML text in-place while preserving indentation and inline comments."""
    keys = dotted_path.split(".")
    stack: List[Tuple[int, str]] = []  # (indent_spaces, key_name)
    out = list(lines)

    for idx, line in enumerate(out):
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        indent = len(line) - len(stripped)
        m = re.match(r"^([A-Za-z0-9_]+)\s*:(.*)$", stripped)
        if not m:
            continue
        kname, rest = m.group(1), m.group(2)
        # Pop deeper/sibling entries from indent stack
        while stack and stack[-1][0] >= indent:
            stack.pop()
        cur_path = [k for _, k in stack] + [kname]
        if cur_path == keys:
            # Preserve any inline `# comment`
            comment = ""
            m_com = re.search(r"(\s+#.*)$", rest)
            if m_com:
                comment = m_com.group(1)
            out[idx] = f"{' ' * indent}{kname}: {new_val_str}{comment}"
            return out, True
        stack.append((indent, kname))
    return out, False


def _patch_required_modes_in_yaml_lines(lines: List[str], new_modes: List[str]) -> Tuple[List[str], bool]:
    """Replace the `software.required_modes:` YAML list block in-place cleanly."""
    in_software = False
    sw_indent = -1
    for idx, line in enumerate(lines):
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if re.match(r"^software\s*:", stripped) and indent == 0:
            in_software = True
            sw_indent = indent
            continue
        if in_software and indent <= sw_indent and not stripped.startswith("-"):
            in_software = False
        if in_software and re.match(r"^required_modes\s*:", stripped):
            rm_indent = indent
            # Find end of existing `- item` lines
            end = idx + 1
            while end < len(lines):
                s2 = lines[end].lstrip(" ")
                if not s2 or s2.startswith("#"):
                    end += 1
                    continue
                i2 = len(lines[end]) - len(s2)
                if i2 >= rm_indent and s2.startswith("-"):
                    end += 1
                else:
                    break
            item_indent = " " * (rm_indent + 2)
            if new_modes:
                new_block = [f"{' ' * rm_indent}required_modes:"] + [f"{item_indent}- {m}" for m in new_modes]
            else:
                new_block = [f"{' ' * rm_indent}required_modes: []"]
            return lines[:idx] + new_block + lines[end:], True
    return lines, False


def _patch_harness_branch_in_yaml_lines(
    lines: List[str],
    branch_name: str,
    updates: Dict[str, Any],
) -> List[str]:
    """Update scalar limits (`min_load_v`, `cruise_a`, `peak_a`, `upstream_fuse_a`) inside a named harness branch."""
    out = list(lines)
    in_branch = False
    br_indent = -1
    for idx, line in enumerate(out):
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if stripped.startswith("- name:"):
            raw_name = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip('"').strip("'")
            if raw_name == branch_name:
                in_branch = True
                br_indent = indent
                continue
            elif in_branch:
                in_branch = False
        elif in_branch:
            if indent <= br_indent:
                in_branch = False
                continue
            m = re.match(r"^([A-Za-z0-9_]+)\s*:(.*)$", stripped)
            if m and m.group(1) in updates:
                kname, rest = m.group(1), m.group(2)
                comment = ""
                m_com = re.search(r"(\s+#.*)$", rest)
                if m_com:
                    comment = m_com.group(1)
                out[idx] = f"{' ' * indent}{kname}: {_format_yaml_scalar(updates[kname])}{comment}"
    return out


def _delete_scalar_in_yaml_lines(lines: List[str], dotted_path: str) -> List[str]:
    """Delete a specific nested scalar line from YAML text cleanly without touching siblings."""
    keys = dotted_path.split(".")
    stack: List[Tuple[int, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        indent = len(line) - len(stripped)
        m = re.match(r"^([A-Za-z0-9_]+)\s*:(.*)$", stripped)
        if not m:
            continue
        kname = m.group(1)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        cur_path = [k for _, k in stack] + [kname]
        if cur_path == keys:
            return lines[:idx] + lines[idx + 1 :]
        stack.append((indent, kname))
    return lines


def _replace_top_subblock(lines: List[str], top_key: str, subkey: str, new_block: List[str]) -> List[str]:
    """Insert or replace a `  <subkey>:` sub-block cleanly inside top-level `<top_key>:`."""
    sec_start = None
    sec_end = len(lines)
    for idx, line in enumerate(lines):
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent == 0 and re.match(rf"^{re.escape(top_key)}\s*:", stripped):
            sec_start = idx
            continue
        if sec_start is not None and indent == 0:
            sec_end = idx
            break
    if sec_start is None:
        return lines

    sub_start = None
    sub_end = None
    for idx in range(sec_start + 1, sec_end):
        stripped = lines[idx].lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(lines[idx]) - len(stripped)
        if indent == 2 and re.match(rf"^{re.escape(subkey)}\s*:", stripped):
            sub_start = idx
            sub_end = idx + 1
            while sub_end < sec_end:
                s2 = lines[sub_end].lstrip(" ")
                if not s2 or s2.startswith("#"):
                    sub_end += 1
                    continue
                i2 = len(lines[sub_end]) - len(s2)
                if i2 > 2 or (i2 == 2 and s2.startswith("-")):
                    sub_end += 1
                else:
                    break
            break

    if sub_start is not None and sub_end is not None:
        return lines[:sub_start] + new_block + lines[sub_end:]
    ins_pos = sec_end
    while ins_pos > sec_start + 1 and not lines[ins_pos - 1].strip():
        ins_pos -= 1
    return lines[:ins_pos] + new_block + lines[ins_pos:]


def _replace_req_subblock(lines: List[str], subkey: str, new_block: List[str]) -> List[str]:
    return _replace_top_subblock(lines, "requirements", subkey, new_block)


def _insert_scalar_in_yaml_lines(lines: List[str], dotted_path: str, val_str: str) -> List[str]:
    """Insert a missing nested scalar cleanly beneath its parent YAML mapping block."""
    parts = dotted_path.split(".")
    parent_keys = parts[:-1]
    leaf_key = parts[-1]
    stack: List[Tuple[int, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        indent = len(line) - len(stripped)
        m = re.match(r"^([A-Za-z0-9_]+)\s*:(.*)$", stripped)
        if not m:
            continue
        kname = m.group(1)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        cur_path = [k for _, k in stack] + [kname]
        if cur_path == parent_keys:
            child_indent = " " * (indent + 2)
            return lines[: idx + 1] + [f"{child_indent}{leaf_key}: {val_str}"] + lines[idx + 1 :]
        stack.append((indent, kname))
    return lines


def _patch_optimization_targets_in_yaml_lines(lines: List[str], targets: List[Dict[str, Any]]) -> List[str]:
    """Insert or replace `requirements.optimization_targets:` cleanly inside `requirements:`."""
    new_block: List[str] = []
    if targets:
        new_block.append("  optimization_targets:")
        for t in targets:
            tid = re.sub(r"[^A-Za-z0-9_]", "_", str(t.get("id") or t.get("name") or "target").strip().lower())
            name = str(t.get("name") or tid).replace('"', "'")
            direction = str(t.get("direction", "maximize")).lower()
            if direction not in ("maximize", "minimize"):
                direction = "maximize"
            unit = str(t.get("unit", "")).replace('"', "'")
            prio = str(t.get("priority", "medium")).lower()
            src = str(t.get("source", "user_primary")).lower()
            if src not in ("user_primary", "ai_inferred"):
                src = "user_primary"
            ref_raw = t.get("reference")
            mkey = str(t.get("metric_key", "")).strip()
            notes = str(t.get("notes", "")).replace('"', "'").strip()
            new_block.append(f"    - id: {tid}")
            new_block.append(f'      name: "{name}"')
            new_block.append(f"      direction: {direction}")
            new_block.append(f"      source: {src}")
            if unit:
                new_block.append(f'      unit: "{unit}"')
            if ref_raw not in (None, ""):
                new_block.append(f"      reference: {_format_yaml_scalar(float(ref_raw))}")
            new_block.append(f"      priority: {prio}")
            if mkey:
                new_block.append(f"      metric_key: {mkey}")
            if notes:
                new_block.append(f'      notes: "{notes}"')
    return _replace_req_subblock(lines, "optimization_targets", new_block)


def _patch_custom_requirements_in_yaml_lines(lines: List[str], custom_reqs: List[Dict[str, Any]]) -> List[str]:
    """Insert or replace `requirements.custom_requirements:` cleanly inside `requirements:`."""
    new_block: List[str] = []
    if custom_reqs:
        new_block.append("  custom_requirements:")
        for r in custom_reqs:
            rid = re.sub(r"[^A-Za-z0-9_]", "_", str(r.get("id") or r.get("name") or "req").strip().lower())
            name = str(r.get("name") or rid).replace('"', "'")
            op = str(r.get("operator", ">=")).strip()
            if op not in (">=", "<=", "=="):
                op = ">="
            val = float(r.get("value", 0.0))
            unit = str(r.get("unit", "")).replace('"', "'")
            group = str(r.get("group", "mission")).lower()
            src = str(r.get("source", "user_primary")).lower()
            if src not in ("user_primary", "ai_inferred"):
                src = "user_primary"
            mkey = str(r.get("metric_key", "")).strip()
            notes = str(r.get("notes", "")).replace('"', "'").strip()
            parent = str(r.get("parent") or "").strip()
            new_block.append(f"    - id: {rid}")
            new_block.append(f'      name: "{name}"')
            new_block.append(f'      operator: "{op}"')
            new_block.append(f"      value: {_format_yaml_scalar(val)}")
            if unit:
                new_block.append(f'      unit: "{unit}"')
            new_block.append(f"      group: {group}")
            new_block.append(f"      source: {src}")
            if parent:
                new_block.append(f'      parent: "{parent}"')
            if mkey:
                new_block.append(f"      metric_key: {mkey}")
            if notes:
                new_block.append(f'      notes: "{notes}"')
    return _replace_req_subblock(lines, "custom_requirements", new_block)


def _patch_sources_in_yaml_lines(lines: List[str], sources: Dict[str, str]) -> List[str]:
    """Insert or replace `requirements.sources:` provenance map (`user_primary` vs `ai_inferred`)."""
    clean = {str(k): str(v) for k, v in sorted(sources.items()) if v in ("user_primary", "ai_inferred")}
    new_block: List[str] = []
    if clean:
        new_block.append("  sources:")
        for k, v in clean.items():
            new_block.append(f'    "{k}": {v}')
    return _replace_req_subblock(lines, "sources", new_block)


def _patch_meta_in_yaml_lines(lines: List[str], meta: Dict[str, Dict[str, Any]]) -> List[str]:
    """Insert or replace `requirements.meta:` overrides (editable label, notes, group, parent on built-ins)."""
    new_block: List[str] = []
    clean_items: List[Tuple[str, Dict[str, str]]] = []
    for k, entry in sorted(meta.items()):
        if not isinstance(entry, dict):
            continue
        sub: Dict[str, str] = {}
        for fld in ("label", "notes", "group", "parent"):
            if fld in entry and entry[fld] is not None:
                sub[fld] = str(entry[fld]).replace('"', "'").strip()
        if sub:
            clean_items.append((str(k), sub))
    if clean_items:
        new_block.append("  meta:")
        for k, sub in clean_items:
            new_block.append(f'    "{k}":')
            for fld, val in sub.items():
                new_block.append(f'      {fld}: "{val}"')
    return _replace_req_subblock(lines, "meta", new_block)


def _patch_custom_modes_in_yaml_lines(lines: List[str], custom_modes: List[Dict[str, Any]]) -> List[str]:
    """Insert or replace `software.custom_modes:` cleanly inside top-level `software:`."""
    new_block: List[str] = []
    if custom_modes:
        new_block.append("  custom_modes:")
        for m in custom_modes:
            mid = re.sub(r"[^A-Za-z0-9_]", "_", str(m.get("id") or m.get("title") or "custom_mode").strip().lower())
            title = str(m.get("title") or mid).replace('"', "'")
            notes = str(m.get("notes") or "").replace('"', "'").strip()
            src = str(m.get("source") or "user_primary").lower()
            if src not in ("user_primary", "ai_inferred"):
                src = "user_primary"
            req_states = [re.sub(r"[^A-Za-z0-9_]", "_", str(s).strip()) for s in (m.get("required_states") or []) if str(s).strip()]
            new_block.append(f"    - id: {mid}")
            new_block.append(f'      title: "{title}"')
            new_block.append(f"      source: {src}")
            if req_states:
                new_block.append("      required_states: [" + ", ".join(req_states) + "]")
            else:
                new_block.append("      required_states: []")
            if notes:
                new_block.append(f'      notes: "{notes}"')
    return _replace_top_subblock(lines, "software", "custom_modes", new_block)


def save_requirement_edits(
    manifest_path: Path,
    *,
    scalar_updates: Dict[str, Any],
    removed_scalar_paths: Optional[List[str]] = None,
    required_modes: Optional[List[str]] = None,
    custom_modes: Optional[List[Dict[str, Any]]] = None,
    harness_updates: Optional[List[Dict[str, Any]]] = None,
    optimization_targets: Optional[List[Dict[str, Any]]] = None,
    custom_requirements: Optional[List[Dict[str, Any]]] = None,
    requirement_sources: Optional[Dict[str, str]] = None,
    requirement_meta: Optional[Dict[str, Dict[str, Any]]] = None,
    approved_joint_keys: Optional[Sequence[str]] = None,
    also_lock: bool = False,
    live_brep_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply edits cleanly to `system.yaml` (preserving comments + creating timestamped backup) and optionally lock."""
    mp = Path(manifest_path).resolve()
    orig_text = mp.read_text(encoding="utf-8")

    # 1. Create automatic backup before any write
    bdir = mp.parent / ".reqs_backups"
    bdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = bdir / f"{mp.stem}.{ts}.yaml"
    shutil.copy2(mp, backup_path)

    # 2. Patch existing keys comment-safely; append missing keys cleanly under their parent sections if added
    lines = orig_text.splitlines()
    is_int_map = {f["path"]: bool(f.get("is_int", False)) for f in FIELD_CATALOG}
    unmatched: Dict[str, Any] = {}

    for rpath in (removed_scalar_paths or []):
        lines = _delete_scalar_in_yaml_lines(lines, str(rpath))
        scalar_updates.pop(str(rpath), None)

    for dotted, raw_val in scalar_updates.items():
        if raw_val is None or raw_val == "":
            continue
        fval = int(round(float(raw_val))) if is_int_map.get(dotted) else float(raw_val)
        v_str = _format_yaml_scalar(fval, is_int=is_int_map.get(dotted, False))
        lines, matched = _patch_scalar_in_yaml_lines(lines, dotted, v_str)
        if not matched:
            unmatched[dotted] = fval

    if required_modes is not None:
        lines, _ = _patch_required_modes_in_yaml_lines(lines, list(required_modes))

    if custom_modes is not None:
        lines = _patch_custom_modes_in_yaml_lines(lines, list(custom_modes))

    if optimization_targets is not None:
        lines = _patch_optimization_targets_in_yaml_lines(lines, list(optimization_targets))

    if custom_requirements is not None:
        lines = _patch_custom_requirements_in_yaml_lines(lines, list(custom_requirements))

    if requirement_sources is not None:
        lines = _patch_sources_in_yaml_lines(lines, dict(requirement_sources))

    if requirement_meta is not None:
        lines = _patch_meta_in_yaml_lines(lines, dict(requirement_meta))

    for hu in (harness_updates or []):
        bname = hu.get("name")
        if bname:
            upd = {k: float(hu[k]) for k in ("min_load_v", "cruise_a", "peak_a", "upstream_fuse_a") if k in hu and hu[k] not in (None, "")}
            if upd:
                lines = _patch_harness_branch_in_yaml_lines(lines, str(bname), upd)

    # Insert any newly restored/added scalar keys cleanly under their parent YAML section
    for dotted, val in unmatched.items():
        v_str = _format_yaml_scalar(val, is_int=is_int_map.get(dotted, False))
        lines = _insert_scalar_in_yaml_lines(lines, dotted, v_str)

    new_text = "\n".join(lines) + "\n"
    # Validate resulting YAML parses cleanly before overwriting!
    yaml.safe_load(new_text)
    mp.write_text(new_text, encoding="utf-8")

    design = DesignIR.load(mp)
    lock_path_str = None
    if also_lock:
        lp = write_requirements_lock(design, approved_joint_keys=approved_joint_keys)
        lock_path_str = str(lp)

    return {
        "saved": True,
        "backup_path": str(backup_path),
        "locked_path": lock_path_str,
        "state": build_requirements_state(mp, live_brep_cache=live_brep_cache),
    }


def remove_declared_joint(
    manifest_path: Path,
    joint_key: str,
    *,
    live_brep_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Safely remove an unbacked/obsolete declared joint from `retention_config.json` with backup."""
    mp = Path(manifest_path).resolve()
    design = DesignIR.load(mp)
    ret_cfg_rel = (design.mechanical or {}).get("retention_config")
    if not ret_cfg_rel:
        raise ValueError("No mechanical.retention_config configured in system.yaml")
    ret_cfg_path = design.resolve_path(ret_cfg_rel)
    if not ret_cfg_path.exists():
        raise FileNotFoundError(f"retention_config not found: {ret_cfg_path}")

    bdir = mp.parent / ".reqs_backups"
    bdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = bdir / f"{ret_cfg_path.stem}.{ts}.json"
    shutil.copy2(ret_cfg_path, backup_path)

    cfg = json.loads(ret_cfg_path.read_text(encoding="utf-8"))
    orig_list = list(cfg.get("declared_joints") or [])
    kept = []
    removed_n = 0
    for dj in orig_list:
        if isinstance(dj, dict):
            k = f"{str(dj.get('a', '')).strip()}|{str(dj.get('b', '')).strip()}"
            if k == joint_key:
                removed_n += 1
                continue
        kept.append(dj)
    if removed_n == 0:
        raise ValueError(f"Declared joint `{joint_key}` not found in {ret_cfg_path.name}")
    cfg["declared_joints"] = kept
    ret_cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    if live_brep_cache is not None:
        live_brep_cache.clear()

    return {
        "removed": True,
        "removed_key": joint_key,
        "backup_path": str(backup_path),
        "state": build_requirements_state(mp, live_brep_cache=live_brep_cache),
    }


def _build_declared_joints_state(
    design: DesignIR,
    lp: Path,
    cards_by_id: Dict[str, Dict[str, Any]],
    live_brep_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble Declared Joints quarantine table, lockfile diff status, and latest/live B-Rep proofs."""
    mech = design.mechanical or {}
    ret_cfg_rel = mech.get("retention_config")
    empty = {
        "exists": False,
        "config_path": "",
        "config_name": "",
        "has_assembly_sc": False,
        "total": 0,
        "locked_count": 0,
        "unapproved_count": 0,
        "modified_count": 0,
        "removed_count": 0,
        "brep_source": "none",
        "brep_pass_count": 0,
        "brep_fail_count": 0,
        "brep_warn_count": 0,
        "removed_vs_lock": [],
        "items": [],
    }
    if not ret_cfg_rel:
        return empty
    ret_cfg_path = design.resolve_path(ret_cfg_rel)
    if not ret_cfg_path.exists():
        return empty

    try:
        cfg = json.loads(ret_cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return empty

    raw_djs = [j for j in (cfg.get("declared_joints") or []) if isinstance(j, dict)]
    asm_sc = design.resolve_path(mech["assembly_sc"]) if mech.get("assembly_sc") else None
    has_asm = bool(asm_sc and asm_sc.exists())
    cfg_mtime = ret_cfg_path.stat().st_mtime
    asm_mtime = asm_sc.stat().st_mtime if has_asm and asm_sc else 0.0

    # Load locked canonical joints
    old_dj_map: Dict[str, Dict[str, Any]] = {}
    if lp.exists():
        try:
            ldoc = json.loads(lp.read_text(encoding="utf-8"))
            for j in ((ldoc.get("snapshot") or {}).get("retention_declared_joints") or []):
                if isinstance(j, dict):
                    old_dj_map[f"{j.get('a', '')}|{j.get('b', '')}"] = j
        except Exception:
            pass

    cur_canon_map = {
        f"{j.get('a', '')}|{j.get('b', '')}": j
        for j in _extract_retention_declared_joints(design)
    }

    # Resolve best available B-Rep audit (1: live in-memory cache, 2: fresh dossier GradeCard, 3: fast schema-only)
    brep_source = "schema_only"
    audit_res: Optional[Dict[str, Any]] = None
    if live_brep_cache and live_brep_cache.get("sig") == (str(ret_cfg_path), cfg_mtime, asm_mtime):
        audit_res = live_brep_cache.get("audit")
        if audit_res:
            brep_source = "live"

    if audit_res is None:
        ret_card = cards_by_id.get("mech.retention_graph") or {}
        d_audit = (ret_card.get("raw") or {}).get("declared_joint_audit")
        gc_path = design.project_root / "reports" / "env_dossier" / "grade_cards.json"
        if (
            isinstance(d_audit, dict)
            and d_audit.get("meshes_verified")
            and gc_path.exists()
            and gc_path.stat().st_mtime >= cfg_mtime - 2.0
        ):
            audit_res = d_audit
            brep_source = "dossier"

    if audit_res is None:
        audit_res = verify_declared_joints_against_meshes(raw_djs, meshes=None)
        brep_source = "schema_only"

    audit_by_key: Dict[str, Dict[str, Any]] = {}
    for jr in (audit_res.get("joints") or []):
        if isinstance(jr, dict):
            audit_by_key[f"{str(jr.get('a', '')).strip()}|{str(jr.get('b', '')).strip()}"] = jr

    fix_by_entity: Dict[str, str] = {}
    for cp in (audit_res.get("culprits") or []):
        if isinstance(cp, dict):
            ent = str(cp.get("entity", ""))
            fix = str(cp.get("suggested_fix", ""))
        else:
            ent = str(getattr(cp, "entity", ""))
            fix = str(getattr(cp, "suggested_fix", ""))
        if ent and fix:
            fix_by_entity[ent] = fix

    items: List[Dict[str, Any]] = []
    locked_cnt = 0
    unapproved_cnt = 0
    modified_cnt = 0
    brep_pass_cnt = 0
    brep_fail_cnt = 0
    brep_warn_cnt = 0

    for dj in raw_djs:
        a = str(dj.get("a", "")).strip()
        b = str(dj.get("b", "")).strip()
        mech_s = str(dj.get("mechanism", "unknown")).strip().lower()
        key = f"{a}|{b}"
        note = str(dj.get("note", "")).strip()

        lock_diff = ""
        if not lp.exists():
            lock_status = "UNLOCKED"
            unapproved_cnt += 1
        elif key not in old_dj_map:
            lock_status = "UNAPPROVED"
            unapproved_cnt += 1
        elif old_dj_map[key] != cur_canon_map.get(key):
            lock_status = "MODIFIED"
            modified_cnt += 1
            old_j = old_dj_map[key]
            new_j = cur_canon_map.get(key) or {}
            diff_parts = []
            for dk in sorted(set(old_j.keys()) | set(new_j.keys())):
                if old_j.get(dk) != new_j.get(dk):
                    diff_parts.append(f"{dk}: {old_j.get(dk)} -> {new_j.get(dk)}")
            lock_diff = "; ".join(diff_parts)
        else:
            lock_status = "LOCKED"
            locked_cnt += 1

        ar = audit_by_key.get(key) or {}
        b_stat = str(ar.get("status", "WARN" if brep_source == "schema_only" else "PASS")).upper()
        if b_stat == "FAIL":
            brep_fail_cnt += 1
        elif b_stat == "WARN":
            brep_warn_cnt += 1
        else:
            brep_pass_cnt += 1

        entity_lbl = f"{b} ({mech_s})"
        items.append({
            "key": key,
            "a": a,
            "b": b,
            "mechanism": mech_s,
            "note": note,
            "force_source": str(ar.get("force_source") or "—"),
            "lock_status": lock_status,
            "lock_diff": lock_diff,
            "brep_status": b_stat,
            "brep_code": str(ar.get("code") or "UNVERIFIED"),
            "proof_summary": str(ar.get("proof_summary") or "Run 3D B-Rep check to verify physical capture."),
            "suggested_fix": fix_by_entity.get(entity_lbl, ""),
            "clamp_fasteners": list(dj.get("clamp_fasteners") or []),
            "clamp_band": str(dj.get("clamp_band") or ""),
            "clamp_mate": str(dj.get("clamp_mate") or ""),
        })

    removed_vs_lock = sorted(set(old_dj_map.keys()) - set(cur_canon_map.keys()))
    return {
        "exists": True,
        "config_path": str(ret_cfg_path),
        "config_name": ret_cfg_path.name,
        "has_assembly_sc": has_asm,
        "total": len(items),
        "locked_count": locked_cnt,
        "unapproved_count": unapproved_cnt,
        "modified_count": modified_cnt,
        "removed_count": len(removed_vs_lock),
        "brep_source": brep_source,
        "brep_pass_count": brep_pass_cnt,
        "brep_fail_count": brep_fail_cnt,
        "brep_warn_count": brep_warn_cnt,
        "removed_vs_lock": removed_vs_lock,
        "items": items,
    }


# ==============================================================================
# 3. Full State Builder for Web UI & CLI Table
# ==============================================================================

def build_requirements_state(
    manifest_path: Path,
    *,
    live_brep_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble the complete view model for the Requirements Studio UI and CLI."""
    design = DesignIR.load(manifest_path)
    raw_yaml = design.raw
    status, metrics, culprits, lock_raw = evaluate_requirements_integrity(design)

    # Load locked snapshot values if lockfile exists
    lp = design.manifest_path.parent / LOCK_FILENAME
    locked_nums: Dict[str, float] = {}
    locked_modes: Optional[List[str]] = None
    locked_utc = None
    if lp.exists():
        try:
            ldoc = json.loads(lp.read_text(encoding="utf-8"))
            locked_utc = ldoc.get("locked_utc")
            lsnap = ldoc.get("snapshot", {})
            locked_nums = _flatten_locked_numbers(lsnap)
            locked_modes = list(lsnap.get("software_required_modes") or [])
        except Exception:
            pass

    measured_map, cards_by_id = _extract_latest_measured(design)

    # Detect dynamic sled HDT cap from declared tolerance process
    sled_hdt_cap = 110.0
    sled_proc_note = ""
    for iface in ((design.tolerance or {}).get("interfaces") or []):
        for pk, prk in (("inner_part", "inner_process"), ("part_a", "process_a"), ("part_b", "process_b")):
            if "sled" in str(iface.get(pk, "")).lower():
                pr = str(iface.get(prk, "")).lower()
                if pr in _PROCESS_MAX_HDT_C:
                    sled_hdt_cap = min(sled_hdt_cap, _PROCESS_MAX_HDT_C[pr])
                    sled_proc_note = f" ({pr} ceiling <= {sled_hdt_cap:.0f}°C)"

    sources_map: Dict[str, str] = dict((design.requirements or {}).get("sources") or {})
    meta_map: Dict[str, Dict[str, Any]] = dict((design.requirements or {}).get("meta") or {})
    fields: List[Dict[str, Any]] = []
    for spec in FIELD_CATALOG:
        doms = spec.get("domains")
        if doms is not None and design.domain not in doms:
            continue
        present, val = _get_nested(raw_yaml, spec["path"])
        if not present:
            continue

        max_ceil = sled_hdt_cap if spec["path"] == "thermal.sled_hdt_c" else spec.get("max_ceil")
        locked_val = locked_nums.get(spec["path"])
        direction = _NUMERIC_DIRECTIONS.get(spec["path"], "exact")
        drift_state = "UNLOCKED"
        if lp.exists():
            if locked_val is None:
                drift_state = "UNTRACKED"
            elif val is not None and abs(float(val) - float(locked_val)) <= 1e-9:
                drift_state = "MATCH"
            elif val is not None:
                is_looser = (
                    (direction == "higher_is_stricter" and float(val) < float(locked_val))
                    or (direction == "lower_is_stricter" and float(val) > float(locked_val))
                )
                drift_state = "LOOSENED" if is_looser else "TIGHTENED"

        m_ov = meta_map.get(spec["path"]) if isinstance(meta_map.get(spec["path"]), dict) else {}
        default_help = spec["help"] + (sled_proc_note if spec["path"] == "thermal.sled_hdt_c" else "")
        eff_label = str(m_ov.get("label") or spec["label"])
        eff_help = str(m_ov["notes"]) if "notes" in m_ov else default_help
        eff_group = str(m_ov.get("group") or spec["group"]).lower()
        if "parent" in m_ov:
            eff_parent = str(m_ov["parent"]).strip() or None
        else:
            eff_parent = spec.get("default_parent")

        src_tag = sources_map.get(spec["path"], "ai_inferred")
        fields.append({
            "path": spec["path"],
            "group": eff_group,
            "default_group": spec["group"],
            "parent": eff_parent,
            "default_parent": spec.get("default_parent"),
            "label": eff_label,
            "default_label": spec["label"],
            "unit": spec["unit"],
            "step": spec["step"],
            "is_int": bool(spec.get("is_int", False)),
            "value": val,
            "present": present,
            "removable": True,
            "source": src_tag,
            "min_floor": spec.get("min_floor"),
            "max_ceil": max_ceil,
            "direction": direction,
            "locked_value": locked_val,
            "drift_state": drift_state,
            "measured": measured_map.get(spec["path"], "—"),
            "help": eff_help,
            "default_help": default_help,
        })

    # Catalog of built-in requirements that are currently NOT in system.yaml (so user can re-add them anytime!)
    present_paths = {f["path"] for f in fields}
    available_builtin_reqs = [
        {
            "path": s["path"],
            "label": s["label"],
            "unit": s["unit"],
            "group": s["group"],
            "default_parent": s.get("default_parent"),
            "step": s["step"],
            "is_int": bool(s.get("is_int", False)),
            "min_floor": s.get("min_floor"),
            "max_ceil": s.get("max_ceil"),
            "direction": _NUMERIC_DIRECTIONS.get(s["path"], "exact"),
            "help": s["help"],
        }
        for s in FIELD_CATALOG
        if s["path"] not in present_paths
        and (s.get("domains") is None or design.domain in s["domains"])
    ]

    # Control modes (strictly filtered by project domain + user-added custom modes + live BOM observability!)
    compat_db = load_compatibility_db()
    modes_db = compat_db.get("control_mode_observability", {})
    periphs_db = compat_db.get("peripherals", {})
    cur_modes = list((design.software or {}).get("required_modes") or [])
    raw_custom_modes = [cm for cm in ((design.software or {}).get("custom_modes") or []) if isinstance(cm, dict) and cm.get("id")]
    obs_audit = audit_software_observability(design)
    observed_states = set(obs_audit.get("observable_states") or [])

    # Build human-readable catalog of observable states available in this domain (for custom mode creation)
    domain_states_set = set(observed_states)
    for mid, mspec in modes_db.items():
        mdoms = mspec.get("domains")
        if mdoms is None or design.domain in mdoms:
            domain_states_set.update(mspec.get("required_states") or [])
    for pinfo in periphs_db.values():
        drvs = pinfo.get("drivers") or {}
        if design.domain == "rov" and ("ardusub" in drvs or "px4" in drvs):
            domain_states_set.update(pinfo.get("observes") or [])
        elif design.domain == "multi_axis_printer" and ("klipper" in drvs or "marlin" in drvs):
            domain_states_set.update(pinfo.get("observes") or [])
        elif design.domain == "pressure_fed_rocket" and "custom_rtos" in drvs:
            domain_states_set.update(pinfo.get("observes") or [])
    available_observable_states = sorted(domain_states_set)

    mode_items: List[Dict[str, Any]] = []
    seen_mode_ids = set()
    for mid, mspec in modes_db.items():
        mdoms = mspec.get("domains")
        if mdoms is not None and design.domain not in mdoms and mid not in cur_modes:
            continue
        seen_mode_ids.add(mid)
        enabled = mid in cur_modes
        was_locked = (locked_modes is not None) and (mid in locked_modes)
        req_st = list(mspec.get("required_states") or [])
        missing_st = [s for s in req_st if s not in observed_states]
        mode_items.append({
            "id": mid,
            "title": mspec.get("title", mid),
            "required_states": req_st,
            "missing_states": missing_st,
            "observable": len(missing_st) == 0,
            "failure_hint": mspec.get("failure_hint", ""),
            "notes": mspec.get("failure_hint", ""),
            "is_custom": False,
            "source": sources_map.get(f"mode:{mid}", "ai_inferred"),
            "enabled": enabled,
            "locked_enabled": was_locked if locked_modes is not None else None,
            "dropped_vs_lock": bool(was_locked and not enabled),
        })

    for cm in raw_custom_modes:
        mid = str(cm["id"])
        if mid in seen_mode_ids:
            continue
        seen_mode_ids.add(mid)
        enabled = mid in cur_modes
        was_locked = (locked_modes is not None) and (mid in locked_modes)
        req_st = list(cm.get("required_states") or [])
        missing_st = [s for s in req_st if s not in observed_states]
        mode_items.append({
            "id": mid,
            "title": str(cm.get("title", mid)),
            "required_states": req_st,
            "missing_states": missing_st,
            "observable": len(missing_st) == 0,
            "failure_hint": "",
            "notes": str(cm.get("notes", "")),
            "is_custom": True,
            "source": str(cm.get("source", "user_primary")).lower(),
            "enabled": enabled,
            "locked_enabled": was_locked if locked_modes is not None else None,
            "dropped_vs_lock": bool(was_locked and not enabled),
        })

    # Power harness rails
    harness_rails: List[Dict[str, Any]] = []
    for br in ((design.harness or {}).get("branches") or []):
        harness_rails.append({
            "name": br.get("name", "Branch"),
            "nominal_v": br.get("nominal_v", 0.0),
            "min_load_v": br.get("min_load_v", 0.0),
            "cruise_a": br.get("cruise_a", 0.0),
            "peak_a": br.get("peak_a", 0.0),
            "upstream_fuse_a": br.get("upstream_fuse_a", 0.0),
        })

    # Domain CDR Checklist with live statuses (supports composable `general` modules!)
    blueprint = load_design_blueprint(design)
    checklist: List[Dict[str, Any]] = []
    for chk in blueprint:
        cid = chk["id"]
        c_live = cards_by_id.get(cid)
        checklist.append({
            "id": cid,
            "title": chk["title"],
            "discipline": chk.get("discipline", "general"),
            "tier": int(chk.get("tier", 1)),
            "gate": chk.get("gate", "gate1_cdr"),
            "required": bool(chk.get("required", True)),
            "rationale": chk.get("rationale", ""),
            "status": c_live["status"] if c_live else "UNVERIFIED",
            "summary": c_live["summary"] if c_live else "Not yet run",
        })

    # Optimization Targets (open-ended push goals with optional expected reference baselines!)
    telemetry_nums = _extract_numeric_telemetry(design, cards_by_id)
    locked_opts_map: Dict[str, Dict[str, Any]] = {}
    if lp.exists():
        try:
            ldoc2 = json.loads(lp.read_text(encoding="utf-8"))
            for ot in (ldoc2.get("snapshot", {}).get("optimization_targets") or []):
                if isinstance(ot, dict):
                    locked_opts_map[str(ot.get("id", ""))] = ot
        except Exception:
            pass

    opt_items: List[Dict[str, Any]] = []
    for raw_t in ((design.requirements or {}).get("optimization_targets") or []):
        if not isinstance(raw_t, dict):
            continue
        tid = str(raw_t.get("id", raw_t.get("name", "target")))
        direction = str(raw_t.get("direction", "maximize")).lower()
        ref_val = float(raw_t["reference"]) if raw_t.get("reference") not in (None, "") else None
        mkey = str(raw_t.get("metric_key", ""))
        cur_val = telemetry_nums.get(mkey) if mkey else None

        eval_status = "TRACKING"
        delta_str = "Open-ended push"
        if cur_val is not None and ref_val is not None:
            beats = (cur_val >= ref_val) if direction == "maximize" else (cur_val <= ref_val)
            eval_status = "BEATING_REF" if beats else "BELOW_REF"
            pct = 100.0 * (cur_val - ref_val) / max(abs(ref_val), 1e-6)
            delta_str = f"{pct:+.1f}% vs ref"
        elif cur_val is not None:
            eval_status = "OPEN_PUSH"
            delta_str = "No fixed cap — push further"

        opt_items.append({
            "id": tid,
            "name": str(raw_t.get("name", tid)),
            "direction": direction,
            "unit": str(raw_t.get("unit", "")),
            "reference": ref_val,
            "priority": str(raw_t.get("priority", "medium")).lower(),
            "source": str(raw_t.get("source", "user_primary")).lower(),
            "metric_key": mkey,
            "notes": str(raw_t.get("notes", "")),
            "current_value": cur_val,
            "eval_status": eval_status,
            "delta_str": delta_str,
            "locked": tid in locked_opts_map,
        })

    # Custom user-added hard requirements (`requirements.custom_requirements`)
    custom_req_items: List[Dict[str, Any]] = []
    for raw_r in ((design.requirements or {}).get("custom_requirements") or []):
        if not isinstance(raw_r, dict):
            continue
        rid = str(raw_r.get("id", raw_r.get("name", "custom_req")))
        op = str(raw_r.get("operator", ">="))
        val_r = float(raw_r.get("value", 0.0))
        mkey = str(raw_r.get("metric_key", ""))
        cur_v = telemetry_nums.get(mkey) if mkey else None
        live_pass = None
        if cur_v is not None:
            if op == ">=":
                live_pass = cur_v >= val_r
            elif op == "<=":
                live_pass = cur_v <= val_r
            else:
                live_pass = abs(cur_v - val_r) <= 1e-6
        custom_req_items.append({
            "id": rid,
            "name": str(raw_r.get("name", rid)),
            "operator": op,
            "value": val_r,
            "unit": str(raw_r.get("unit", "")),
            "group": str(raw_r.get("group", "mission")).lower(),
            "parent": str(raw_r.get("parent") or "").strip() or None,
            "source": str(raw_r.get("source", "user_primary")).lower(),
            "metric_key": mkey,
            "notes": str(raw_r.get("notes", "")),
            "current_value": cur_v,
            "live_pass": live_pass,
        })

    # Clean up orphan parent links (e.g. if a parent requirement was removed)
    valid_req_ids = {f["path"] for f in fields} | {f"custom:{r['id']}" for r in custom_req_items}
    for f in fields:
        if f["parent"] and f["parent"] not in valid_req_ids:
            f["parent"] = None
    for r in custom_req_items:
        if r["parent"] and r["parent"] not in valid_req_ids:
            r["parent"] = None

    n_primary = sum(1 for f in fields if f["source"] == "user_primary") + sum(1 for r in custom_req_items if r["source"] == "user_primary") + sum(1 for o in opt_items if o["source"] == "user_primary")
    n_ai = sum(1 for f in fields if f["source"] != "user_primary") + sum(1 for r in custom_req_items if r["source"] != "user_primary") + sum(1 for o in opt_items if o["source"] != "user_primary")
    declared_joints_state = _build_declared_joints_state(design, lp, cards_by_id, live_brep_cache=live_brep_cache)

    return {
        "project": {
            "id": design.project_id,
            "name": design.name,
            "domain": design.domain,
            "version": design.version,
            "description": design.description,
            "manifest_path": str(design.manifest_path),
            "lock_path": str(lp),
            "lock_exists": lp.exists(),
            "locked_utc": locked_utc,
        },
        "integrity": {
            "status": status.value,
            "lock_state": lock_raw["lock_state"],
            "floor_violations": lock_raw["floor_violations"],
            "loosened_count": lock_raw["loosened_count"],
            "sha256": lock_raw["current_sha256"][:12],
            "culprits": [c.to_dict() for c in culprits],
            "primary_count": n_primary,
            "ai_inferred_count": n_ai,
        },
        "categories": CATEGORY_CATALOG,
        "fields": fields,
        "available_builtin_reqs": available_builtin_reqs,
        "custom_requirements": custom_req_items,
        "optimization_targets": opt_items,
        "optimization_presets": OPTIMIZATION_PRESETS,
        "available_telemetry": telemetry_nums,
        "modes": mode_items,
        "observed_states": sorted(observed_states),
        "available_observable_states": available_observable_states,
        "harness_rails": harness_rails,
        "declared_joints": declared_joints_state,
        "checklist": checklist,
    }


def print_requirements_cli(manifest_path: Path) -> int:
    """Print a clean, readable terminal overview of all requirements, lock status & latest measurements."""
    st = build_requirements_state(manifest_path)
    p = st["project"]
    ig = st["integrity"]
    print(f"\n=== Requirements Studio: {p['name']} ({p['domain']} v{p['version']}) ===")
    print(f"  Manifest  : {p['manifest_path']}")
    print(f"  Lockfile  : {p['lock_path']} [{ig['lock_state']} | status={ig['status']} | sha={ig['sha256']}]")
    print(f"  Origin    : PRIMARY={ig.get('primary_count', 0)} | AI-INFERRED={ig.get('ai_inferred_count', 0)}")
    print("-" * 114)
    print(f"  {'Origin':10s} | {'Requirement':36s} | {'Value':10s} | {'Floor/Cap':12s} | {'Lock':9s} | {'Latest Measured'}")
    print("-" * 114)
    for f in st["fields"]:
        orig_s = "PRIMARY" if f.get("source") == "user_primary" else "AI-INF"
        val_s = f"{f['value']} {f['unit']}".strip() if f["value"] is not None else "—"
        bounds = []
        if f["min_floor"] is not None:
            bounds.append(f">={f['min_floor']}")
        if f["max_ceil"] is not None:
            bounds.append(f"<={f['max_ceil']}")
        b_s = " ".join(bounds) or "—"
        print(f"  {orig_s:10s} | {f['label'][:36]:36s} | {val_s[:10]:10s} | {b_s[:12]:12s} | {f['drift_state'][:9]:9s} | {f['measured'][:28]}")
    print("-" * 114)
    cust = st.get("custom_requirements") or []
    if cust:
        print(f"  Custom Hard Requirements ({len(cust)}):")
        for cr in cust:
            orig_s = "PRIMARY" if cr.get("source") == "user_primary" else "AI-INF"
            cur_s = f"{cr['current_value']} {cr['unit']}".strip() if cr["current_value"] is not None else "—"
            lp_s = "MANUAL" if cr["live_pass"] is None else ("PASS" if cr["live_pass"] else "FAIL")
            print(f"    - [{orig_s:7s}] {cr['name']:34s} {cr['operator']} {cr['value']} {cr['unit']:6s} | cur={cur_s:10s} ({lp_s})")
    opts = st.get("optimization_targets") or []
    if opts:
        print(f"  Optimization Targets ({len(opts)}):")
        for o in opts:
            orig_s = "PRIMARY" if o.get("source") == "user_primary" else "AI-INF"
            arrow = "MAX ↑" if o["direction"] == "maximize" else "MIN ↓"
            ref_s = f"ref {'>=' if o['direction']=='maximize' else '<='} {o['reference']} {o['unit']}".strip() if o["reference"] is not None else "open-ended (no fixed cap)"
            cur_s = f"{o['current_value']} {o['unit']}".strip() if o["current_value"] is not None else "—"
            print(f"    - [{orig_s:7s}][{o['priority'].upper():6s}] {arrow} {o['name']:30s} | cur={cur_s:11s} | {ref_s} ({o['eval_status']})")
    en_modes = [m["id"] for m in st["modes"] if m["enabled"]]
    print(f"  Required Modes ({len(en_modes)}): {', '.join(en_modes)}")
    if ig["culprits"]:
        dj_culprits = [c for c in ig["culprits"] if str(c.get("entity", "")).startswith("declared_joint:") or c.get("entity") == "retention_declared_joints"]
        other_culprits = [c for c in ig["culprits"] if c not in dj_culprits]
        print("  Integrity Notices:")
        for c in other_culprits:
            print(f"    - [{c['severity']}] {c['entity']}: {c['message']}")
        if dj_culprits:
            dj_st = st.get("declared_joints") or {}
            print(
                f"    - [FAIL] Declared Joints Quarantine: {dj_st.get('unapproved_count', 0)} unapproved, "
                f"{dj_st.get('modified_count', 0)} modified, {dj_st.get('locked_count', 0)} locked "
                f"(review in `env-reqs` Declared Joints tab or run `env-lock.exe`)."
            )
    print("")
    return 0 if ig["status"] != "FAIL" else 1


# ==============================================================================
# 4. Local Interactive Web Server (`env-reqs`)
# ==============================================================================

class _ExclusiveThreadingHTTPServer(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer that prevents Windows dual-bind silent port hijacking."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


def _is_port_listening(host: str, port: int, timeout: float = 0.20) -> bool:
    """Active TCP connect probe catching older servers bound with SO_REUSEADDR on Windows."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def bind_requirements_server(
    host: str,
    port: int,
    handler_cls: Any,
    *,
    auto_port: bool = True,
    max_tries: int = 25,
) -> Tuple[http.server.ThreadingHTTPServer, int, Optional[int]]:
    """Bind Requirements Studio exclusively, probing active listeners & stepping to free port if occupied.

    Returns:
        (httpd, bound_port, occupied_requested_port_or_None)
    """
    attempts = range(port, port + max_tries) if auto_port else [port]
    occupied_original: Optional[int] = None
    last_err: Optional[Exception] = None

    for cand in attempts:
        if _is_port_listening(host, cand):
            if cand == port:
                occupied_original = port
            last_err = OSError(f"Port {cand} on {host} is already listening (another server is active).")
            continue
        try:
            httpd = _ExclusiveThreadingHTTPServer((host, cand), handler_cls)
            return httpd, cand, occupied_original
        except OSError as exc:
            if cand == port:
                occupied_original = port
            last_err = exc
            continue

    raise OSError(
        f"Could not bind Requirements Studio on {host}:{port}"
        + (f"..{port + max_tries - 1}" if auto_port else " (--strict-port)")
        + f": {last_err}"
    )


def launch_requirements_studio(
    manifest_path: Path,
    *,
    port: int = 8775,
    open_browser: bool = True,
    auto_port: bool = True,
) -> None:
    """Launch the local interactive Requirements & Spec Studio in the default browser."""
    mp = Path(manifest_path).resolve()
    if "examples" not in mp.parent.parts:
        try:
            from env_core.project_git import ensure_project_git

            ensure_project_git(mp.parent, init_if_missing=True)
        except Exception:
            pass
    ui_path = Path(__file__).resolve().parent / "reqs_ui.html"
    live_brep_cache: Dict[str, Any] = {}
    cache_lock = threading.Lock()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = ui_path.read_text(encoding="utf-8").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/state":
                try:
                    with cache_lock:
                        snap_cache = dict(live_brep_cache)
                    self._send_json(200, build_requirements_state(mp, live_brep_cache=snap_cache))
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            if self.path in ("/api/save", "/api/save_and_lock"):
                also_lock = (self.path == "/api/save_and_lock") or bool(body.get("also_lock", False))
                try:
                    with cache_lock:
                        snap_cache = dict(live_brep_cache)
                    res = save_requirement_edits(
                        mp,
                        scalar_updates=body.get("scalar_updates") or {},
                        removed_scalar_paths=body.get("removed_scalar_paths") or [],
                        required_modes=body.get("required_modes"),
                        custom_modes=body.get("custom_modes"),
                        harness_updates=body.get("harness_updates"),
                        optimization_targets=body.get("optimization_targets"),
                        custom_requirements=body.get("custom_requirements"),
                        requirement_sources=body.get("requirement_sources"),
                        requirement_meta=body.get("requirement_meta"),
                        approved_joint_keys=body.get("approved_joint_keys"),
                        also_lock=also_lock,
                        live_brep_cache=snap_cache,
                    )
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
            elif self.path in ("/api/lock_only", "/api/lock_declared_joints"):
                try:
                    design = DesignIR.load(mp)
                    approved_keys = body.get("approved_joint_keys")
                    lp = write_requirements_lock(design, approved_joint_keys=approved_keys)
                    with cache_lock:
                        snap_cache = dict(live_brep_cache)
                    self._send_json(200, {"locked_path": str(lp), "state": build_requirements_state(mp, live_brep_cache=snap_cache)})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
            elif self.path == "/api/audit_declared_joints":
                try:
                    design = DesignIR.load(mp)
                    out_dir = design.project_root / "reports" / "env_dossier"
                    mech = design.mechanical or {}
                    ret_cfg_path = design.resolve_path(mech["retention_config"]) if mech.get("retention_config") else None
                    asm_sc = design.resolve_path(mech["assembly_sc"]) if mech.get("assembly_sc") else None
                    audit_res = audit_project_declared_joints(design, out_dir, load_meshes=True)
                    with cache_lock:
                        if ret_cfg_path and ret_cfg_path.exists() and audit_res is not None:
                            live_brep_cache["sig"] = (
                                str(ret_cfg_path),
                                ret_cfg_path.stat().st_mtime,
                                asm_sc.stat().st_mtime if (asm_sc and asm_sc.exists()) else 0.0,
                            )
                            live_brep_cache["audit"] = audit_res
                        snap_cache = dict(live_brep_cache)
                    self._send_json(200, {"audited": True, "state": build_requirements_state(mp, live_brep_cache=snap_cache)})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
            elif self.path == "/api/remove_declared_joint":
                try:
                    jkey = str(body.get("joint_key") or "").strip()
                    if not jkey:
                        self._send_json(400, {"error": "Missing joint_key"})
                        return
                    with cache_lock:
                        res = remove_declared_joint(mp, jkey, live_brep_cache=live_brep_cache)
                    self._send_json(200, res)
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    httpd, bound_port, occupied_port = bind_requirements_server(
        "127.0.0.1", port, _Handler, auto_port=auto_port
    )
    url = f"http://127.0.0.1:{bound_port}/"
    print(f"\n=== VeriMent Requirements & Spec Studio ===")
    if occupied_port is not None:
        print(f"  [PORT GUARD] Port {occupied_port} was already occupied by another process!")
        print(f"               Auto-selected free port {bound_port} to prevent Windows port-sharing collision.")
    print(f"  Project  : {mp}")
    print(f"  Studio   : {url}")
    print("  Features : Visual editing, live safety-floor guards, latest sim readout, comment-safe save + SHA-256 lock")
    print("  Press Ctrl+C to stop.\n")

    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Requirements Studio.")
    finally:
        httpd.server_close()
