"""Personal Workspace, Engineer Profile & Tool Ecosystem Registry (`env_core.user_profile`).

Stores user preferences, skill levels, equipment, preferred vendors, external document
integrations, personal software stacks, and external inventory repository links strictly
OUTSIDE the Veriment codebase (default `~/.veriment/` + user-chosen standalone Git repo,
or overridden via `VERIMENT_HOME`).

Every preference field is optional and tracks provenance (`user_set` vs `agent_inferred`)
so agents can progressively fill unset defaults during conversation without overriding
explicit human choices.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
import yaml

ENV_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ENV_ROOT / "templates"
PERSONAL_STACKS_TEMPLATE_DIR = TEMPLATES_DIR / "personal_stacks"
GITHUB_REPO_URL = "https://github.com/GoldenSpamfish/VeriMent"

# ---------------------------------------------------------------------------
# Reference Catalogs (Clean, Concise, Truthful Status)
# ---------------------------------------------------------------------------

BACKGROUND_OPTIONS: List[Dict[str, str]] = [
    {"id": "mechanical", "label": "Mechanical Engineering"},
    {"id": "electrical", "label": "Electrical / PCB Design"},
    {"id": "robotics", "label": "Robotics / Mechatronics"},
    {"id": "embedded", "label": "Embedded / Firmware"},
    {"id": "aerospace_marine", "label": "Aerospace / Marine / UXV"},
    {"id": "scientist", "label": "Scientist / Lab Researcher"},
    {"id": "industrial_design", "label": "Industrial / Product Design"},
    {"id": "maker", "label": "Maker / Hardware Builder"},
    {"id": "technician", "label": "Machinist / Lab Technician"},
    {"id": "student_educator", "label": "Student / Educator"},
]

EXPERIENCE_LEVELS: List[Dict[str, str]] = [
    {"id": "", "label": "Not specified (adapt naturally)"},
    {"id": "beginner", "label": "Getting started — explain steps & safety clearly"},
    {"id": "intermediate", "label": "Intermediate — built projects before, skip basics"},
    {"id": "experienced", "label": "Experienced — direct specs, edge cases & trade-offs"},
    {"id": "professional", "label": "Senior / Principal — concise numbers & verification proof"},
]

SKILL_CATALOG: List[Dict[str, str]] = [
    {"id": "fdm_3d_printing", "label": "FDM 3D printing", "category": "Fabrication"},
    {"id": "sla_resin", "label": "SLA / Resin 3D printing", "category": "Fabrication"},
    {"id": "cnc_milling", "label": "CNC milling / routing", "category": "Fabrication"},
    {"id": "manual_machining", "label": "Manual mill & lathe", "category": "Fabrication"},
    {"id": "woodworking", "label": "Woodworking & shop carpentry", "category": "Fabrication"},
    {"id": "laser_cutting", "label": "Laser cutting / engraving", "category": "Fabrication"},
    {"id": "sheet_metal", "label": "Sheet-metal bending & rivets", "category": "Fabrication"},
    {"id": "power_tools", "label": "Hand & power tools", "category": "Fabrication"},
    {"id": "welding_brazing", "label": "Welding / brazing", "category": "Fabrication"},
    {"id": "composites", "label": "Fiberglass / carbon layup", "category": "Fabrication"},
    {"id": "soldering_through_hole", "label": "Through-hole soldering", "category": "Electronics"},
    {"id": "smd_rework", "label": "SMD & hot-air rework", "category": "Electronics"},
    {"id": "wire_crimping", "label": "Wire crimping (JST, Molex, ferrules)", "category": "Electronics"},
    {"id": "bench_debug", "label": "Multimeter & oscilloscope debug", "category": "Electronics"},
    {"id": "mains_ac_wiring", "label": "Mains AC wiring & safety", "category": "Electronics"},
    {"id": "parametric_cad", "label": "Parametric 3D CAD", "category": "Design & Code"},
    {"id": "pcb_layout", "label": "Schematic & PCB layout", "category": "Design & Code"},
    {"id": "fea_cfd", "label": "Structural FEA / fluid CFD", "category": "Design & Code"},
    {"id": "embedded_code", "label": "Embedded C / C++ / Python", "category": "Design & Code"},
]

SKILL_LEVEL_OPTIONS: List[Dict[str, str]] = [
    {"id": "unset", "label": "Unset"},
    {"id": "none", "label": "None"},
    {"id": "learning", "label": "Learning"},
    {"id": "comfortable", "label": "Comfortable"},
    {"id": "expert", "label": "Expert"},
]

SOFTWARE_CATALOG: List[Dict[str, Any]] = [
    # CAD (Core & Adapters)
    {"id": "solidcraft", "category": "cad", "label": "SolidCraft", "support": "native",
     "support_label": "Native first-class", "note": "Live B-Rep checks, sketch audit, retention, DFM & direct Bambu slicing."},
    {"id": "step_stl", "category": "cad", "label": "STEP / STL Universal Export", "support": "bridge",
     "support_label": "Universal bridge", "note": "Built-in mesh/B-Rep verification for any exported STEP or STL geometry."},
    {"id": "fusion360", "category": "cad", "label": "Autodesk Fusion", "support": "bridge",
     "support_label": "STEP/STL export (native adapter available to build)", "note": "Export STEP/STL today or scaffold a native add-in adapter."},
    {"id": "solidworks", "category": "cad", "label": "SolidWorks", "support": "bridge",
     "support_label": "STEP/STL export (native adapter available to build)", "note": "Works via STEP/STL export today; native COM adapter PR-ready."},
    {"id": "onshape", "category": "cad", "label": "Onshape", "support": "bridge",
     "support_label": "STEP/STL export (API adapter available to build)", "note": "Works via STEP/STL export today; REST API adapter PR-ready."},
    {"id": "freecad", "category": "cad", "label": "FreeCAD", "support": "bridge",
     "support_label": "STEP/STL export (Python adapter available to build)", "note": "Works via STEP/STL export today; headless Python adapter PR-ready."},
    {"id": "build123d", "category": "cad", "label": "build123d / CadQuery", "support": "bridge",
     "support_label": "STEP/STL export (native adapter available to build)", "note": "Scriptable Python CAD; pairs directly via STEP/STL export."},
    {"id": "openscad", "category": "cad", "label": "OpenSCAD", "support": "bridge",
     "support_label": "STL export", "note": "Mesh checks supported via exported STL."},
    {"id": "inventor", "category": "cad", "label": "Autodesk Inventor", "support": "not_implemented",
     "support_label": "Not yet native (use STEP/STL)", "note": "Native connector not yet built."},
    {"id": "rhino", "category": "cad", "label": "Rhino 3D", "support": "not_implemented",
     "support_label": "Not yet native (use STEP/STL)", "note": "Native connector not yet built."},
    # EDA (KiCad core + others)
    {"id": "kicad", "category": "eda", "label": "KiCad (8 / 9 / 10)", "support": "native",
     "support_label": "Native first-class", "note": "Live ERC/DRC, netlist checks & ngspice conducted EMI/SI simulation."},
    {"id": "altium", "category": "eda", "label": "Altium Designer", "support": "not_implemented",
     "support_label": "Not yet native", "note": "Native connector not yet built; export KiCad/netlist or request adapter."},
    {"id": "easyeda", "category": "eda", "label": "EasyEDA / Pro", "support": "not_implemented",
     "support_label": "Not yet native", "note": "Native connector not yet built."},
    {"id": "fusion_electronics", "category": "eda", "label": "Fusion Electronics / Eagle", "support": "not_implemented",
     "support_label": "Not yet native", "note": "Native connector not yet built."},
    {"id": "ltspice", "category": "eda", "label": "LTspice / QSPICE", "support": "not_implemented",
     "support_label": "Not yet native (ngspice bundled via KiCad)", "note": "Use ngspice natively or export netlists."},
    # CAM / Slicers
    {"id": "bambu_studio", "category": "cam", "label": "Bambu Studio", "support": "native",
     "support_label": "Native first-class", "note": "CLI slicing, chamber/plate presets, camera check & LAN print dispatch."},
    {"id": "orcaslicer", "category": "cam", "label": "OrcaSlicer", "support": "not_implemented",
     "support_label": "Not yet native", "note": "STL export works directly; CLI automation adapter PR-ready."},
    {"id": "prusaslicer", "category": "cam", "label": "PrusaSlicer", "support": "not_implemented",
     "support_label": "Not yet native", "note": "STL export works directly; CLI automation adapter PR-ready."},
    {"id": "cura", "category": "cam", "label": "UltiMaker Cura", "support": "not_implemented",
     "support_label": "Not yet native", "note": "STL export works directly."},
    # Simulation / Scripting
    {"id": "calculix", "category": "sim", "label": "CalculiX + Gmsh FEA", "support": "native",
     "support_label": "Supported (local Docker / WSL2)", "note": "Continuum C3D10 static & modal FEA."},
    {"id": "openfoam", "category": "sim", "label": "OpenFOAM CFD", "support": "native",
     "support_label": "Supported (local Docker / WSL2)", "note": "External RANS drag, pressure & wake streamlines."},
    {"id": "python_scipy", "category": "sim", "label": "Python / NumPy / SciPy", "support": "native",
     "support_label": "Native", "note": "First-principles sizing, tolerance stackup & custom project solver plugins."},
    {"id": "matlab", "category": "sim", "label": "MATLAB / Simulink", "support": "not_implemented",
     "support_label": "Not yet native", "note": "External script integration not yet built."},
]

PERSONAL_STACK_CATALOG: List[Dict[str, str]] = [
    {"id": "ardupilot", "label": "ArduPilot / ArduSub",
     "note": "Autonomous vehicle & subsea firmware stack + SITL definitions (installed into your personal repo)."},
    {"id": "px4", "label": "PX4 Autopilot",
     "note": "PX4 flight/rover firmware compatibility + lockstep definitions (installed into your personal repo)."},
    {"id": "klipper", "label": "Klipper Firmware",
     "note": "Multi-MCU 3D printer & motion controller definitions (installed into your personal repo)."},
    {"id": "ros2", "label": "ROS 2 / Micro-ROS",
     "note": "Robotics middleware & custom embedded controller targets (installed into your personal repo)."},
]

WORKSPACE_INTEGRATION_OPTIONS: List[Dict[str, str]] = [
    {"id": "google_workspace", "label": "Google Drive / Docs / Sheets",
     "note": "Export BOMs, inventory sheets, and design review docs compatible with Drive & Sheets."},
    {"id": "ms_office", "label": "Microsoft Office (Word / Excel / OneDrive)",
     "note": "Export .xlsx BOM/inventory workbooks and clean Word/SharePoint-ready markdown."},
    {"id": "confluence", "label": "Atlassian Confluence / Jira",
     "note": "Keep verification summaries & handoffs formatted for Confluence pages and Jira tickets."},
    {"id": "notion", "label": "Notion", "note": "Markdown + CSV tables ready to paste or sync into Notion."},
    {"id": "obsidian", "label": "Obsidian / Local Markdown Vault", "note": "Clean wikilink-friendly markdown artifacts."},
    {"id": "github_gitlab", "label": "GitHub / GitLab", "note": "PR checklists, issue templates, and repo-native workflows."},
]

VENDOR_CATALOG: List[Dict[str, str]] = [
    {"id": "mcmaster", "label": "McMaster-Carr"},
    {"id": "misumi", "label": "Misumi"},
    {"id": "sendcutsend", "label": "SendCutSend"},
    {"id": "jlcpcb_jlc3dp", "label": "JLCPCB / JLC3DP"},
    {"id": "pcbway", "label": "PCBWay"},
    {"id": "oshcut", "label": "OSHCut"},
    {"id": "xometry", "label": "Xometry"},
    {"id": "digikey", "label": "DigiKey"},
    {"id": "mouser", "label": "Mouser"},
    {"id": "lcsc", "label": "LCSC"},
    {"id": "adafruit_sparkfun_pololu", "label": "Adafruit / SparkFun / Pololu"},
    {"id": "bambu_store", "label": "Bambu Lab Store"},
    {"id": "amazon", "label": "Amazon"},
    {"id": "local_hardware", "label": "Local Hardware / Metal Supply"},
]

EQUIPMENT_PRESETS: List[Dict[str, Any]] = [
    {"id": "bambu_h2d", "kind": "fdm_printer", "name": "Bambu Lab H2D", "envelope_mm": "350x320x325",
     "materials": ["ASA", "PETG", "PLA", "PA-CF", "TPU"]},
    {"id": "bambu_p1s_x1c", "kind": "fdm_printer", "name": "Bambu Lab P1S / X1C", "envelope_mm": "256x256x256",
     "materials": ["ASA", "PETG", "PLA", "PLA-CF", "TPU"]},
    {"id": "bambu_a1", "kind": "fdm_printer", "name": "Bambu Lab A1", "envelope_mm": "256x256x256",
     "materials": ["PLA", "PETG", "TPU"]},
    {"id": "prusa_voron", "kind": "fdm_printer", "name": "Prusa / Voron FDM", "envelope_mm": "250x210x220",
     "materials": ["PETG", "ASA", "ABS", "PLA"]},
    {"id": "sla_resin", "kind": "sla_printer", "name": "SLA / MSLA Resin Printer", "envelope_mm": "192x120x200",
     "materials": ["Tough Resin", "Standard Resin", "Engineering Resin"]},
    {"id": "cnc_router", "kind": "cnc_mill", "name": "Desktop CNC Router / Mill", "envelope_mm": "400x400x100",
     "materials": ["6061 Aluminum", "Delrin / POM", "Hardwood", "FR4"]},
    {"id": "laser_cutter", "kind": "laser_cutter", "name": "CO2 / Diode Laser Cutter", "envelope_mm": "600x400",
     "materials": ["Cast Acrylic", "Birch Plywood", "Delrin", "Silicone Sheet"]},
    {"id": "solder_bench", "kind": "electronics_bench", "name": "Soldering, Hot-Air & Crimping Bench",
     "envelope_mm": "", "materials": ["Leaded/Lead-Free Solder", "Silicone & PTFE Wire", "JST/Molex"]},
    {"id": "woodshop", "kind": "woodshop", "name": "Woodworking & Hand/Power Tools",
     "envelope_mm": "", "materials": ["Plywood", "Hardwood", "MDF", "Extrusion"]},
]


# ---------------------------------------------------------------------------
# Paths, Pointer Config & Default Profile
# ---------------------------------------------------------------------------

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_veriment_home() -> Path:
    """Return user config home (`VERIMENT_HOME` env var or `~/.veriment`)."""
    override = os.environ.get("VERIMENT_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".veriment").resolve()


def get_config_path() -> Path:
    return get_veriment_home() / "config.yaml"


def default_workspace_dir() -> Path:
    return get_veriment_home() / "workspace"


def load_home_config() -> Dict[str, Any]:
    cfg_path = get_config_path()
    if not cfg_path.exists():
        return {
            "schema_version": 1,
            "workspace_dir": str(default_workspace_dir()),
            "inventory_dir": None,
        }
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    ws = str(data.get("workspace_dir") or default_workspace_dir())
    return {
        "schema_version": int(data.get("schema_version", 1)),
        "workspace_dir": str(Path(ws).expanduser().resolve()),
        "inventory_dir": (
            str(Path(str(data["inventory_dir"])).expanduser().resolve())
            if data.get("inventory_dir")
            else None
        ),
    }


def save_home_config(workspace_dir: str | Path, inventory_dir: str | Path | None = None) -> Path:
    home = get_veriment_home()
    home.mkdir(parents=True, exist_ok=True)
    ws_path = str(Path(workspace_dir).expanduser().resolve())
    inv_path = str(Path(inventory_dir).expanduser().resolve()) if inventory_dir else None
    payload = {
        "schema_version": 1,
        "workspace_dir": ws_path,
        "inventory_dir": inv_path,
    }
    cfg_path = get_config_path()
    cfg_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return cfg_path


def get_personal_workspace_dir() -> Path:
    return Path(load_home_config()["workspace_dir"]).resolve()


def get_profile_path() -> Path:
    return get_personal_workspace_dir() / "profile.yaml"


def default_profile() -> Dict[str, Any]:
    skills_default = {
        s["id"]: {
            "label": s["label"],
            "category": s["category"],
            "level": "unset",
            "custom": False,
        }
        for s in SKILL_CATALOG
    }
    return {
        "schema_version": 1,
        "onboarding_completed": False,
        "theme": "light",
        "identity": {
            "display_name": "",
            "backgrounds": [],
            "experience_level": "",
        },
        "skills": skills_default,
        "conventions": {
            "units": "metric",
            "mains_region": "120v_60hz",
            "fastener_preferences": {
                "preferred_standards": [],
                "single_driver_bit_mm": None,
                "preferred_finishes": [],
                "avoid_finishes": [],
                "notes": "",
            },
        },
        "software": {
            "cad_primary": "solidcraft",
            "cad_familiar": ["solidcraft", "step_stl"],
            "eda_primary": "kicad",
            "eda_familiar": ["kicad"],
            "cam_slicers": ["bambu_studio"],
            "analysis_tools": ["python_scipy"],
            "personal_stacks": [],
        },
        "workspace_integrations": {
            "connected": [],
            "preferred_exports": ["markdown", "csv"],
            "notes": "",
        },
        "vendors": {
            "region": "us",
            "preferred": [],
            "custom_vendors": [],
        },
        "manufacturing": {
            "in_house_equipment": [],
            "outsourcing": {
                "sheet_metal": "sendcutsend",
                "pcb_pcba": "jlcpcb_jlc3dp",
                "cnc_metal": "",
                "industrial_3d_print": "jlcpcb_jlc3dp",
                "bias": "balanced",
            },
        },
        "inventory": {
            "enabled": False,
            "path": "",
            "adapter": "native_git",
        },
        "field_provenance": {},
        "updated_at": _utc_now(),
    }


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def init_personal_workspace(
    workspace_dir: str | Path | None = None,
    *,
    init_git: bool = True,
    link_as_active: bool = True,
) -> Dict[str, Any]:
    """Create or ensure a standalone Git-managed personal workspace outside Veriment."""
    ws = Path(workspace_dir).expanduser().resolve() if workspace_dir else get_personal_workspace_dir()
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "software_stacks").mkdir(exist_ok=True)

    gi = ws / ".gitignore"
    if not gi.exists():
        gi.write_text(
            "# Veriment personal workspace\n"
            "*.tmp\n"
            "__pycache__/\n"
            ".DS_Store\n"
            "Thumbs.db\n"
            "inventory/photos/originals/\n"
            "inventory/runs/\n",
            encoding="utf-8",
        )

    ga = ws / ".gitattributes"
    if not ga.exists():
        ga.write_text("* text=auto eol=lf\n*.yaml text eol=lf\n*.yml text eol=lf\n", encoding="utf-8")

    readme = ws / "README.md"
    if not readme.exists():
        readme.write_text(
            "# Veriment Personal Workspace\n\n"
            "User-owned configuration repo kept separate from the Veriment codebase.\n\n"
            "- `profile.yaml`: Optional skills, CAD/EDA preferences, vendors, equipment & doc hooks.\n"
            "- `software_stacks/`: Optional firmware/robotics extensions (e.g. ArduPilot, PX4, Klipper, ROS 2).\n"
            "- `inventory/`: Default standalone shop parts inventory repository.\n",
            encoding="utf-8",
        )

    prof_path = ws / "profile.yaml"
    if not prof_path.exists():
        prof_path.write_text(yaml.safe_dump(default_profile(), sort_keys=False), encoding="utf-8")

    git_initialized = False
    has_git = (ws / ".git").exists()
    if init_git and not has_git:
        git_exe = shutil.which("git")
        if git_exe:
            try:
                proc = subprocess.run(
                    [git_exe, "init", "-b", "main"],
                    cwd=str(ws),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if proc.returncode == 0 and (ws / ".git").exists():
                    git_initialized = True
                    has_git = True
            except Exception:
                pass

    if link_as_active:
        cfg = load_home_config()
        save_home_config(ws, inventory_dir=cfg.get("inventory_dir"))

    return {
        "workspace_dir": str(ws),
        "profile_path": str(prof_path),
        "software_stacks_dir": str(ws / "software_stacks"),
        "git_initialized": git_initialized,
        "has_git": has_git,
    }


def load_profile() -> Dict[str, Any]:
    prof_path = get_profile_path()
    base = default_profile()
    if not prof_path.exists():
        return base
    raw = yaml.safe_load(prof_path.read_text(encoding="utf-8")) or {}
    return _deep_merge(base, raw)


def save_profile(profile: Dict[str, Any], *, ensure_workspace: bool = True) -> Path:
    ws = get_personal_workspace_dir()
    if ensure_workspace:
        init_personal_workspace(ws, init_git=True, link_as_active=True)
    else:
        ws.mkdir(parents=True, exist_ok=True)
    merged = _deep_merge(default_profile(), profile)
    merged["updated_at"] = _utc_now()
    prof_path = ws / "profile.yaml"
    prof_path.write_text(yaml.safe_dump(merged, sort_keys=False), encoding="utf-8")
    return prof_path


def _get_nested(obj: Dict[str, Any], dotted_path: str) -> Any:
    cur: Any = obj
    for part in dotted_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_nested(obj: Dict[str, Any], dotted_path: str, value: Any) -> None:
    parts = dotted_path.split(".")
    cur = obj
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def set_profile_field(
    dotted_path: str,
    value: Any,
    *,
    source: str = "user_set",
    force: bool = False,
) -> Dict[str, Any]:
    """Update a dotted field in profile.yaml while respecting user provenance.

    When `source == "agent_inferred"`, refuses to overwrite an existing `user_set`
    value unless `force=True`.
    """
    if source not in ("user_set", "agent_inferred"):
        raise ValueError(f"Invalid source '{source}'; expected 'user_set' or 'agent_inferred'.")

    prof = load_profile()
    prov = prof.setdefault("field_provenance", {})
    existing_meta = prov.get(dotted_path) or {}
    existing_val = _get_nested(prof, dotted_path)

    is_meaningful_existing = existing_val not in (None, "", [], {}, "unset")
    if (
        source == "agent_inferred"
        and not force
        and existing_meta.get("source") == "user_set"
        and is_meaningful_existing
    ):
        return {
            "updated": False,
            "reason": "locked_by_user_set",
            "path": dotted_path,
            "value": existing_val,
        }

    _set_nested(prof, dotted_path, value)
    prov[dotted_path] = {"source": source, "updated_at": _utc_now()}
    if source == "user_set" and dotted_path != "onboarding_completed":
        prof["onboarding_completed"] = True
    save_path = save_profile(prof)
    return {
        "updated": True,
        "path": dotted_path,
        "value": value,
        "source": source,
        "profile_path": str(save_path),
    }


def install_personal_stack(stack_id: str) -> Dict[str, Any]:
    """Copy a starter personal software stack into `<workspace>/software_stacks/` and record it."""
    sid = stack_id.strip().lower()
    src = PERSONAL_STACKS_TEMPLATE_DIR / f"{sid}.yaml"
    if not src.exists():
        available = sorted(p.stem for p in PERSONAL_STACKS_TEMPLATE_DIR.glob("*.yaml"))
        raise ValueError(f"Unknown personal stack '{stack_id}'. Available: {available}")

    ws_info = init_personal_workspace(get_personal_workspace_dir(), init_git=True, link_as_active=True)
    dst = Path(ws_info["software_stacks_dir"]) / f"{sid}.yaml"
    if not dst.exists():
        shutil.copy2(src, dst)

    prof = load_profile()
    stacks = list(prof.get("software", {}).get("personal_stacks") or [])
    if sid not in stacks:
        stacks.append(sid)
        prof.setdefault("software", {})["personal_stacks"] = stacks
        save_profile(prof)

    return {
        "stack_id": sid,
        "installed_path": str(dst),
        "personal_stacks": stacks,
    }


def list_installed_personal_stacks(workspace_dir: Path | None = None) -> List[str]:
    ws = workspace_dir or get_personal_workspace_dir()
    sdir = ws / "software_stacks"
    if not sdir.exists():
        return []
    return sorted(p.stem for p in sdir.glob("*.yaml"))


def build_tool_support_actions(tool_id: str) -> Dict[str, str]:
    """Return a pre-filled GitHub feature request URL and a copyable Agent PR prompt."""
    tool = next((t for t in SOFTWARE_CATALOG if t["id"] == tool_id), None)
    label = tool["label"] if tool else tool_id
    cat = tool["category"].upper() if tool else "TOOL"

    query = urlencode({
        "title": f"[Adapter Request] Support {label} ({cat})",
        "body": (
            f"### Tool / Software\n{label} (`{tool_id}`, category `{cat}`)\n\n"
            "### Desired Workflow\nDescribe how you use this tool alongside Veriment "
            "(CAD/EDA export, headless verification, BOM sync, or slicing).\n\n"
            "### Environment\nOS / Version:\n"
        ),
    })
    github_issue_url = f"{GITHUB_REPO_URL}/issues/new?{query}"

    if tool and tool["category"] == "cad":
        guide_ref = "cad_adapters/CONTRIBUTING.md"
        adapter_target = f"cad_adapters/{tool_id}_adapter.py"
    else:
        guide_ref = "cad_adapters/CONTRIBUTING.md and env_core/backends.py"
        adapter_target = f"env_core/ or solvers/ integration for {label}"

    agent_prompt = (
        f"Build a Veriment adapter for {label} (`{tool_id}`). "
        f"Read `{guide_ref}` first, implement `{adapter_target}` with clean graceful fallback "
        f"when the external app is absent, add regression tests under `tests/`, verify all tests pass, "
        f"and prepare a clean Git branch + PR summary for {GITHUB_REPO_URL}."
    )
    return {
        "tool_id": tool_id,
        "label": label,
        "github_issue_url": github_issue_url,
        "agent_pr_prompt": agent_prompt,
    }


def resolve_active_inventory_dir(profile: Dict[str, Any] | None = None) -> Optional[Path]:
    prof = profile or load_profile()
    cfg = load_home_config()
    raw_inv = (prof.get("inventory") or {}).get("path") or cfg.get("inventory_dir")
    if raw_inv:
        p = Path(str(raw_inv)).expanduser().resolve()
        if (p / "inventory_manifest.yaml").exists():
            return p
    default_inv = get_personal_workspace_dir() / "inventory"
    if (default_inv / "inventory_manifest.yaml").exists():
        return default_inv
    return None


def render_agent_brief(
    profile: Dict[str, Any] | None = None,
    *,
    include_inventory: bool = True,
) -> str:
    """Render a compact, agent-agnostic Markdown context brief (~25-40 lines)."""
    prof = profile or load_profile()
    ident = prof.get("identity") or {}
    conv = prof.get("conventions") or {}
    sw = prof.get("software") or {}
    integ = prof.get("workspace_integrations") or {}
    vendors = prof.get("vendors") or {}
    mfg = prof.get("manufacturing") or {}

    bg_map = {b["id"]: b["label"] for b in BACKGROUND_OPTIONS}
    bgs = [bg_map.get(b, b) for b in (ident.get("backgrounds") or [])]
    exp = ident.get("experience_level") or "unspecified"

    rated_skills = [
        f"{v.get('label', k)} ({v.get('level')})"
        for k, v in (prof.get("skills") or {}).items()
        if isinstance(v, dict) and v.get("level") not in (None, "", "unset")
    ]

    equip_bits = [
        f"{e.get('name', e.get('id'))}"
        + (f" [{', '.join(e.get('materials') or [])}]" if e.get("materials") else "")
        for e in (mfg.get("in_house_equipment") or [])
    ]

    lines = [
        "# Veriment User Profile Brief",
        f"- **Profile Status:** {'Configured' if prof.get('onboarding_completed') else 'Default (ask gently as needed; save learned facts via `env-profile set <path> <val> --source agent_inferred`)'}",
        f"- **Background & Level:** {', '.join(bgs) if bgs else 'unspecified'} | Comfort: {exp}",
        f"- **Conventions:** Units={conv.get('units', 'metric')} | Mains={conv.get('mains_region', '120v_60hz')}",
        f"- **Core Tools:** CAD={sw.get('cad_primary', 'solidcraft')} (familiar: {', '.join(sw.get('cad_familiar') or []) or 'none'}) | EDA={sw.get('eda_primary', 'kicad')} | CAM={', '.join(sw.get('cam_slicers') or []) or 'none'}",
    ]
    fp = conv.get("fastener_preferences") or {}
    fp_bits: List[str] = []
    if fp.get("preferred_standards"):
        fp_bits.append(f"Use: {', '.join(fp['preferred_standards'])}")
    if fp.get("single_driver_bit_mm"):
        fp_bits.append(f"Single bit: {fp['single_driver_bit_mm']} mm hex")
    if fp.get("preferred_finishes"):
        fp_bits.append(f"Finishes: {', '.join(fp['preferred_finishes'])}")
    if fp.get("avoid_finishes"):
        fp_bits.append(f"AVOID: {', '.join(fp['avoid_finishes'])}")
    if fp.get("notes"):
        fp_bits.append(str(fp["notes"]))
    if fp_bits:
        lines.append(f"- **Fastener Rules:** {' | '.join(fp_bits)}")
    if sw.get("personal_stacks"):
        lines.append(f"- **Personal Software Stacks:** {', '.join(sw['personal_stacks'])}")
    if rated_skills:
        lines.append(f"- **Verified Shop/Eng Skills:** {', '.join(rated_skills[:12])}" + (" ..." if len(rated_skills) > 12 else ""))
    if vendors.get("preferred") or vendors.get("custom_vendors"):
        vlist = list(vendors.get("preferred") or []) + list(vendors.get("custom_vendors") or [])
        lines.append(f"- **Preferred Vendors ({vendors.get('region', 'us').upper()}):** {', '.join(vlist)}")
    if equip_bits:
        lines.append(f"- **In-House Equipment:** {'; '.join(equip_bits)}")
    out = mfg.get("outsourcing") or {}
    out_bits = [f"{k}={v}" for k, v in out.items() if v and k != "bias"]
    if out_bits:
        lines.append(f"- **Outsourcing ({out.get('bias', 'balanced')}):** {', '.join(out_bits)}")
    if integ.get("connected"):
        lines.append(f"- **Doc/Workspace Hooks:** {', '.join(integ['connected'])} (exports: {', '.join(integ.get('preferred_exports') or ['markdown'])})")

    if include_inventory:
        inv_dir = resolve_active_inventory_dir(prof)
        if inv_dir:
            try:
                from inventory_core.store import InventoryStore

                store = InventoryStore(inv_dir)
                summary = store.summarize_design_safe_inventory()
                lines.append("")
                lines.append("## Shop Parts Inventory (Use Carefully)")
                lines.append(f"- **Repo:** `{inv_dir}` ({summary['total_active']} active items | {summary['location_count']} locations)")
                lines.append(f"- **Level 1 Design Defaults:** {', '.join(summary['design_default_highlights']) or 'none logged yet'} (safe to inform metric/imperial & standard hardware).")
                lines.append(f"- **Level 2 Known COTS:** {summary['known_cots_count']} verified parts (use only when technically optimal; ask user to physically confirm stock).")
                lines.append(f"- **Level 3 Prototype-Only:** {summary['prototype_only_count']} unverified parts (DO NOT insert into normal designs; offer cooperative SN/photo elevation if needed).")
                if summary["housekeeping_candidates"] > 0:
                    lines.append(f"- **Level 4 Reference / Cleanup Queue:** {summary['housekeeping_candidates']} candidates (`env-inventory cleanup`).")
            except Exception as exc:
                lines.append(f"- **Inventory:** Linked at `{inv_dir}` (summary unavailable: {exc})")

    return "\n".join(lines) + "\n"


def build_setup_state(*, backends_cache: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build complete JSON state for the First-Launch Configurator & Feature Tour UI."""
    from env_core.backends import probe_backends

    prof = load_profile()
    cfg = load_home_config()
    ws = Path(cfg["workspace_dir"])
    has_git_ws = (ws / ".git").exists()
    installed_stacks = list_installed_personal_stacks(ws)
    backends = backends_cache if backends_cache is not None else {k: v.to_dict() for k, v in probe_backends().items()}
    inv_dir = resolve_active_inventory_dir(prof)

    software_items = []
    for item in SOFTWARE_CATALOG:
        row = dict(item)
        row["actions"] = build_tool_support_actions(item["id"])
        software_items.append(row)

    tour_examples = [
        {
            "id": "quadrinator",
            "kicker": "01 // MAKER-STYLE MACHINE DESIGN",
            "title": "Quadrinator",
            "category_label": "Multi-Head 4-Quadrant CoreXY Printer",
            "subtitle": "Multi-head CoreXY printer — 4-quadrant CAD, 25 3D cable harnesses, SendCutSend Z-truss, CNC root saddle & Klipper shaper crosstalk",
            "image": "/docs_assets/showcase_quadrinator_hero.png",
            "hero_image": "/docs_assets/showcase_quadrinator_hero.png",
            "hero_label": "Enclosed Assembly",
            "hero_surface": "light",
            "hero_caption": "SOLIDCRAFT B-REP // 4-QUADRANT COREXY ENCLOSED CHASSIS",
            "detail_image": "/docs_assets/showcase_quadrinator_internal.png",
            "alt_image": "/docs_assets/showcase_quadrinator_internal.png",
            "alt_label": "Open-Frame Kinematics",
            "alt_surface": "light",
            "alt_caption": "SOLIDCRAFT B-REP // OPEN-FRAME GANTRIES & CPAP BLOWER HOSES",
            "caption": "SOLIDCRAFT B-REP // 4-QUADRANT COREXY & CPAP COOLING",
            "specs": [
                {"label": "Frame Stiffness", "value": "69.5 Hz (CalculiX FEA)"},
                {"label": "Wiring & Harness", "value": "25 Routed 3D Cables"},
                {"label": "Fabrication", "value": "SendCutSend Truss + CNC Saddle"},
            ],
        },
        {
            "id": "autoscope",
            "kicker": "02 // FLUID-INVOLVED LAB EQUIPMENT",
            "title": "AutoScope",
            "category_label": "4-Axis Motorized Microscope & Microfluidic Stage",
            "subtitle": "Motorized 4-axis microscope & leak-proof silicone-gasketed microfluidic pumped slides with exploded assembly manuals & Bambu LAN slicing",
            "image": "/docs_assets/showcase_autoscope_hero.png",
            "hero_image": "/docs_assets/showcase_autoscope_hero.png",
            "hero_label": "Full Motorized Rig",
            "hero_surface": "light",
            "hero_caption": "SOLIDCRAFT B-REP // FULL 4-AXIS MOTORIZED MICROSCOPE RIG",
            "detail_image": "/docs_assets/showcase_autoscope_stage.png",
            "alt_image": "/docs_assets/showcase_autoscope_stage.png",
            "alt_label": "Exploded Stage Clamp",
            "alt_surface": "light",
            "alt_caption": "SOLIDCRAFT B-REP // EXPLODED STAGE RAIL CLAMP & XL430 CARRIER",
            "caption": "SOLIDCRAFT B-REP // EXPLODED STAGE RAIL CLAMP & XL430 CARRIER",
            "specs": [
                {"label": "Motion Control", "value": "4-Axis Motorized Stage"},
                {"label": "Fluidics", "value": "Silicone-Gasketed Pumped Slide"},
                {"label": "Manufacturing", "value": "Zero-Support FDM + Bambu LAN"},
            ],
        },
        {
            "id": "squid",
            "kicker": "03 // ROV & SUBSEA UXV SYSTEMS",
            "title": "Project Squid",
            "category_label": "High-Speed Quad-Ducted Autonomous ROV",
            "subtitle": "Pressure-hull buckling, OpenFOAM CFD, CalculiX modal FEA, KiCad + ngspice EMI & 6-step storyboard manuals",
            "image": "/docs_assets/showcase_squid_hero.png",
            "hero_image": "/docs_assets/showcase_squid_hero.png",
            "hero_label": "Studio Hull CAD",
            "hero_surface": "light",
            "hero_caption": "SOLIDCRAFT B-REP // QUAD-DUCTED KORT 19A PRESSURE HULL",
            "detail_image": "/docs_assets/showcase_squid_cfd.png",
            "alt_image": "/docs_assets/showcase_squid_cfd.png",
            "alt_label": "OpenFOAM 3D CFD",
            "alt_surface": "dark",
            "alt_caption": "OPENFOAM RANS CFD // 793K CELLS · 62 RK4 STREAMLINES",
            "caption": "OPENFOAM RANS CFD // 793K CELLS · 62 RK4 STREAMLINES",
            "specs": [
                {"label": "Hydrodynamics", "value": "Cd 0.300 @ 3.5 m/s (OpenFOAM)"},
                {"label": "Structures", "value": "CalculiX Modal & Hull Buckling"},
                {"label": "Avionics & EMI", "value": "KiCad 10 + ngspice Conducted EMI"},
            ],
        },
    ]

    starter_prompts = [
        {
            "title": "Start a new build from scratch",
            "prompt": "Let's design a compact desktop peristaltic pump. Research real stepper/tubing datasheets first, create a project with env-init, and walk me through the spec lock.",
        },
        {
            "title": "Verify CAD & printability before spending money",
            "prompt": "Check our CAD assembly for thin walls, seam protrusions, 6-DOF bolt retention, and tool clearance, then slice the printed brackets for my Bambu printer.",
        },
        {
            "title": "Organize workshop bins from phone photos",
            "prompt": "Look through the new workshop photos in my inventory inbox, map the shelf and drawers top-down, tag safe fasteners vs prototype-only scrap, and tell me which closer photos you need.",
        },
        {
            "title": "Generate wiring diagrams & assembly instructions",
            "prompt": "Create a pin-mapped wiring diagram with crimp lengths and an illustrated step-by-step assembly manual showing where each shop part lives.",
        },
    ]

    return {
        "version": "0.10",
        "veriment_repo": str(ENV_ROOT),
        "home_dir": str(get_veriment_home()),
        "workspace_dir": str(ws),
        "workspace_initialized": (ws / "profile.yaml").exists(),
        "workspace_has_git": has_git_ws,
        "installed_personal_stacks": installed_stacks,
        "active_inventory_dir": str(inv_dir) if inv_dir else "",
        "profile": prof,
        "backends": backends,
        "catalogs": {
            "backgrounds": BACKGROUND_OPTIONS,
            "experience_levels": EXPERIENCE_LEVELS,
            "skills": SKILL_CATALOG,
            "skill_levels": SKILL_LEVEL_OPTIONS,
            "software": software_items,
            "personal_stacks": PERSONAL_STACK_CATALOG,
            "workspace_integrations": WORKSPACE_INTEGRATION_OPTIONS,
            "vendors": VENDOR_CATALOG,
            "equipment_presets": EQUIPMENT_PRESETS,
        },
        "tour_examples": tour_examples,
        "starter_prompts": starter_prompts,
        "agent_brief_preview": render_agent_brief(prof, include_inventory=True),
    }
