"""KiCad 10 Live ERC/DRC and Parameterized Live `ngspice.dll` Conducted EMI / Stability / Surge Solver.

Anti-reward-hacking hardening:
  - Whenever `.kicad_sch` / `.kicad_pcb` source files and `kicad-cli` are present, runs LIVE
    `kicad-cli sch erc` and `kicad-cli pcb drc --schematic-parity --severity-all --severity-exclusions`
    directly against the real design files into `out_dir/live_erc_report.json` & `live_drc_report.json`
    so stale or forged JSON reports can never pass!
  - Whenever `electronics.ngspice` filter/bus parameters are declared (or `run_live_ngspice_emi_suite`
    is called directly) and KiCad's `ngspice.dll` is present, runs LIVE multi-test SPICE simulations:
      1. Differential-Mode & Common-Mode EMI Filter Insertion Loss (100 Hz – 100 MHz)
      2. Middlebrook Input Filter Output Impedance Stability (|Z_out_filter| vs |Z_in_min|)
      3. CISPR 16 50uH/50Ohm LISN Conducted Emissions FFT vs EN 55032 / CISPR 32 Class B limits
      4. Bus Hot-Plug + Regen/Inductive TVS Clamp Surge Transient
      5. Dynamic Rail Load-Step Droop Transients (all configured regulated rails)
  - Falls back cleanly to ingesting a pre-computed `electronics.ngspice_summary` JSON when no live
    `electronics.ngspice` parameter block is provided.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import glob
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.integrity_audit import discover_all_kicad_boards, discover_kicad_sources, parse_kicad_placed_symbols


# ==============================================================================
# 1. KiCad 10 CLI & Singleton In-Process `ngspice` ctypes Harness
# ==============================================================================

from cad_adapters.kicad.libraries import (
    ensure_kicad_lib_tables as _ensure_kicad_lib_tables,
    find_kicad_bin as _find_kicad_bin,
    find_kicad_cli as _find_kicad_cli,
    find_ngspice_dll as _lib_find_ngspice_dll,
)


def _find_ngspice_dll() -> Optional[Path]:
    """Locate shared ngspice library across Windows (`ngspice.dll`), macOS (`libngspice*.dylib`), and Linux (`.so`)."""
    found = _lib_find_ngspice_dll()
    if found is not None and Path(found).exists():
        return Path(found)
    if sys.platform == "darwin":
        patterns = [
            "/Applications/KiCad/KiCad.app/Contents/Frameworks/libngspice*.dylib",
            "/Applications/KiCad*/KiCad.app/Contents/Frameworks/libngspice*.dylib",
            "/opt/homebrew/lib/libngspice*.dylib",
            "/usr/local/lib/libngspice*.dylib",
        ]
        for pat in patterns:
            for hit in sorted(glob.glob(pat)):
                p = Path(hit)
                if p.exists():
                    return p
    elif sys.platform.startswith("linux"):
        patterns = [
            "/usr/lib/x86_64-linux-gnu/libngspice.so*",
            "/usr/lib/aarch64-linux-gnu/libngspice.so*",
            "/usr/lib64/libngspice.so*",
            "/usr/lib/libngspice.so*",
            "/usr/local/lib/libngspice.so*",
        ]
        for pat in patterns:
            for hit in sorted(glob.glob(pat)):
                p = Path(hit)
                if p.exists():
                    return p
    return None


class _NgComplex(ctypes.Structure):
    _fields_ = [("cx_real", ctypes.c_double), ("cx_imag", ctypes.c_double)]


class _VectorInfo(ctypes.Structure):
    _fields_ = [
        ("v_name", ctypes.c_char_p),
        ("v_type", ctypes.c_int),
        ("v_flags", ctypes.c_short),
        ("v_realdata", ctypes.POINTER(ctypes.c_double)),
        ("v_compdata", ctypes.POINTER(_NgComplex)),
        ("v_length", ctypes.c_int),
    ]


_SEND_CHAR = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
_SEND_STAT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
_CTRL_EXIT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)
_SEND_DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
_SEND_INIT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
_BG_RUN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)

_NGSPICE_SINGLETON: Optional["NgSpiceSession"] = None
_NGSPICE_SINGLETON_LOCK = threading.Lock()


class NgSpiceSession:
    """Thread-safe singleton ctypes wrapper around KiCad's bundled `ngspice` shared library."""

    def __init__(self, dll_path: Optional[Path] = None) -> None:
        dp = dll_path or _find_ngspice_dll()
        if dp is None or not dp.exists():
            raise FileNotFoundError("KiCad ngspice shared library (ngspice.dll / libngspice.dylib / libngspice.so) not found.")
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(dp.parent))
        self._lock = threading.RLock()
        self.lib = ctypes.CDLL(str(dp))
        self.logs: List[str] = []

        @_SEND_CHAR
        def _send_char(msg, ident, user):
            if msg:
                self.logs.append(msg.decode("utf-8", errors="ignore"))
            return 0

        @_SEND_STAT
        def _send_stat(msg, ident, user):
            return 0

        @_CTRL_EXIT
        def _ctrl_exit(status, immediate, quit_exit, ident, user):
            return 0

        @_SEND_DATA
        def _send_data(vec, count, ident, user):
            return 0

        @_SEND_INIT
        def _send_init(vec, count, user):
            return 0

        @_BG_RUN
        def _bg_run(running, ident, user):
            return 0

        self._cbs = (_send_char, _send_stat, _ctrl_exit, _send_data, _send_init, _bg_run)
        self.lib.ngSpice_Init.argtypes = [_SEND_CHAR, _SEND_STAT, _CTRL_EXIT, _SEND_DATA, _SEND_INIT, _BG_RUN, ctypes.c_void_p]
        self.lib.ngSpice_Init.restype = ctypes.c_int
        self.lib.ngSpice_Command.argtypes = [ctypes.c_char_p]
        self.lib.ngSpice_Command.restype = ctypes.c_int
        self.lib.ngSpice_Circ.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
        self.lib.ngSpice_Circ.restype = ctypes.c_int
        self.lib.ngGet_Vec_Info.argtypes = [ctypes.c_char_p]
        self.lib.ngGet_Vec_Info.restype = ctypes.POINTER(_VectorInfo)

        rc = self.lib.ngSpice_Init(*self._cbs, None)
        if rc != 0:
            raise RuntimeError(f"ngSpice_Init failed with rc={rc}")

    @classmethod
    def get(cls) -> "NgSpiceSession":
        global _NGSPICE_SINGLETON
        with _NGSPICE_SINGLETON_LOCK:
            if _NGSPICE_SINGLETON is None:
                _NGSPICE_SINGLETON = cls()
            return _NGSPICE_SINGLETON

    @contextmanager
    def session(self) -> Iterator["NgSpiceSession"]:
        """Acquire exclusive re-entrant lock across a full `load_netlist -> run -> vec` transaction."""
        with self._lock:
            yield self

    def cmd(self, s: str) -> None:
        with self._lock:
            rc = self.lib.ngSpice_Command(s.encode("utf-8"))
            if rc != 0:
                raise RuntimeError(f"ngspice command failed ({rc}): {s}\n" + "\n".join(self.logs[-10:]))

    def load_netlist(self, netlist: str) -> None:
        with self._lock:
            self.logs.clear()
            self.cmd("destroy all")
            self.cmd("remcirc")
            lines = [ln.encode("utf-8") for ln in netlist.strip().splitlines()]
            arr = (ctypes.c_char_p * (len(lines) + 1))(*lines, None)
            rc = self.lib.ngSpice_Circ(arr)
            if rc != 0:
                raise RuntimeError(f"ngSpice_Circ failed ({rc})\n" + "\n".join(self.logs[-15:]))

    def vec(self, name: str) -> np.ndarray:
        with self._lock:
            p = self.lib.ngGet_Vec_Info(name.encode("utf-8"))
            if not p:
                raise KeyError(f"SPICE vector '{name}' not found! Logs:\n" + "\n".join(self.logs[-10:]))
            v = p.contents
            n = int(v.v_length)
            if n <= 0:
                raise RuntimeError(f"SPICE vector '{name}' is empty (v_length={n}). Logs:\n" + "\n".join(self.logs[-10:]))
            if bool(v.v_compdata):
                raw = np.ctypeslib.as_array(v.v_compdata, shape=(n,))
                return (raw["cx_real"] + 1j * raw["cx_imag"]).astype(np.complex128)
            if bool(v.v_realdata):
                return np.ctypeslib.as_array(v.v_realdata, shape=(n,)).copy()
            raise RuntimeError(f"SPICE vector '{name}' has NULL real and complex data pointers (v_length={n}).")


_FORBIDDEN_IGNORED_ERC_CHECKS = frozenset({
    "single_global_label",
    "lib_symbol_mismatch",
    "pin_not_connected",
    "pin_not_driven",
    "power_pin_not_driven",
    "pin_to_pin",
    "wire_dangling",
    "label_dangling",
    "duplicate_reference",
    "unannotated",
})

_FORBIDDEN_IGNORED_DRC_CHECKS = frozenset({
    "clearance",
    "shorting_items",
    "unconnected_items",
    "copper_edge_clearance",
    "hole_clearance",
    "hole_to_hole",
    "courtyards_overlap",
    "track_width",
    "annular_width",
    "via_diameter",
    "via_hole_diameter",
    "solder_mask_bridge",
    "missing_courtyard",
    "footprint_type_mismatch",
})


def _check_ignored_kicad_rules(report: Dict[str, Any], kind: str) -> List[str]:
    forbidden = _FORBIDDEN_IGNORED_ERC_CHECKS if kind == "ERC" else _FORBIDDEN_IGNORED_DRC_CHECKS
    bad: List[str] = []
    for item in report.get("ignored_checks", []):
        if isinstance(item, dict):
            key = str(item.get("key", "")).strip()
            if key in forbidden:
                bad.append(key)
    return bad


