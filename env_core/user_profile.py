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
from importlib.metadata import PackageNotFoundError, version as _pkg_version
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
import yaml

ENV_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ENV_ROOT / "templates"
PERSONAL_STACKS_TEMPLATE_DIR = TEMPLATES_DIR / "personal_stacks"
BRANDS_ASSETS_DIR = ENV_ROOT / "docs" / "assets" / "brands"
GITHUB_REPO_URL = "https://github.com/GoldenSpamfish/VeriMent"

_BRAND_ASSET_FILES: Optional[set[str]] = None


def _get_brand_asset_files() -> set[str]:
    global _BRAND_ASSET_FILES
    if _BRAND_ASSET_FILES is None:
        try:
            _BRAND_ASSET_FILES = set(os.listdir(BRANDS_ASSETS_DIR))
        except OSError:
            _BRAND_ASSET_FILES = set()
    return _BRAND_ASSET_FILES


def _brand_icon_url(slug: str) -> str:
    """Resolve a locally bundled brand logo SVG/PNG to its served URL."""
    if not slug:
        return ""
    files = _get_brand_asset_files()
    for ext in (".svg", ".png"):
        fname = f"{slug}{ext}"
        if fname in files:
            return f"/docs_assets/brands/{fname}"
    return ""


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _veriment_version() -> str:
    try:
        return _pkg_version("veriment")
    except PackageNotFoundError:
        return "0.13.0"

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
    {"id": "", "label": "Not specified"},
    {"id": "beginner", "label": "Beginner — clear steps & safety"},
    {"id": "intermediate", "label": "Intermediate — skip basics"},
    {"id": "experienced", "label": "Experienced — specs & trade-offs"},
    {"id": "professional", "label": "Principal — numbers & proof"},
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

AUTONOMY_MODES: List[Dict[str, str]] = [
    {"id": "decide_per_project", "label": "Decide in chat per project (default)"},
    {"id": "collaborative", "label": "Co-design together (you steer, agent drafts & checks)"},
    {"id": "verify_only", "label": "Verification & solver partner (I author CAD/EDA; Veriment audits & simulates)"},
    {"id": "autonomous_drafts", "label": "Agent-led drafts between check-ins (draft, verify & pause for review)"},
]

AUTONOMY_AREAS: List[Dict[str, str]] = [
    {"id": "architecture_specs", "label": "Core architecture & requirements"},
    {"id": "mechanical_cad", "label": "Mechanical 3D CAD authoring"},
    {"id": "pcb_electronics", "label": "Schematics & PCB layout"},
    {"id": "wiring_harnesses", "label": "Wiring diagrams & harnesses"},
    {"id": "simulation_dfm", "label": "DFM audits, FEA & CFD"},
    {"id": "sourcing_bom", "label": "Part sourcing & BOM"},
    {"id": "slicing_manuals", "label": "Print slicing & assembly manuals"},
]

AUTONOMY_LEVEL_OPTIONS: List[Dict[str, str]] = [
    {"id": "unset", "label": "Decide later"},
    {"id": "human_led", "label": "I do this"},
    {"id": "collaborative", "label": "Co-design"},
    {"id": "agent_led", "label": "Agent-led"},
]

SOFTWARE_CATEGORIES: List[Dict[str, str]] = [
    {"id": "cad", "label": "3D CAD & Modeling", "icon": "cube", "profile_key": "cad_familiar"},
    {"id": "eda", "label": "EDA & PCB Layout", "icon": "chip", "profile_key": "eda_familiar"},
    {"id": "ide", "label": "Firmware & Code IDEs", "icon": "code", "profile_key": "ide_familiar"},
    {"id": "cam", "label": "Slicers & CAM", "icon": "layers", "profile_key": "cam_slicers"},
    {"id": "sim", "label": "Simulation & Analysis", "icon": "wave", "profile_key": "analysis_tools"},
]

SOFTWARE_CATALOG: List[Dict[str, Any]] = [
    # CAD (Core & Adapters)
    {"id": "solidcraft", "category": "cad", "label": "SolidCraft", "support": "native", "logo": _brand_icon_url("solidcraft"),
     "support_label": "Native", "note": "Live B-Rep checks, sketch audit, retention, DFM & direct Bambu slicing."},
    {"id": "step_stl", "category": "cad", "label": "STEP / STL Universal Export", "support": "bridge", "logo": _brand_icon_url("step_stl"),
     "support_label": "STEP / STL", "note": "Built-in mesh/B-Rep verification for any exported STEP or STL geometry."},
    {"id": "fusion360", "category": "cad", "label": "Autodesk Fusion", "support": "bridge", "logo": _brand_icon_url("autodesk"),
     "support_label": "STEP / STL (adapter PR)", "note": "Export STEP/STL today or scaffold a native add-in adapter."},
    {"id": "solidworks", "category": "cad", "label": "SolidWorks", "support": "bridge", "logo": _brand_icon_url("dassaultsystemes"),
     "support_label": "STEP / STL (adapter PR)", "note": "Works via STEP/STL export today; native COM adapter PR-ready."},
    {"id": "onshape", "category": "cad", "label": "Onshape", "support": "bridge", "logo": _brand_icon_url("onshape"),
     "support_label": "STEP / STL (API PR)", "note": "Works via STEP/STL export today; REST API adapter PR-ready."},
    {"id": "freecad", "category": "cad", "label": "FreeCAD", "support": "bridge", "logo": _brand_icon_url("freecad"),
     "support_label": "STEP / STL (Python PR)", "note": "Works via STEP/STL export today; headless Python adapter PR-ready."},
    {"id": "build123d", "category": "cad", "label": "build123d / CadQuery", "support": "bridge", "logo": _brand_icon_url("build123d"),
     "support_label": "STEP / STL (adapter PR)", "note": "Scriptable Python CAD; pairs directly via STEP/STL export."},
    {"id": "openscad", "category": "cad", "label": "OpenSCAD", "support": "bridge", "logo": _brand_icon_url("openscad"),
     "support_label": "STL", "note": "Mesh checks supported via exported STL."},
    {"id": "inventor", "category": "cad", "label": "Autodesk Inventor", "support": "not_implemented", "logo": _brand_icon_url("autodesk"),
     "support_label": "Adapter requested (STEP/STL)", "note": "Native connector not yet built."},
    {"id": "creo", "category": "cad", "label": "PTC Creo", "support": "bridge", "logo": _brand_icon_url("ptc"),
     "support_label": "STEP / STL", "note": "Verifies exported neutral STEP assemblies directly."},
    {"id": "nx_catia", "category": "cad", "label": "Siemens NX / CATIA", "support": "bridge", "logo": _brand_icon_url("siemens"),
     "support_label": "STEP / STL", "note": "Verifies exported neutral STEP assemblies directly."},
    {"id": "rhino", "category": "cad", "label": "Rhino 3D", "support": "not_implemented", "logo": _brand_icon_url("rhinoceros"),
     "support_label": "Adapter requested (STEP/STL)", "note": "Native connector not yet built."},
    # EDA (KiCad core + others)
    {"id": "kicad", "category": "eda", "label": "KiCad (8 / 9 / 10)", "support": "native", "logo": _brand_icon_url("kicad"),
     "support_label": "Native", "note": "Live ERC/DRC, netlist checks & ngspice conducted EMI/SI simulation."},
    {"id": "altium", "category": "eda", "label": "Altium Designer", "support": "not_implemented", "logo": _brand_icon_url("altiumdesigner"),
     "support_label": "Adapter requested", "note": "Native connector not yet built; export KiCad/netlist or request adapter."},
    {"id": "cadence_orcad", "category": "eda", "label": "Cadence OrCAD / Allegro", "support": "not_implemented", "logo": _brand_icon_url("cadence"),
     "support_label": "Adapter requested", "note": "Export IPC-2581/ODB++ or request enterprise schematic bridge."},
    {"id": "easyeda", "category": "eda", "label": "EasyEDA / Pro", "support": "not_implemented", "logo": _brand_icon_url("easyeda"),
     "support_label": "Adapter requested", "note": "Native connector not yet built."},
    {"id": "fusion_electronics", "category": "eda", "label": "Fusion Electronics / Eagle", "support": "not_implemented", "logo": _brand_icon_url("autodesk"),
     "support_label": "Adapter requested", "note": "Native connector not yet built."},
    {"id": "ltspice", "category": "eda", "label": "LTspice / QSPICE", "support": "not_implemented", "logo": _brand_icon_url("ltspice"),
     "support_label": "Adapter requested (ngspice)", "note": "Use ngspice natively or export netlists."},
    # Firmware & Code IDEs
    {"id": "arduino_ide", "category": "ide", "label": "Arduino IDE", "support": "native", "logo": _brand_icon_url("arduino"),
     "support_label": "Supported", "note": "Standard Arduino sketches, libraries & board targets."},
    {"id": "platformio", "category": "ide", "label": "PlatformIO (VS Code)", "support": "native", "logo": _brand_icon_url("platformio"),
     "support_label": "Supported", "note": "Multi-board C/C++ builds for ESP32, STM32, Teensy & AVR."},
    {"id": "vscode", "category": "ide", "label": "VS Code / Cursor / Windsurf", "support": "native", "logo": _brand_icon_url("visualstudiocode"),
     "support_label": "Supported", "note": "C/C++, Python, CMake, and embedded extensions."},
    {"id": "stm32cubeide", "category": "ide", "label": "STM32CubeIDE", "support": "bridge", "logo": _brand_icon_url("stmicroelectronics"),
     "support_label": "HAL / CMake", "note": "Generates HAL/CMake firmware ready for CubeIDE."},
    {"id": "esp_idf", "category": "ide", "label": "ESP-IDF", "support": "native", "logo": _brand_icon_url("espressif"),
     "support_label": "Supported", "note": "Native Espressif CMake & menuconfig project layouts."},
    {"id": "thonny_micropython", "category": "ide", "label": "Thonny / MicroPython / CircuitPython", "support": "native", "logo": _brand_icon_url("micropython"),
     "support_label": "Python", "note": "Direct MicroPython / CircuitPython scripts for Pico & ESP32."},
    {"id": "clion", "category": "ide", "label": "JetBrains CLion / PyCharm", "support": "bridge", "logo": _brand_icon_url("clion"),
     "support_label": "CMake / Python", "note": "Standard CMakeLists.txt and Python virtualenvs."},
    {"id": "mplab_x", "category": "ide", "label": "MPLAB X / Keil / IAR", "support": "not_implemented", "logo": _brand_icon_url("microchip"),
     "support_label": "Adapter requested", "note": "Portable C drivers supported; IDE project wrapper not yet native."},
    # Slicers & CAM
    {"id": "bambu_studio", "category": "cam", "label": "Bambu Studio", "support": "native", "logo": _brand_icon_url("bambulab"),
     "support_label": "Native", "note": "CLI slicing, chamber/plate presets, camera check & LAN print dispatch."},
    {"id": "orcaslicer", "category": "cam", "label": "OrcaSlicer", "support": "not_implemented", "logo": _brand_icon_url("orcaslicer"),
     "support_label": "Adapter requested", "note": "STL export works directly; CLI automation adapter PR-ready."},
    {"id": "prusaslicer", "category": "cam", "label": "PrusaSlicer", "support": "not_implemented", "logo": _brand_icon_url("prusa3d"),
     "support_label": "Adapter requested", "note": "STL export works directly; CLI automation adapter PR-ready."},
    {"id": "cura", "category": "cam", "label": "UltiMaker Cura", "support": "not_implemented", "logo": _brand_icon_url("ultimaker"),
     "support_label": "Adapter requested", "note": "STL export works directly."},
    {"id": "fusion_cam", "category": "cam", "label": "Fusion / Mastercam CAM", "support": "not_implemented", "logo": _brand_icon_url("generic_cnc"),
     "support_label": "Adapter requested", "note": "Exports STEP for tool-access & 3-axis CNC machinability checks."},
    # Simulation & Analysis
    {"id": "calculix", "category": "sim", "label": "CalculiX + Gmsh FEA", "support": "native", "logo": _brand_icon_url("calculix"),
     "support_label": "Local Docker / WSL2", "note": "Continuum C3D10 static, contact & modal FEA."},
    {"id": "openfoam", "category": "sim", "label": "OpenFOAM CFD", "support": "native", "logo": _brand_icon_url("openfoam"),
     "support_label": "Local Docker / WSL2", "note": "External RANS drag, MRF turbomachinery & internal duct CFD."},
    {"id": "python_scipy", "category": "sim", "label": "Python / NumPy / SciPy", "support": "native", "logo": _brand_icon_url("python"),
     "support_label": "Native", "note": "First-principles sizing, tolerance stackup & custom project solver plugins."},
    {"id": "ansys_sim", "category": "sim", "label": "Ansys Mechanical / Fluent", "support": "not_implemented", "logo": _brand_icon_url("ansys"),
     "support_label": "Adapter requested", "note": "STEP/mesh exchange supported; request direct workbench bridge."},
    {"id": "comsol", "category": "sim", "label": "COMSOL Multiphysics", "support": "not_implemented", "logo": _brand_icon_url("comsol"),
     "support_label": "Adapter requested", "note": "STEP geometry exchange supported."},
    {"id": "matlab", "category": "sim", "label": "MATLAB / Simulink", "support": "not_implemented", "logo": _brand_icon_url("matlab"),
     "support_label": "Adapter requested", "note": "External script integration not yet built."},
]

