"""Veriment Electronics, Connector, Component, PCB Standards & Material Library (`env_core.electronics_lib`).

Fast cached loaders, parametric search, connector recommendation engine, and
IPC-2221B / IPC-2152 PCB engineering calculators backed by `library/*.yaml`.
"""

from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from env_core import fast_yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIB_DIR = _REPO_ROOT / "library"

_IP_RANK = {
    "IP00": 0,
    "IP20": 20,
    "IP40": 40,
    "IP50": 50,
    "IP54": 54,
    "IP65": 65,
    "IP66": 66,
    "IP67": 67,
    "IP68": 68,
    "IP69K": 69,
}


def _read_yaml(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    raw = fast_yaml.load_yaml_file(path, copy_result=False)
    return raw if isinstance(raw, dict) else {}


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")


def _ip_score(ip: Optional[str]) -> int:
    s = str(ip or "").strip().upper()
    if s in _IP_RANK:
        return _IP_RANK[s]
    m = re.search(r"IP(\d)(\d)", s)
    return int(m.group(1)) * 10 + int(m.group(2)) if m else 0


# ---------------------------------------------------------------------------
# Connectors catalog
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _connectors_cache() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    data = _read_yaml(_LIB_DIR / "connectors" / "connectors.yaml")
    raw = data.get("connectors") if isinstance(data.get("connectors"), dict) else {}
    catalog: Dict[str, Dict[str, Any]] = {}
    alias_map: Dict[str, str] = {}
    for cid, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        item = {"id": str(cid), **entry}
        catalog[str(cid)] = item
        for key in [str(cid), str(entry.get("label") or ""), *(entry.get("aliases") or [])]:
            nk = _norm_key(key)
            if nk and nk not in alias_map:
                alias_map[nk] = str(cid)
            kl = str(key).strip().lower()
            if kl and kl not in alias_map:
                alias_map[kl] = str(cid)
    return catalog, alias_map


def load_connectors() -> Dict[str, Dict[str, Any]]:
    """Return all datasheet-grounded connectors from `library/connectors/connectors.yaml`."""
    catalog, _ = _connectors_cache()
    return {k: dict(v) for k, v in catalog.items()}


def resolve_connector(query: str) -> Optional[Dict[str, Any]]:
    """Resolve a connector by ID, alias, or `<family>-<pins>` string (e.g. `'jst-gh-4'`, `'xt60'`)."""
    q = str(query or "").strip()
    if not q:
        return None
    catalog, alias_map = _connectors_cache()
    ql = q.lower()
    nk = _norm_key(q)
    cid = alias_map.get(ql) or alias_map.get(nk)
    if cid and cid in catalog:
        return dict(catalog[cid])

    m = re.fullmatch(r"(.+?)[-_](\d+)", ql)
    if m:
        base, count_str = m.group(1), m.group(2)
        cid = alias_map.get(base) or alias_map.get(_norm_key(base))
        if cid and cid in catalog:
            item = dict(catalog[cid])
            req = int(count_str)
            valid = item.get("pin_counts")
            if isinstance(valid, list) and valid and req not in valid:
                return None
            item["requested_pins"] = req
            return item
    return None


def search_connectors(
    query: str = "",
    *,
    category: Optional[str] = None,
    min_current_a: Optional[float] = None,
    min_voltage_v: Optional[float] = None,
    min_pins: Optional[int] = None,
    ip_rating: Optional[str] = None,
    awg: Optional[int] = None,
    pitch_mm: Optional[float] = None,
    locking: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """Parametric search over the connector catalog."""
    catalog, _ = _connectors_cache()
    tokens = [t for t in re.split(r"[\s,;/]+", str(query or "").strip().lower()) if t]
    min_ip = _ip_score(ip_rating) if ip_rating else 0
    results: List[Tuple[int, Dict[str, Any]]] = []

    for cid, c in catalog.items():
        if category and str(c.get("category") or "").lower() != category.lower():
            continue
        if min_current_a is not None and float(c.get("rated_current_a") or 0.0) < float(min_current_a):
            continue
        if min_voltage_v is not None and float(c.get("rated_voltage_v") or 0.0) < float(min_voltage_v):
            continue
        pins_list = c.get("pin_counts") or []
        if min_pins is not None and (not pins_list or max(pins_list) < int(min_pins)):
            continue
        if min_ip and _ip_score(c.get("ip_rating")) < min_ip:
            continue
        if awg is not None:
            a_min = c.get("awg_min")
            a_max = c.get("awg_max")
            if a_min is not None and a_max is not None and not (int(a_min) <= int(awg) <= int(a_max)):
                continue
        if pitch_mm is not None:
            p = c.get("pitch_mm")
            if p is None or abs(float(p) - float(pitch_mm)) > 0.15:
                continue
        if locking and str(c.get("locking") or "").lower() != locking.lower():
            continue

        score = 0
        if tokens:
            haystack = " ".join(
                [
                    cid,
                    str(c.get("label") or ""),
                    str(c.get("category") or ""),
                    str(c.get("source") or ""),
                    str(c.get("kicad_footprint_hint") or ""),
                    " ".join(str(a) for a in (c.get("aliases") or [])),
                    " ".join(str(u) for u in (c.get("typical_uses") or [])),
                ]
            ).lower()
            if not all(t in haystack for t in tokens):
                continue
            if any(cid == t or t in [str(a).lower() for a in (c.get("aliases") or [])] for t in tokens):
                score += 10
            score += sum(2 for t in tokens if t in str(c.get("label") or "").lower())
        results.append((score, dict(c)))

    results.sort(key=lambda pair: (-pair[0], float(pair[1].get("rated_current_a") or 0.0), pair[1]["id"]))
    return [item for _, item in results[: max(1, int(limit))]]


def recommend_connectors(
    *,
    current_a: float,
    voltage_v: float = 24.0,
    pins: int = 2,
    awg: Optional[int] = None,
    sealed: bool = False,
    category: Optional[str] = None,
    locked: bool = False,
    safety_margin: float = 1.25,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Recommend best-fit connectors for a given current, voltage, pin count, wire gauge, and environment."""
    catalog, _ = _connectors_cache()
    req_current = float(current_a) * float(safety_margin)
    candidates: List[Tuple[float, Dict[str, Any]]] = []

    for cid, c in catalog.items():
        if category and str(c.get("category") or "").lower() != category.lower():
            continue
        if c.get("category") == "fuse_holder" and category != "fuse_holder":
            continue
        rated_i = float(c.get("rated_current_a") or 0.0)
        rated_v = float(c.get("rated_voltage_v") or 0.0)
        if rated_i < req_current or rated_v < float(voltage_v):
            continue
        valid_pins = c.get("pin_counts") or []
        if pins and valid_pins and int(pins) not in valid_pins:
            continue
        if awg is not None:
            a_min, a_max = c.get("awg_min"), c.get("awg_max")
            if a_min is not None and a_max is not None and not (int(a_min) <= int(awg) <= int(a_max)):
                continue
        if sealed and _ip_score(c.get("ip_rating")) < 67:
            continue
        if locked and str(c.get("locking") or "none").lower() in ("none", "friction"):
            continue

        # Score: prefer tight current headroom (avoid recommending 175A SB175 for a 2A signal),
        # positive locking, polarization, and low contact resistance.
        oversize_ratio = rated_i / max(req_current, 0.25)
        lock_bonus = 0.0 if str(c.get("locking") or "") in ("positive_latch", "threaded", "bayonet", "lever", "screw_clamp", "bolted") else 1.5
        pol_bonus = 0.0 if c.get("polarized") else 1.0
        mohm = float(c.get("contact_resistance_mohm") or 15.0)
        penalty = math.log1p(oversize_ratio) * 2.0 + lock_bonus + pol_bonus + mohm * 0.02

        item = dict(c)
        item["current_margin"] = round(rated_i / max(float(current_a), 1e-6), 2)
        item["voltage_margin"] = round(rated_v / max(float(voltage_v), 1e-6), 2)
        candidates.append((penalty, item))

    candidates.sort(key=lambda pair: (pair[0], pair[1]["id"]))
    return [item for _, item in candidates[: max(1, int(limit))]]


# ---------------------------------------------------------------------------
# Components catalog
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _components_cache() -> Dict[str, Dict[str, Any]]:
    data = _read_yaml(_LIB_DIR / "components" / "components.yaml")
    raw = data.get("components") if isinstance(data.get("components"), dict) else {}
    out: Dict[str, Dict[str, Any]] = {}
    for cid, entry in raw.items():
        if isinstance(entry, dict):
            out[str(cid)] = {"id": str(cid), **entry}
    return out


def load_components() -> Dict[str, Dict[str, Any]]:
    """Return all components from `library/components/components.yaml`."""
    return {k: dict(v) for k, v in _components_cache().items()}


def _comp_max_voltage(c: Dict[str, Any]) -> float:
    vals = [
        c.get("vin_max_v"),
        c.get("vds_max_v"),
        c.get("vbus_max_v"),
        c.get("rated_voltage_v"),
        c.get("full_voltage_v"),
        c.get("nominal_voltage_v"),
        c.get("supply_v"),
    ]
    nums = [float(v) for v in vals if isinstance(v, (int, float))]
    return max(nums) if nums else 0.0


def _comp_max_current(c: Dict[str, Any]) -> float:
    vals = [
        c.get("rated_current_a"),
        c.get("rated_current_A"),
        c.get("max_current_A"),
        c.get("max_cont_current_A"),
    ]
    nums = [float(v) for v in vals if isinstance(v, (int, float))]
    return max(nums) if nums else 0.0


def search_components(
    query: str = "",
    *,
    category: Optional[str] = None,
    min_voltage_v: Optional[float] = None,
    min_current_a: Optional[float] = None,
    package: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """Search domain-agnostic PCB & electrical components by keyword and specs."""
    comps = _components_cache()
    tokens = [t for t in re.split(r"[\s,;/]+", str(query or "").strip().lower()) if t]
    out: List[Tuple[int, Dict[str, Any]]] = []

    for cid, c in comps.items():
        if category and str(c.get("category") or "").lower() != category.lower():
            continue
        if min_voltage_v is not None and _comp_max_voltage(c) < float(min_voltage_v):
            continue
        if min_current_a is not None and _comp_max_current(c) < float(min_current_a):
            continue
        if package and package.lower() not in str(c.get("package") or "").lower():
            continue

        score = 0
        if tokens:
            haystack = " ".join(
                [
                    cid,
                    str(c.get("name") or ""),
                    str(c.get("mpn") or ""),
                    str(c.get("category") or ""),
                    str(c.get("package") or ""),
                    str(c.get("kicad_footprint") or ""),
                    str(c.get("kicad_symbol") or ""),
                    str(c.get("source") or ""),
                    " ".join(str(u) for u in (c.get("typical_uses") or [])),
                ]
            ).lower()
            if not all(t in haystack for t in tokens):
                continue
            if any(t == cid.lower() or t == str(c.get("mpn") or "").lower() for t in tokens):
                score += 10
            score += sum(2 for t in tokens if t in str(c.get("name") or "").lower())
        out.append((score, dict(c)))

    out.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    return [item for _, item in out[: max(1, int(limit))]]


# ---------------------------------------------------------------------------
# PCB Standards, Fab Profiles, IPC-2221B & IPC-2152 Calculators
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _pcb_standards_cache() -> Dict[str, Any]:
    return _read_yaml(_LIB_DIR / "pcb" / "pcb_standards.yaml")


def load_pcb_standards() -> Dict[str, Any]:
    """Load `library/pcb/pcb_standards.yaml` (IPC-2221B, IPC-2152, fab profiles, checklists)."""
    return dict(_pcb_standards_cache())


def list_fab_profiles() -> List[str]:
    """List available PCB fab-house DFM capability profile IDs."""
    profs = _pcb_standards_cache().get("fab_profiles")
    return sorted(profs.keys()) if isinstance(profs, dict) else []


def load_fab_profile(profile_id: str) -> Optional[Dict[str, Any]]:
    """Return a PCB fab-house DFM profile (e.g. `'jlcpcb_4layer_standard'`, `'oshpark_2layer'`)."""
    profs = _pcb_standards_cache().get("fab_profiles")
    if not isinstance(profs, dict):
        return None
    key = str(profile_id or "").strip().lower()
    if key in profs:
        return {"id": key, **profs[key]}
    nk = _norm_key(key)
    for pid, prof in profs.items():
        if _norm_key(pid) == nk:
            return {"id": pid, **prof}
    return None


def ipc2221_clearance_mm(
    voltage_v: float,
    *,
    coating: str = "soldermask",
    altitude_m: float = 0.0,
    internal: bool = False,
    component_lead: bool = False,
) -> float:
    """IPC-2221B Table 6-1 minimum electrical conductor spacing in mm.

    `coating`: `'soldermask'` (B4, default), `'uncoated'` (B2/B3), or `'conformal'` (A5/A7).
    """
    v = abs(float(voltage_v))
    std = _pcb_standards_cache().get("ipc2221b_clearance_creepage") or {}
    bands = std.get("bands") or []
    above = std.get("above_500v_per_v_mm") or {}

    coat = str(coating or "soldermask").strip().lower()
    if internal:
        col = "B1_internal_mm"
    elif component_lead:
        col = "A7_component_leads_conformal_mm" if coat in ("conformal", "coated") else "A6_component_leads_uncoated_mm"
    elif coat in ("uncoated", "bare", "none"):
        col = "B3_external_uncoated_alt_mm" if float(altitude_m) > 3050.0 else "B2_external_uncoated_sea_mm"
    elif coat in ("conformal", "coated"):
        col = "A5_external_conformal_mm"
    else:
        col = "B4_external_soldermask_mm"

    if not bands:
        return round(max(0.10, 0.005 * v), 3)

    for band in bands:
        if v <= float(band["max_v"]):
            return round(float(band[col]), 4)

    base_500 = float(bands[-1][col])
    slope = float(above.get(col, 0.00305))
    return round(base_500 + (v - 500.0) * slope, 4)


def _ipc2152_params() -> Tuple[float, float, float, float, float, float, float]:
    cfg = (_pcb_standards_cache().get("ipc2152_ampacity") or {})
    fit = cfg.get("universal_fit") or {}
    return (
        float(cfg.get("copper_thickness_mm_per_oz", 0.035)),
        float(fit.get("k_external_no_plane", 0.0647)),
        float(fit.get("b_temp_exp", 0.4281)),
        float(fit.get("c_area_exp", 0.6732)),
        float(fit.get("internal_multiplier_no_plane", 0.80)),
        float(fit.get("plane_proximity_multiplier", 1.38)),
        float(fit.get("via_barrel_multiplier", 0.82)),
    )


def ipc2152_trace_ampacity_a(
    width_mm: float,
    *,
    copper_oz: float = 1.0,
    temp_rise_c: float = 10.0,
    internal: bool = False,
    with_plane: bool = False,
) -> float:
    """IPC-2152 continuous trace current capacity (A) for a given width, copper weight, and temperature rise."""
    w = float(width_mm)
    oz = float(copper_oz)
    dt = float(temp_rise_c)
    if w <= 0.0 or oz <= 0.0 or dt <= 0.0:
        return 0.0
    t_per_oz, k, b, c, int_mult, plane_mult, _ = _ipc2152_params()
    thickness_mm = oz * t_per_oz
    area_mil2 = (w * thickness_mm) / (0.0254 * 0.0254)
    mult = (int_mult if internal else 1.0) * (plane_mult if with_plane else 1.0)
    amps = k * mult * (dt ** b) * (area_mil2 ** c)
    return round(amps, 3)


def ipc2152_trace_width_mm(
    current_a: float,
    *,
    copper_oz: float = 1.0,
    temp_rise_c: float = 10.0,
    internal: bool = False,
    with_plane: bool = False,
) -> float:
    """IPC-2152 required copper trace width (mm) to carry `current_a` at `temp_rise_c`."""
    i_a = float(current_a)
    oz = float(copper_oz)
    dt = float(temp_rise_c)
    if i_a <= 0.0 or oz <= 0.0 or dt <= 0.0:
        return 0.0
    t_per_oz, k, b, c, int_mult, plane_mult, _ = _ipc2152_params()
    thickness_mm = oz * t_per_oz
    mult = (int_mult if internal else 1.0) * (plane_mult if with_plane else 1.0)
    area_mil2 = (i_a / (k * mult * (dt ** b))) ** (1.0 / c)
    area_mm2 = area_mil2 * (0.0254 * 0.0254)
    return round(area_mm2 / thickness_mm, 4)


def ipc2152_via_ampacity_a(
    drill_mm: float,
    *,
    plating_um: float = 25.0,
    temp_rise_c: float = 10.0,
    with_plane: bool = False,
) -> float:
    """IPC-2152 plated through-hole via continuous current capacity (A).

    Applies embedded FR-4 internal thermal confinement and cylindrical pad-to-barrel
    crowding (`min(0.55, internal_multiplier * via_barrel_multiplier)`) scaled by
    `plane_proximity_multiplier` when tied to filled copper planes, matching
    `solvers.pcb_physics.via_barrel_ampacity_a`.
    """
    d = float(drill_mm)
    t_mm = float(plating_um) / 1000.0
    dt = float(temp_rise_c)
    if d <= 0.0 or t_mm <= 0.0 or dt <= 0.0:
        return 0.0
    _, k, b, c, int_mult, plane_mult, via_mult = _ipc2152_params()
    # Cylindrical barrel copper cross-section area (mm^2)
    area_mm2 = math.pi * (d + t_mm) * t_mm
    area_mil2 = area_mm2 / (0.0254 * 0.0254)
    barrel_mult = min(0.55, int_mult * via_mult) * (plane_mult if with_plane else 1.0)
    amps = k * barrel_mult * (dt ** b) * (area_mil2 ** c)
    return round(amps, 3)


# ---------------------------------------------------------------------------
# Materials & Processes loaders
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _materials_cache() -> Dict[str, Dict[str, Any]]:
    data = _read_yaml(_LIB_DIR / "materials" / "materials.yaml")
    raw = data.get("materials") if isinstance(data.get("materials"), dict) else {}
    return {str(k): {"id": str(k), **v} for k, v in raw.items() if isinstance(v, dict)}


def load_materials() -> Dict[str, Dict[str, Any]]:
    """Return calibrated material definitions from `library/materials/materials.yaml`."""
    return {k: dict(v) for k, v in _materials_cache().items()}


@lru_cache(maxsize=1)
def _processes_cache() -> Dict[str, Dict[str, Any]]:
    proc_dir = _LIB_DIR / "processes"
    out: Dict[str, Dict[str, Any]] = {}
    if proc_dir.is_dir():
        for p in sorted(proc_dir.glob("*.yaml")):
            data = _read_yaml(p)
            if data:
                pid = str(data.get("process_id") or p.stem)
                out[pid] = {"id": pid, **data}
    return out


def load_processes() -> Dict[str, Dict[str, Any]]:
    """Return manufacturing process tolerance models from `library/processes/*.yaml`."""
    return {k: dict(v) for k, v in _processes_cache().items()}


__all__ = [
    "ipc2152_trace_ampacity_a",
    "ipc2152_trace_width_mm",
    "ipc2152_via_ampacity_a",
    "ipc2221_clearance_mm",
    "list_fab_profiles",
    "load_components",
    "load_connectors",
    "load_fab_profile",
    "load_materials",
    "load_pcb_standards",
    "load_processes",
    "recommend_connectors",
    "resolve_connector",
    "search_components",
    "search_connectors",
]