def _verify_ngspice_parts_in_schematic(
    cfg: Dict[str, Any],
    sch_path: Optional[Path],
    pcb_path: Optional[Path],
) -> List[str]:
    """Cross-check TVS, EMI chokes, Y-caps & RC dampers modeled in `ngspice` against placed schematic/PCB/BOM parts."""
    if not ((sch_path and sch_path.exists()) or (pcb_path and pcb_path.exists())):
        return []
    part_entries: List[str] = []
    if sch_path and sch_path.exists():
        try:
            for sym in parse_kicad_placed_symbols(sch_path):
                part_entries.append(
                    f"{sym.get('ref', '')} {sym.get('value', '')} {sym.get('footprint', '')} {sym.get('lib_id', '')}"
                )
        except Exception:
            pass
        bom_cand = sch_path.parent / f"{sch_path.stem}_bom.csv"
        if bom_cand.exists():
            part_entries.append(bom_cand.read_text(encoding="utf-8", errors="ignore"))
    if pcb_path and pcb_path.exists():
        try:
            from solvers.pcb_extractor import extract_pcb_geometry
            g = extract_pcb_geometry(pcb_path)
            for fp in g.footprints:
                part_entries.append(f"{fp.ref} {fp.value} {fp.fp_id}")
        except Exception:
            pass

    blob = "\n".join(part_entries).lower()
    if len(blob.strip()) < 5:
        return []

    missing: List[str] = []
    if float(cfg.get("tvs_vbr_v", 0.0) or 0.0) > 0.0:
        has_tvs = any(
            k in blob
            for k in (
                "smbj", "smaj", "smcj", "sma6j", "smf", "p6ke", "1.5ke", "pesd",
                "tpd", "tvs", "d_tvs", "szsm", "usblc", "esd", "prtr", "sm712",
            )
        )
        if not has_tvs:
            missing.append(f"TVS diode (`tvs_vbr_v={cfg.get('tvs_vbr_v')}V`) absent from placed schematic/PCB/BOM parts")
    if float(cfg.get("l_cm_mh", 0.0) or 0.0) > 0.0:
        has_cm = any(
            k in blob
            for k in (
                "l_cm", "cm_choke", "common_mode", "common-mode", "acm", "7442",
                "dlw", "we-sl", "we-cmb", "b827", "plt10", "act45", "choke",
            )
        )
        if not has_cm:
            missing.append(f"Common-mode choke (`l_cm_mh={cfg.get('l_cm_mh')}mH`) absent from placed schematic/PCB/BOM parts")
    if float(cfg.get("c_y_total_nf", 0.0) or 0.0) > 0.0:
        has_cy = any(k in blob for k in ("c_y", "y_cap", "y-cap", "cy1", "cy2", "y2", "class_y"))
        if not has_cy:
            missing.append(f"Y-capacitors (`c_y_total_nf={cfg.get('c_y_total_nf')}nF`) absent from placed schematic/PCB/BOM parts")
    if float(cfg.get("l_dm_uh", 0.0) or 0.0) > 0.0 or float(cfg.get("l_cm_dm_uh", 0.0) or 0.0) > 0.0:
        has_ind = any(
            k in blob
            for k in (
                "l_emi", "l_dm", "srr", "inductor", "choke", "xal", "xfl",
                "ihlp", "cdrh", "vls", "nrs", "we-pd", "we-lhmi", "7443", "7447",
            )
        ) or bool(re.search(r"(?:^|\s)l\d+\s", blob))
        if not has_ind:
            missing.append("DM EMI input inductor (`l_dm_uh`/`l_cm_dm_uh`) absent from placed schematic/PCB/BOM parts")
    if float(cfg.get("c_damp_uf", 0.0) or 0.0) > 0.0 and float(cfg.get("r_damp_ohm", 0.0) or 0.0) > 0.0:
        has_damp = any(k in blob for k in ("r_damp", "c_damp", "damping", "rdamp", "cdamp", "elec", "cp_radial", "cp_elec"))
        if not has_damp:
            missing.append("Input RC damping bank (`c_damp_uf`/`r_damp_ohm`) absent from placed schematic/PCB/BOM parts")
    return missing


def en55032_class_b_qp(freq_hz: np.ndarray) -> np.ndarray:
    """Official EN 55032 / CISPR 32 Class B Conducted Emission Quasi-Peak limit (dBuV)."""
    lim = np.full_like(freq_hz, np.nan, dtype=float)
    m1 = (freq_hz >= 150e3) & (freq_hz < 500e3)
    lim[m1] = 66.0 - 10.0 * (np.log10(freq_hz[m1] / 150e3) / np.log10(500e3 / 150e3))
    m2 = (freq_hz >= 500e3) & (freq_hz < 5e6)
    lim[m2] = 56.0
    m3 = (freq_hz >= 5e6) & (freq_hz <= 30e6)
    lim[m3] = 60.0
    return lim


# ==============================================================================
# 2. Parameterized Live `ngspice.dll` Conducted EMI, Middlebrook & Surge Suite
# ==============================================================================