PERSONAL_STACK_CATALOG: List[Dict[str, str]] = [
    {"id": "ardupilot", "label": "ArduPilot / ArduSub", "domain": "Vehicles & UXV", "logo": _brand_icon_url("ardupilot"),
     "note": "Autonomous vehicle & subsea firmware + SITL."},
    {"id": "px4", "label": "PX4 Autopilot", "domain": "Vehicles & UXV", "logo": _brand_icon_url("px4"),
     "note": "PX4 flight/rover firmware & lockstep sim."},
    {"id": "klipper", "label": "Klipper Firmware", "domain": "Motion & Printers", "logo": _brand_icon_url("klipper"),
     "note": "Multi-MCU printer & motion controller config."},
    {"id": "ros2", "label": "ROS 2 / Micro-ROS", "domain": "Robotics", "logo": _brand_icon_url("ros"),
     "note": "ROS 2 middleware & embedded nodes."},
    {"id": "betaflight_inav", "label": "Betaflight / INAV", "domain": "Vehicles & UXV", "logo": _brand_icon_url("betaflight"),
     "note": "Fixed-wing & multirotor FC presets."},
    {"id": "marlin", "label": "Marlin 2.x Firmware", "domain": "Motion & Printers", "logo": _brand_icon_url("marlin"),
     "note": "Standalone 3D printer & linear motion firmware."},
    {"id": "grbl_linuxcnc", "label": "grblHAL / LinuxCNC", "domain": "CNC & Shop Motion", "logo": _brand_icon_url("linuxcnc"),
     "note": "CNC mill, lathe & laser motion targets."},
    {"id": "zephyr_freertos", "label": "Zephyr / FreeRTOS", "domain": "Embedded RTOS", "logo": _brand_icon_url("zephyr"),
     "note": "Real-time RTOS devicetree & CAN/EtherCAT."},
    {"id": "esphome_iot", "label": "ESPHome / Lab IoT", "domain": "Lab & Telemetry", "logo": _brand_icon_url("esphome"),
     "note": "Declarative ESP32/RP2040 nodes & telemetry."},
    {"id": "mujoco_isaac", "label": "MuJoCo / Isaac Lab", "domain": "Physics & Control", "logo": _brand_icon_url("mujoco"),
     "note": "Rigid-body contact sim & actuator targets."},
]

WORKSPACE_INTEGRATION_OPTIONS: List[Dict[str, str]] = [
    {"id": "google_workspace", "label": "Google Drive / Docs / Sheets", "logo": _brand_icon_url("googledrive"),
     "note": "Export BOMs, inventory sheets, and design review docs compatible with Drive & Sheets."},
    {"id": "ms_office", "label": "Microsoft Office (Word / Excel / OneDrive)", "logo": _brand_icon_url("ms_office"),
     "note": "Export .xlsx BOM/inventory workbooks and clean Word/SharePoint-ready markdown."},
    {"id": "confluence", "label": "Atlassian Confluence / Jira", "logo": _brand_icon_url("confluence"),
     "note": "Keep verification summaries & handoffs formatted for Confluence pages and Jira tickets."},
    {"id": "notion", "label": "Notion", "logo": _brand_icon_url("notion"),
     "note": "Markdown + CSV tables ready to paste or sync into Notion."},
    {"id": "obsidian", "label": "Obsidian / Local Markdown Vault", "logo": _brand_icon_url("obsidian"),
     "note": "Clean wikilink-friendly markdown artifacts."},
    {"id": "github_gitlab", "label": "GitHub / GitLab", "logo": _brand_icon_url("github"),
     "note": "PR checklists, issue templates, and repo-native workflows."},
]

VENDOR_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "electronics_suppliers",
        "label": "Electronics & Components",
        "icon": "chip",
        "items": [
            {"id": "digikey", "label": "DigiKey", "logo": _brand_icon_url("digikey")},
            {"id": "mouser", "label": "Mouser", "logo": _brand_icon_url("mouser")},
            {"id": "lcsc", "label": "LCSC", "logo": _brand_icon_url("lcsc")},
            {"id": "adafruit_sparkfun_pololu", "label": "Adafruit / SparkFun / Pololu", "logo": _brand_icon_url("adafruit")},
            {"id": "newark_farnell", "label": "Newark / Farnell", "logo": _brand_icon_url("newark")},
            {"id": "arrow_avnet", "label": "Arrow / Avnet", "logo": _brand_icon_url("arrow")},
        ],
    },
    {
        "id": "mechanical_suppliers",
        "label": "Mechanical, Fasteners & Raw Stock",
        "icon": "cog",
        "items": [
            {"id": "mcmaster", "label": "McMaster-Carr", "logo": _brand_icon_url("mcmaster")},
            {"id": "misumi", "label": "Misumi", "logo": _brand_icon_url("misumi")},
            {"id": "onlinemetals", "label": "OnlineMetals / MetalsDepot", "logo": _brand_icon_url("onlinemetals")},
            {"id": "igus_thk", "label": "igus / THK Linear", "logo": _brand_icon_url("igus")},
            {"id": "boltdepot", "label": "BelMetric / Bolt Depot", "logo": _brand_icon_url("belmetric")},
            {"id": "thorlabs_edmund", "label": "Thorlabs / Edmund Optics", "logo": _brand_icon_url("thorlabs")},
        ],
    },
    {
        "id": "maker_printing_suppliers",
        "label": "3D Printing & Rapid Supplies",
        "icon": "layers",
        "items": [
            {"id": "bambu_store", "label": "Bambu Lab Store", "logo": _brand_icon_url("bambulab")},
            {"id": "polymaker_prusament", "label": "Polymaker / Prusament", "logo": _brand_icon_url("prusa3d")},
            {"id": "amazon", "label": "Amazon", "logo": _brand_icon_url("amazon")},
        ],
    },
    {
        "id": "local_general_suppliers",
        "label": "Industrial & Local Supply",
        "icon": "building",
        "items": [
            {"id": "grainger_fastenal", "label": "Grainger / Fastenal", "logo": _brand_icon_url("grainger")},
            {"id": "local_hardware", "label": "Local Hardware / Metal Supply", "logo": _brand_icon_url("local_hardware")},
        ],
    },
]

VENDOR_CATALOG: List[Dict[str, str]] = [
    {"id": item["id"], "label": item["label"], "logo": item.get("logo", ""), "category_id": cat["id"]}
    for cat in VENDOR_CATEGORIES
    for item in cat["items"]
]

OUTSOURCING_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "pcb_pcba",
        "label": "PCB & PCBA Assembly",
        "icon": "chip",
        "items": [
            {"id": "jlcpcb", "label": "JLCPCB", "logo": _brand_icon_url("jlcpcb")},
            {"id": "pcbway", "label": "PCBWay", "logo": _brand_icon_url("pcbway")},
            {"id": "oshpark", "label": "OSH Park (USA)", "logo": _brand_icon_url("oshpark")},
            {"id": "eurocircuits", "label": "Eurocircuits (EU)", "logo": _brand_icon_url("eurocircuits")},
            {"id": "macrofab_tempo", "label": "MacroFab / Tempo", "logo": _brand_icon_url("macrofab")},
        ],
    },
    {
        "id": "sheet_laser",
        "label": "Sheet Metal & Laser Cutting",
        "icon": "layers",
        "items": [
            {"id": "sendcutsend", "label": "SendCutSend", "logo": _brand_icon_url("sendcutsend")},
            {"id": "oshcut", "label": "OSHCut", "logo": _brand_icon_url("oshcut")},
            {"id": "protocase", "label": "Protocase Enclosures", "logo": _brand_icon_url("protocase")},
        ],
    },
    {
        "id": "cnc_machining",
        "label": "CNC Machining & Turning",
        "icon": "wrench",
        "items": [
            {"id": "xometry", "label": "Xometry", "logo": _brand_icon_url("xometry")},
            {"id": "protolabs", "label": "Protolabs", "logo": _brand_icon_url("protolabs")},
            {"id": "fictiv", "label": "Fictiv", "logo": _brand_icon_url("fictiv")},
            {"id": "local_machine_shop", "label": "Local Machine / Fab Shop", "logo": _brand_icon_url("local_machine_shop")},
        ],
    },
    {
        "id": "industrial_3dp",
        "label": "Industrial & Rapid 3D Printing",
        "icon": "cube",
        "items": [
            {"id": "jlc3dp", "label": "JLC3DP", "logo": _brand_icon_url("jlc3dp")},
            {"id": "craftcloud", "label": "Craftcloud", "logo": _brand_icon_url("craftcloud")},
            {"id": "hubs_network", "label": "Hubs (Protolabs Network)", "logo": _brand_icon_url("hubs")},
            {"id": "shapeways_treatstock", "label": "Shapeways / Treatstock", "logo": _brand_icon_url("shapeways")},
        ],
    },
]

OUTSOURCING_CATALOG: List[Dict[str, str]] = [
    {"id": item["id"], "label": item["label"], "logo": item.get("logo", ""), "category_id": cat["id"]}
    for cat in OUTSOURCING_CATEGORIES
    for item in cat["items"]
]

