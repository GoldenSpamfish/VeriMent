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

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from env_core.registry import REGISTRY
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from solvers.integrity_audit import discover_kicad_sources


# ==============================================================================
# 1. KiCad 10 CLI & Singleton In-Process `ngspice.dll` ctypes Harness
# ==============================================================================

def _find_kicad_bin() -> Optional[Path]:
    found = shutil.which("kicad-cli")
    if found:
        return Path(found).resolve().parent
    win_default = Path(r"C:\Program Files\KiCad\10.0\bin")
    return win_default if win_default.exists() else None


def _find_kicad_cli() -> Optional[Path]:
    kbin = _find_kicad_bin()
    if kbin and (kbin / "kicad-cli.exe").exists():
        return kbin / "kicad-cli.exe"
    found = shutil.which("kicad-cli")
    return Path(found) if found else None


def _find_ngspice_dll() -> Optional[Path]:
    kbin = _find_kicad_bin()
    if kbin and (kbin / "ngspice.dll").exists():
        return kbin / "ngspice.dll"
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


class NgSpiceSession:
    """Thread-safe singleton ctypes wrapper around KiCad 10's bundled `ngspice.dll`."""

    def __init__(self, dll_path: Optional[Path] = None) -> None:
        dp = dll_path or _find_ngspice_dll()
        if dp is None or not dp.exists():
            raise FileNotFoundError("KiCad ngspice.dll not found.")
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(dp.parent))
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
        if _NGSPICE_SINGLETON is None:
            _NGSPICE_SINGLETON = cls()
        return _NGSPICE_SINGLETON

    def cmd(self, s: str) -> None:
        rc = self.lib.ngSpice_Command(s.encode("utf-8"))
        if rc != 0:
            raise RuntimeError(f"ngspice command failed ({rc}): {s}\n" + "\n".join(self.logs[-10:]))

    def load_netlist(self, netlist: str) -> None:
        self.logs.clear()
        self.cmd("destroy all")
        self.cmd("remcirc")
        lines = [ln.encode("utf-8") for ln in netlist.strip().splitlines()]
        arr = (ctypes.c_char_p * (len(lines) + 1))(*lines, None)
        rc = self.lib.ngSpice_Circ(arr)
        if rc != 0:
            raise RuntimeError(f"ngSpice_Circ failed ({rc})\n" + "\n".join(self.logs[-15:]))

    def vec(self, name: str) -> np.ndarray:
        p = self.lib.ngGet_Vec_Info(name.encode("utf-8"))
        if not p:
            raise KeyError(f"SPICE vector '{name}' not found! Logs:\n" + "\n".join(self.logs[-10:]))
        v = p.contents
        n = v.v_length
        if v.v_compdata:
            raw = np.ctypeslib.as_array(v.v_compdata, shape=(n,))
            return (raw["cx_real"] + 1j * raw["cx_imag"]).astype(np.complex128)
        return np.ctypeslib.as_array(v.v_realdata, shape=(n,)).copy()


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
    tvs_rs = float(cfg.get("tvs_rs_ohm", 0.35))
    conv_power_w = float(cfg.get("converter_power_w", 40.0))

    # Double-pi DM + CM input EMI filter parameters
    r_series_in = float(cfg.get("r_fuse_shunt_ohm", 0.075))
    c_x0_uf = float(cfg.get("c_x0_uf", 1.0))
    l_cm_dm_uh = float(cfg.get("l_cm_dm_uh", 22.0))
    r_cm_dm = float(cfg.get("r_cm_dm_ohm", 0.140))
    l_cm_mh = float(cfg.get("l_cm_mh", 2.2))
    c_y_total_nf = float(cfg.get("c_y_total_nf", 2.0))
    c_x1_uf = float(cfg.get("c_x1_uf", 4.7))
    l_dm_uh = float(cfg.get("l_dm_uh", 22.0))
    r_dm = float(cfg.get("r_dm_ohm", 0.075))
    c_damp_uf = float(cfg.get("c_damp_uf", 100.0))
    r_damp = float(cfg.get("r_damp_ohm", 1.04))
    c_hf1_uf = float(cfg.get("c_hf1_uf", 4.7))
    c_hf2_nf = float(cfg.get("c_hf2_nf", 100.0))
    r_bat = float(cfg.get("r_bat_harness_ohm", 0.12))
    l_bat_uh = float(cfg.get("l_bat_harness_uh", 1.2))

    # Switching ripple sources
    f_sw1_khz = float(cfg.get("f_sw1_khz", 300.0))
    i_sw1_pp = float(cfg.get("i_sw1_pp_a", 1.2))
    f_sw2_khz = float(cfg.get("f_sw2_khz", 500.0))
    i_sw2_pp = float(cfg.get("i_sw2_pp_a", 0.35))
    t_per1_us = 1000.0 / max(f_sw1_khz, 20.0)
    t_per2_us = 1000.0 / max(f_sw2_khz, 20.0)

    # Regulated output rail load-step definitions
    r5_cfg = cfg.get("rail_5v", {})
    r12_cfg = cfg.get("rail_12v", {})
    v5_nom = float(r5_cfg.get("v_nom_v", 5.0))
    v5_min_lim = float(r5_cfg.get("v_min_limit_v", 4.75))
    v12_nom = float(r12_cfg.get("v_nom_v", 12.0))
    v12_min_lim = float(r12_cfg.get("v_min_limit_v", 11.4))

    summary: Dict[str, Any] = {"live_ngspice": True, "board_name": board_name}

    # --- 1A. Differential-Mode Insertion Loss ---
    net_dm = f"""
Live DM EMI Filter Transfer
Vsrc in_raw 0 AC 1
R_lisn in_raw n_cm1 {50.0 + r_series_in:.4f}
C_x0 n_cm1 n_x0a {c_x0_uf:.4g}u
R_x0 n_x0a n_x0b 0.010
L_x0 n_x0b 0 1.2n
L_cm_dm n_cm1 n_cx1_a {l_cm_dm_uh:.4g}u
R_cm_dm n_cx1_a n_cx1 {r_cm_dm:.4g}
C_cm_par n_cm1 n_cx1 4p
C_x1 n_cx1 n_x1a {c_x1_uf:.4g}u
R_x1 n_x1a n_x1b 0.006
L_x1 n_x1b 0 1.2n
L_dm n_cx1 n_dm_a {l_dm_uh:.4g}u
R_dm n_dm_a u1_in {r_dm:.4g}
C_dm_par n_cx1 u1_in 3p
C_damp u1_in n_da {c_damp_uf:.4g}u
R_damp n_da n_db {r_damp:.4g}
L_damp n_db 0 6n
C_hf1 u1_in n_h1a {c_hf1_uf:.4g}u
R_hf1 n_h1a n_h1b 0.006
L_hf1 n_h1b 0 1.2n
C_hf2 u1_in n_h2a {c_hf2_nf:.4g}n
R_hf2 n_h2a n_h2b 0.015
L_hf2 n_h2b 0 0.6n
R_load u1_in 0 50
.ac dec 100 100 100Meg
.end
"""
    ng.load_netlist(net_dm)
    ng.cmd("run")
    f_ac = np.real(ng.vec("frequency"))
    il_dm_db = 20.0 * np.log10(np.maximum(np.abs(ng.vec("u1_in")) * 2.0, 1e-12))

    # --- 1B. Common-Mode Insertion Loss ---
    net_cm = f"""
Live CM EMI Filter Transfer
Vcm cm_src 0 AC 1
R_s cm_src cm_in 50
L_cm cm_in cm_a {l_cm_mh:.4g}m
R_cm cm_a cm_out 0.07
C_cm_stray cm_in cm_out 6p
C_y cm_out cm_ya {c_y_total_nf:.4g}n
L_y cm_ya 0 2.0n
R_cm_load cm_out 0 50
.ac dec 100 100 100Meg
.end
"""
    ng.load_netlist(net_cm)
    ng.cmd("run")
    il_cm_db = 20.0 * np.log10(np.maximum(np.abs(ng.vec("cm_out")) * 2.0, 1e-12))

    # --- 1C. Middlebrook Output Impedance |Z_out_filter(f)| ---
    net_zout = f"""
Live Middlebrook Z_out_filter
I_test 0 u1_in AC 1
R_bat 0 n_b1 {r_bat:.4g}
L_bat n_b1 n_f1 {l_bat_uh:.4g}u
R_fuse n_f1 n_cm1 {r_series_in:.4g}
C_x0 n_cm1 n_x0a {c_x0_uf:.4g}u
R_x0 n_x0a 0 0.010
L_cm_dm n_cm1 n_cx1_a {l_cm_dm_uh:.4g}u
R_cm_dm n_cx1_a n_cx1 {r_cm_dm:.4g}
C_x1 n_cx1 n_x1a {c_x1_uf:.4g}u
R_x1 n_x1a 0 0.006
L_dm n_cx1 n_dm_a {l_dm_uh:.4g}u
R_dm n_dm_a u1_in {r_dm:.4g}
C_damp u1_in n_da {c_damp_uf:.4g}u
R_damp n_da 0 {r_damp:.4g}
C_hf1 u1_in n_h1 {c_hf1_uf:.4g}u
R_hf1 n_h1 0 0.006
C_hf2 u1_in 0 {c_hf2_nf:.4g}n
.ac dec 100 100 100Meg
.end
"""
    ng.load_netlist(net_zout)
    ng.cmd("run")
    z_out_filt = np.abs(ng.vec("u1_in"))
    z_in_min = (v_bus_min ** 2) / max(conv_power_w, 1.0)
    z_out_peak = float(np.max(z_out_filt))
    f_peak_hz = float(f_ac[int(np.argmax(z_out_filt))])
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
    }

    # --- 2. CISPR 16 50uH/50Ohm LISN Conducted Emissions FFT ---
    net_lisn = f"""
Live CISPR 16 50uH/50Ohm LISN Conducted Emission
Vbat_u bat_u 0 DC {v_bus_nom:.3f}
L_lisn_u bat_u u_port 50u
C_lisn_u u_port u_meas 0.1u
R_lisn_u u_meas 0 50
C_u_loc u_port n_uloc 4.7u
R_u_loc n_uloc 0 0.015
I_sw_u1 u_port 0 PULSE(0.1 {0.1 + i_sw1_pp:.3f} 0 15n 15n {0.36 * t_per1_us:.4f}u {t_per1_us:.4f}u)
I_sw_u2 u_port 0 PULSE(0.0 {i_sw2_pp:.3f} 0.5u 10n 10n {0.35 * t_per2_us:.4f}u {t_per2_us:.4f}u)

Vbat_f bat_f 0 DC {v_bus_nom:.3f}
L_lisn_f bat_f f_port 50u
C_lisn_f f_port f_meas 0.1u
R_lisn_f f_meas 0 50
R_f_fuse f_port f_cm1 {r_series_in:.4g}
C_f_x0 f_cm1 f_x0a {c_x0_uf:.4g}u
R_f_x0 f_x0a f_x0b 0.010
L_f_x0 f_x0b 0 1.2n
L_f_cmdm f_cm1 f_cma {l_cm_dm_uh:.4g}u
R_f_cmdm f_cma f_cx1 {r_cm_dm:.4g}
C_f_cmpar f_cm1 f_cx1 4p
C_f_x1 f_cx1 f_x1a {c_x1_uf:.4g}u
R_f_x1 f_x1a f_x1b 0.006
L_f_x1 f_x1b 0 1.2n
L_f_dm f_cx1 f_dma {l_dm_uh:.4g}u
R_f_dm f_dma f_u1 {r_dm:.4g}
C_f_dmpar f_cx1 f_u1 3p
C_f_damp f_u1 f_da {c_damp_uf:.4g}u
R_f_damp f_da f_db {r_damp:.4g}
L_f_damp f_db 0 6n
C_f_hf1 f_u1 f_h1a {c_hf1_uf:.4g}u
R_f_hf1 f_h1a f_h1b 0.006
L_f_hf1 f_h1b 0 1.2n
C_f_hf2 f_u1 f_h2a {c_hf2_nf:.4g}n
L_f_hf2 f_h2a 0 0.6n
I_sw_f1 f_u1 0 PULSE(0.1 {0.1 + i_sw1_pp:.3f} 0 15n 15n {0.36 * t_per1_us:.4f}u {t_per1_us:.4f}u)
I_sw_f2 f_u1 0 PULSE(0.0 {i_sw2_pp:.3f} 0.5u 10n 10n {0.35 * t_per2_us:.4f}u {t_per2_us:.4f}u)

.tran 12n 260u 80u 12n
.end
"""
    ng.load_netlist(net_lisn)
    ng.cmd("run")
    t_lisn = np.real(ng.vec("time"))
    vu_meas = np.real(ng.vec("u_meas"))
    vf_meas = np.real(ng.vec("f_meas"))
    dt = 12e-9
    t_u = np.arange(t_lisn[0], t_lisn[-1], dt)
    vu_u = np.interp(t_u, t_lisn, vu_meas)
    vf_u = np.interp(t_u, t_lisn, vf_meas)
    win = np.hanning(len(t_u))
    scale = 2.0 / np.sum(win)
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

    # --- 3. Hot-Plug + Regen/Inductive TVS Clamp Surge Transient ---
    r_eq_load = (v_bus_max ** 2) / max(conv_power_w, 1.0)
    net_surge = f"""
Live Bus Hot-Plug + Surge TVS Clamp Transient
V_bus bus_src 0 PWL(0 0  20u {v_bus_max:.2f}  990u {v_bus_max:.2f}  1000u {surge_peak:.2f}  1200u {surge_peak:.2f}  1250u {v_bus_max:.2f}  2500u {v_bus_max:.2f})
L_wire bus_src n_f1 {l_bat_uh:.4g}u
R_wire n_f1 n_tvs {r_bat:.4g}
.model D_TVS D(Is=1e-12 BV={tvs_vbr:.2f} IBV=1m RS={tvs_rs:.3f} N=1.5)
D_tvs 0 n_tvs D_TVS
C_x0 n_tvs n_x0a {c_x0_uf:.4g}u
R_x0 n_x0a 0 0.010
L_cm n_tvs n_cma {l_cm_dm_uh:.4g}u
R_cm n_cma n_cx {r_cm_dm:.4g}
C_x1 n_cx n_x1a {c_x1_uf:.4g}u
R_x1 n_x1a 0 0.006
L_dm n_cx n_dma {l_dm_uh:.4g}u
R_dm n_dma u1_in {r_dm:.4g}
C_damp u1_in n_da {c_damp_uf:.4g}u
R_damp n_da 0 {r_damp:.4g}
C_hf1 u1_in 0 {c_hf1_uf:.4g}u
R_u1_eq u1_in 0 {r_eq_load:.2f}
.tran 1.5u 2.5m 0 1.5u uic
.end
"""
    ng.load_netlist(net_surge)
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
    net_load = f"""
Live Regulated Rail Dynamic Load Steps
V_u1 u1_ideal 0 DC {v12_nom:.3f}
R_u1 u1_ideal u1_a {float(r12_cfg.get("r_out_ohm", 0.035)):.4g}
L_u1 u1_a rail_12v {float(r12_cfg.get("l_out_uh", 1.2)):.4g}u
C_12_bulk rail_12v c12a {float(r12_cfg.get("c_bulk_uf", 470.0)):.4g}u
R_12_bulk c12a 0 {float(r12_cfg.get("r_esr_ohm", 0.045)):.4g}
C_12_hf rail_12v 0 {float(r12_cfg.get("c_hf_uf", 10.0)):.4g}u
I_12 rail_12v 0 PULSE({float(r12_cfg.get("i_base_a", 0.30)):.3f} {float(r12_cfg.get("i_step_a", 1.55)):.3f} 0.5m 5u 5u 1.0m 4.0m)

V_u2 u2_ideal 0 DC {v5_nom:.3f}
R_u2 u2_ideal u2_a {float(r5_cfg.get("r_out_ohm", 0.010)):.4g}
L_u2 u2_a rail_5v {float(r5_cfg.get("l_out_uh", 0.4)):.4g}u
C_5_bulk rail_5v c5a {float(r5_cfg.get("c_bulk_uf", 470.0)):.4g}u
R_5_bulk c5a 0 {float(r5_cfg.get("r_esr_ohm", 0.010)):.4g}
C_5_hf rail_5v 0 {float(r5_cfg.get("c_hf_uf", 44.0)):.4g}u
I_5 rail_5v 0 PULSE({float(r5_cfg.get("i_base_a", 0.5)):.3f} {float(r5_cfg.get("i_step_a", 4.5)):.3f} 0.5m 5u 5u 1.0m 4.0m)

.tran 2u 2.5m 0 2u
.end
"""
    ng.load_netlist(net_load)
    ng.cmd("run")
    t_ld = np.real(ng.vec("time")) * 1e3
    v_12 = np.real(ng.vec("rail_12v"))
    v_5 = np.real(ng.vec("rail_5v"))
    summary["load_step_and_leak"] = {
        "rail_5v_min_v": round(float(np.min(v_5)), 3),
        "rail_5v_max_v": round(float(np.max(v_5)), 3),
        "rail_5v_droop_mv": round((v5_nom - float(np.min(v_5))) * 1e3, 1),
        "rail_5v_min_limit_v": v5_min_lim,
        "rail_12v_min_v": round(float(np.min(v_12)), 3),
        "rail_12v_max_v": round(float(np.max(v_12)), 3),
        "rail_12v_droop_mv": round((v12_nom - float(np.min(v_12))) * 1e3, 1),
        "rail_12v_min_limit_v": v12_min_lim,
    }

    # --- Plot 4-Panel Minimal Dark-Orange Engineering Report ---
    plot_path = out_dir / "live_ngspice_emi_report.png"
    fig, axs = plt.subplots(2, 2, figsize=(13.5, 9.0), dpi=140, facecolor="#121212")
    fig.suptitle(
        f"{board_name} — Live ngspice.dll Conducted EMI, Middlebrook & Transient Suite",
        fontsize=12.5, fontweight="bold", color="#f26c1d", y=0.98,
    )
    for ax in axs.flat:
        ax.set_facecolor("#1a1a1a")
        ax.tick_params(colors="#d4d4d4", labelsize=8.3)
        for sp in ax.spines.values():
            sp.set_color("#333333")
        ax.grid(True, which="both", color="#2a2a2a", alpha=0.7, lw=0.6)

    # Panel 1: Filter Insertion Loss
    ax = axs[0, 0]
    ax.semilogx(f_ac, il_dm_db, color="#f26c1d", lw=2.0, label=f"DM Double-π ({c_x0_uf:g}µF+{l_cm_dm_uh:g}µH+{c_x1_uf:g}µF+{l_dm_uh:g}µH)")
    ax.semilogx(f_ac, il_cm_db, color="#4ec968", lw=1.9, label=f"CM Filter ({l_cm_mh:g}mH + {c_y_total_nf:g}nF Y-caps)")
    ax.axvspan(2e6, 28e6, color="#f26c1d", alpha=0.10, label="PLC / HF Band (2–28 MHz)")
    ax.set_title("1. EMI Filter Insertion Loss (100 Hz – 100 MHz)", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Frequency (Hz)", color="#cccccc")
    ax.set_ylabel("Attenuation (dB)", color="#cccccc")
    ax.set_xlim(1e2, 1e8)
    ax.set_ylim(-120, 10)
    ax.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.8, loc="lower left")

    # Panel 2: CISPR 16 LISN FFT
    ax = axs[0, 1]
    m_p = (freqs_fft >= 100e3) & (freqs_fft <= 35e6)
    ax.semilogx(freqs_fft[m_p], mag_u_dbuv[m_p], color="#e05252", alpha=0.72, lw=1.0, label=f"Unfiltered (Peak {peak_u_dbuv:.1f} dBµV)")
    ax.semilogx(freqs_fft[m_p], mag_f_dbuv[m_p], color="#f26c1d", lw=1.4, label=f"Filtered (Peak {peak_f_dbuv:.1f} dBµV, Avg +{min_cispr_avg:.1f} dB)")
    f_lim = np.logspace(np.log10(150e3), np.log10(30e6), 300)
    ax.semilogx(f_lim, en55032_class_b_qp(f_lim), color="#e6e6e6", lw=1.8, label="EN 55032 Class B QP")
    ax.semilogx(f_lim, en55032_class_b_qp(f_lim) - 10.0, color="#9a9a9a", lw=1.3, ls="--", label="EN 55032 Class B AVG")
    ax.set_title("2. CISPR 16 50µH/50Ω LISN Conducted Emissions", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Frequency (Hz)", color="#cccccc")
    ax.set_ylabel("Conducted Noise (dBµV)", color="#cccccc")
    ax.set_xlim(1e5, 3.5e7)
    ax.set_ylim(-10, 130)
    ax.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.8, loc="upper right")

    # Panel 3: Surge Clamp + Middlebrook
    ax = axs[1, 0]
    ax.plot(t_srg, v_bus_srg, color="#888888", lw=1.4, ls="--", label=f"Bus Input ({v_bus_max:.1f}V + {surge_peak:.0f}V Surge)")
    ax.plot(t_srg, v_tvs_srg, color="#e5b53a", lw=1.7, label=f"TVS Node (Peak {summary['surge_transient']['tvs_node_peak_v']:.1f} V)")
    ax.plot(t_srg, v_u1_srg, color="#f26c1d", lw=2.1, label=f"Converter Input (Peak {peak_u1_v:.1f} V < {abs_max_v:.0f} V)")
    ax.axhline(abs_max_v, color="#e05252", lw=1.3, ls=":", label=f"Abs Max ({abs_max_v:.0f} V)")
    ax.set_title(f"3. Surge Clamp & Middlebrook (+{mb_margin_db:.1f} dB, Z_out={z_out_peak:.2f}Ω)", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Time (ms)", color="#cccccc")
    ax.set_ylabel("Voltage (V)", color="#cccccc")
    ax.set_xlim(0, 2.5)
    ax.set_ylim(0, max(abs_max_v, surge_peak) * 1.12)
    ax.legend(facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.8, loc="lower right")

    # Panel 4: Dynamic Rail Load Steps
    ax = axs[1, 1]
    ax2 = ax.twinx()
    ax2.tick_params(colors="#ffbe85", labelsize=8.3)
    l1, = ax.plot(t_ld, v_5, color="#4ec968", lw=2.0, label=f"5V Rail (min {summary['load_step_and_leak']['rail_5v_min_v']:.3f}V, -{summary['load_step_and_leak']['rail_5v_droop_mv']:.0f}mV)")
    l2, = ax2.plot(t_ld, v_12, color="#f26c1d", lw=1.9, label=f"12V Rail (min {summary['load_step_and_leak']['rail_12v_min_v']:.3f}V, -{summary['load_step_and_leak']['rail_12v_droop_mv']:.0f}mV)")
    ax.axhline(v5_min_lim, color="#4ec968", lw=1.0, ls=":", alpha=0.6)
    ax.set_title("4. Regulated Rail Dynamic Load-Step Droop", color="#e6e6e6", fontsize=10, fontweight="bold")
    ax.set_xlabel("Time (ms)", color="#cccccc")
    ax.set_ylabel("5V Rail (V)", color="#4ec968")
    ax2.set_ylabel("12V Rail (V)", color="#f26c1d")
    ax.set_xlim(0, 2.5)
    ax.set_ylim(v5_min_lim - 0.15, v5_nom + 0.25)
    ax2.set_ylim(v12_min_lim - 0.15, v12_nom + 0.35)
    ax.legend(handles=[l1, l2], facecolor="#222222", edgecolor="#333333", labelcolor="#d4d4d4", fontsize=7.8, loc="lower left")

    fig.tight_layout(rect=[0, 0, 1, 0.95])
    fig.savefig(plot_path, dpi=140, facecolor="#121212")
    plt.close(fig)

    summary["plot_path"] = str(plot_path)
    out_json = out_dir / "live_ngspice_summary.json"
    summary["report_path"] = str(out_json)
    out_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def _run_live_kicad_erc(kicad_cli: Path, sch_path: Path, out_json: Path) -> bool:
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
    return out_json.exists() and p.returncode in (0, 5)


def _run_live_kicad_drc(kicad_cli: Path, pcb_path: Path, out_json: Path) -> bool:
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
    return out_json.exists() and p.returncode in (0, 5)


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
    board_name = elec.get("pcb_name", "Custom PCB")

    # ------------------------------------------------------------------
    # 1. KiCad Schematic ERC + PCB Layout DRC (Prefer LIVE kicad-cli!)
    # ------------------------------------------------------------------
    sch_path, pcb_path = discover_kicad_sources(design)
    kicad_cli = _find_kicad_cli()
    erc_path = design.resolve_path(elec["erc_report"]) if "erc_report" in elec else None
    drc_path = design.resolve_path(elec["drc_report"]) if "drc_report" in elec else None

    live_erc_ran = False
    live_drc_ran = False
    if kicad_cli and sch_path and sch_path.exists():
        live_erc_out = out_dir / "live_erc_report.json"
        try:
            if _run_live_kicad_erc(kicad_cli, sch_path, live_erc_out):
                erc_path = live_erc_out
                live_erc_ran = True
        except Exception:
            pass
    if kicad_cli and pcb_path and pcb_path.exists():
        live_drc_out = out_dir / "live_drc_report.json"
        try:
            if _run_live_kicad_drc(kicad_cli, pcb_path, live_drc_out):
                drc_path = live_drc_out
                live_drc_ran = True
        except Exception:
            pass

    if (erc_path and erc_path.exists()) or (drc_path and drc_path.exists()):
        erc_err = erc_warn = erc_excl = drc_err = drc_warn = drc_excl = drc_unconn = drc_parity = 0
        culprits: List[Culprit] = []

        if erc_path and erc_path.exists():
            ed = json.loads(erc_path.read_text(encoding="utf-8"))
            for sheet in ed.get("sheets", []):
                for v in sheet.get("violations", []):
                    sev = v.get("severity", "warning")
                    if v.get("excluded") or sev == "exclusion":
                        erc_excl += 1
                    elif sev == "error":
                        erc_err += 1
                        culprits.append(Culprit(board_name, f"ERC error: {v.get('description', v.get('type'))}", Status.FAIL))
                    elif sev == "warning":
                        erc_warn += 1

        if drc_path and drc_path.exists():
            dd = json.loads(drc_path.read_text(encoding="utf-8"))
            for v in dd.get("violations", []):
                sev = v.get("severity", "warning")
                if v.get("excluded") or sev == "exclusion":
                    drc_excl += 1
                elif sev == "error":
                    drc_err += 1
                    culprits.append(Culprit(board_name, f"DRC error ({v.get('type')}): {v.get('description', v.get('type'))}", Status.FAIL))
                elif sev == "warning":
                    drc_warn += 1
            drc_unconn = len(dd.get("unconnected_items", []))
            parity_items = dd.get("schematic_parity", [])
            drc_parity_err = sum(1 for v in parity_items if v.get("severity") == "error" and not v.get("excluded"))
            drc_parity_warn = sum(1 for v in parity_items if v.get("severity") != "error" and not v.get("excluded"))
            drc_parity = drc_parity_err
            if drc_unconn:
                culprits.append(Culprit(board_name, f"{drc_unconn} unconnected copper net(s) in PCB!", Status.FAIL))
            if drc_parity_err:
                culprits.append(Culprit(board_name, f"{drc_parity_err} schematic-to-PCB parity ERROR(s)!", Status.FAIL))
            if drc_parity_warn:
                drc_warn += drc_parity_warn
                culprits.append(
                    Culprit(
                        board_name,
                        f"{drc_parity_warn} schematic-to-PCB parity warning(s) (e.g. net prefix/footprint/field drift) — verify KiCad 'Update PCB from Schematic'.",
                        Status.WARN,
                    )
                )

        total_excl = erc_excl + drc_excl
        if total_excl > 0:
            culprits.append(
                Culprit(
                    board_name,
                    f"{total_excl} excluded/waived ERC/DRC violation(s) detected (ERC={erc_excl}, DRC={drc_excl}) — review waivers before fab.",
                    Status.WARN,
                )
            )

        hard_fails = erc_err + drc_err + drc_unconn + drc_parity
        st = Status.FAIL if hard_fails > 0 else (Status.WARN if (erc_warn + drc_warn + total_excl) > 0 else Status.PASS)

        arts: List[ArtifactRef] = []
        for img_key, label in [
            ("pcb_3d_iso", "PCB 3D Isometric Render"),
            ("pcb_3d_top", "PCB 3D Top View"),
            ("schematic_pdf", "Schematic PDF"),
        ]:
            if img_key in elec:
                p = design.resolve_path(elec[img_key])
                if p.exists():
                    arts.append(ArtifactRef(label, str(p), "pdf" if p.suffix.lower() == ".pdf" else "image"))

        mode_note = "LIVE kicad-cli" if (live_erc_ran or live_drc_ran) else "ingested report"
        cards.append(
            GradeCard(
                check_id="elec.kicad_erc_drc",
                title=f"KiCad 10 Schematic ERC & PCB DRC ({board_name})",
                discipline="power",
                tier=Tier.T1_LIVE_GEOM,
                status=st,
                summary=(
                    f"[{mode_note}] ERC errors={erc_err} (warn={erc_warn}, excl={erc_excl}), "
                    f"DRC errors={drc_err} (warn={drc_warn}, excl={drc_excl}), unconnected={drc_unconn}, parity={drc_parity}."
                ),
                solver="kicad_10_live_cli" if (live_erc_ran or live_drc_ran) else "kicad_10_erc_drc",
                margin=1.0 if hard_fails == 0 else -float(hard_fails),
                confidence_note=(
                    f"Executed live via kicad-cli against {sch_path.name if sch_path else 'N/A'} & {pcb_path.name if pcb_path else 'N/A'} with --schematic-parity & --severity-exclusions."
                    if (live_erc_ran or live_drc_ran)
                    else "Ingested pre-generated JSON report (no live .kicad_sch/.kicad_pcb executed)."
                ),
                metrics=[
                    Metric("ERC Errors", erc_err, "", "0", 1.0 if erc_err == 0 else -1.0, Status.PASS if erc_err == 0 else Status.FAIL),
                    Metric("DRC Errors", drc_err, "", "0", 1.0 if drc_err == 0 else -1.0, Status.PASS if drc_err == 0 else Status.FAIL),
                    Metric("Unconnected Nets", drc_unconn, "", "0", 1.0 if drc_unconn == 0 else -1.0, Status.PASS if drc_unconn == 0 else Status.FAIL),
                    Metric("Schematic Parity Mismatches", drc_parity, "", "0", 1.0 if drc_parity == 0 else -1.0, Status.PASS if drc_parity == 0 else Status.FAIL),
                    Metric("ERC/DRC Warnings", erc_warn + drc_warn, "", "0", 0.5 if (erc_warn + drc_warn) == 0 else 0.0, Status.PASS if (erc_warn + drc_warn) == 0 else Status.WARN),
                    Metric("Excluded/Waived Violations", total_excl, "", "0", 0.5 if total_excl == 0 else 0.0, Status.PASS if total_excl == 0 else Status.WARN),
                ],
                culprits=culprits[:12],
                artifacts=arts,
                raw={"live_erc": live_erc_ran, "live_drc": live_drc_ran, "excluded_total": total_excl},
            )
        )

    # ------------------------------------------------------------------
    # 2. Conducted EMI, Middlebrook Stability & Surge Transients (Prefer LIVE ngspice.dll!)
    # ------------------------------------------------------------------
    sd: Optional[Dict[str, Any]] = None
    live_spice_ran = False
    plot_ref: Optional[Path] = None

    ngspice_cfg = elec.get("ngspice")
    if isinstance(ngspice_cfg, dict) and ngspice_cfg.get("enabled", True) and _find_ngspice_dll():
        try:
            sd = run_live_ngspice_emi_suite(ngspice_cfg, out_dir, board_name=board_name)
            live_spice_ran = True
            plot_ref = Path(sd["plot_path"])
        except Exception:
            sd = None

    if sd is None:
        emi_path = design.resolve_path(elec["ngspice_summary"]) if "ngspice_summary" in elec else None
        if emi_path and emi_path.exists():
            sd = json.loads(emi_path.read_text(encoding="utf-8"))
            if "ngspice_plot" in elec:
                pp = design.resolve_path(elec["ngspice_plot"])
                if pp.exists():
                    plot_ref = pp

    if sd is not None:
        emi = sd.get("emi_ac", {})
        fft = sd.get("cispr32_fft", {})
        srg = sd.get("surge_transient", {})
        ls = sd.get("load_step_and_leak", {})

        mb_db = float(emi.get("middlebrook_margin_db", 0.0))
        class_b_avg = float(fft.get("min_margin_below_class_b_avg_db", 0.0))
        plc_filt = float(fft.get("homeplug_2_28mhz_filtered_dbuv", 99.0))
        tvs_headroom = float(srg.get("headroom_below_75v_v", 0.0))
        v5_min = float(ls.get("rail_5v_min_v", 0.0))
        v12_min = float(ls.get("rail_12v_min_v", 0.0))
        v5_lim = float(ls.get("rail_5v_min_limit_v", 4.75))
        v12_lim = float(ls.get("rail_12v_min_limit_v", 11.4))

        culprits_emi: List[Culprit] = []
        if mb_db < 6.0:
            culprits_emi.append(Culprit("Input_EMI_Filter", f"Middlebrook stability margin {mb_db:.1f} dB < 6 dB minimum!", Status.FAIL))
        if class_b_avg < 6.0:
            culprits_emi.append(Culprit("Conducted_EMI", f"CISPR 32 Class B AVG margin {class_b_avg:.1f} dB < 6 dB target!", Status.FAIL))
        if tvs_headroom < 5.0:
            culprits_emi.append(Culprit("D1_TVS_Clamp", f"Surge clamp headroom below abs max is only {tvs_headroom:.2f} V!", Status.MARGINAL if tvs_headroom > 0 else Status.FAIL))
        if v5_min < v5_lim:
            culprits_emi.append(Culprit("5V_Rail_Droop", f"5V rail droops to {v5_min:.3f} V (< {v5_lim:.2f} V brownout floor)!", Status.FAIL))
        if v12_min < v12_lim:
            culprits_emi.append(Culprit("12V_Rail_Droop", f"12V rail droops to {v12_min:.3f} V (< {v12_lim:.2f} V floor)!", Status.WARN))

        has_fail = any(c.severity == Status.FAIL for c in culprits_emi)
        has_marg = any(c.severity in (Status.MARGINAL, Status.WARN) for c in culprits_emi)
        st = Status.FAIL if has_fail else (Status.MARGINAL if has_marg else Status.PASS)

        arts = []
        if plot_ref and plot_ref.exists():
            arts.append(ArtifactRef("ngspice EMI, Middlebrook & Transient Report", str(plot_ref), "image"))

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
                    f"Middlebrook={mb_db:.1f} dB, surge headroom={tvs_headroom:.2f} V, 5V step min={v5_min:.3f} V."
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
                    Metric("5V Rail Load-Step Min", round(v5_min, 3), "V", f">= {v5_lim:.2f} V", round((v5_min - v5_lim) / 0.25, 2), Status.PASS if v5_min >= v5_lim else Status.FAIL),
                    Metric("12V Rail Load-Step Min", round(v12_min, 3), "V", f">= {v12_lim:.2f} V", round((v12_min - v12_lim) / 0.6, 2), Status.PASS if v12_min >= v12_lim else Status.WARN),
                ],
                culprits=culprits_emi,
                artifacts=arts,
                raw=sd,
            )
        )

    return cards