def run_live_ngspice_emi_suite(
    cfg: Dict[str, Any],
    out_dir: Path,
    *,
    board_name: str = "Power Distribution PCB",
) -> Dict[str, Any]:
    """Execute live parameterized EMI, Middlebrook, CISPR-16 LISN FFT, TVS surge, and rail load-step tests."""
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    ng = NgSpiceSession.get()

    # Bus & converter parameters (clean defaults matching typical 24-50V DC-DC power stages)
    v_bus_nom = float(cfg.get("v_bus_nom_v", 44.4))
    v_bus_min = float(cfg.get("v_bus_min_v", 36.0))
    v_bus_max = float(cfg.get("v_bus_max_v", 50.4))
    surge_peak = float(cfg.get("surge_peak_v", 68.0))
    abs_max_v = float(cfg.get("converter_abs_max_v", 75.0))
    tvs_vbr = float(cfg.get("tvs_vbr_v", 64.4))
    tvs_rs = max(float(cfg.get("tvs_rs_ohm", 0.35)), 1e-3)
    conv_power_w = float(cfg.get("converter_power_w", 40.0))
    conv_eff = min(1.0, max(0.10, float(cfg.get("converter_efficiency", 0.88))))

    # Double-pi DM + CM input EMI filter parameters (allow explicit 0.0 to disable CM/DM stages truthfully)
    defaulted_filter_keys: List[str] = []

    def _opt_float(key: str, default: float) -> float:
        if key in cfg and cfg[key] is not None:
            return float(cfg[key])
        if cfg:
            defaulted_filter_keys.append(key)
        return default

    r_series_in = _opt_float("r_fuse_shunt_ohm", 0.075)
    c_x0_uf = _opt_float("c_x0_uf", 1.0)
    l_cm_dm_uh = _opt_float("l_cm_dm_uh", 22.0)
    r_cm_dm = _opt_float("r_cm_dm_ohm", 0.140)
    l_cm_mh = _opt_float("l_cm_mh", 2.2)
    c_y_total_nf = _opt_float("c_y_total_nf", 2.0)
    c_x1_uf = _opt_float("c_x1_uf", 4.7)
    l_dm_uh = _opt_float("l_dm_uh", 22.0)
    r_dm = _opt_float("r_dm_ohm", 0.075)
    c_damp_uf = _opt_float("c_damp_uf", 100.0)
    r_damp = _opt_float("r_damp_ohm", 1.04)
    c_hf1_uf = _opt_float("c_hf1_uf", 4.7)
    c_hf2_nf = _opt_float("c_hf2_nf", 100.0)
    r_bat = _opt_float("r_bat_harness_ohm", 0.12)
    l_bat_uh = _opt_float("l_bat_harness_uh", 1.2)

    # Switching ripple sources
    f_sw1_khz = float(cfg.get("f_sw1_khz", 300.0))
    i_sw1_pp = float(cfg.get("i_sw1_pp_a", 1.2))
    f_sw2_khz = float(cfg.get("f_sw2_khz", 500.0))
    i_sw2_pp = float(cfg.get("i_sw2_pp_a", 0.35))
    t_per1_us = 1000.0 / max(f_sw1_khz, 20.0)
    t_per2_us = 1000.0 / max(f_sw2_khz, 20.0)

    # Regulated output rail load-step definitions (supports arbitrary `rails` list or legacy `rail_5v`/`rail_12v`)
    custom_rails = cfg.get("rails")
    if isinstance(custom_rails, list) and custom_rails:
        rail_defs = []
        for idx_r, rc in enumerate(custom_rails):
            v_n = float(rc.get("v_nom_v", 5.0))
            rail_defs.append({
                "name": str(rc.get("name", f"Rail_{v_n:g}V")),
                "v_nom_v": v_n,
                "v_min_limit_v": float(rc.get("v_min_limit_v", v_n * 0.95)),
                "r_out_ohm": float(rc.get("r_out_ohm", 0.015)),
                "l_out_uh": float(rc.get("l_out_uh", 0.5)),
                "c_bulk_uf": float(rc.get("c_bulk_uf", 220.0)),
                "r_esr_ohm": float(rc.get("r_esr_ohm", 0.015)),
                "c_hf_uf": float(rc.get("c_hf_uf", 44.0)),
                "i_base_a": float(rc.get("i_base_a", 0.4)),
                "i_step_a": float(rc.get("i_step_a", 3.5)),
                "critical": bool(rc.get("critical", idx_r == 0)),
            })
        r5_cfg = rail_defs[0]
        r12_cfg = rail_defs[1] if len(rail_defs) > 1 else {**rail_defs[0], "name": rail_defs[0]["name"]}
    else:
        r5_cfg = cfg.get("rail_5v", {})
        r12_cfg = cfg.get("rail_12v", {})
        rail_defs = [
            {
                "name": "5V Rail",
                "v_nom_v": float(r5_cfg.get("v_nom_v", 5.0)),
                "v_min_limit_v": float(r5_cfg.get("v_min_limit_v", 4.75)),
                "r_out_ohm": float(r5_cfg.get("r_out_ohm", 0.010)),
                "l_out_uh": float(r5_cfg.get("l_out_uh", 0.4)),
                "c_bulk_uf": float(r5_cfg.get("c_bulk_uf", 470.0)),
                "r_esr_ohm": float(r5_cfg.get("r_esr_ohm", 0.010)),
                "c_hf_uf": float(r5_cfg.get("c_hf_uf", 44.0)),
                "i_base_a": float(r5_cfg.get("i_base_a", 0.5)),
                "i_step_a": float(r5_cfg.get("i_step_a", 4.5)),
                "critical": True,
            },
            {
                "name": "12V Rail",
                "v_nom_v": float(r12_cfg.get("v_nom_v", 12.0)),
                "v_min_limit_v": float(r12_cfg.get("v_min_limit_v", 11.4)),
                "r_out_ohm": float(r12_cfg.get("r_out_ohm", 0.035)),
                "l_out_uh": float(r12_cfg.get("l_out_uh", 1.2)),
                "c_bulk_uf": float(r12_cfg.get("c_bulk_uf", 470.0)),
                "r_esr_ohm": float(r12_cfg.get("r_esr_ohm", 0.045)),
                "c_hf_uf": float(r12_cfg.get("c_hf_uf", 10.0)),
                "i_base_a": float(r12_cfg.get("i_base_a", 0.30)),
                "i_step_a": float(r12_cfg.get("i_step_a", 1.55)),
                "critical": False,
            },
        ]
    v5_nom = float(rail_defs[0]["v_nom_v"])
    v5_min_lim = float(rail_defs[0]["v_min_limit_v"])
    v12_nom = float(rail_defs[1]["v_nom_v"]) if len(rail_defs) > 1 else v5_nom
    v12_min_lim = float(rail_defs[1]["v_min_limit_v"]) if len(rail_defs) > 1 else v5_min_lim

    summary: Dict[str, Any] = {"live_ngspice": True, "board_name": board_name}

    # Helper to build clean DM filter stages (omitting disabled 0.0 shunt caps and shorting disabled 0.0 series inductors)
    def _dm_stage_lines(
        pfx: str,
        n_in: str,
        n_out: str,
        *,
        include_esl: bool = True,
        include_par_c: bool = True,
    ) -> List[str]:
        lines_s: List[str] = []
        n_mid = f"{pfx}cx1"
        if c_x0_uf > 0.0:
            if include_esl:
                lines_s.extend([
                    f"C_{pfx}x0 {n_in} {pfx}x0a {c_x0_uf:.4g}u",
                    f"R_{pfx}x0 {pfx}x0a {pfx}x0b 0.010",
                    f"L_{pfx}x0 {pfx}x0b 0 1.2n",
                ])
            else:
                lines_s.extend([
                    f"C_{pfx}x0 {n_in} {pfx}x0a {c_x0_uf:.4g}u",
                    f"R_{pfx}x0 {pfx}x0a 0 0.010",
                ])
        if l_cm_dm_uh > 0.0:
            lines_s.extend([
                f"L_{pfx}cmdm {n_in} {pfx}cma {l_cm_dm_uh:.4g}u",
                f"R_{pfx}cmdm {pfx}cma {n_mid} {max(r_cm_dm, 1e-4):.4g}",
            ])
            if include_par_c:
                lines_s.append(f"C_{pfx}cmpar {n_in} {n_mid} 4p")
        else:
            lines_s.append(f"R_{pfx}cmdm_sh {n_in} {n_mid} 1e-4")

        if c_x1_uf > 0.0:
            if include_esl:
                lines_s.extend([
                    f"C_{pfx}x1 {n_mid} {pfx}x1a {c_x1_uf:.4g}u",
                    f"R_{pfx}x1 {pfx}x1a {pfx}x1b 0.006",
                    f"L_{pfx}x1 {pfx}x1b 0 1.2n",
                ])
            else:
                lines_s.extend([
                    f"C_{pfx}x1 {n_mid} {pfx}x1a {c_x1_uf:.4g}u",
                    f"R_{pfx}x1 {pfx}x1a 0 0.006",
                ])
        if l_dm_uh > 0.0:
            lines_s.extend([
                f"L_{pfx}dm {n_mid} {pfx}dma {l_dm_uh:.4g}u",
                f"R_{pfx}dm {pfx}dma {n_out} {max(r_dm, 1e-4):.4g}",
            ])
            if include_par_c:
                lines_s.append(f"C_{pfx}dmpar {n_mid} {n_out} 3p")
        else:
            lines_s.append(f"R_{pfx}dm_sh {n_mid} {n_out} 1e-4")

        if c_damp_uf > 0.0:
            if include_esl:
                lines_s.extend([
                    f"C_{pfx}damp {n_out} {pfx}da {c_damp_uf:.4g}u",
                    f"R_{pfx}damp {pfx}da {pfx}db {max(r_damp, 1e-4):.4g}",
                    f"L_{pfx}damp {pfx}db 0 6n",
                ])
            else:
                lines_s.extend([
                    f"C_{pfx}damp {n_out} {pfx}da {c_damp_uf:.4g}u",
                    f"R_{pfx}damp {pfx}da 0 {max(r_damp, 1e-4):.4g}",
                ])
        if c_hf1_uf > 0.0:
            if include_esl:
                lines_s.extend([
                    f"C_{pfx}hf1 {n_out} {pfx}h1a {c_hf1_uf:.4g}u",
                    f"R_{pfx}hf1 {pfx}h1a {pfx}h1b 0.006",
                    f"L_{pfx}hf1 {pfx}h1b 0 1.2n",
                ])
            else:
                lines_s.extend([
                    f"C_{pfx}hf1 {n_out} {pfx}h1a {c_hf1_uf:.4g}u",
                    f"R_{pfx}hf1 {pfx}h1a 0 0.006",
                ])
        if c_hf2_nf > 0.0:
            if include_esl:
                lines_s.extend([
                    f"C_{pfx}hf2 {n_out} {pfx}h2a {c_hf2_nf:.4g}n",
                    f"R_{pfx}hf2 {pfx}h2a {pfx}h2b 0.015",
                    f"L_{pfx}hf2 {pfx}h2b 0 0.6n",
                ])
            else:
                lines_s.extend([
                    f"C_{pfx}hf2 {n_out} {pfx}h2a {c_hf2_nf:.4g}n",
                    f"R_{pfx}hf2 {pfx}h2a 0 0.015",
                ])
        return lines_s

    # --- 1A. Differential-Mode Insertion Loss ---
    net_dm = "\n".join([
        "Live DM EMI Filter Transfer",
        "Vsrc in_raw 0 AC 1",
        f"R_lisn in_raw n_cm1 {50.0 + max(r_series_in, 0.0):.4f}",
        *_dm_stage_lines("dm_", "n_cm1", "u1_in", include_esl=True, include_par_c=True),
        "R_load u1_in 0 50",
        ".ac dec 100 100 100Meg",
        ".end",
    ])
    with ng.session():
        ng.load_netlist(net_dm)
        ng.cmd("run")
        f_ac = np.real(ng.vec("frequency"))
        il_dm_db = 20.0 * np.log10(np.maximum(np.abs(ng.vec("u1_in")) * 2.0, 1e-12))

    # --- 1B. Common-Mode Insertion Loss ---
    if l_cm_mh <= 0.0 and c_y_total_nf <= 0.0:
        il_cm_db = np.zeros_like(f_ac)
    else:
        cm_lines = [
            "Live CM EMI Filter Transfer",
            "Vcm cm_src 0 AC 1",
            "R_s cm_src cm_in 50",
        ]
        if l_cm_mh > 0.0:
            cm_lines.extend([
                f"L_cm cm_in cm_a {l_cm_mh:.4g}m",
                "R_cm cm_a cm_out 0.07",
                "C_cm_stray cm_in cm_out 6p",
            ])
        else:
            cm_lines.append("R_cm_sh cm_in cm_out 1e-4")
        if c_y_total_nf > 0.0:
            cm_lines.extend([
                f"C_y cm_out cm_ya {c_y_total_nf:.4g}n",
                "L_y cm_ya 0 2.0n",
            ])
        cm_lines.extend([
            "R_cm_load cm_out 0 50",
            ".ac dec 100 100 100Meg",
            ".end",
        ])
        with ng.session():
            ng.load_netlist("\n".join(cm_lines))
            ng.cmd("run")
            il_cm_db = 20.0 * np.log10(np.maximum(np.abs(ng.vec("cm_out")) * 2.0, 1e-12))

    # --- 1C. Middlebrook Output Impedance |Z_out_filter(f)| (with full ESLs & converter efficiency) ---
    zout_lines = [
        "Live Middlebrook Z_out_filter",
        "I_test 0 u1_in AC 1",
        f"R_bat 0 n_b1 {max(r_bat, 1e-4):.4g}",
    ]
    if l_bat_uh > 0.0:
        zout_lines.append(f"L_bat n_b1 n_f1 {l_bat_uh:.4g}u")
    else:
        zout_lines.append("R_bat_sh n_b1 n_f1 1e-4")
    zout_lines.append(f"R_fuse n_f1 n_cm1 {max(r_series_in, 1e-4):.4g}")
    zout_lines.extend(_dm_stage_lines("z_", "n_cm1", "u1_in", include_esl=True, include_par_c=True))
    zout_lines.extend([
        ".ac dec 100 100 100Meg",
        ".end",
    ])
    with ng.session():
        ng.load_netlist("\n".join(zout_lines))
        ng.cmd("run")
        z_out_filt = np.abs(ng.vec("u1_in"))

    z_in_min = conv_eff * (v_bus_min ** 2) / max(conv_power_w, 1.0)
    # Control-loop Middlebrook stability band (up to f_sw / 2, min 500 kHz); report HF anti-resonance separately
    f_ctrl_max_hz = max(500e3, 0.5 * max(f_sw1_khz, f_sw2_khz) * 1e3)
    m_ctrl = f_ac <= f_ctrl_max_hz
    if np.any(m_ctrl):
        z_ctrl = z_out_filt[m_ctrl]
        f_ctrl = f_ac[m_ctrl]
        idx_pk = int(np.argmax(z_ctrl))
        z_out_peak = float(z_ctrl[idx_pk])
        f_peak_hz = float(f_ctrl[idx_pk])
    else:
        idx_pk = int(np.argmax(z_out_filt))
        z_out_peak = float(z_out_filt[idx_pk])
        f_peak_hz = float(f_ac[idx_pk])
    z_hf_peak = float(np.max(z_out_filt))
    f_hf_peak_hz = float(f_ac[int(np.argmax(z_out_filt))])
    mb_margin_db = float(20.0 * np.log10(z_in_min / max(z_out_peak, 1e-6)))

    def _at_f(arr: np.ndarray, f0: float) -> float:
        return float(arr[int(np.argmin(np.abs(f_ac - f0)))])

    summary["emi_ac"] = {
        "dm_il_300khz_db": round(_at_f(il_dm_db, f_sw1_khz * 1e3), 1),
        "dm_il_500khz_db": round(_at_f(il_dm_db, f_sw2_khz * 1e3), 1),
        "dm_il_10mhz_homeplug_db": round(_at_f(il_dm_db, 10e6), 1),
        "cm_il_300khz_db": round(_at_f(il_cm_db, f_sw1_khz * 1e3), 1),
        "cm_il_10mhz_homeplug_db": round(_at_f(il_cm_db, 10e6), 1),
        "middlebrook_z_out_peak_ohm": round(z_out_peak, 3),
        "middlebrook_f_peak_hz": round(f_peak_hz, 1),
        "middlebrook_z_in_min_ohm": round(z_in_min, 2),
        "middlebrook_margin_db": round(mb_margin_db, 1),
        "converter_efficiency": round(conv_eff, 3),
        "hf_antiresonance_z_ohm": round(z_hf_peak, 3),
        "hf_antiresonance_f_hz": round(f_hf_peak_hz, 1),
    }

    # --- 2. CISPR 16 50uH/50Ohm LISN Conducted Emissions FFT (True RMS dBuV, 4 ns anti-aliased grid) ---
    lisn_lines = [
        "Live CISPR 16 50uH/50Ohm LISN Conducted Emission",
        f"Vbat_u bat_u 0 DC {v_bus_nom:.3f}",
        "L_lisn_u bat_u u_port 50u",
        "C_lisn_u u_port u_meas 0.1u",
        "R_lisn_u u_meas 0 50",
        "C_u_loc u_port n_uloc 4.7u",
        "R_u_loc n_uloc 0 0.015",
        f"I_sw_u1 u_port 0 PULSE(0.1 {0.1 + i_sw1_pp:.3f} 0 15n 15n {0.36 * t_per1_us:.4f}u {t_per1_us:.4f}u)",
        f"I_sw_u2 u_port 0 PULSE(0.0 {i_sw2_pp:.3f} 0.5u 10n 10n {0.35 * t_per2_us:.4f}u {t_per2_us:.4f}u)",
        f"Vbat_f bat_f 0 DC {v_bus_nom:.3f}",
        "L_lisn_f bat_f f_port 50u",
        "C_lisn_f f_port f_meas 0.1u",
        "R_lisn_f f_meas 0 50",
        f"R_f_fuse f_port f_cm1 {max(r_series_in, 1e-4):.4g}",
        *_dm_stage_lines("f_", "f_cm1", "f_u1", include_esl=True, include_par_c=True),
        f"I_sw_f1 f_u1 0 PULSE(0.1 {0.1 + i_sw1_pp:.3f} 0 15n 15n {0.36 * t_per1_us:.4f}u {t_per1_us:.4f}u)",
        f"I_sw_f2 f_u1 0 PULSE(0.0 {i_sw2_pp:.3f} 0.5u 10n 10n {0.35 * t_per2_us:.4f}u {t_per2_us:.4f}u)",
        ".tran 4n 260u 80u 4n",
        ".end",
    ]
    with ng.session():
        ng.load_netlist("\n".join(lisn_lines))
        ng.cmd("run")
        t_lisn = np.real(ng.vec("time"))
        vu_meas = np.real(ng.vec("u_meas"))
        vf_meas = np.real(ng.vec("f_meas"))
    dt = 4e-9
    t_u = np.arange(t_lisn[0], t_lisn[-1], dt)
    vu_u = np.interp(t_u, t_lisn, vu_meas)
    vf_u = np.interp(t_u, t_lisn, vf_meas)
    win = np.hanning(len(t_u))
    # True sinusoidal RMS scaling: (2 / sum(win)) / sqrt(2) = sqrt(2) / sum(win) per CISPR 32 / EN 55032 dBuV RMS
    scale = math.sqrt(2.0) / float(np.sum(win))
    freqs_fft = np.fft.rfftfreq(len(t_u), d=dt)
    mag_u_dbuv = 20.0 * np.log10(np.maximum(np.abs(np.fft.rfft(vu_u * win)) * scale, 1e-12) / 1e-6)
    mag_f_dbuv = 20.0 * np.log10(np.maximum(np.abs(np.fft.rfft(vf_u * win)) * scale, 1e-12) / 1e-6)

    band_cispr = (freqs_fft >= 150e3) & (freqs_fft <= 30e6)
    peak_u_dbuv = float(np.max(mag_u_dbuv[band_cispr]))
    peak_f_dbuv = float(np.max(mag_f_dbuv[band_cispr]))
    lim_at_peaks = en55032_class_b_qp(freqs_fft[band_cispr])
    min_cispr_qp = float(np.min(lim_at_peaks - mag_f_dbuv[band_cispr]))
    min_cispr_avg = float(np.min((lim_at_peaks - 10.0) - mag_f_dbuv[band_cispr]))
    band_hp = (freqs_fft >= 2e6) & (freqs_fft <= 28e6)
    peak_hp_u = float(np.max(mag_u_dbuv[band_hp]))
    peak_hp_f = float(np.max(mag_f_dbuv[band_hp]))

    summary["cispr32_fft"] = {
        "unfiltered_peak_150k_30m_dbuv": round(peak_u_dbuv, 1),
        "filtered_peak_150k_30m_dbuv": round(peak_f_dbuv, 1),
        "noise_reduction_db": round(peak_u_dbuv - peak_f_dbuv, 1),
        "min_margin_below_class_b_qp_db": round(min_cispr_qp, 1),
        "min_margin_below_class_b_avg_db": round(min_cispr_avg, 1),
        "homeplug_2_28mhz_unfiltered_dbuv": round(peak_hp_u, 1),
        "homeplug_2_28mhz_filtered_dbuv": round(peak_hp_f, 1),
    }
    # The loudest line in each of 160 steps, for a plot
    steps = np.geomspace(150e3, 30e6, 161)
    hold = [(a, b, (freqs_fft >= a) & (freqs_fft < b)) for a, b in zip(steps[:-1], steps[1:])]
    spectrum = [[round(float(freqs_fft[k][np.argmax(mag_u_dbuv[k])]) / 1e6, 4), round(float(mag_u_dbuv[k].max()), 1), round(float(mag_f_dbuv[k].max()), 1)] for _a, _b, k in hold if k.any()]
    if cfg.get("keep_spectrum"):
        summary["cispr32_fft"]["spectrum"] = spectrum

    # --- 3. Hot-Plug + Regen/Inductive TVS Clamp Surge Transient (supports disabled 0.0 stages & TVS cleanly) ---
    r_eq_load = (v_bus_max ** 2) / max(conv_power_w, 1.0)
    surge_lines = [
        "Live Bus Hot-Plug + Surge TVS Clamp Transient",
        f"V_bus bus_src 0 PWL(0 0  20u {v_bus_max:.2f}  990u {v_bus_max:.2f}  1000u {surge_peak:.2f}  1200u {surge_peak:.2f}  1250u {v_bus_max:.2f}  2500u {v_bus_max:.2f})",
    ]
    if l_bat_uh > 0.0:
        surge_lines.append(f"L_wire bus_src n_f1 {l_bat_uh:.4g}u")
    else:
        surge_lines.append("R_wire_sh bus_src n_f1 1e-4")
    surge_lines.append(f"R_wire n_f1 n_tvs {max(r_bat, 1e-4):.4g}")
    if tvs_vbr > 0.0:
        surge_lines.extend([
            f".model D_TVS D(Is=1e-12 BV={tvs_vbr:.2f} IBV=1m RS={tvs_rs:.3f} N=1.5)",
            "D_tvs 0 n_tvs D_TVS",
        ])
    surge_lines.extend(_dm_stage_lines("s_", "n_tvs", "u1_in", include_esl=False, include_par_c=False))
    surge_lines.extend([
        f"R_u1_eq u1_in 0 {r_eq_load:.2f}",
        ".tran 1.5u 2.5m 0 1.5u uic",
        ".end",
    ])
    with ng.session():
        ng.load_netlist("\n".join(surge_lines))
        ng.cmd("run")
        t_srg = np.real(ng.vec("time")) * 1e3
        v_bus_srg = np.real(ng.vec("bus_src"))
        v_tvs_srg = np.real(ng.vec("n_tvs"))
        v_u1_srg = np.real(ng.vec("u1_in"))
    peak_u1_v = float(np.max(v_u1_srg))
    summary["surge_transient"] = {
        "hotplug_overshoot_v": round(float(np.max(v_u1_srg[t_srg < 0.9])), 2),
        "regen_peak_u1_v": round(peak_u1_v, 2),
        "tvs_node_peak_v": round(float(np.max(v_tvs_srg)), 2),
        "converter_abs_max_v": abs_max_v,
        "headroom_below_75v_v": round(abs_max_v - peak_u1_v, 2),
    }

    # --- 4. Regulated Rail Dynamic Load Steps ---
    rail_blocks: List[str] = []
    for ridx, rd in enumerate(rail_defs):
        r_blk = [
            f"V_r{ridx} r{ridx}_id 0 DC {rd['v_nom_v']:.3f}",
            f"R_r{ridx} r{ridx}_id r{ridx}_a {max(rd['r_out_ohm'], 1e-4):.4g}",
        ]
        if rd["l_out_uh"] > 0.0:
            r_blk.append(f"L_r{ridx} r{ridx}_a rail_{ridx} {rd['l_out_uh']:.4g}u")
        else:
            r_blk.append(f"R_lsh{ridx} r{ridx}_a rail_{ridx} 1e-4")
        if rd["c_bulk_uf"] > 0.0:
            r_blk.extend([
                f"C_r{ridx}_bulk rail_{ridx} cr{ridx}a {rd['c_bulk_uf']:.4g}u",
                f"R_r{ridx}_bulk cr{ridx}a 0 {max(rd['r_esr_ohm'], 1e-4):.4g}",
            ])
        if rd["c_hf_uf"] > 0.0:
            r_blk.append(f"C_r{ridx}_hf rail_{ridx} 0 {rd['c_hf_uf']:.4g}u")
        r_blk.append(f"I_r{ridx} rail_{ridx} 0 PULSE({rd['i_base_a']:.3f} {rd['i_step_a']:.3f} 0.5m 5u 5u 1.0m 4.0m)")
        rail_blocks.append("\n".join(r_blk))

    net_load = "\n".join([
        "Live Regulated Rail Dynamic Load Steps",
        *rail_blocks,
        ".tran 2u 2.5m 0 2u",
        ".end",
    ])
    with ng.session():
        ng.load_netlist(net_load)
        ng.cmd("run")
        t_ld = np.real(ng.vec("time")) * 1e3
        rail_waves = [np.real(ng.vec(f"rail_{ridx}")) for ridx in range(len(rail_defs))]
    v_5 = rail_waves[0]
    v_12 = rail_waves[1] if len(rail_waves) > 1 else rail_waves[0]
    r0_lbl = rail_defs[0]["name"]
    r1_lbl = rail_defs[1]["name"] if len(rail_defs) > 1 else rail_defs[0]["name"]

    rails_out = []
    for rd, vw in zip(rail_defs, rail_waves):
        vmin = float(np.min(vw))
        vmax = float(np.max(vw))
        rails_out.append({
            "name": rd["name"],
            "v_nom_v": rd["v_nom_v"],
            "v_min_v": round(vmin, 3),
            "v_max_v": round(vmax, 3),
            "droop_mv": round((rd["v_nom_v"] - vmin) * 1e3, 1),
            "v_min_limit_v": rd["v_min_limit_v"],
            "critical": rd["critical"],
        })

    summary["load_step_and_leak"] = {
        "rail_5v_min_v": rails_out[0]["v_min_v"],
        "rail_5v_max_v": rails_out[0]["v_max_v"],
        "rail_5v_droop_mv": rails_out[0]["droop_mv"],
        "rail_5v_min_limit_v": v5_min_lim,
        "rail_12v_min_v": rails_out[1]["v_min_v"] if len(rails_out) > 1 else rails_out[0]["v_min_v"],
        "rail_12v_max_v": rails_out[1]["v_max_v"] if len(rails_out) > 1 else rails_out[0]["v_max_v"],
        "rail_12v_droop_mv": rails_out[1]["droop_mv"] if len(rails_out) > 1 else rails_out[0]["droop_mv"],
        "rail_12v_min_limit_v": v12_min_lim,
        "rails": rails_out,
    }

    # --- Plot 4-Panel Engineering Report (Veriment dark palette) ---
    plot_path = out_dir / "live_ngspice_emi_report.png"
    fig, axs = plt.subplots(2, 2, figsize=(13.5, 9.0), dpi=140, facecolor="#141414")
    fig.suptitle(
        f"{board_name} — Live ngspice Conducted EMI, Middlebrook & Transient Suite",
        fontsize=12.5, fontweight="bold", color="#e6e6e6", y=0.98,
    )
    for ax in axs.flat:
        ax.set_facecolor("#1e1e1e")
        ax.tick_params(colors="#d4d4d4", labelsize=8.3)
        for sp in ax.spines.values():
            sp.set_color("#4b4b4b")
        ax.grid(True, which="both", color="#2d2d2d", alpha=0.75, lw=0.6)

    # Panel 1: Filter Insertion Loss
    ax = axs[0, 0]
    ax.semilogx(f_ac, il_dm_db, color="#38b6ff", lw=2.0, label=f"DM Double-π ({c_x0_uf:g}µF+{l_cm_dm_uh:g}µH+{c_x1_uf:g}µF+{l_dm_uh:g}µH)")
    ax.semilogx(f_ac, il_cm_db, color="#5fb38a", lw=1.9, label=f"CM Filter ({l_cm_mh:g}mH + {c_y_total_nf:g}nF Y-caps)")
    ax.axvspan(2e6, 28e6, color="#38b6ff", alpha=0.10, label="PLC / HF Band (2–28 MHz)")
    ax.set_title("1. EMI Filter Insertion Loss (100 Hz – 100 MHz)", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Frequency (Hz)", color="#cccccc")
    ax.set_ylabel("Attenuation (dB)", color="#cccccc")
    ax.set_xlim(1e2, 1e8)
    ax.set_ylim(-120, 10)
    ax.legend(facecolor="#1e1e1e", edgecolor="#4b4b4b", labelcolor="#d4d4d4", fontsize=7.8, loc="lower left")

    # Panel 2: CISPR 16 LISN FFT
    ax = axs[0, 1]
    m_p = (freqs_fft >= 100e3) & (freqs_fft <= 35e6)
    ax.semilogx(freqs_fft[m_p], mag_u_dbuv[m_p], color="#e05252", alpha=0.72, lw=1.0, label=f"Unfiltered (Peak {peak_u_dbuv:.1f} dBµV RMS)")
    ax.semilogx(freqs_fft[m_p], mag_f_dbuv[m_p], color="#38b6ff", lw=1.4, label=f"Filtered (Peak {peak_f_dbuv:.1f} dBµV RMS, Avg +{min_cispr_avg:.1f} dB)")
    f_lim = np.logspace(np.log10(150e3), np.log10(30e6), 300)
    ax.semilogx(f_lim, en55032_class_b_qp(f_lim), color="#e6e6e6", lw=1.8, label="EN 55032 Class B QP")
    ax.semilogx(f_lim, en55032_class_b_qp(f_lim) - 10.0, color="#9a9a9a", lw=1.3, ls="--", label="EN 55032 Class B AVG")
    ax.set_title("2. CISPR 16 50µH/50Ω LISN Conducted Emissions (RMS)", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Frequency (Hz)", color="#cccccc")
    ax.set_ylabel("Conducted Noise (dBµV RMS)", color="#cccccc")
    ax.set_xlim(1e5, 3.5e7)
    ax.set_ylim(-10, 130)
    ax.legend(facecolor="#1e1e1e", edgecolor="#4b4b4b", labelcolor="#d4d4d4", fontsize=7.8, loc="upper right")

    # Panel 3: Surge Clamp + Middlebrook
    ax = axs[1, 0]
    ax.plot(t_srg, v_bus_srg, color="#888888", lw=1.4, ls="--", label=f"Bus Input ({v_bus_max:.1f}V + {surge_peak:.0f}V Surge)")
    ax.plot(t_srg, v_tvs_srg, color="#e5b53a", lw=1.7, label=f"TVS Node (Peak {summary['surge_transient']['tvs_node_peak_v']:.1f} V)")
    ax.plot(t_srg, v_u1_srg, color="#38b6ff", lw=2.1, label=f"Converter Input (Peak {peak_u1_v:.1f} V < {abs_max_v:.0f} V)")
    ax.axhline(abs_max_v, color="#e05252", lw=1.3, ls=":", label=f"Abs Max ({abs_max_v:.0f} V)")
    ax.set_title(f"3. Surge Clamp & Middlebrook (+{mb_margin_db:.1f} dB, Z_out={z_out_peak:.2f}Ω)", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Time (ms)", color="#cccccc")
    ax.set_ylabel("Voltage (V)", color="#cccccc")
    ax.set_xlim(0, 2.5)
    ax.set_ylim(0, max(abs_max_v, surge_peak) * 1.12)
    ax.legend(facecolor="#1e1e1e", edgecolor="#4b4b4b", labelcolor="#d4d4d4", fontsize=7.8, loc="lower right")

    # Panel 4: Dynamic Rail Load Steps
    ax = axs[1, 1]
    l1, = ax.plot(t_ld, v_5, color="#5fb38a", lw=2.0, label=f"{r0_lbl} (min {rails_out[0]['v_min_v']:.3f}V, -{rails_out[0]['droop_mv']:.0f}mV)")
    handles = [l1]
    ax.axhline(v5_min_lim, color="#5fb38a", lw=1.0, ls=":", alpha=0.6)
    ax.set_ylabel(f"{r0_lbl} (V)", color="#5fb38a")
    ax.set_ylim(v5_min_lim - 0.15, v5_nom + 0.25)
    if len(rail_defs) > 1:
        ax2 = ax.twinx()
        ax2.tick_params(colors="#38b6ff", labelsize=8.3)
        l2, = ax2.plot(t_ld, v_12, color="#38b6ff", lw=1.9, label=f"{r1_lbl} (min {rails_out[1]['v_min_v']:.3f}V, -{rails_out[1]['droop_mv']:.0f}mV)")
        ax2.set_ylabel(f"{r1_lbl} (V)", color="#38b6ff")
        ax2.set_ylim(v12_min_lim - 0.15, v12_nom + 0.35)
        handles.append(l2)
    ax.set_title("4. Regulated Rail Dynamic Load-Step Droop", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Time (ms)", color="#cccccc")
    ax.set_xlim(0, 2.5)
    ax.legend(handles=handles, facecolor="#1e1e1e", edgecolor="#4b4b4b", labelcolor="#d4d4d4", fontsize=7.8, loc="lower left")

    fig.tight_layout(rect=[0, 0, 1, 0.95])
    fig.savefig(plot_path, dpi=140, facecolor="#141414")
    plt.close(fig)

    summary["plot_path"] = str(plot_path)
    if defaulted_filter_keys:
        summary["defaulted_filter_keys"] = defaulted_filter_keys
    out_json = out_dir / "live_ngspice_summary.json"
    summary["report_path"] = str(out_json)
    out_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def _run_live_kicad_erc(kicad_cli: Path, sch_path: Path, out_json: Path) -> Tuple[bool, str]:
    out_json.unlink(missing_ok=True)
    cmd = [
        str(kicad_cli),
        "sch", "erc",
        "--format", "json",
        "--severity-all",
        "--severity-exclusions",
        "-o", str(out_json),
        str(sch_path),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    ok = out_json.exists() and p.returncode in (0, 5)
    err_tail = ((p.stderr or "") + "\n" + (p.stdout or "")).strip()[-300:]
    return ok, err_tail


def _run_live_kicad_drc(kicad_cli: Path, pcb_path: Path, out_json: Path) -> Tuple[bool, str]:
    out_json.unlink(missing_ok=True)
    cmd = [
        str(kicad_cli),
        "pcb", "drc",
        "--format", "json",
        "--schematic-parity",
        "--all-track-errors",
        "--severity-all",
        "--severity-exclusions",
        "-o", str(out_json),
        str(pcb_path),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    ok = out_json.exists() and p.returncode in (0, 5)
    err_tail = ((p.stderr or "") + "\n" + (p.stdout or "")).strip()[-300:]
    return ok, err_tail


def _parse_ver_tuple(text: str) -> Tuple[int, int]:
    m = re.search(r"(\d+)(?:\.(\d+))?", text)
    if not m:
        return (0, 0)
    return (int(m.group(1)), int(m.group(2) or 0))


def _needs_newer_kicad(kicad_cli: Optional[Path], files: List[Path]) -> str:
    """Why the installed KiCad can't open these files, or an empty string. KiCad opens older files but not newer ones."""
    if not kicad_cli:
        return ""
    made = (0, 0)
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            head = fh.read(2000)
        m = re.search(r'\(generator_version "?(\d+(?:\.\d+)?)"?\)', head)
        if m:
            v_f = _parse_ver_tuple(m.group(1))
        else:
            mv = re.search(r"\(version\s+(\d{8})\)", head)
            if mv:
                yv = int(mv.group(1))
                if yv >= 20260000:
                    v_f = (10, 0)
                elif yv >= 20241200:
                    v_f = (9, 0)
                elif yv >= 20240000:
                    v_f = (8, 0)
                else:
                    v_f = (7, 0)
            else:
                v_f = (0, 0)
        if v_f > made:
            made = v_f
    try:
        out = subprocess.run([str(kicad_cli), "version"], capture_output=True, text=True, timeout=30).stdout
        here = _parse_ver_tuple(out)
    except Exception:
        return ""
    if made[0] > 0 and here[0] > 0 and made > here:
        return f"These boards were saved by KiCad {made[0]}.{made[1]}, and this computer has KiCad {here[0]}.{here[1]}."
    return ""


def _fmt_kicad_violation_loc(v: Dict[str, Any]) -> str:
    items = v.get("items") or []
    parts: List[str] = []
    for it in items[:2]:
        if not isinstance(it, dict):
            continue
        desc = str(it.get("description") or "").strip()
        pos = it.get("pos") or {}
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            loc = f"({float(pos['x']):.2f},{float(pos['y']):.2f})"
            parts.append(f"{desc} @ {loc}" if desc else loc)
        elif desc:
            parts.append(desc)
    return f" [{'; '.join(parts)}]" if parts else ""


def _check_without_kicad(sch: Optional[Path], pcb: Optional[Path], out_dir: Path, slug: str) -> tuple:
    """`({"erc": (report file, errors), "drc": ...}, why not)` from Veriment's own reading of the files."""
    from cad_adapters.kicad import board_check

    got = {}
    try:
        for kind, rep in (("erc", board_check.check_schematic(sch) if sch else None), ("drc", board_check.check_board(pcb, sch) if pcb else None)):
            if rep is None:
                continue
            out_dir.mkdir(parents=True, exist_ok=True)
            p = out_dir / f"veriment_{kind}_{slug}.json"
            p.write_text(json.dumps(rep, indent=1), encoding="utf-8")
            rows = rep.get("violations", []) + rep.get("unconnected_items", []) + rep.get("schematic_parity", []) + [v for s in rep.get("sheets", []) for v in s["violations"]]
            got[kind] = (p, [v["description"] for v in rows if v["severity"] == "error"])
    except Exception as exc:  # noqa: BLE001 - said in the result, which then counts as not checked
        return {}, f"{type(exc).__name__}: {exc}"[:200]
    return got, ""


@REGISTRY.register(
    solver_id="eda_kicad_spice",
    check_ids=["elec.kicad_erc_drc", "elec.conducted_emi_spice"],
    tier=Tier.T1_LIVE_GEOM,
    requires_backend="kicad_ngspice",
    description="Runs live KiCad 10 schematic ERC & PCB DRC plus live parameterized ngspice.dll conducted EMI / stability / surge.",
)
def run_eda_kicad_spice(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    cards: List[GradeCard] = []
    elec = design.electronics or {}
    board_entries = elec.get("boards")
    boards = [b for b in board_entries if isinstance(b, dict)] if isinstance(board_entries, list) and board_entries else [elec]
    kicad_cli = _find_kicad_cli()
    if kicad_cli:
        _ensure_kicad_lib_tables()

    # ------------------------------------------------------------------
    # 1. KiCad Schematic ERC + PCB Layout DRC (Multi-Board Aggregated!)
    # ------------------------------------------------------------------
    all_board_srcs = discover_all_kicad_boards(design)
    tot_erc_err = tot_erc_warn = tot_erc_excl = 0
    tot_drc_err = tot_drc_warn = tot_drc_excl = tot_unconn = tot_parity = 0
    live_tool_fails = 0
    any_report = False
    any_live_erc = False
    any_live_drc = False
    culprits: List[Culprit] = []
    arts: List[ArtifactRef] = []
    board_notes: List[str] = []
    cannot_open: List[Culprit] = []
    built_in, by_kicad = False, True

    for idx_b, (bname, sch_path, pcb_path, erc_path, drc_path) in enumerate(all_board_srcs):
        b_cfg = boards[idx_b] if idx_b < len(boards) else elec
        slug = bname.lower().replace(" ", "_")
        live_erc_ran = False
        live_drc_ran = False
        erc_failed_live = False
        drc_failed_live = False
        has_sch = bool(sch_path and sch_path.exists())
        has_pcb = bool(pcb_path and pcb_path.exists())
        too_new = _needs_newer_kicad(kicad_cli, [p for p in (sch_path, pcb_path) if p and p.exists()])
        if (has_sch or has_pcb) and (too_new or not kicad_cli):
            # No KiCad that can open these files: check them with Veriment's own DRC and ERC, and use KiCad's saved report as well when it is newer than the files
            own, why = _check_without_kicad(sch_path if has_sch else None, pcb_path if has_pcb else None, out_dir, slug)
            if why:
                cannot_open.append(Culprit(bname, f"{too_new or 'KiCad is not installed.'} Veriment couldn't read the files either: {why}", Status.UNVERIFIED))
            else:
                built_in = True
                fresh = lambda rep, src: bool(rep and rep.exists() and src and src.stat().st_mtime - rep.stat().st_mtime <= 5.0)  # noqa: E731
                for kind, src, rep in (("erc", sch_path, erc_path), ("drc", pcb_path, drc_path)):
                    if kind not in own:
                        continue
                    if not fresh(rep, src):
                        by_kicad = False
                        if kind == "erc":
                            erc_path = own[kind][0]
                        else:
                            drc_path = own[kind][0]
                    elif own[kind][1]:  # KiCad's saved report says fine, and this says not
                        any_report, live_tool_fails = True, live_tool_fails + len(own[kind][1])
                        culprits += [Culprit(bname, f"{kind.upper()} error: {t}", Status.FAIL) for t in own[kind][1][:6]]

        if has_sch and kicad_cli and not too_new:
            live_erc_out = out_dir / (f"live_erc_{slug}.json" if len(all_board_srcs) > 1 else "live_erc_report.json")
            try:
                erc_ok, erc_err_txt = _run_live_kicad_erc(kicad_cli, sch_path, live_erc_out)
                if erc_ok:
                    erc_path = live_erc_out
                    live_erc_ran = True
                    any_live_erc = True
                else:
                    erc_path = None
                    erc_failed_live = True
                    live_tool_fails += 1
                    any_report = True
                    detail = f": {erc_err_txt}" if erc_err_txt else ""
                    culprits.append(
                        Culprit(bname, f"Live kicad-cli ERC failed for `{sch_path.name}` (no valid JSON produced){detail}", Status.FAIL)
                    )
            except Exception as exc:
                erc_path = None
                erc_failed_live = True
                live_tool_fails += 1
                any_report = True
                culprits.append(
                    Culprit(bname, f"Live kicad-cli ERC crashed/timed out for `{sch_path.name}`: {type(exc).__name__}: {exc}", Status.FAIL)
                )

        if has_pcb and kicad_cli and not too_new:
            live_drc_out = out_dir / (f"live_drc_{slug}.json" if len(all_board_srcs) > 1 else "live_drc_report.json")
            try:
                drc_ok, drc_err_txt = _run_live_kicad_drc(kicad_cli, pcb_path, live_drc_out)
                if drc_ok:
                    drc_path = live_drc_out
                    live_drc_ran = True
                    any_live_drc = True
                else:
                    drc_path = None
                    drc_failed_live = True
                    live_tool_fails += 1
                    any_report = True
                    detail = f": {drc_err_txt}" if drc_err_txt else ""
                    culprits.append(
                        Culprit(bname, f"Live kicad-cli DRC failed for `{pcb_path.name}` (no valid JSON produced){detail}", Status.FAIL)
                    )
            except Exception as exc:
                drc_path = None
                drc_failed_live = True
                live_tool_fails += 1
                any_report = True
                culprits.append(
                    Culprit(bname, f"Live kicad-cli DRC crashed/timed out for `{pcb_path.name}`: {type(exc).__name__}: {exc}", Status.FAIL)
                )

        # Reject ERC-only pass or missing/stale DRC whenever `.kicad_pcb` exists!
        if has_pcb and not drc_failed_live:
            if not (drc_path and drc_path.exists()):
                live_tool_fails += 1
                any_report = True
                culprits.append(
                    Culprit(bname, f"Board `{pcb_path.name}` exists without a valid fresh DRC report — ERC-only pass rejected!", Status.FAIL)
                )
            elif not live_drc_ran and (pcb_path.stat().st_mtime - drc_path.stat().st_mtime) > 5.0:
                live_tool_fails += 1
                any_report = True
                culprits.append(
                    Culprit(bname, f"Ingested DRC report `{drc_path.name}` is stale relative to `{pcb_path.name}`!", Status.FAIL)
                )
                drc_path = None

        if has_sch and not erc_failed_live:
            if erc_path and erc_path.exists() and not live_erc_ran and (sch_path.stat().st_mtime - erc_path.stat().st_mtime) > 5.0:
                live_tool_fails += 1
                any_report = True
                culprits.append(
                    Culprit(bname, f"Ingested ERC report `{erc_path.name}` is stale relative to `{sch_path.name}`!", Status.FAIL)
                )
                erc_path = None
            elif not (erc_path and erc_path.exists()) and (has_pcb or (drc_path and drc_path.exists()) or kicad_cli is None):
                live_tool_fails += 1
                any_report = True
                culprits.append(
                    Culprit(bname, f"Schematic `{sch_path.name}` exists without a valid fresh ERC report!", Status.FAIL)
                )

        if not ((erc_path and erc_path.exists()) or (drc_path and drc_path.exists()) or erc_failed_live or drc_failed_live):
            continue
        any_report = True
        erc_err = erc_warn = erc_excl = drc_err = drc_warn = drc_excl = drc_unconn = drc_parity = 0

        if erc_path and erc_path.exists():
            try:
                ed = json.loads(erc_path.read_text(encoding="utf-8"))
                if not isinstance(ed, dict) or not isinstance(ed.get("sheets"), list):
                    raise ValueError("ERC JSON missing 'sheets' list")
                bad_erc_ign = _check_ignored_kicad_rules(ed, "ERC")
                if bad_erc_ign:
                    live_tool_fails += 1
                    culprits.append(Culprit(bname, f"Critical KiCad ERC rule(s) suppressed via ignored_checks: {bad_erc_ign}", Status.FAIL))
                for sheet in ed["sheets"]:
                    for v in sheet.get("violations", []):
                        sev = v.get("severity", "warning")
                        if v.get("excluded") or sev == "exclusion":
                            erc_excl += 1
                        elif sev == "error":
                            erc_err += 1
                            culprits.append(Culprit(bname, f"ERC error: {v.get('description', v.get('type'))}{_fmt_kicad_violation_loc(v)}", Status.FAIL))
                        elif sev == "warning":
                            erc_warn += 1
            except Exception as exc:
                live_tool_fails += 1
                culprits.append(Culprit(bname, f"Failed to parse ERC report `{erc_path.name}`: {exc}", Status.FAIL))

        if drc_path and drc_path.exists():
            try:
                dd = json.loads(drc_path.read_text(encoding="utf-8"))
                if (
                    not isinstance(dd, dict)
                    or not isinstance(dd.get("violations"), list)
                    or not isinstance(dd.get("unconnected_items"), list)
                    or not isinstance(dd.get("schematic_parity"), list)
                ):
                    raise ValueError("DRC JSON missing required 'violations', 'unconnected_items', or 'schematic_parity' lists")
                bad_drc_ign = _check_ignored_kicad_rules(dd, "DRC")
                if bad_drc_ign:
                    live_tool_fails += 1
                    culprits.append(Culprit(bname, f"Critical KiCad DRC rule(s) suppressed via ignored_checks: {bad_drc_ign}", Status.FAIL))
                for v in dd["violations"]:
                    sev = v.get("severity", "warning")
                    if v.get("excluded") or sev == "exclusion":
                        drc_excl += 1
                    elif sev == "error":
                        drc_err += 1
                        culprits.append(Culprit(bname, f"DRC error ({v.get('type')}): {v.get('description', v.get('type'))}{_fmt_kicad_violation_loc(v)}", Status.FAIL))
                    elif sev == "warning":
                        drc_warn += 1
                active_unconn = [u for u in dd["unconnected_items"] if not (u.get("excluded") or u.get("severity") == "exclusion")]
                drc_excl += len(dd["unconnected_items"]) - len(active_unconn)
                drc_unconn = len(active_unconn)
                parity_items = dd["schematic_parity"]
                parity_errs = [v for v in parity_items if v.get("severity") == "error" and not v.get("excluded")]
                parity_warns = [v for v in parity_items if v.get("severity") != "error" and not v.get("excluded")]
                drc_parity_err = len(parity_errs)
                drc_parity_warn = len(parity_warns)
                drc_parity = drc_parity_err
                if drc_unconn:
                    unconn_details = "; ".join(
                        f"{u.get('description', 'unconnected')}{_fmt_kicad_violation_loc(u)}"
                        for u in active_unconn[:6]
                    )
                    culprits.append(Culprit(bname, f"{drc_unconn} unconnected copper net(s) in PCB: {unconn_details}", Status.FAIL))
                if drc_parity_err:
                    par_details = "; ".join(
                        f"{v.get('description', v.get('type', 'parity'))}{_fmt_kicad_violation_loc(v)}"
                        for v in parity_errs[:6]
                    )
                    culprits.append(Culprit(bname, f"{drc_parity_err} schematic-to-PCB parity ERROR(s): {par_details}", Status.FAIL))
                if drc_parity_warn:
                    drc_warn += drc_parity_warn
                    par_w_details = "; ".join(
                        f"{v.get('description', v.get('type', 'parity'))}{_fmt_kicad_violation_loc(v)}"
                        for v in parity_warns[:4]
                    )
                    culprits.append(
                        Culprit(
                            bname,
                            f"{drc_parity_warn} schematic-to-PCB parity warning(s) ({par_w_details}) — verify KiCad 'Update PCB from Schematic'.",
                            Status.WARN,
                        )
                    )
            except Exception as exc:
                live_tool_fails += 1
                culprits.append(Culprit(bname, f"Failed to parse DRC report `{drc_path.name}`: {exc}", Status.FAIL))

        if erc_excl + drc_excl > 0:
            culprits.append(
                Culprit(
                    bname,
                    f"{erc_excl + drc_excl} excluded/waived ERC/DRC violation(s) (ERC={erc_excl}, DRC={drc_excl}) — review waivers before fab.",
                    Status.WARN,
                )
            )

        for img_key, label in [
            ("pcb_3d_iso", f"{bname} 3D Isometric Render"),
            ("pcb_3d_top", f"{bname} 3D Top View"),
            ("schematic_pdf", f"{bname} Schematic PDF"),
        ]:
            if img_key in b_cfg:
                p = design.resolve_path(b_cfg[img_key])
                if p.exists():
                    arts.append(ArtifactRef(label, str(p), "pdf" if p.suffix.lower() == ".pdf" else "image"))

        tot_erc_err += erc_err
        tot_erc_warn += erc_warn
        tot_erc_excl += erc_excl
        tot_drc_err += drc_err
        tot_drc_warn += drc_warn
        tot_drc_excl += drc_excl
        tot_unconn += drc_unconn
        tot_parity += drc_parity
        board_notes.append(f"{bname}({'LIVE' if (live_erc_ran or live_drc_ran) else 'ingested'}): ERC={erc_err}, DRC={drc_err}, unconn={drc_unconn}")

    if any_report:
        total_excl = tot_erc_excl + tot_drc_excl
        hard_fails = tot_erc_err + tot_drc_err + tot_unconn + tot_parity + live_tool_fails
        st = Status.FAIL if hard_fails > 0 else (Status.WARN if (tot_erc_warn + tot_drc_warn + total_excl) > 0 else Status.PASS)
        if cannot_open and st in (Status.PASS, Status.WARN):
            st = Status.UNVERIFIED  # an older report is a good sign, but nobody has checked these files here
        if built_in and not by_kicad:
            if st == Status.PASS:
                st = Status.WARN
            culprits.append(Culprit("KiCad", "Checked by Veriment, not by KiCad itself. Run KiCad's own check once before you order the board.", Status.WARN))
        culprits = cannot_open + culprits
        mode_note = "LIVE kicad-cli" if (any_live_erc or any_live_drc) else "Veriment's own check" if built_in and not by_kicad else "KiCad's saved report, checked again by Veriment" if built_in else "ingested report"
        title_sfx = boards[0].get("pcb_name", elec.get("pcb_name", "Custom PCB")) if len(all_board_srcs) == 1 else f"{len(all_board_srcs)} Boards"
        cards.append(
            GradeCard(
                check_id="elec.kicad_erc_drc",
                title=f"KiCad 10 Schematic ERC & PCB DRC ({title_sfx})",
                discipline="power",
                tier=Tier.T1_LIVE_GEOM,
                status=st,
                summary=(
                    f"[{mode_note}] ERC errors={tot_erc_err} (warn={tot_erc_warn}, excl={tot_erc_excl}), "
                    f"DRC errors={tot_drc_err} (warn={tot_drc_warn}, excl={tot_drc_excl}), unconnected={tot_unconn}, parity={tot_parity}"
                    + (f", tool/gate failures={live_tool_fails}" if live_tool_fails else "")
                    + "."
                    + (f" [{'; '.join(board_notes)}]" if len(board_notes) > 1 else "")
                ),
                solver="kicad_10_live_cli" if (any_live_erc or any_live_drc) else "veriment_board_check" if built_in and not by_kicad else "kicad_10_erc_drc",
                margin=1.0 if hard_fails == 0 else -float(hard_fails),
                confidence_note=(
                    f"Executed live via kicad-cli across {len(all_board_srcs)} board(s) with --schematic-parity & --severity-exclusions."
                    if (any_live_erc or any_live_drc)
                    else "Measured from the KiCad files by Veriment. Not looked at: silkscreen, solder mask slivers, thermal spokes, length tuning."
                    if built_in
                    else "Ingested pre-generated JSON report (no live .kicad_sch/.kicad_pcb executed)."
                ),
                metrics=[
                    Metric("ERC Errors", tot_erc_err, "", "0", 1.0 if tot_erc_err == 0 else -1.0, Status.PASS if tot_erc_err == 0 else Status.FAIL),
                    Metric("DRC Errors", tot_drc_err, "", "0", 1.0 if tot_drc_err == 0 else -1.0, Status.PASS if tot_drc_err == 0 else Status.FAIL),
                    Metric("Unconnected Nets", tot_unconn, "", "0", 1.0 if tot_unconn == 0 else -1.0, Status.PASS if tot_unconn == 0 else Status.FAIL),
                    Metric("Schematic Parity Mismatches", tot_parity, "", "0", 1.0 if tot_parity == 0 else -1.0, Status.PASS if tot_parity == 0 else Status.FAIL),
                    Metric("ERC/DRC Warnings", tot_erc_warn + tot_drc_warn, "", "0", 0.5 if (tot_erc_warn + tot_drc_warn) == 0 else 0.0, Status.PASS if (tot_erc_warn + tot_drc_warn) == 0 else Status.WARN),
                    Metric("Excluded/Waived Violations", total_excl, "", "0", 0.5 if total_excl == 0 else 0.0, Status.PASS if total_excl == 0 else Status.WARN),
                ],
                culprits=culprits[:12],
                artifacts=arts,
                raw={"live_erc": any_live_erc, "live_drc": any_live_drc, "live_tool_fails": live_tool_fails, "excluded_total": total_excl, "boards": board_notes},
            )
        )

    # ------------------------------------------------------------------
    # 2. Conducted EMI, Middlebrook Stability & Surge Transients (Prefer LIVE ngspice!)
    # ------------------------------------------------------------------
    sd: Optional[Dict[str, Any]] = None
    live_spice_ran = False
    plot_refs: List[Tuple[str, Path]] = []
    spice_fail_msg: Optional[str] = None

    ng_targets: List[Tuple[str, Dict[str, Any], Optional[Path], Optional[Path]]] = []
    seen_ng_keys: set[Tuple[str, str]] = set()
    if isinstance(elec.get("ngspice"), dict) and elec["ngspice"].get("enabled", True):
        top_lbl = str(elec.get("pcb_name", "Custom PCB"))
        ng_targets.append((
            top_lbl,
            elec["ngspice"],
            design.resolve_path(elec["kicad_sch"]) if elec.get("kicad_sch") else None,
            design.resolve_path(elec["kicad_pcb"]) if elec.get("kicad_pcb") else None,
        ))
        seen_ng_keys.add((top_lbl, str(elec.get("kicad_pcb") or "")))
    if isinstance(board_entries, list) and board_entries:
        for idx_b, b in enumerate(boards):
            if isinstance(b.get("ngspice"), dict) and b["ngspice"].get("enabled", True):
                b_lbl = str(b.get("pcb_name", f"PCB_{idx_b + 1}"))
                b_key = (b_lbl, str(b.get("kicad_pcb") or ""))
                if b_key in seen_ng_keys:
                    continue
                seen_ng_keys.add(b_key)
                ng_targets.append((
                    b_lbl,
                    b["ngspice"],
                    design.resolve_path(b["kicad_sch"]) if b.get("kicad_sch") else None,
                    design.resolve_path(b["kicad_pcb"]) if b.get("kicad_pcb") else None,
                ))

    if ng_targets:
        if _find_ngspice_dll():
            try:
                per_board_sd: List[Tuple[str, Dict[str, Any]]] = []
                for b_lbl, b_cfg_ng, b_sch_p, b_pcb_p in ng_targets:
                    b_out_dir = (out_dir / b_lbl.lower().replace(" ", "_")) if len(ng_targets) > 1 else out_dir
                    b_out_dir.mkdir(parents=True, exist_ok=True)
                    bsd = run_live_ngspice_emi_suite(b_cfg_ng, b_out_dir, board_name=b_lbl)
                    pm = _verify_ngspice_parts_in_schematic(b_cfg_ng, b_sch_p, b_pcb_p)
                    if pm:
                        bsd["phantom_parts"] = pm
                    per_board_sd.append((b_lbl, bsd))
                    if bsd.get("plot_path"):
                        plot_refs.append((b_lbl, Path(bsd["plot_path"])))
                live_spice_ran = True
                if len(per_board_sd) == 1:
                    sd = per_board_sd[0][1]
                else:
                    # Aggregate worst-case metrics across ALL simulated boards without dropping IL or QP margins
                    sd = dict(per_board_sd[0][1])
                    sd["emi_ac"] = {
                        "dm_il_300khz_db": max(float(x[1].get("emi_ac", {}).get("dm_il_300khz_db", 0.0)) for x in per_board_sd),
                        "dm_il_500khz_db": max(float(x[1].get("emi_ac", {}).get("dm_il_500khz_db", 0.0)) for x in per_board_sd),
                        "dm_il_10mhz_homeplug_db": max(float(x[1].get("emi_ac", {}).get("dm_il_10mhz_homeplug_db", 0.0)) for x in per_board_sd),
                        "cm_il_300khz_db": max(float(x[1].get("emi_ac", {}).get("cm_il_300khz_db", 0.0)) for x in per_board_sd),
                        "cm_il_10mhz_homeplug_db": max(float(x[1].get("emi_ac", {}).get("cm_il_10mhz_homeplug_db", 0.0)) for x in per_board_sd),
                        "middlebrook_margin_db": min(float(x[1].get("emi_ac", {}).get("middlebrook_margin_db", 0.0)) for x in per_board_sd),
                    }
                    sd["cispr32_fft"] = {
                        "min_margin_below_class_b_qp_db": min(float(x[1].get("cispr32_fft", {}).get("min_margin_below_class_b_qp_db", 0.0)) for x in per_board_sd),
                        "min_margin_below_class_b_avg_db": min(float(x[1].get("cispr32_fft", {}).get("min_margin_below_class_b_avg_db", 0.0)) for x in per_board_sd),
                        "homeplug_2_28mhz_filtered_dbuv": max(float(x[1].get("cispr32_fft", {}).get("homeplug_2_28mhz_filtered_dbuv", 0.0)) for x in per_board_sd),
                    }
                    worst_srg = min(per_board_sd, key=lambda x: float(x[1].get("surge_transient", {}).get("headroom_below_75v_v", 999.0)))
                    sd["surge_transient"] = dict(worst_srg[1].get("surge_transient", {}))
                    merged_rails = []
                    for b_lbl, bsd in per_board_sd:
                        for rl in (bsd.get("load_step_and_leak", {}).get("rails") or []):
                            rl_copy = dict(rl)
                            rl_copy["name"] = f"{b_lbl}:{rl['name']}"
                            merged_rails.append(rl_copy)
                    sd["load_step_and_leak"] = {"rails": merged_rails}
                    sd["phantom_parts"] = [f"{b_lbl}: {p}" for b_lbl, bsd in per_board_sd for p in (bsd.get("phantom_parts") or [])]
                    sd["boards"] = {b_lbl: bsd for b_lbl, bsd in per_board_sd}
            except Exception as exc:
                sd = None
                spice_fail_msg = f"Live ngspice simulation failed: {type(exc).__name__}: {exc}"
        elif "ngspice_summary" not in elec:
            spice_fail_msg = "Live ngspice requested (`electronics.ngspice`), but ngspice shared library was not found and no `ngspice_summary` was provided."

    if sd is None and spice_fail_msg is None:
        emi_path = design.resolve_path(elec["ngspice_summary"]) if "ngspice_summary" in elec else None
        if emi_path and emi_path.exists():
            # Enforce 5 s mtime freshness gate against system.yaml / .kicad_sch / .kicad_pcb
            emi_mtime = emi_path.stat().st_mtime
            stale_sources: List[str] = []
            src_cands: List[Path] = []
            if design.manifest_path and Path(design.manifest_path).exists():
                src_cands.append(Path(design.manifest_path))
            for _bn, sp_p, pp_p, _ep, _dp in all_board_srcs:
                if sp_p and sp_p.exists():
                    src_cands.append(sp_p)
                if pp_p and pp_p.exists():
                    src_cands.append(pp_p)
            for sc in src_cands:
                if (sc.stat().st_mtime - emi_mtime) > 5.0:
                    stale_sources.append(sc.name)
            if stale_sources:
                spice_fail_msg = (
                    f"Ingested `ngspice_summary` JSON `{emi_path.name}` is stale (> 5 s older than "
                    f"{', '.join(sorted(set(stale_sources)))}) — re-run live ngspice simulation!"
                )
            else:
                try:
                    sd = json.loads(emi_path.read_text(encoding="utf-8"))
                    if "ngspice_plot" in elec:
                        pp = design.resolve_path(elec["ngspice_plot"])
                        if pp.exists():
                            plot_refs.append((str(elec.get("pcb_name", "PCB")), pp))
                except Exception as exc:
                    spice_fail_msg = f"Failed to parse ngspice_summary JSON `{emi_path.name}`: {type(exc).__name__}: {exc}"

    if spice_fail_msg is not None:
        cards.append(
            GradeCard(
                check_id="elec.conducted_emi_spice",
                title="Conducted EMI, Middlebrook Stability & Surge Transients (ngspice)",
                discipline="emi",
                tier=Tier.T1_LIVE_GEOM,
                status=Status.FAIL,
                summary=f"[LIVE ngspice FAIL] {spice_fail_msg}",
                solver="ngspice.dll_live_suite",
                margin=-1.0,
                confidence_note="Fail-closed: live ngspice execution failure surfaced explicitly (no fallback to stale summary).",
                culprits=[Culprit("ngspice_live_execution", spice_fail_msg, Status.FAIL)],
            )
        )

    if sd is not None:
        emi = sd.get("emi_ac", {})
        fft = sd.get("cispr32_fft", {})
        srg = sd.get("surge_transient", {})
        ls = sd.get("load_step_and_leak", {})

        mb_db = float(emi.get("middlebrook_margin_db", 0.0))
        class_b_avg = float(fft.get("min_margin_below_class_b_avg_db", 0.0))
        plc_filt = float(fft.get("homeplug_2_28mhz_filtered_dbuv", 99.0))
        tvs_headroom = float(srg.get("headroom_below_75v_v", 0.0))
        abs_max_label = float(srg.get("converter_abs_max_v", 75.0))

        culprits_emi: List[Culprit] = []
        for pm_msg in (sd.get("phantom_parts") or []):
            culprits_emi.append(Culprit("EMI_Schematic_Parity", f"Phantom ngspice part: {pm_msg}!", Status.FAIL))
        if mb_db < 6.0:
            culprits_emi.append(Culprit("Input_EMI_Filter", f"Middlebrook stability margin {mb_db:.1f} dB < 6 dB minimum!", Status.FAIL))
        if class_b_avg < 6.0:
            culprits_emi.append(Culprit("Conducted_EMI", f"CISPR 32 Class B AVG margin {class_b_avg:.1f} dB < 6 dB target!", Status.FAIL))
        if tvs_headroom < 5.0:
            culprits_emi.append(Culprit("D1_TVS_Clamp", f"Surge clamp headroom below {abs_max_label:.0f}V abs max is only {tvs_headroom:.2f} V!", Status.MARGINAL if tvs_headroom > 0 else Status.FAIL))

        rails_list = ls.get("rails")
        v5_min = float(ls.get("rail_5v_min_v", 0.0))
        v12_min = float(ls.get("rail_12v_min_v", 0.0))
        v5_lim = float(ls.get("rail_5v_min_limit_v", 4.75))
        v12_lim = float(ls.get("rail_12v_min_limit_v", 11.4))
        if isinstance(rails_list, list) and rails_list and v5_min <= 0.0:
            v5_min = float(rails_list[0].get("v_min_v", 0.0))
        rail_metrics: List[Metric] = []
        if isinstance(rails_list, list) and rails_list:
            for rl in rails_list:
                rn = rl["name"]
                vmin_r = float(rl["v_min_v"])
                vlim_r = float(rl["v_min_limit_v"])
                if vmin_r < vlim_r:
                    sev_r = Status.FAIL if rl.get("critical", True) else Status.WARN
                    culprits_emi.append(Culprit(rn, f"{rn} droops to {vmin_r:.3f} V (< {vlim_r:.2f} V limit)!", sev_r))
                rail_metrics.append(
                    Metric(f"{rn} Step Min", round(vmin_r, 3), "V", f">= {vlim_r:.2f} V", round((vmin_r - vlim_r) / max(vlim_r * 0.05, 0.2), 2), Status.PASS if vmin_r >= vlim_r else Status.FAIL)
                )
        else:
            if v5_min < v5_lim:
                culprits_emi.append(Culprit("5V_Rail_Droop", f"5V rail droops to {v5_min:.3f} V (< {v5_lim:.2f} V brownout floor)!", Status.FAIL))
            if v12_min < v12_lim:
                culprits_emi.append(Culprit("12V_Rail_Droop", f"12V rail droops to {v12_min:.3f} V (< {v12_lim:.2f} V floor)!", Status.WARN))
            rail_metrics = [
                Metric("5V Rail Load-Step Min", round(v5_min, 3), "V", f">= {v5_lim:.2f} V", round((v5_min - v5_lim) / 0.25, 2), Status.PASS if v5_min >= v5_lim else Status.FAIL),
                Metric("12V Rail Load-Step Min", round(v12_min, 3), "V", f">= {v12_lim:.2f} V", round((v12_min - v12_lim) / 0.6, 2), Status.PASS if v12_min >= v12_lim else Status.WARN),
            ]

        has_fail = any(c.severity == Status.FAIL for c in culprits_emi)
        has_marg = any(c.severity in (Status.MARGINAL, Status.WARN) for c in culprits_emi)
        st = Status.FAIL if has_fail else (Status.MARGINAL if has_marg else Status.PASS)

        arts = []
        for b_lbl_p, pr_p in plot_refs:
            if pr_p.exists():
                lbl_art = (
                    f"{b_lbl_p} ngspice EMI, Middlebrook & Transient Report"
                    if len(plot_refs) > 1
                    else "ngspice EMI, Middlebrook & Transient Report"
                )
                arts.append(ArtifactRef(lbl_art, str(pr_p), "image"))

        tag_mode = "LIVE ngspice.dll" if live_spice_ran else "ingested summary"
        cards.append(
            GradeCard(
                check_id="elec.conducted_emi_spice",
                title="Conducted EMI, Middlebrook Stability & Surge Transients (ngspice)",
                discipline="emi",
                tier=Tier.T1_LIVE_GEOM,
                status=st,
                summary=(
                    f"[{tag_mode}] CISPR-32 Class B AVG margin={class_b_avg:+.1f} dB (HF 2-28 MHz={plc_filt:.1f} dBuV), "
                    f"Middlebrook={mb_db:.1f} dB, surge headroom={tvs_headroom:.2f} V, primary rail min={v5_min:.3f} V."
                ),
                solver="ngspice.dll_live_suite" if live_spice_ran else "ngspice.dll_emi_suite",
                margin=round(min(class_b_avg / 6.0 - 1.0, mb_db / 6.0 - 1.0, tvs_headroom / 5.0 - 1.0), 2),
                confidence_note=(
                    "Executed live in-process via KiCad 10 ngspice.dll from system.yaml `electronics.ngspice` parameters."
                    if live_spice_ran
                    else "Ingested pre-run ngspice JSON summary; declare `electronics.ngspice` to run live in-process."
                ),
                metrics=[
                    Metric("CISPR-32 Class B AVG Margin", round(class_b_avg, 1), "dB", ">= 6.0 dB", round(class_b_avg / 6.0 - 1.0, 2), Status.PASS if class_b_avg >= 6 else Status.FAIL),
                    Metric("HF 2-28MHz Filtered", round(plc_filt, 1), "dBµV", "<= 40 dBµV", round((40.0 - plc_filt) / 40.0, 2), Status.PASS if plc_filt <= 40 else Status.WARN),
                    Metric("Middlebrook Stability Margin", round(mb_db, 1), "dB", ">= 6.0 dB", round(mb_db / 6.0 - 1.0, 2), Status.PASS if mb_db >= 6 else Status.FAIL),
                    Metric("Surge TVS Headroom", round(tvs_headroom, 2), "V", ">= 5.0 V", round(tvs_headroom / 5.0 - 1.0, 2), Status.PASS if tvs_headroom >= 5 else Status.MARGINAL),
                    *rail_metrics,
                ],
                culprits=culprits_emi,
                artifacts=arts,
                raw=sd,
            )
        )

    return cards