EQUIPMENT_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "fdm_printer",
        "label": "FDM & FFF 3D Printers",
        "icon": "cube",
        "machines": [
            {"id": "bambu_h2d", "kind": "fdm_printer", "name": "Bambu Lab H2D", "envelope_mm": "350x320x325",
             "logo": _brand_icon_url("bambulab"), "materials": ["ASA", "PETG", "PLA", "PA-CF", "TPU"]},
            {"id": "bambu_p1s_x1c", "kind": "fdm_printer", "name": "Bambu Lab X1C / P1S", "envelope_mm": "256x256x256",
             "logo": _brand_icon_url("bambulab"), "materials": ["ASA", "PETG", "PLA", "PA-CF", "TPU"]},
            {"id": "bambu_a1", "kind": "fdm_printer", "name": "Bambu Lab A1 / A1 Mini", "envelope_mm": "256x256x256",
             "logo": _brand_icon_url("bambulab"), "materials": ["PLA", "PETG", "TPU"]},
            {"id": "prusa_mk4s", "kind": "fdm_printer", "name": "Prusa MK4S / CORE One", "envelope_mm": "250x220x270",
             "logo": _brand_icon_url("prusa3d"), "materials": ["PETG", "ASA", "PLA", "TPU"]},
            {"id": "voron_24", "kind": "fdm_printer", "name": "Voron 2.4 / Trident", "envelope_mm": "350x350x330",
             "logo": _brand_icon_url("vorondesign"), "materials": ["ABS", "ASA", "PETG", "PC", "PA-CF"]},
            {"id": "creality_k1", "kind": "fdm_printer", "name": "Creality K1 / Ender 3", "envelope_mm": "220x220x250",
             "logo": _brand_icon_url("creality"), "materials": ["PLA", "PETG", "TPU"]},
            {"id": "stratasys_ultimaker", "kind": "fdm_printer", "name": "Industrial FFF (Stratasys / Ultimaker)", "envelope_mm": "",
             "logo": _brand_icon_url("stratasys"), "materials": ["ULTEM", "PC-ABS", "PA-CF", "ASA"]},
        ],
    },
    {
        "id": "sla_printer",
        "label": "Resin, SLA, SLS & MJF",
        "icon": "layers",
        "machines": [
            {"id": "elegoo_saturn", "kind": "sla_printer", "name": "Elegoo Saturn / Mars", "envelope_mm": "218x123x220",
             "logo": _brand_icon_url("elegoo"), "materials": ["Tough Resin", "ABS-Like", "Standard Resin"]},
            {"id": "formlabs_form", "kind": "sla_printer", "name": "Formlabs Form 3 / 4", "envelope_mm": "200x125x210",
             "logo": _brand_icon_url("formlabs"), "materials": ["Tough 2000", "Rigid 10K", "High Temp"]},
            {"id": "anycubic_mono", "kind": "sla_printer", "name": "Anycubic Photon Mono", "envelope_mm": "192x120x200",
             "logo": _brand_icon_url("anycubic"), "materials": ["Tough Resin", "Standard Resin"]},
            {"id": "industrial_sls_mjf", "kind": "sla_printer", "name": "Powder-Bed SLS / MJF", "envelope_mm": "",
             "logo": _brand_icon_url("generic_am"), "materials": ["PA12", "PA11", "TPU-90A"]},
            {"id": "industrial_sla", "kind": "sla_printer", "name": "Large-Format Industrial SLA", "envelope_mm": "",
             "logo": _brand_icon_url("formlabs"), "materials": ["Somos Watershed", "Ceramic-Filled", "Clear"]},
        ],
    },
    {
        "id": "cnc_mill",
        "label": "CNC Mills, Lathes & EDM",
        "icon": "wrench",
        "machines": [
            {"id": "shapeoko_pro", "kind": "cnc_mill", "name": "Shapeoko 4 / 5 Pro", "envelope_mm": "800x800x100",
             "logo": _brand_icon_url("carbide3d"), "materials": ["6061 Aluminum", "Delrin / POM", "Hardwood", "FR4"]},
            {"id": "makera_carvera", "kind": "cnc_mill", "name": "Carvera / Carvera Air", "envelope_mm": "360x240x140",
             "logo": _brand_icon_url("makera"), "materials": ["6061 Aluminum", "FR4 PCB", "POM", "Carbon Fiber"]},
            {"id": "tormach_haas", "kind": "cnc_mill", "name": "Tormach PCNC / Haas Mini Mill", "envelope_mm": "450x300x300",
             "logo": _brand_icon_url("tormach"), "materials": ["6061 / 7075 Aluminum", "Stainless", "Mild Steel", "POM"]},
            {"id": "cnc_router", "kind": "cnc_mill", "name": "3018 / Desktop CNC Router", "envelope_mm": "300x180x45",
             "logo": _brand_icon_url("generic_cnc"), "materials": ["FR4 PCB", "POM", "Hardwood", "Thin Aluminum"]},
            {"id": "vmc_3axis", "kind": "cnc_mill", "name": "3-Axis Vertical Machining Center (VMC)", "envelope_mm": "",
             "logo": _brand_icon_url("haas"), "materials": ["6061 / 7075 Al", "Stainless", "Tool Steel", "Delrin"]},
            {"id": "vmc_5axis", "kind": "cnc_mill", "name": "5-Axis Simultaneous VMC / Mill-Turn", "envelope_mm": "",
             "logo": _brand_icon_url("haas"), "materials": ["7075-T6", "Titanium", "Inconel", "PEEK"]},
            {"id": "cnc_lathe", "kind": "cnc_mill", "name": "CNC Turning Center / Lathe", "envelope_mm": "",
             "logo": _brand_icon_url("generic_cnc"), "materials": ["Brass", "316 Stainless", "6061", "Acetal"]},
            {"id": "wire_edm", "kind": "cnc_mill", "name": "Wire / Sinker EDM", "envelope_mm": "",
             "logo": _brand_icon_url("generic_cnc"), "materials": ["Hardened Tool Steel", "Carbide", "Titanium"]},
            {"id": "metal_am", "kind": "cnc_mill", "name": "Direct Metal Additive (DMLS / SLM)", "envelope_mm": "",
             "logo": _brand_icon_url("generic_am"), "materials": ["316L", "Ti6Al4V", "AlSi10Mg", "Inconel 718"]},
        ],
    },
    {
        "id": "laser_cutter",
        "label": "Laser, Waterjet & Sheet Metal",
        "icon": "zap",
        "machines": [
            {"id": "xtool_p2", "kind": "laser_cutter", "name": "xTool P2 / S1", "envelope_mm": "600x305",
             "logo": _brand_icon_url("xtool"), "materials": ["Cast Acrylic", "Birch Plywood", "Delrin"]},
            {"id": "omtech_k40", "kind": "laser_cutter", "name": "OMTech / K40 CO2 Laser", "envelope_mm": "600x400",
             "logo": _brand_icon_url("generic_shop"), "materials": ["Cast Acrylic", "Birch Plywood", "Silicone Sheet"]},
            {"id": "glowforge", "kind": "laser_cutter", "name": "Glowforge", "envelope_mm": "495x279",
             "logo": _brand_icon_url("glowforge"), "materials": ["Cast Acrylic", "Hardwood", "Plywood"]},
            {"id": "epilog_trotec", "kind": "laser_cutter", "name": "Epilog / Trotec", "envelope_mm": "610x305",
             "logo": _brand_icon_url("epilog"), "materials": ["Cast Acrylic", "Delrin", "Anodized Aluminum"]},
            {"id": "fiber_laser", "kind": "laser_cutter", "name": "Industrial Fiber Laser Cutter", "envelope_mm": "",
             "logo": _brand_icon_url("generic_cnc"), "materials": ["5052/6061 Aluminum", "Stainless", "Mild Steel", "Brass"]},
            {"id": "waterjet", "kind": "laser_cutter", "name": "Abrasive Waterjet Cutter", "envelope_mm": "",
             "logo": _brand_icon_url("omax"), "materials": ["Plate Aluminum", "Titanium", "Carbon Fiber", "G10"]},
            {"id": "cnc_press_brake", "kind": "laser_cutter", "name": "CNC Press Brake & Sheet Shear", "envelope_mm": "",
             "logo": _brand_icon_url("generic_shop"), "materials": ["5052-H32", "CRS Steel", "304 Stainless"]},
        ],
    },
    {
        "id": "electronics_bench",
        "label": "Electronics Bench, SMT & RF",
        "icon": "chip",
        "machines": [
            {"id": "solder_bench", "kind": "electronics_bench", "name": "Soldering & Hot-Air Rework",
             "logo": _brand_icon_url("generic_bench"), "envelope_mm": "", "materials": ["Through-Hole", "0603/QFN SMD", "Leaded/Pb-Free"]},
            {"id": "scope_psu", "kind": "electronics_bench", "name": "Bench PSU / DMM / Oscilloscope",
             "logo": _brand_icon_url("generic_bench"), "envelope_mm": "", "materials": ["DC Bring-Up", "Logic / PWM Probe"]},
            {"id": "reflow_oven", "kind": "electronics_bench", "name": "Reflow Hotplate / Oven",
             "logo": _brand_icon_url("generic_bench"), "envelope_mm": "", "materials": ["Lead-Free / SnBi Paste", "Double-Sided SMT"]},
            {"id": "smt_pnp", "kind": "electronics_bench", "name": "SMT Pick-and-Place & Stencil Line",
             "logo": _brand_icon_url("generic_bench"), "envelope_mm": "", "materials": ["0402/BGA Assemblies", "Nitrogen Reflow"]},
            {"id": "rf_vna_sa", "kind": "electronics_bench", "name": "VNA / Spectrum Analyzer / EMI Probe",
             "logo": _brand_icon_url("generic_bench"), "envelope_mm": "", "materials": ["S-Parameters", "Antenna Match", "Pre-Compliance"]},
        ],
    },
    {
        "id": "inspection_composites",
        "label": "Metrology, Environmental & Composites",
        "icon": "ruler",
        "machines": [
            {"id": "cmm_3d_scanner", "kind": "inspection_composites", "name": "CMM / Laser Tracker / 3D Scanner",
             "logo": _brand_icon_url("generic_metrology"), "envelope_mm": "", "materials": ["GD&T Inspection", "Reverse Engineering"]},
            {"id": "thermal_chamber", "kind": "inspection_composites", "name": "Environmental / Thermal-Vacuum Chamber",
             "logo": _brand_icon_url("generic_bench"), "envelope_mm": "", "materials": ["Thermal Soak", "Leak / Pressure Test"]},
            {"id": "composites_autoclave", "kind": "inspection_composites", "name": "Prepreg Composites / Autoclave / Oven",
             "logo": _brand_icon_url("generic_am"), "envelope_mm": "", "materials": ["Carbon Epoxy", "Aramid", "Fiberglass"]},
            {"id": "injection_molding", "kind": "inspection_composites", "name": "Injection Molding / Thermoforming",
             "logo": _brand_icon_url("generic_shop"), "envelope_mm": "", "materials": ["ABS", "PA66", "PC", "HDPE"]},
        ],
    },
    {
        "id": "shop_tools",
        "label": "Manual Shop & Metalwork",
        "icon": "cog",
        "machines": [
            {"id": "manual_mill_lathe", "kind": "shop_tools", "name": "Manual Mill / Lathe",
             "logo": _brand_icon_url("local_machine_shop"), "envelope_mm": "", "materials": ["Aluminum", "Mild Steel", "Brass", "POM"]},
            {"id": "woodshop", "kind": "shop_tools", "name": "Woodshop / Saws / Drill Press",
             "logo": _brand_icon_url("generic_shop"), "envelope_mm": "", "materials": ["Plywood", "Hardwood", "Extrusion"]},
            {"id": "sheet_brake", "kind": "shop_tools", "name": "Manual Sheet Brake / Riveter",
             "logo": _brand_icon_url("generic_shop"), "envelope_mm": "", "materials": ["5052 Aluminum", "Cold-Rolled Steel", "Pop Rivets"]},
            {"id": "mig_tig_welder", "kind": "shop_tools", "name": "MIG / TIG Welder",
             "logo": _brand_icon_url("generic_shop"), "envelope_mm": "", "materials": ["Mild Steel", "Stainless", "Aluminum"]},
        ],
    },
]

EQUIPMENT_PRESETS: List[Dict[str, Any]] = [
    dict(m, category_id=cat["id"])
    for cat in EQUIPMENT_CATEGORIES
    for m in cat["machines"]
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
    default_cfg = {
        "schema_version": 1,
        "workspace_dir": str(default_workspace_dir()),
        "inventory_dir": None,
    }
    if not cfg_path.exists():
        return default_cfg
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            return default_cfg
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return default_cfg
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
    _atomic_write_text(cfg_path, yaml.safe_dump(payload, sort_keys=False))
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
            "bio": "",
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
            "engineering_preferences": {
                "mechanical": "",
                "electronics": "",
                "manufacturing": "",
                "general": "",
            },
        },
        "software": {
            "cad_primary": "solidcraft",
            "cad_familiar": ["solidcraft", "step_stl"],
            "eda_primary": "kicad",
            "eda_familiar": ["kicad"],
            "ide_primary": "",
            "ide_familiar": [],
            "cam_slicers": ["bambu_studio"],
            "analysis_tools": ["calculix", "openfoam", "python_scipy"],
            "custom_by_category": {"cad": [], "eda": [], "ide": [], "cam": [], "sim": []},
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
            "custom_by_category": {},
        },
        "manufacturing": {
            "equipment_categories": [],
            "in_house_equipment": [],
            "outsourcing": {
                "preferred": ["sendcutsend", "jlcpcb", "jlc3dp"],
                "custom": [],
                "custom_by_category": {},
                "bias": "balanced",
            },
        },
        "inventory": {
            "enabled": False,
            "path": "",
            "adapter": "native_git",
        },
        "collaboration": {
            "overall_mode": "decide_per_project",
            "area_autonomy": {a["id"]: "unset" for a in AUTONOMY_AREAS},
            "notes": "",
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
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                if proc.returncode != 0:
                    proc = subprocess.run(
                        [git_exe, "init"],
                        cwd=str(ws),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=15,
                    )
                    if proc.returncode == 0:
                        subprocess.run(
                            [git_exe, "symbolic-ref", "HEAD", "refs/heads/main"],
                            cwd=str(ws),
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=10,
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
    try:
        raw = yaml.safe_load(prof_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return base
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return base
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
    _atomic_write_text(prof_path, yaml.safe_dump(merged, sort_keys=False))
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
    include_setup_guide: bool = True,
) -> str:
    """Render a compact, agent-agnostic Markdown install brief and profile."""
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
    ]
    bio_txt = " ".join(str(ident.get("bio") or "").split())
    if bio_txt:
        lines.append(f"- **Background Bio:** {bio_txt[:400]}")
    lines.extend([
        f"- **Conventions:** Units={conv.get('units', 'metric')} | Mains={conv.get('mains_region', '120v_60hz')}",
        f"- **Core Tools:** CAD={sw.get('cad_primary', 'solidcraft')} (familiar: {', '.join(sw.get('cad_familiar') or []) or 'none'}) | EDA={sw.get('eda_primary', 'kicad')} | CAM={', '.join(sw.get('cam_slicers') or []) or 'none'}"
        + (f" | IDE={sw.get('ide_primary') or 'auto'} (familiar: {', '.join(sw.get('ide_familiar') or []) or 'none'})" if (sw.get("ide_primary") or sw.get("ide_familiar")) else ""),
        f"- **Analysis & Solvers:** {', '.join(sw.get('analysis_tools') or []) or 'none'}",
    ])
    sw_custom = sw.get("custom_by_category") or {}
    sw_custom_bits = [
        f"{k.upper()}: {', '.join(str(x).strip() for x in vals if str(x).strip())}"
        for k, vals in sw_custom.items()
        if isinstance(vals, list) and any(str(x).strip() for x in vals)
    ]
    if sw_custom_bits:
        lines.append(f"- **Custom Software:** {' | '.join(sw_custom_bits)}")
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
    ep = conv.get("engineering_preferences") or {}
    ep_bits = [
        f"{lbl}: {str(ep.get(key)).strip()}"
        for key, lbl in (
            ("mechanical", "Mechanical"),
            ("electronics", "Electronics"),
            ("manufacturing", "Manufacturing"),
            ("general", "General"),
        )
        if str(ep.get(key) or "").strip()
    ]
    if ep_bits:
        lines.append(f"- **Engineering Preferences:** {' | '.join(ep_bits)}")
    if sw.get("personal_stacks"):
        lines.append(f"- **Personal Software Stacks:** {', '.join(sw['personal_stacks'])}")
    if rated_skills:
        lines.append(f"- **Verified Shop/Eng Skills:** {', '.join(rated_skills[:12])}" + (" ..." if len(rated_skills) > 12 else ""))
    v_cat_custom = [
        str(x).strip()
        for vals in (vendors.get("custom_by_category") or {}).values()
        if isinstance(vals, list)
        for x in vals
        if str(x).strip()
    ]
    vlist = list(vendors.get("preferred") or []) + list(vendors.get("custom_vendors") or []) + v_cat_custom
    if vlist:
        lines.append(f"- **Preferred Suppliers ({vendors.get('region', 'us').upper()}):** {', '.join(vlist)}")
    if equip_bits:
        lines.append(f"- **In-House Equipment:** {'; '.join(equip_bits)}")
    out = mfg.get("outsourcing") or {}
    out_cat_custom = [
        str(x).strip()
        for vals in (out.get("custom_by_category") or {}).values()
        if isinstance(vals, list)
        for x in vals
        if str(x).strip()
    ]
    out_pref = list(out.get("preferred") or []) + list(out.get("custom") or []) + out_cat_custom
    if out_pref:
        lines.append(f"- **Outsourcing ({out.get('bias', 'balanced')}):** {', '.join(out_pref)}")
    else:
        out_bits = [f"{k}={v}" for k, v in out.items() if v and k not in ("bias", "preferred", "custom", "custom_by_category")]
        if out_bits:
            lines.append(f"- **Outsourcing ({out.get('bias', 'balanced')}):** {', '.join(out_bits)}")
    if integ.get("connected"):
        lines.append(f"- **Doc/Workspace Hooks:** {', '.join(integ['connected'])} (exports: {', '.join(integ.get('preferred_exports') or ['markdown'])})")

    collab = prof.get("collaboration") or {}
    mode_map = {m["id"]: m["label"] for m in AUTONOMY_MODES}
    area_map = {a["id"]: a["label"] for a in AUTONOMY_AREAS}
    overall_id = str(collab.get("overall_mode") or "decide_per_project").strip()
    overall_lbl = mode_map.get(overall_id, overall_id)
    area_vals = collab.get("area_autonomy") or {}
    by_lvl: Dict[str, List[str]] = {"human_led": [], "collaborative": [], "agent_led": []}
    for aid, a_lbl in area_map.items():
        lv = str(area_vals.get(aid) or "unset").strip()
        if lv in by_lvl:
            by_lvl[lv].append(a_lbl)
    aut_bits: List[str] = []
    if overall_id and overall_id != "decide_per_project":
        aut_bits.append(f"Style={overall_lbl}")
    if by_lvl["human_led"]:
        aut_bits.append(f"I do this: {', '.join(by_lvl['human_led'])}")
    if by_lvl["collaborative"]:
        aut_bits.append(f"Co-design: {', '.join(by_lvl['collaborative'])}")
    if by_lvl["agent_led"]:
        aut_bits.append(f"Agent-led: {', '.join(by_lvl['agent_led'])}")
    collab_notes = " ".join(str(collab.get("notes") or "").split())
    if collab_notes:
        aut_bits.append(f"Notes: {collab_notes[:240]}")
    if aut_bits:
        lines.append(f"- **Autonomy & Ownership:** {' | '.join(aut_bits)}")
    else:
        lines.append("- **Autonomy & Ownership:** Decide per project (ask in chat which parts the user wants hands-on vs. co-designed vs. agent-led)")

    if include_setup_guide:
        cad_set = {str(sw.get("cad_primary") or "").strip()} | {str(x).strip() for x in (sw.get("cad_familiar") or [])}
        eda_set = {str(sw.get("eda_primary") or "").strip()} | {str(x).strip() for x in (sw.get("eda_familiar") or [])}
        ide_set = {str(sw.get("ide_primary") or "").strip()} | {str(x).strip() for x in (sw.get("ide_familiar") or [])}
        cam_set = {str(x).strip() for x in (sw.get("cam_slicers") or [])}
        sim_set = {str(x).strip() for x in (sw.get("analysis_tools") or [])}
        stacks = [str(x).strip() for x in (sw.get("personal_stacks") or []) if str(x).strip()]
        checked_ids = {x for x in (cad_set | eda_set | ide_set | cam_set | sim_set) if x}
        not_imp = [
            t["label"]
            for t in SOFTWARE_CATALOG
            if t["id"] in checked_ids and t.get("support") == "not_implemented"
        ]
        want_ccx = "calculix" in sim_set
        want_of = "openfoam" in sim_set
        inv_cfg = prof.get("inventory") or {}
        inv_active = bool(inv_cfg.get("enabled")) or bool(inv_cfg.get("path"))

        lines.extend([
            "",
            "## Single-Step Install & Setup (Agent Instructions)",
            "> **Agent:** Treat this brief as the single-step Veriment installer and profile. Check what is already installed first; skip ready items and walk the user interactively through installing anything missing below.",
        ])
        step_num = 1
        lines.extend([
            f"{step_num}. **Core Veriment & Agent Integration:**",
            f"   - Clone if absent: `git clone {GITHUB_REPO_URL}.git`",
            "   - Install `.venv`, CLIs, and plugin: Windows `.\\scripts\\setup.ps1 -InstallPlugin -WithDev -NoWizard` | macOS/Linux/WSL2 `./scripts/setup.sh --install-plugin --no-wizard` (Claude Code auto-loads `CLAUDE.md` + `.claude/skills/`; Antigravity uses the installed plugin; other agents read `AGENTS.md` + `skills/`).",
            "   - Probe workstation backends: run `env-backends` (`.venv/Scripts/env-backends.exe` or `.venv/bin/env-backends`).",
        ])
        step_num += 1

        ws_lines = [
            f"{step_num}. **Personal Workspace & Preferences (outside Veriment):**",
            "   - Initialize workspace if missing (`env-profile init-workspace`) and save the profile preferences above to `<workspace>/profile.yaml` (`env-profile set <field> <value> --source user_set`).",
        ]
        if stacks:
            stack_cmds = ", ".join(f"`env-profile add-stack {sid}`" for sid in stacks)
            ws_lines.append(f"   - Install selected personal domain stacks: {stack_cmds}.")
        if inv_active:
            ws_lines.append("   - Initialize/verify standalone shop inventory (`env-inventory init <path>` / `env-inventory --lan`).")
        lines.extend(ws_lines)
        step_num += 1

        tool_lines: List[str] = []
        if "solidcraft" in cad_set:
            tool_lines.append("   - **SolidCraft:** verify via `env-backends` (native B-Rep; universal STEP/STL verification also works without it).")
        if "kicad" in eda_set:
            tool_lines.append("   - **KiCad + ngspice:** verify `kicad_ngspice` via `env-backends`; install KiCad if missing (`winget install --id KiCad.KiCad` / `brew install --cask kicad` / OS package manager).")
        if "bambu_studio" in cam_set:
            tool_lines.append("   - **Bambu Studio (optional):** verify `bambu_studio` via `env-backends` for direct slicing & LAN print dispatch.")
        if "mujoco_isaac" in stacks:
            tool_lines.append("   - **MuJoCo Physics:** run `uv pip install mujoco` (or `setup.ps1 -WithPhysics`) if missing.")
        if not_imp:
            tool_lines.append(f"   - **Custom adapters ({', '.join(not_imp)}):** neutral exchange works now; read `cad_adapters/CONTRIBUTING.md` if the user wants an adapter PR.")
        if tool_lines:
            lines.append(f"{step_num}. **Selected Core Tools:**")
            lines.extend(tool_lines)
            step_num += 1

        if want_ccx or want_of:
            if want_ccx and want_of:
                solver_heading = "CalculiX + Gmsh FEA & OpenFOAM CFD"
                apt_cmd = (
                    "`sudo apt-get update && sudo apt-get install -y calculix-ccx gmsh python3-gmsh && "
                    "curl -fsSL https://dl.openfoam.com/add-debian-repo.sh | sudo bash && "
                    "sudo apt-get update && sudo apt-get install -y openfoam-default`"
                )
                smoke_cmd = "ccx -v && gmsh --version && simpleFoam -help | head -n 5"
            elif want_ccx:
                solver_heading = "CalculiX + Gmsh FEA"
                apt_cmd = "`sudo apt-get update && sudo apt-get install -y calculix-ccx gmsh python3-gmsh`"
                smoke_cmd = "ccx -v && gmsh --version"
            else:
                solver_heading = "OpenFOAM CFD"
                apt_cmd = (
                    "`curl -fsSL https://dl.openfoam.com/add-debian-repo.sh | sudo bash && "
                    "sudo apt-get update && sudo apt-get install -y openfoam-default`"
                )
                smoke_cmd = "simpleFoam -help | head -n 5"

            lines.extend([
                f"{step_num}. **Local Continuum Solvers ({solver_heading}):**",
                "   - Check `env-backends` (`Tier-2 Solver Container` / `ag-env-tier2:latest`) first and skip if READY.",
                "   - Windows (WSL2 + Docker): Admin PowerShell `powershell -ExecutionPolicy Bypass -File .\\solvers\\wsl_templates\\setup_wsl_docker.ps1` (installs WSL2 Ubuntu 24.04 + Docker Desktop, checks BIOS SVM/VT-x, and builds `ag-env-tier2:latest` on re-run; inside WSL2 without Docker Desktop run `sudo bash solvers/wsl_templates/provision_wsl_docker.sh`).",
                "   - Docker image build (Windows/macOS/Linux): `docker build -f solvers/wsl_templates/Dockerfile.tier2 -t ag-env-tier2:latest .`",
                f"   - Native Linux / WSL2 alternative (no Docker): {apt_cmd}",
                f"   - Verify: re-run `env-backends` and `docker run --rm ag-env-tier2:latest bash -lc \"{smoke_cmd}\"`. ",
            ])
            step_num += 1

        lines.extend([
            f"{step_num}. **Domain Extensions & Contributing PRs:**",
            f"   - Add domain checklists or solvers cleanly in projects (`project.domain_blueprint`, `project.solver_plugins`) or `<workspace>/software_stacks/`, and open PRs (or distilled session Field Reports via `templates/field_report.md` -> `community/field_reports/`) at {GITHUB_REPO_URL}.",
        ])
        step_num += 1
        lines.extend([
            f"{step_num}. **Kickoff & First Project Conversation (Run Right After Setup):**",
            "   - Once installation checks finish, summarize which local tools and solvers are ready and **ask the user what they want to build** rather than generating CAD or schematics immediately.",
            "   - Share a short optional checklist of context that helps you give better feedback early:",
            "     - Core goal, physical problem, and operating environment",
            "     - Rough size, mass, power, force, or budget bounds (and hard constraints)",
            "     - Existing COTS parts, shop stock, motors, sensors, or boards already on hand",
            "     - Target fabrication methods and build quantity (in-house machines vs. outsourced fab houses)",
            "     - Existing CAD, KiCad, firmware, or simulation repositories to integrate with",
            "   - Set clear expectations up front: plan to spend time **aligning on core architecture, load paths, electrical topology, and key tradeoffs** interactively before moving into detailed CAD, PCB layout, or heavy simulations.",
            "   - Confirm **autonomy and division of work** in chat (especially for any unset areas): ask which parts the user wants to **handle hands-on** (while Veriment verifies, runs DFM, and simulates), which to **co-design together**, and which to **delegate to the agent** between check-ins (save lasting preferences with `env-profile set collaboration.<field> <val> --source agent_inferred`).",
        ])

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
                if summary.get("tool_count", 0) > 0:
                    tool_names = ", ".join(summary.get("tool_highlights") or [])
                    lines.append(f"- **Logged Shop Tools & Dies:** {summary['tool_count']} logged ({tool_names}) — check compatible crimps/tools when selecting connectors.")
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

    hero_showcase = [
        {
            "id": "subsea_cad",
            "label": "Subsea & UXV CAD",
            "headline": "End-to-end verified hardware, ready to manufacture.",
            "image": "/docs_assets/render_squid_hero.png",
            "caption": "Parametric multi-body B-Rep assemblies with hydrofoil shrouds, sealed bays, and zero-support print splits",
        },
        {
            "id": "structural_fea",
            "label": "3D Structural FEA",
            "headline": "Continuum modal & static stress verification inside every loop.",
            "image": "/docs_assets/render_sim_frame_fea.png",
            "caption": "CalculiX C3D10 full-chassis modal response with translucent shear panels and bonded joint stiffness",
        },
        {
            "id": "conjugate_cfd",
            "label": "Internal Duct CFD",
            "headline": "Real 3D velocity fields and streamline balancing before prototyping.",
            "image": "/docs_assets/render_sim_duct_cfd.png",
            "caption": "OpenFOAM internal conjugate plenum and dual-nozzle impingement streamlines up to 62 m/s",
        },
        {
            "id": "multi_axis",
            "label": "Multi-Axis Robotics",
            "headline": "Synchronized kinematics, laser enclosures, and routed looms.",
            "image": "/docs_assets/render_quadrinator_hero.png",
            "caption": "Multi-gantry motion frame with clear polycarbonate shear panels and 3D-routed harnesses",
        },
        {
            "id": "pcb_3d",
            "label": "Populated 3D PCBs",
            "headline": "Schematic, copper pour, 3D STEP validation, and build-ready harness guides.",
            "image": "/docs_assets/render_squid_pdu_pcb.png",
            "caption": "Multi-layer power distribution PCB with 100% populated 3D connectors and zero unwaived ERC/DRC",
        },
    ]

    tour_examples = [
        {
            "id": "squid",
            "kicker": "Marine, Subsea & UXV CAD",
            "title": "Autonomous Marine & Subsea",
            "category_label": "Shrouded Hydrodynamics & Pressure Enclosures",
            "subtitle": "Quad-ducted hull, O-ring endcaps, and fairings",
            "image": "/docs_assets/render_squid_hero.png",
            "hero_image": "/docs_assets/render_squid_hero.png",
            "hero_label": "3D CAD Assembly",
            "hero_surface": "dark",
            "hero_caption": "Multi-body sealed pressure hull, fairings, and shrouded thrusters",
            "detail_image": "/docs_assets/render_sim_hull_cfd.png",
            "alt_image": "/docs_assets/render_sim_hull_cfd.png",
            "alt_label": "External Hull CFD",
            "alt_surface": "dark",
            "alt_caption": "OpenFOAM steady RANS · 793k cells · Cd 0.300 at 3.5 m/s",
            "caption": "OpenFOAM steady RANS · 793k cells · Cd 0.300 at 3.5 m/s",
            "views": [
                {"label": "3D CAD Assembly", "image": "/docs_assets/render_squid_hero.png", "surface": "dark", "is_sim": False, "floating": True,
                 "caption": "Multi-body sealed pressure hull, dorsal fairings, and shrouded thruster pods"},
                {"label": "External Hull CFD", "image": "/docs_assets/render_sim_hull_cfd.png", "surface": "dark", "is_sim": True, "floating": True,
                 "caption": "793k-cell OpenFOAM RANS streamlines verifying low-drag hull profile"},
                {"label": "Turbomachinery CFD", "image": "/docs_assets/render_sim_prop_cfd.png", "surface": "dark", "is_sim": True, "floating": True,
                 "caption": "OpenFOAM MRF rotating-frame propeller and shrouded stator flow at 3600 RPM"},
            ],
            "specs": [
                {"label": "Hull Drag Audit", "value": "OpenFOAM RANS · Cd 0.300"},
                {"label": "Rotor Thrust Check", "value": "71.9 N · 1.89× Cavitation Margin"},
                {"label": "Enclosure Proof", "value": "O-Ring Groove & Buckling Check"},
            ],
        },
        {
            "id": "quadrinator",
            "kicker": "Multi-Axis Motion Platforms",
            "title": "High-Speed Motion & Machines",
            "category_label": "Synchronized Gantries, Frames & Pneumatic Cooling",
            "subtitle": "Rigid shear-paneled frame with 25 routed looms",
            "image": "/docs_assets/render_quadrinator_hero.png",
            "hero_image": "/docs_assets/render_quadrinator_hero.png",
            "hero_label": "3D Machine CAD",
            "hero_surface": "dark",
            "hero_caption": "4-gantry CoreXY architecture with optically clear polycarbonate shear panels",
            "detail_image": "/docs_assets/render_sim_frame_fea.png",
            "alt_image": "/docs_assets/render_sim_frame_fea.png",
            "alt_label": "3D Frame Modal FEA",
            "alt_surface": "dark",
            "alt_caption": "CalculiX C3D10 · 69.5 Hz fundamental mode · 5.7 µm portal sway",
            "caption": "4-gantry CoreXY architecture with optically clear polycarbonate shear panels",
            "views": [
                {"label": "3D Machine CAD", "image": "/docs_assets/render_quadrinator_hero.png", "surface": "dark", "is_sim": False, "floating": True,
                 "caption": "4-gantry CoreXY platform with optically clear laser-cut polycarbonate shear panels"},
                {"label": "Frame Modal FEA", "image": "/docs_assets/render_sim_frame_fea.png", "surface": "dark", "is_sim": True, "floating": True,
                 "caption": "Full-chassis C3D10 modal FEA with bonded shear panels (23.8 Hz -> 69.5 Hz)"},
                {"label": "Internal Duct CFD", "image": "/docs_assets/render_sim_duct_cfd.png", "surface": "dark", "is_sim": True, "floating": True,
                 "caption": "Conjugate internal hose & dual-nozzle impingement streamlines at 62 m/s"},
                {"label": "Linear Kinematics", "image": "/docs_assets/showcase_quadrinator_internal.png", "surface": "light", "is_sim": False, "floating": False,
                 "caption": "Internal belt paths, linear rail blocks, and CNC/sheet-metal brace stack"},
                {"label": "3D Routed Looms", "image": "/docs_assets/showcase_harness_3d.png", "surface": "light", "is_sim": False, "floating": False,
                 "caption": "25 3D-routed cable harnesses checked for gland clearance and bend radii"},
            ],
            "specs": [
                {"label": "Chassis Stiffness", "value": "69.5 Hz Modal · 5.7 µm Sway"},
                {"label": "Balanced Cooling Flow", "value": "5.64 CFM/head · 4.8% L/R Δ"},
                {"label": "3D Wire Looms", "value": "25 Interference-Checked Paths"},
            ],
        },
        {
            "id": "autoscope",
            "kicker": "Optics & Fluidic Instruments",
            "title": "Precision Stages & Fluidics",
            "category_label": "Motorized Positioning, Clamps & Zero-Support Prints",
            "subtitle": "Gasketed fluid slides and rigid friction-locked clamps",
            "image": "/docs_assets/render_autoscope_hero.png",
            "hero_image": "/docs_assets/render_autoscope_hero.png",
            "hero_label": "3D Stage Assembly",
            "hero_surface": "light",
            "hero_caption": "Multi-axis optical stage with elastomeric fluid gasket and zero-support bracketry",
            "detail_image": "/docs_assets/render_sim_root_fea.png",
            "alt_image": "/docs_assets/render_sim_root_fea.png",
            "alt_label": "Bracket Stress FEA",
            "alt_surface": "dark",
            "alt_caption": "CalculiX C3D10 static overload stress across bolted saddle root",
            "caption": "Multi-axis optical stage with elastomeric fluid gasket and zero-support bracketry",
            "views": [
                {"label": "3D Stage Assembly", "image": "/docs_assets/render_autoscope_hero.png", "surface": "light", "is_sim": False, "floating": True,
                 "caption": "Multi-axis optical stage with silicone-gasketed fluid slide & linear guides"},
                {"label": "Bracket Stress FEA", "image": "/docs_assets/render_sim_root_fea.png", "surface": "dark", "is_sim": True, "floating": True,
                 "caption": "CalculiX Von Mises stress intensity around bolted saddle root (64.2 MPa peak)"},
                {"label": "Exploded Fastening", "image": "/docs_assets/showcase_autoscope_stage.png", "surface": "light", "is_sim": False, "floating": False,
                 "caption": "Exploded rail clamp proving single-bit hex fastener seating & 6-DOF capture"},
            ],
            "specs": [
                {"label": "Bolted Root Stress", "value": "CalculiX C3D10 Static Check"},
                {"label": "Fluid Containment", "value": "Gasketed Quick-Swap Slide"},
                {"label": "DFM Print Split", "value": "Zero Supports · 0.45 mm Chamfer"},
            ],
        },
        {
            "id": "spine_pcb",
            "kicker": "Embedded Electronics & Power",
            "title": "Multi-Layer PCBs & Harnesses",
            "category_label": "KiCad 3D Modeling, Copper Routing & Build Guides",
            "subtitle": "Raytraced 3D boards, copper pours & pin-mapped looms",
            "image": "/docs_assets/render_squid_pdu_pcb.png",
            "hero_image": "/docs_assets/render_squid_pdu_pcb.png",
            "hero_label": "Raytraced 3D PCB",
            "hero_surface": "dark",
            "hero_caption": "KiCad raytraced 4-layer power distribution board with 100% populated 3D packages",
            "detail_image": "/docs_assets/showcase_pcb_routing.png",
            "alt_image": "/docs_assets/showcase_pcb_routing.png",
            "alt_label": "4-Layer Copper Routing",
            "alt_surface": "dark",
            "alt_caption": "4-layer copper pours, HV isolation creepage & differential impedance routing",
            "caption": "KiCad raytraced 4-layer power distribution board with 100% populated 3D packages",
            "views": [
                {"label": "Raytraced 3D PCB", "image": "/docs_assets/render_squid_pdu_pcb.png", "surface": "dark", "is_sim": False, "floating": True,
                 "caption": "Populated 3D STEP/WRL assembly verifying tall inductor & terminal block fit"},
                {"label": "Copper & Planes", "image": "/docs_assets/showcase_pcb_routing.png", "surface": "dark", "is_sim": True, "floating": False,
                 "caption": "KiCad 4-layer F.Cu/In1/In2/B.Cu routing, thermal stitching & silkscreen audit"},
                {"label": "Wiring Workbench", "image": "/docs_assets/showcase_wiring_workbench.png", "surface": "light", "is_sim": False, "floating": False,
                 "caption": "All-CAD Hybrid workbench with 7 loom styles, pin zoom & build schedule"},
            ],
            "specs": [
                {"label": "3D Component Coverage", "value": "100% Connectors & Magnetics"},
                {"label": "Design Rules", "value": "Zero Unwaived ERC / DRC"},
                {"label": "Wiring Linting", "value": "Browser getBBox() 0-Overlap Gate"},
            ],
        },
    ]

    simulation_gallery = [
        {
            "step": 3,
            "idx": 0,
            "project_id": "quadrinator",
            "view_index": 1,
            "floating": True,
            "title": "Full-Chassis Modal FEA",
            "solver": "CalculiX C3D10",
            "metric": "69.5 Hz · 5.7 µm sway",
            "image": "/docs_assets/render_sim_frame_fea.png",
        },
        {
            "step": 3,
            "idx": 1,
            "project_id": "autoscope",
            "view_index": 1,
            "floating": True,
            "title": "Bolted Bracket Static FEA",
            "solver": "CalculiX C3D10",
            "metric": "30.8 MPa p98.5 peak",
            "image": "/docs_assets/render_sim_root_fea.png",
        },
        {
            "step": 3,
            "idx": 2,
            "project_id": "quadrinator",
            "view_index": 2,
            "floating": True,
            "title": "Conjugate Plenum & Nozzle CFD",
            "solver": "OpenFOAM SST",
            "metric": "412k cells · 62 m/s jets",
            "image": "/docs_assets/render_sim_duct_cfd.png",
        },
        {
            "step": 3,
            "idx": 3,
            "project_id": "squid",
            "view_index": 1,
            "floating": True,
            "title": "External Hull RANS CFD",
            "solver": "OpenFOAM · 793k cells",
            "metric": "Cd 0.300 streamline map",
            "image": "/docs_assets/render_sim_hull_cfd.png",
        },
        {
            "step": 3,
            "idx": 4,
            "project_id": "squid",
            "view_index": 2,
            "floating": True,
            "title": "Rotating Turbomachinery CFD",
            "solver": "OpenFOAM MRF",
            "metric": "3600 RPM · 71.9 N thrust",
            "image": "/docs_assets/render_sim_prop_cfd.png",
        },
        {
            "step": 4,
            "idx": 2,
            "project_id": "spine_pcb",
            "view_index": 2,
            "floating": False,
            "title": "Pin-Mapped Wiring Workbench",
            "solver": "All-CAD Hybrid",
            "metric": "7 loom styles · 400% pin proof",
            "image": "/docs_assets/showcase_wiring_workbench.png",
        },
    ]

    capability_tour = {
        "multiphysics": [
            {
                "label": "Chassis Modal FEA",
                "kicker": "3D Continuum Static & Modal",
                "title": "Full-Frame Modal Stiffness FEA",
                "category_label": "CalculiX C3D10 + Bonded Shear Panels",
                "image": "/docs_assets/render_sim_frame_fea.png",
                "surface": "dark",
                "is_sim": True,
                "floating": True,
                "caption": "1:1 CAD-matched structural portal modal response rendered from quadratic tetrahedral elements",
                "specs": [
                    {"label": "Fundamental Mode", "value": "69.5 Hz loaded (+2.9×)"},
                    {"label": "Lateral Deflection", "value": "5.7 µm under 30 N load"},
                    {"label": "Shear Coupling", "value": "Crown + Tie Bar + PC Panels"},
                ],
            },
            {
                "label": "Bracket Stress FEA",
                "kicker": "High-Stress Root Optimization",
                "title": "Bolted Bracket Von Mises FEA",
                "category_label": "CalculiX C3D10 · Overload Case",
                "image": "/docs_assets/render_sim_root_fea.png",
                "surface": "dark",
                "is_sim": True,
                "floating": True,
                "caption": "Surface Von Mises hotspot mapping guides fillet placement, gussets, and bolted flange thickness",
                "specs": [
                    {"label": "Hotspot Stress (p98.5)", "value": "30.8 MPa (64.2 MPa peak)"},
                    {"label": "Contact Transfer", "value": "Multi-Bolt Flange *TIE"},
                    {"label": "DFM Goal", "value": "3-Axis CNC Saddle Bracket"},
                ],
            },
            {
                "label": "Internal Duct CFD",
                "kicker": "Conjugate Internal Flow",
                "title": "Plenum & Twin-Nozzle Streamline CFD",
                "category_label": "OpenFOAM k-Omega SST · 412k Cells",
                "image": "/docs_assets/render_sim_duct_cfd.png",
                "surface": "dark",
                "is_sim": True,
                "floating": True,
                "caption": "Full curved feeder hose, split manifold, and translucent walls proving symmetrical nozzle velocity",
                "specs": [
                    {"label": "Per-Branch Flow", "value": "5.64 CFM at 2563 Pa"},
                    {"label": "L/R Exit Balance", "value": "62.3 vs 59.4 m/s (4.8% Δ)"},
                    {"label": "Cell Resolution", "value": "412,714 Finite-Volume Cells"},
                ],
            },
            {
                "label": "External Hull CFD",
                "kicker": "External Aerodynamics & Hydrodynamics",
                "title": "Whole-Vehicle RANS Streamlines",
                "category_label": "OpenFOAM · 793k Hex/Prism Cells",
                "image": "/docs_assets/render_sim_hull_cfd.png",
                "surface": "dark",
                "is_sim": True,
                "floating": True,
                "caption": "793,504-cell OpenFOAM steady RANS wake & pressure map directly on native vehicle CAD",
                "specs": [
                    {"label": "Drag Coefficient", "value": "Cd 0.300 at 3.5 m/s"},
                    {"label": "Boundary Mesh", "value": "Hex-Dominant + Viscous Layers"},
                    {"label": "Direct Input", "value": "Watertight STL from CAD"},
                ],
            },
            {
                "label": "Turbomachinery CFD",
                "kicker": "Rotating Reference Frame",
                "title": "Shrouded Rotor & Stator CFD",
                "category_label": "OpenFOAM MRF · 3600 RPM",
                "image": "/docs_assets/render_sim_prop_cfd.png",
                "surface": "dark",
                "is_sim": True,
                "floating": True,
                "caption": "Multiple Reference Frame (MRF) rotor/stator interaction inside a profiled shroud duct",
                "specs": [
                    {"label": "Net Shrouded Thrust", "value": "71.9 N (Rotor + Duct)"},
                    {"label": "Cavitation Check", "value": "1.89× Margin at -78.7 kPa"},
                    {"label": "Rotating Mesh", "value": "236,819 MRF Zone Cells"},
                ],
            },
        ],
        "electronics": [
            {
                "label": "Raytraced 3D PCB",
                "kicker": "Mechanical-ECAD Co-Design",
                "title": "100% Populated 3D PCB Assemblies",
                "category_label": "KiCad Raytrace · Envelope Check",
                "image": "/docs_assets/render_squid_pdu_pcb.png",
                "surface": "dark",
                "is_sim": False,
                "floating": True,
                "caption": "Every connector, power inductor, fuse, and capacitor verified in 3D against enclosure standoffs",
                "specs": [
                    {"label": "3D Model Coverage", "value": "100% Connectors Verified"},
                    {"label": "ERC & DRC Gate", "value": "Zero Unwaived Violations"},
                    {"label": "Step Co-Sim", "value": "Matches Chassis Mounting Bosses"},
                ],
            },
            {
                "label": "Copper & Planes",
                "kicker": "Multi-Layer PCB Layout",
                "title": "4-Layer Copper Routing & Pours",
                "category_label": "F.Cu / In1 / In2 / B.Cu Verification",
                "image": "/docs_assets/showcase_pcb_routing.png",
                "surface": "dark",
                "is_sim": True,
                "floating": False,
                "caption": "Automated checks for high-current pour bottlenecks, creepage gaps, differential pairs & silkscreen",
                "specs": [
                    {"label": "Layer Stack", "value": "4-Layer Heavy Copper + Ground Planes"},
                    {"label": "Isolation Audit", "value": "Creepage & Clearance Verified"},
                    {"label": "Export Pack", "value": "Gerbers + CPL + Interactive BOM"},
                ],
            },
            {
                "label": "Wiring Workbench",
                "kicker": "Build-Ready Harness Guide",
                "title": "Pin-Mapped All-CAD Wiring",
                "category_label": "7 Muted Loom Styles · White Canvas",
                "image": "/docs_assets/showcase_wiring_workbench.png",
                "surface": "light",
                "is_sim": False,
                "floating": False,
                "caption": "Studio CAD board cutouts paired with sub-pixel pin landing proofs, wire gauges & cut lengths",
                "specs": [
                    {"label": "Automated Linting", "value": "0-Overlap Browser getBBox() Gate"},
                    {"label": "Jacket Styles", "value": "PET, PTFE, Ribbon, Shielded, HS"},
                    {"label": "Inspector Detail", "value": "400% Pin & Terminal Callouts"},
                ],
            },
            {
                "label": "3D Cable Routing",
                "kicker": "Physical Loom Clearance",
                "title": "3D-Routed Chassis Cable Harnesses",
                "category_label": "Bend Radius & Enclosure Glands",
                "image": "/docs_assets/showcase_harness_3d.png",
                "surface": "light",
                "is_sim": False,
                "floating": False,
                "caption": "Sectioned 3D CAD proving service loops, strain relief glands, and zero fan or belt collisions",
                "specs": [
                    {"label": "Routed Splines", "value": "25 Complete Loom Paths"},
                    {"label": "Clearance Audit", "value": "Verified in CAD Cross-Section"},
                    {"label": "BOM Integration", "value": "Wire Lengths Auto-Synced"},
                ],
            },
        ],
        "documentation": [
            {
                "label": "Illustrated Manual & Cutaway",
                "kicker": "Build Guides & Cross-Sections",
                "title": "Assembly Plates & Hatched Cutaways",
                "category_label": "Step-by-Step Field & Bench Service",
                "image": "/docs_assets/showcase_manual_plate.png",
                "surface": "dark",
                "is_sim": False,
                "floating": False,
                "caption": "Clear top-entry closure plates paired with hatched B-Rep cutaways proving seal & latch geometry",
                "specs": [
                    {"label": "Cross-Sections", "value": "Hatched B-Rep Cutaways"},
                    {"label": "Torque & Seal", "value": "Exact Spec & Bolt Callouts"},
                    {"label": "Shop Links", "value": "Ties Back to Drawer & Bin IDs"},
                ],
            },
            {
                "label": "Automated Storyboard",
                "kicker": "Kinematics & Assembly Sequence",
                "title": "Collision-Checked Build Storyboard",
                "category_label": "Multi-Step Exploded Sub-Assemblies",
                "image": "/docs_assets/showcase_autoscope_storyboard.png",
                "surface": "dark",
                "is_sim": False,
                "floating": False,
                "caption": "Automated insertion vectors, driver reach verification & trapped-part detection",
                "specs": [
                    {"label": "Path Planner", "value": "26-Dir + L-Path Trajectory"},
                    {"label": "Tool Reach", "value": ">= 40 mm Driver Clearance"},
                    {"label": "Trap Detection", "value": "Flags Hidden Order Bugs Early"},
                ],
            },
        ],
    }

    ecosystem_logos = [
        {"label": "SolidCraft", "logo": _brand_icon_url("solidcraft")},
        {"label": "KiCad", "logo": _brand_icon_url("kicad")},
        {"label": "Fusion", "logo": _brand_icon_url("autodesk")},
        {"label": "SolidWorks", "logo": _brand_icon_url("dassaultsystemes")},
        {"label": "Onshape", "logo": _brand_icon_url("onshape")},
        {"label": "Bambu Lab", "logo": _brand_icon_url("bambulab")},
        {"label": "PlatformIO", "logo": _brand_icon_url("platformio")},
        {"label": "VS Code", "logo": _brand_icon_url("visualstudiocode")},
        {"label": "CalculiX", "logo": _brand_icon_url("calculix")},
        {"label": "OpenFOAM", "logo": _brand_icon_url("openfoam")},
        {"label": "McMaster", "logo": _brand_icon_url("mcmaster")},
        {"label": "DigiKey", "logo": _brand_icon_url("digikey")},
    ]

    starter_prompts = [
        {
            "title": "Design a new assembly",
            "prompt": "Let's design a compact desktop peristaltic pump. Research real stepper/tubing datasheets first, create a project with env-init, and walk me through the spec lock.",
        },
        {
            "title": "Run CAD, DFM & FEA checks",
            "prompt": "Check our CAD assembly for thin walls, seam protrusions, 6-DOF bolt retention, and tool clearance, then slice the printed brackets for my printer.",
        },
        {
            "title": "Map shop bins & tooling from photos",
            "prompt": "Look through the new workshop photos in my inventory inbox, map the shelf and drawers top-down, tag safe fasteners vs prototype-only scrap, and log my crimp dies.",
        },
        {
            "title": "Build wiring diagram & manual",
            "prompt": "Create a pin-mapped wiring diagram with crimp lengths and an illustrated step-by-step assembly manual showing where each shop part lives.",
        },
    ]

    landing_bands = [
        {
            "id": "cad",
            "feature_id": "cad",
            "surface": "light",
            "title": "3D CAD & DFM",
            "summary": "Clean, human-editable parametric assemblies checked continuously for fit, fasteners, and printability.",
            "image": "/docs_assets/render_quadrinator_hero.png",
            "floating": True,
            "is_sim": False,
        },
        {
            "id": "fea",
            "feature_id": "fea",
            "surface": "dark",
            "title": "Structural FEA",
            "summary": "Modal stiffness, contact, and stress hotspots solved from CAD.",
            "image": "/docs_assets/render_sim_frame_fea.png",
            "floating": True,
            "is_sim": True,
        },
        {
            "id": "cfd_internal",
            "feature_id": "cfd",
            "surface": "white",
            "title": "Internal & External Flow",
            "summary": "Cooling nozzles, curved ducts, and external wakes balanced in 3D.",
            "image": "/docs_assets/render_sim_duct_cfd.png",
            "secondary_image": "/docs_assets/render_sim_hull_cfd.png",
            "floating": True,
            "is_sim": True,
            "layout": "dual",
        },
        {
            "id": "cfd_prop",
            "feature_id": "cfd",
            "surface": "dark",
            "title": "Rotating Turbomachinery",
            "summary": "Shrouded rotors, blade loading, and swirling helical wakes solved on real CAD.",
            "image": "/docs_assets/render_sim_prop_cfd.png",
            "floating": True,
            "is_sim": True,
        },
        {
            "id": "electronics",
            "feature_id": "electronics",
            "surface": "light",
            "title": "PCBs & Electronics",
            "summary": "Populated 3D KiCad boards checked alongside rules and copper pours.",
            "image": "/docs_assets/render_squid_pdu_pcb.png",
            "floating": True,
            "is_sim": False,
        },
        {
            "id": "wiring",
            "feature_id": "wiring",
            "surface": "white",
            "title": "Wiring Diagrams",
            "summary": "Pin-mapped harnesses with exact wire gauges and terminal callouts.",
            "image": "/docs_assets/showcase_wiring_workbench.png",
            "floating": False,
            "is_sim": False,
            "layout": "wide",
        },
        {
            "id": "manuals",
            "feature_id": "manuals",
            "surface": "dark",
            "title": "Build Manuals",
            "summary": "Crisp B-Rep line drawings with exploded fasteners, callouts, and mobile-ready single-step guides.",
            "image": "/docs_assets/showcase_manual_plate.png",
            "floating": False,
            "is_sim": False,
            "layout": "wide",
        },
    ]

    feature_pages = [
        {
            "id": "cad",
            "title": "3D CAD & Automated DFM",
            "summary": "Multi-part assemblies for motion systems, optics, and sealed hulls.",
            "sections": [
                {
                    "title": "Clear Motion Enclosures",
                    "summary": "Synchronized gantries, transparent panels, and internal routing checked together.",
                    "image": "/docs_assets/render_quadrinator_hero.png",
                    "surface": "light",
                    "floating": True,
                },
                {
                    "title": "Pressure Hulls & Fairings",
                    "summary": "Curved shells, shrouded thrusters, and access hatches with locked envelopes.",
                    "image": "/docs_assets/render_squid_hero.png",
                    "surface": "dark",
                    "floating": True,
                },
                {
                    "title": "Stages & Fluid Handling",
                    "summary": "Gasketed slides, linear guides, and clamps built for support-free printing.",
                    "image": "/docs_assets/render_autoscope_hero.png",
                    "surface": "white",
                    "floating": True,
                },
                {
                    "title": "Internal Kinematics",
                    "summary": "Belt paths, carriages, and bracing inspected inside cutaway views.",
                    "image": "/docs_assets/showcase_quadrinator_internal.png",
                    "surface": "light",
                    "floating": False,
                },
                {
                    "title": "Exploded Fastener Retention",
                    "summary": "Bolt seats, nut traps, and seams verified for tool reach.",
                    "image": "/docs_assets/showcase_autoscope_stage.png",
                    "surface": "white",
                    "floating": False,
                },
            ],
        },
        {
            "id": "fea",
            "title": "Structural & Modal FEA",
            "summary": "Continuum finite-element checks catching flex, resonance, and stress before build.",
            "sections": [
                {
                    "title": "Full-Frame Modal Stiffness",
                    "summary": "Chassis tetrahedral modes quantify how panel bracing adds rigidity.",
                    "image": "/docs_assets/render_sim_frame_fea.png",
                    "surface": "dark",
                    "floating": True,
                },
                {
                    "title": "Bracket Stress Hotspots",
                    "summary": "Von Mises mapping sizes gussets and ribs around loaded fasteners.",
                    "image": "/docs_assets/render_sim_root_fea.png",
                    "surface": "light",
                    "floating": True,
                },
            ],
        },
        {
            "id": "cfd",
            "title": "Computational Fluid Dynamics",
            "summary": "3D flow visualization across ducts, rotors, and external hulls.",
            "sections": [
                {
                    "title": "Shrouded Rotor Flow",
                    "summary": "Rotating-frame CFD reveals slipstream thrust, suction, and stator wake.",
                    "image": "/docs_assets/render_sim_prop_cfd.png",
                    "surface": "dark",
                    "floating": True,
                },
                {
                    "title": "Plenum & Nozzle Airflow",
                    "summary": "Curved manifolds balanced end-to-end across dual cooling jets.",
                    "image": "/docs_assets/render_sim_duct_cfd.png",
                    "surface": "white",
                    "floating": True,
                    "layout": "tall",
                },
                {
                    "title": "External Vehicle Wake",
                    "summary": "Steady streamlines verify attached flow and low pressure drag.",
                    "image": "/docs_assets/render_sim_hull_cfd.png",
                    "surface": "dark",
                    "floating": True,
                },
            ],
        },
        {
            "id": "electronics",
            "title": "PCBs & Power Electronics",
            "summary": "Schematics, 4-layer copper pours, 3D packages, and harness clearances.",
            "sections": [
                {
                    "title": "Populated 3D PCBs",
                    "summary": "Every connector, inductor, and terminal checked against enclosure walls.",
                    "image": "/docs_assets/render_squid_pdu_pcb.png",
                    "surface": "light",
                    "floating": True,
                },
                {
                    "title": "Multi-Layer Copper",
                    "summary": "Direct layer inspection verifies heavy pours, thermal vias, and creepage.",
                    "image": "/docs_assets/showcase_pcb_routing.png",
                    "surface": "dark",
                    "floating": False,
                },
                {
                    "title": "3D Harness Clearances",
                    "summary": "Sectioned loom splines confirm bend radii clear moving belts.",
                    "image": "/docs_assets/showcase_harness_3d.png",
                    "surface": "white",
                    "floating": False,
                },
            ],
        },
        {
            "id": "wiring",
            "title": "Wiring Workbenches & Harnesses",
            "summary": "Build-ready wiring guides linking real CAD cutouts to exact pinouts.",
            "sections": [
                {
                    "title": "Pin-Mapped Workbench",
                    "summary": "Docked 3-pane workbench pairing a white CAD schematic with connector pinouts, wire specs, and 3D routing context.",
                    "image": "/docs_assets/showcase_wiring_workbench.png",
                    "surface": "white",
                    "floating": False,
                    "layout": "wide",
                },
                {
                    "title": "3D Routed Looms",
                    "summary": "Physical paths keep wire cut lengths synced with enclosure bends.",
                    "image": "/docs_assets/showcase_harness_3d.png",
                    "surface": "light",
                    "floating": False,
                },
            ],
        },
        {
            "id": "manuals",
            "title": "Build Manuals & Storyboards",
            "summary": "Native B-Rep unshaded-with-edges plates, exploded fasteners, and single-step bench guides.",
            "sections": [
                {
                    "title": "B-Rep Exploded Step Guides",
                    "summary": "Unshaded-with-edges geometry with exploded medium-steel screws, dashed insertion axes, and fastener callouts.",
                    "image": "/docs_assets/showcase_manual_plate.png",
                    "surface": "dark",
                    "floating": False,
                    "layout": "wide",
                },
                {
                    "title": "Multi-Fastener Sub-Assemblies",
                    "summary": "Step-by-step web docs separating part geometry, torque callouts, and clear next-step navigation.",
                    "image": "/docs_assets/showcase_manual_step2.png",
                    "surface": "light",
                    "floating": False,
                    "layout": "wide",
                },
            ],
        },
    ]

    how_it_works = [
        {
            "id": "cad_sim_loop",
            "surface": "light",
            "title": "CAD, DFM Checks & Physics Loops",
            "summary": "Built for back-and-forth engineering sessions — keep editing CAD directly while your agent runs DFM checks and local solvers.",
            "steps": [
                {
                    "title": "Editable CAD & Collab Guards",
                    "body": "Enforces clean zero-DOF parametric sketches and human-edit guards so you can open and modify parts anytime without losing work.",
                },
                {
                    "title": "Local Continuum Solvers",
                    "body": "Meshes exact geometry into CalculiX FEA and OpenFOAM CFD on your workstation.",
                },
                {
                    "title": "Give-and-Take Iteration",
                    "body": "Surfaces cutaways, hotspots, and pressure losses so you and your agent can refine designs across multi-session loops.",
                },
            ],
            "images": ["/docs_assets/render_sim_root_fea.png"],
            "floating": True,
            "cli_proof": "env-grade system.yaml --discipline mechanical",
        },
        {
            "id": "electronics_e2e",
            "surface": "dark",
            "title": "End-to-End Electronics & Wiring",
            "summary": "Links system wire harnesses directly to KiCad layouts and circuit simulation.",
            "steps": [
                {
                    "title": "Pin-Mapped Harnesses",
                    "body": "Generates 3D chassis cable splines and white-canvas wiring guides with exact pin landings.",
                },
                {
                    "title": "KiCad Schematics & 3D Fit",
                    "body": "Verifies ERC/DRC, copper pours, HV creepage, and populated 3D component clearances.",
                },
                {
                    "title": "Netlist Simulation",
                    "body": "Runs ngspice EMI, LISN filters, and signal-integrity checks before ordering boards.",
                },
            ],
            "images": [
                "/docs_assets/showcase_pcb_routing.png",
                "/docs_assets/showcase_harness_3d.png",
            ],
            "floating": False,
            "cli_proof": "env-grade system.yaml --discipline electronics",
        },
        {
            "id": "sourcing_inventory",
            "surface": "white",
            "title": "Real Sourcing & Shop Inventory",
            "summary": "Designs around buyable supplier parts and tracks drawers without cluttering production.",
            "steps": [
                {
                    "title": "Datasheet-First Sourcing",
                    "body": "Grounds envelopes and BOMs in your preferred component suppliers and fab houses.",
                },
                {
                    "title": "Phone-Photo Bin Mapping",
                    "body": "Maps Shelf to Drawer to Bin from photos with highlight overlays for fast retrieval.",
                },
                {
                    "title": "4-Tier Reuse Guardrails",
                    "body": "Locks standard metric/imperial fasteners while isolating unverified parts from production.",
                },
            ],
            "tiers": [
                {"title": "1 · Design Defaults", "body": "Standard fasteners and common stock safe for sizing."},
                {"title": "2 · Known COTS", "body": "Verified parts; agent asks to confirm physical stock."},
                {"title": "3 · Prototype-Only", "body": "Unverified bin finds kept out of production builds."},
                {"title": "4 · Reference / Cleanup", "body": "Low-utility scrap queued for bench decluttering."},
            ],
            "logos": [
                {"label": "McMaster-Carr", "logo": _brand_icon_url("mcmaster")},
                {"label": "DigiKey", "logo": _brand_icon_url("digikey")},
                {"label": "Mouser", "logo": _brand_icon_url("mouser")},
                {"label": "SendCutSend", "logo": _brand_icon_url("sendcutsend")},
                {"label": "JLCPCB", "logo": _brand_icon_url("jlcpcb")},
                {"label": "Xometry", "logo": _brand_icon_url("xometry")},
                {"label": "InvenTree", "logo": _brand_icon_url("inventree")},
                {"label": "Homebox", "logo": _brand_icon_url("homebox")},
            ],
            "cli_proof": "env-inventory --lan",
        },
        {
            "id": "open_agent_ecosystem",
            "surface": "dark",
            "title": "Free, Open Source & Agent-Native",
            "summary": "Complementary by default — use as much or as little as you want alongside your existing CAD, EDA, and coding agent.",
            "agents": ["Claude Code", "Antigravity", "Codex", "Cursor", "Any CLI Agent"],
            "steps": [
                {
                    "title": "Complementary & Open",
                    "body": "Plugs into Claude Code, Antigravity, Codex, or Cursor — bring your own CAD/EDA exports or let it drive native tools whenever you want.",
                },
                {
                    "title": "Shared Project Context",
                    "body": "Keeps CAD and electronics inside the same repo as ROS 2, Isaac Sim, MuJoCo, or ArduPilot.",
                },
                {
                    "title": "Extend Your Domain & Share PRs",
                    "body": "Drop custom solvers, adapters, or domain checklists into your workspace—or open a PR so others can pull them on demand without bloating core.",
                },
            ],
            "logos": [
                {"label": "ROS 2", "logo": _brand_icon_url("ros")},
                {"label": "MuJoCo", "logo": _brand_icon_url("mujoco")},
                {"label": "NVIDIA Isaac", "logo": _brand_icon_url("nvidia")},
                {"label": "ArduPilot", "logo": _brand_icon_url("ardupilot")},
                {"label": "PX4", "logo": _brand_icon_url("px4")},
                {"label": "Klipper", "logo": _brand_icon_url("klipper")},
                {"label": "LinuxCNC", "logo": _brand_icon_url("linuxcnc")},
                {"label": "Zephyr", "logo": _brand_icon_url("zephyr")},
                {"label": "ESPHome", "logo": _brand_icon_url("esphome")},
                {"label": "GitHub", "logo": _brand_icon_url("github")},
            ],
            "cli_proof": "env-profile --agent-brief",
        },
    ]

    contributing_guide = {
        "headline": "Help Test & Improve Veriment",
        "summary": "Solo project with one physical build completed so far. Real bench results, fab-house DFM quotes, and distilled Field Report PRs are what make the checks reliable.",
        "testing_tracks": [
            {
                "title": "PCB Design & Hardware Testing",
                "body": "Test multi-layer KiCad layouts, ERC/DRC checks, and ngspice EMI/SI against real bench oscilloscope traces, thermal cameras, and JLCPCB or PCBWay assembly feedback.",
            },
            {
                "title": "Multiphysics Simulation",
                "body": "Correlate CalculiX FEA stiffness and stress plus OpenFOAM duct, wake, and turbomachinery CFD against load cells, calipers, anemometers, or bench tests.",
            },
            {
                "title": "CNC, Sheet Metal & Injection Molding DFM",
                "body": "Stress-test tool access, bend reliefs, draft angles, uniform wall rules, and parting lines by diffing Veriment checks against Xometry, Protolabs, and SendCutSend quotes.",
            },
            {
                "title": "Broader Project Domains",
                "body": "Contribute checklists, solver plugins, CAD adapters, or example manifests for RF, high-voltage power, robotics, optics, acoustics, or custom shop workflows.",
            },
        ],
        "maturity_rows": [
            {
                "tier": "Hardware validated",
                "scope": "Support-free FDM assemblies, gasketed fluidics, optical stages, assembly manuals, Bambu slicing",
            },
            {
                "tier": "Simulation only — needs bench data",
                "scope": "KiCad 4-layer PCBs & ngspice EMI/SI, CalculiX FEA, OpenFOAM CFD, SendCutSend sheet metal, 3-axis CNC",
            },
            {
                "tier": "Early — looking for testers",
                "scope": "Injection molding DFM, RF / mixed-signal / HV PCBs, composites & welding, new project domains",
            },
        ],
        "field_report_steps": [
            {
                "title": "Build or Test Normally",
                "body": "Run Veriment on your hardware project, compare against fab-house DFM quotes (JLCPCB, Protolabs, Xometry, SendCutSend) or physical bench measurements.",
            },
            {
                "title": "Distill With Your Agent",
                "body": "Paste the prompt into Claude Code, Antigravity, Codex, or Cursor to strip all proprietary files and emit a 1-page sanitized Field Report (templates/field_report.md).",
            },
            {
                "title": "Open a PR or Issue",
                "body": "Submit community/field_reports/YYYY-MM-DD_<area>_<slug>.md (or an adapter/domain PR) so verified findings become permanent regression tests.",
            },
        ],
        "field_report_prompt": (
            "Distill the key hardware, DFM, simulation, or workflow findings from this session into a sanitized Veriment Field Report PR. "
            "Use `templates/field_report.md` to write `community/field_reports/YYYY-MM-DD_<area>_<slug>.md` with zero proprietary CAD/Gerber files, "
            "company names, or raw chat transcripts—summarize what Veriment caught, what it missed or false-flagged, any fab-house quote or bench measurements, "
            "a minimal synthetic repro if possible, and concrete rule, skill, or solver fixes."
        ),
        "github_pr_url": f"{GITHUB_REPO_URL}/pulls",
        "github_issue_url": f"{GITHUB_REPO_URL}/issues/new",
    }

    built_hardware = [
        {
            "id": "autoscope",
            "name": "AutoScope",
            "tagline": "4-Axis Motorized Microscope & Microfluidic Pumped Slides",
            "status": "Built & running",
            "repo_url": "https://github.com/GoldenSpamfish/AutoScope",
            "summary": (
                "Retrofits a bench microscope with four Robotis Dynamixel servos "
                "(Stage X, Stage Y, focus, and objective turret) plus clamped ASA microfluidic "
                "flow-cell slides with hand-cut silicone gaskets. Most of the motorized frame went "
                "together on the first try, while real bench testing exposed gear fit issues and "
                "5+ slide-sealing iterations that fed directly back into Veriment."
            ),
            "hero_image": "/docs_assets/render_autoscope_hero.png",
            "highlights": [
                {
                    "title": "Assembly fit",
                    "body": "17 parametric SolidCraft components, 217 zero-DOF sketches, support-free ASA prints, and 13/13 verified mates.",
                },
                {
                    "title": "Fluidics & seals",
                    "body": "1×3\" and 2×2\" clamped glass flow cells shaped over 5+ wet bench iterations with Shore 20A gaskets and aggressive barbed fittings.",
                },
                {
                    "title": "Print-to-bench loop",
                    "body": "Sliced and sent directly to Bambu printers over LAN with live bed-camera checks, paired with an automated observer app for focus-stacked DIC & darkfield imaging.",
                },
            ],
            "media": [
                {
                    "title": "Live Focus-Stacked Capture (16-Cell Gonium)",
                    "caption": "Focus-stacked DIC capture taken through the motorized stage and observer pipeline.",
                    "image": "/docs_assets/build_autoscope_gonium16_dic.jpg",
                    "kind": "capture",
                },
                {
                    "title": "Exploded Stage Clamp & Fasteners",
                    "caption": "Split-clamp preload and tool-clearance geometry prior to slicing.",
                    "image": "/docs_assets/showcase_autoscope_stage.png",
                    "kind": "cad",
                },
                {
                    "title": "Assembly Storyboard",
                    "caption": "Collision-checked assembly sequence used during build.",
                    "image": "/docs_assets/showcase_autoscope_storyboard.png",
                    "kind": "manual",
                },
            ],
            "build_log": {
                "title": "Build Log: What Worked, What Broke, and What Changed in Veriment",
                "intro": (
                    "Hardware is where CAD assumptions meet calipers, textured print beds, and water under pressure. "
                    "Below is what actually happened taking AutoScope from CAD to a running microscope — including what took "
                    "multiple bench iterations and the checks and tools that got built into Veriment as a result."
                ),
                "sections": [
                    {
                        "heading": "1. The motorized frame went together cleanly — until reference fit drift showed up",
                        "paragraphs": [
                            "Most of the 4-axis retrofit (17 parametric SolidCraft components, 217 zero-DOF sketches, flat-bed PolyLite ASA brackets, and split clamps) printed without supports and bolted onto the microscope with very little rework.",
                            "Friction showed up at the boundary between the commercial microscope and the printed drive train: small discrepancies between the measured reference model and the physical knobs and stage required gear center-distance and tooth-fit adjustments before the herringbone drives turned smoothly without binding.",
                            "An earlier bracket thickening revision (6.0 → 7.5 mm on the front-right XY saddle) also skinned over M3 clearance holes with 1.50 mm of solid ASA because those cuts sat on a hardcoded XY + 155.5 mm offset plane instead of the top solid face, while a split-clamp collar grew past a fixed blind slot cut and left a 1.5 mm bridge.",
                        ],
                        "image": "/docs_assets/build_autoscope_focus_gear.png",
                        "caption": "Focus-drive herringbone gear and split-clamp bracket on the microscope spine — physical test-fitting caught reference drift and drove stricter face-anchored sketch rules.",
                        "veriment_change": "Added stricter face-anchored cut-plane checks (sketch_audit), logged buried-hole and split-slot through-cut ray-cast audits (dfm_lint / mate_check), and verified parametric dimension sweeps (adapt_check) so thickening parts does not seal bolt bores.",
                    },
                    {
                        "heading": "2. Five-plus iterations to seal the microfluidic pumped slides",
                        "paragraphs": [
                            "Getting a 3D-printed PolyLite ASA flow cell to clamp thin glass coverslips cleanly and hold water under pump pressure took over five physical iterations across the 1×3\" and 2×2\" slides.",
                            "First, 3.2 / 4.0 mm barbed nozzles let silicone tubing pop off under pressure (replaced by upright-printed 3.55 / 4.60 mm aggressive barbs with concentric wall loops). Next, a 0.70 mm feed trough let soft Shore 20A silicone pinch shut under clamping pressure, while widening the middle-gasket entry mouth to 7.0 mm flexed and cracked a 0.203 mm Corning Willow Glass coverslip — resolved with 2.00 mm flared diffuser troughs and a narrower 4.5 mm mouth (2.4× lower glass-edge bending stress).",
                            "Finally, printing on a Textured PEI bed left micro-valleys across sealing lands that wept until moving to a 5.50 mm monolithic billet lid (11.4× stiffer, 18 M3 bolts), +0.75 mm compression-limiter standoffs capping gasket squeeze at 50%, a +0.40 mm seal ridge for 77% bite, and 15% top-surface ironing.",
                        ],
                        "veriment_change": "Reinforced Veriment's prototyping rules around elastomer compression limits, glass edge support spans, and print-bed texture vs sealing ridges.",
                    },
                    {
                        "heading": "3. Slicing and wiring bugs turned into permanent tools",
                        "paragraphs": [
                            "Dozens of real test prints exposed rough edges in the print workflow that were promoted straight into Veriment: bypassing Bambu Studio CLI multi-part overlap bugs, merging H2D sibling G-code template files, adding stick-less TLS :6000 eMMC LAN upload for H2D printers, programmatic 3MF support painting (cutting HIPS waste from 1.08 g to 0.21 g with zero stray specks in M3 bores), a 3-second pure-Python 3D G-code extrusion previewer, and mandatory live bed-camera checks before dispatching prints.",
                            "Wiring the Dynamixel servos, relay, 12 V supply, and pump lid also exposed how awkward abstract schematic boxes are on a messy workbench, pushing Veriment toward gradient-stripped CAD cutouts with sub-pixel pin-centroid mapping (wiring_cutout.py) verified at 400% zoom.",
                        ],
                        "veriment_change": "Promoted directly into Veriment's reusable engine: Bambu LAN/H2D/3MF support-painting tooling, 3D G-code previewer, and pin-mapped all-CAD wiring workbenches.",
                    },
                    {
                        "heading": "4. Closing the loop with live automated microscopy",
                        "paragraphs": [
                            "Once the mechanical drives and sealed flow cells held steady on the bench, the same repository grew a Python observer app driving live focus-stacked DIC, darkfield, and Rheinberg captures — including the 16-cell Gonium colony shown above.",
                            "Keeping CAD, BOMs, slicing configs, wiring guides, and camera-control code inside one shared context made alternating between mechanical fixes and optical tracking software much faster than maintaining disconnected tool silos.",
                        ],
                    },
                ],
                "veriment_upgrades": [
                    {
                        "issue": "Reference drift & sealed M3 holes after thickening brackets",
                        "fix": "Face-anchored cut-plane checks, through-bore ray-cast audit proposals, and parametric sweep verification",
                    },
                    {
                        "issue": "5+ sealing, barb pop-off & coverslip cracking rounds on ASA slides",
                        "fix": "Elastomer squeeze-limit guidelines, top-surface ironing profiles, and upright concentric barb rules",
                    },
                    {
                        "issue": "H2D/P1S CLI slicing traps, stray hole supports & blind remote prints",
                        "fix": "Sibling template merging, TLS :6000 eMMC LAN upload, 3MF painted supports, 3D G-code preview & camera gate",
                    },
                    {
                        "issue": "Boxy wiring diagrams slowing down physical bench hookup",
                        "fix": "Gradient-stripped SolidCraft CAD cutouts with sub-pixel pin mapping (wiring_cutout.py)",
                    },
                ],
            },
            "bench_notes": "Physical bench photos of the microscope rig and pumped slides coming next — more completed projects will be added here as they reach hardware.",
        }
    ]

    return {
        "version": _veriment_version(),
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
            "autonomy_modes": AUTONOMY_MODES,
            "autonomy_areas": AUTONOMY_AREAS,
            "autonomy_levels": AUTONOMY_LEVEL_OPTIONS,
            "software_categories": SOFTWARE_CATEGORIES,
            "software": software_items,
            "personal_stacks": PERSONAL_STACK_CATALOG,
            "workspace_integrations": WORKSPACE_INTEGRATION_OPTIONS,
            "vendor_categories": VENDOR_CATEGORIES,
            "vendors": VENDOR_CATALOG,
            "outsourcing_categories": OUTSOURCING_CATEGORIES,
            "outsourcing_services": OUTSOURCING_CATALOG,
            "equipment_categories": EQUIPMENT_CATEGORIES,
            "equipment_presets": EQUIPMENT_PRESETS,
        },
        "ecosystem_logos": ecosystem_logos,
        "hero_showcase": hero_showcase,
        "landing_bands": landing_bands,
        "feature_pages": feature_pages,
        "how_it_works": how_it_works,
        "contributing_guide": contributing_guide,
        "built_hardware": built_hardware,
        "tour_examples": tour_examples,
        "simulation_gallery": simulation_gallery,
        "capability_tour": capability_tour,
        "starter_prompts": starter_prompts,
        "agent_brief_preview": render_agent_brief(prof, include_inventory=True),
    }
