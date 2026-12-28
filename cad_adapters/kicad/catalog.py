"""Curated Zero-KiCad PCB Parts, Footprints, Symbols & Connectors Library.

Provides 65+ datasheet-accurate PCB footprints, schematic symbols, connector
family mappings (linked directly to `env_core/connectors.py` family IDs),
JLCPCB/PCBWay CPL rotation offsets, and pin-by-name metadata so boards can be
authored, checked, routed, rendered, and exported 100% standalone offline on
Windows, macOS, and Linux — with zero KiCad installation required.

Also integrates seamlessly as a lookup/alias & offline fallback layer for
`libraries.py`, `schematic.py`, `pcb_builder.py`, `board_writer.py`, and
`board_model.py` when KiCad libraries ARE installed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union


@dataclass(frozen=True)
class CatalogPart:
    """Single curated PCB part definition binding symbol, footprint, connector family & fab metadata."""

    id: str
    category: str                               # "connector" | "passive" | "discrete" | "ic" | "mechanical"
    description: str
    symbol_id: str
    footprint_id: str
    pin_count: int = 2
    pin_names: Dict[str, str] = field(default_factory=dict)
    connector_family: Optional[str] = None      # Canonical family ID aligned with env_core/connectors.py
    pitch_mm: float = 0.0
    rated_amps: Optional[float] = None
    rated_volts: Optional[float] = None
    gauge_awg: Optional[Tuple[int, int]] = None
    mating_part: str = ""
    height_mm: float = 2.0
    jlcpcb_rot_offset: float = 0.0
    default_mpn: str = ""
    default_lcsc: str = ""
    aliases: Tuple[str, ...] = ()


# ==============================================================================
# S-Expression Primitive Builders (Valid KiCad 7/8/9/10 `.kicad_mod` & `.kicad_sym`)
# ==============================================================================

def _f(v: float) -> str:
    s = f"{float(v):.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _fp_rect_lines(x0: float, y0: float, x1: float, y1: float, layer: str, width: float = 0.1) -> List[str]:
    pts = ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0))
    return [
        f'\t(fp_line (start {_f(a)} {_f(b)}) (end {_f(c)} {_f(d)}) (stroke (width {_f(width)}) (type solid)) (layer "{layer}"))'
        for a, b, c, d in pts
    ]


def _fp_circle(cx: float, cy: float, r: float, layer: str, width: float = 0.12) -> str:
    return f'\t(fp_circle (center {_f(cx)} {_f(cy)}) (end {_f(cx + r)} {_f(cy)}) (stroke (width {_f(width)}) (type solid)) (fill none) (layer "{layer}"))'


def _fp_header(name: str, descr: str, tags: str, attrs: Sequence[str], ref_y: float = -2.0, val_y: float = 2.0) -> List[str]:
    attr_s = " ".join(attrs)
    return [
        f'(footprint "{name}" (version 20221018) (generator veriment_catalog)',
        '\t(layer "F.Cu")',
        f'\t(descr "{descr}")',
        f'\t(tags "{tags}")',
        f'\t(attr {attr_s})' if attr_s else "",
        f'\t(fp_text reference "REF**" (at 0 {_f(ref_y)}) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))',
        f'\t(fp_text value "{name}" (at 0 {_f(val_y)}) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))',
    ]


def _smd_pad(num: str, x: float, y: float, w: float, h: float, shape: str = "roundrect", rratio: float = 0.25, rot: float = 0.0) -> str:
    at = f"{_f(x)} {_f(y)}" + (f" {_f(rot)}" if abs(rot) > 1e-6 else "")
    rr = f" (roundrect_rratio {_f(rratio)})" if shape == "roundrect" else ""
    return f'\t(pad "{num}" smd {shape} (at {at}) (size {_f(w)} {_f(h)}) (layers "F.Cu" "F.Paste" "F.Mask"){rr})'


def _tht_pad(
    num: str,
    x: float,
    y: float,
    w: float,
    h: float,
    drill: float,
    shape: str = "circle",
    drill_y: Optional[float] = None,
    rot: float = 0.0,
) -> str:
    at = f"{_f(x)} {_f(y)}" + (f" {_f(rot)}" if abs(rot) > 1e-6 else "")
    if drill_y is not None and abs(drill_y - drill) > 1e-4:
        dr = f"(drill oval {_f(drill)} {_f(drill_y)})"
    else:
        dr = f"(drill {_f(drill)})"
    return f'\t(pad "{num}" thru_hole {shape} (at {at}) (size {_f(w)} {_f(h)}) {dr} (layers "*.Cu" "*.Mask"))'


def _npth_pad(x: float, y: float, drill: float, drill_y: Optional[float] = None) -> str:
    if drill_y is not None and abs(drill_y - drill) > 1e-4:
        dr = f"(drill oval {_f(drill)} {_f(drill_y)})"
        sz = f"{_f(drill)} {_f(drill_y)}"
        sh = "oval"
    else:
        dr = f"(drill {_f(drill)})"
        sz = f"{_f(drill)} {_f(drill)}"
        sh = "circle"
    return f'\t(pad "" np_thru_hole {sh} (at {_f(x)} {_f(y)}) (size {sz}) {dr} (layers "*.Cu" "*.Mask"))'


def _finish_fp(lines: List[str]) -> str:
    return "\n".join([ln for ln in lines if ln] + [")"]) + "\n"


# ==============================================================================
# Parametric Footprint Generators (Datasheet-Accurate IPC-7351 Geometry)
# ==============================================================================

# Standard 2-pin SMD chip packages: (body_l, body_w, pad_x_center, pad_w, pad_h, crtyd_margin)
_CHIP_DIMS: Dict[str, Tuple[float, float, float, float, float, float]] = {
    "0402": (1.00, 0.50, 0.48, 0.56, 0.62, 0.15),
    "0603": (1.60, 0.80, 0.775, 0.80, 0.95, 0.25),
    "0805": (2.00, 1.25, 0.9125, 1.025, 1.40, 0.25),
    "1206": (3.20, 1.60, 1.475, 1.15, 1.75, 0.25),
    "1210": (3.20, 2.50, 1.475, 1.15, 2.65, 0.25),
    "2512": (6.30, 3.20, 2.85, 1.40, 3.40, 0.25),
}

_CHIP_METRIC: Dict[str, str] = {
    "0402": "1005Metric",
    "0603": "1608Metric",
    "0805": "2012Metric",
    "1206": "3216Metric",
    "1210": "3225Metric",
    "2512": "6332Metric",
}


def _gen_chip_2pin(fp_name: str, pkg: str, polarized: bool = False) -> str:
    bl, bw, px, pw, ph, cm = _CHIP_DIMS[pkg]
    lines = _fp_header(fp_name, f"SMD {pkg} 2-pin package", f"SMD {pkg}", ["smd"], ref_y=-(ph / 2 + 0.9), val_y=(ph / 2 + 0.9))
    lines.append(_smd_pad("1", -px, 0.0, pw, ph))
    lines.append(_smd_pad("2", px, 0.0, pw, ph))
    lines += _fp_rect_lines(-bl / 2, -bw / 2, bl / 2, bw / 2, "F.Fab", 0.10)
    cx = max(bl / 2, px + pw / 2) + cm
    cy = max(bw / 2, ph / 2) + cm
    lines += _fp_rect_lines(-cx, -cy, cx, cy, "F.CrtYd", 0.05)
    sx = bl / 2 - 0.1
    sy = ph / 2 + 0.22
    if polarized:
        # Cathode U-bracket on left (pin 1)
        lines.append(f'\t(fp_line (start {_f(-px - pw / 2 - 0.25)} {_f(-sy)}) (end {_f(-px - pw / 2 - 0.25)} {_f(sy)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    lines.append(f'\t(fp_line (start {_f(-sx * 0.5)} {_f(-sy)}) (end {_f(sx * 0.5)} {_f(-sy)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    lines.append(f'\t(fp_line (start {_f(-sx * 0.5)} {_f(sy)}) (end {_f(sx * 0.5)} {_f(sy)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    return _finish_fp(lines)


# SMD Diode / TVS packages (SMA/DO-214AC, SMB/DO-214AA, SMC/DO-214AB, SOD-123, SOD-323)
_DIODE_DIMS: Dict[str, Tuple[float, float, float, float, float]] = {
    "D_SMA": (4.30, 2.60, 2.00, 1.70, 1.70),
    "D_SMB": (4.50, 3.60, 2.15, 2.10, 2.20),
    "D_SMC": (6.80, 5.90, 3.30, 2.50, 3.30),
    "D_SOD-123": (2.65, 1.60, 1.65, 0.90, 1.20),
    "D_SOD-323": (1.70, 1.25, 1.15, 0.65, 0.70),
}


def _gen_diode_smd(fp_name: str, key: str) -> str:
    bl, bw, px, pw, ph = _DIODE_DIMS[key]
    lines = _fp_header(fp_name, f"Diode {key} SMD", f"diode {key}", ["smd"], ref_y=-(bw / 2 + 1.1), val_y=(bw / 2 + 1.1))
    lines.append(_smd_pad("1", -px, 0.0, pw, ph))
    lines.append(_smd_pad("2", px, 0.0, pw, ph))
    lines += _fp_rect_lines(-bl / 2, -bw / 2, bl / 2, bw / 2, "F.Fab", 0.10)
    cx = max(bl / 2, px + pw / 2) + 0.25
    cy = max(bw / 2, ph / 2) + 0.25
    lines += _fp_rect_lines(-cx, -cy, cx, cy, "F.CrtYd", 0.05)
    # Cathode bar on left (pin 1)
    bar_x = -(px + pw / 2 + 0.25)
    lines.append(f'\t(fp_line (start {_f(bar_x)} {_f(-cy + 0.1)}) (end {_f(bar_x)} {_f(cy - 0.1)}) (stroke (width 0.15) (type solid)) (layer "F.SilkS"))')
    lines.append(f'\t(fp_line (start {_f(bar_x)} {_f(-cy + 0.1)}) (end {_f(bl / 2)} {_f(-cy + 0.1)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    lines.append(f'\t(fp_line (start {_f(bar_x)} {_f(cy - 0.1)}) (end {_f(bl / 2)} {_f(cy - 0.1)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    return _finish_fp(lines)


def _gen_electrolytic_smd(fp_name: str, dia: float, height: float) -> str:
    base = dia + 0.3
    px = (dia * 0.5) + 0.45
    pw = max(2.0, dia * 0.35)
    ph = max(0.9, dia * 0.16)
    lines = _fp_header(fp_name, f"SMD Aluminum Electrolytic {dia}x{height}mm", "capacitor electrolytic smd", ["smd"], ref_y=-(base / 2 + 1.1), val_y=(base / 2 + 1.1))
    lines.append(_smd_pad("1", -px, 0.0, pw, ph))
    lines.append(_smd_pad("2", px, 0.0, pw, ph))
    lines += _fp_rect_lines(-base / 2, -base / 2, base / 2, base / 2, "F.Fab", 0.10)
    lines.append(_fp_circle(0.0, 0.0, dia / 2, "F.Fab", 0.10))
    cx = max(base / 2, px + pw / 2) + 0.25
    cy = base / 2 + 0.25
    lines += _fp_rect_lines(-cx, -cy, cx, cy, "F.CrtYd", 0.05)
    lines.append(_fp_circle(0.0, 0.0, dia / 2 + 0.15, "F.SilkS", 0.12))
    return _finish_fp(lines)


def _gen_electrolytic_tht(fp_name: str, dia: float, pitch: float) -> str:
    drill = 0.8 if dia <= 8.0 else 1.0
    pad_d = drill + 0.8
    lines = _fp_header(fp_name, f"THT Radial Electrolytic D{dia}mm P{pitch}mm", "capacitor electrolytic tht", ["through_hole"], ref_y=-(dia / 2 + 1.2), val_y=(dia / 2 + 1.2))
    # KiCad convention: pin 1 (+) at origin (0, 0), pin 2 (-) at (pitch, 0), body centered at (pitch/2, 0)
    cx = pitch / 2.0
    lines.append(_tht_pad("1", 0.0, 0.0, pad_d, pad_d, drill, shape="rect"))
    lines.append(_tht_pad("2", pitch, 0.0, pad_d, pad_d, drill, shape="circle"))
    lines.append(_fp_circle(cx, 0.0, dia / 2, "F.Fab", 0.10))
    lines.append(_fp_circle(cx, 0.0, dia / 2 + 0.15, "F.SilkS", 0.12))
    r_c = dia / 2 + 0.35
    lines += _fp_rect_lines(cx - r_c, -r_c, cx + r_c, r_c, "F.CrtYd", 0.05)
    return _finish_fp(lines)


def _gen_inductor_smd(fp_name: str, size: float, height: float) -> str:
    px = size * 0.36
    pw = size * 0.34
    ph = size * 0.80
    lines = _fp_header(fp_name, f"Shielded Power Inductor {size}x{size}mm H{height}mm", "inductor power smd", ["smd"], ref_y=-(size / 2 + 1.1), val_y=(size / 2 + 1.1))
    lines.append(_smd_pad("1", -px, 0.0, pw, ph))
    lines.append(_smd_pad("2", px, 0.0, pw, ph))
    lines += _fp_rect_lines(-size / 2, -size / 2, size / 2, size / 2, "F.Fab", 0.10)
    c = size / 2 + 0.25
    lines += _fp_rect_lines(-c, -c, c, c, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-size / 2 - 0.1, -size / 2 - 0.1, size / 2 + 0.1, size / 2 + 0.1, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_sot23(fp_name: str, pins: int = 3) -> str:
    # KiCad official SOT-23 / SOT-23-5 / SOT-23-6 geometry (origin at center)
    bw, bh = (1.30, 2.90) if pins == 3 else (1.60, 2.90)
    px = 0.93 if pins == 3 else 1.1375
    pw, ph = (1.475, 0.60) if pins == 3 else (1.075, 0.60)
    lines = _fp_header(fp_name, f"SOT-23-{pins}" if pins > 3 else "SOT-23", f"SOT-23", ["smd"], ref_y=-2.4, val_y=2.4)
    if pins == 3:
        lines.append(_smd_pad("1", -px, -0.95, pw, ph))
        lines.append(_smd_pad("2", -px, 0.95, pw, ph))
        lines.append(_smd_pad("3", px, 0.0, pw, ph))
    elif pins == 5:
        lines.append(_smd_pad("1", -px, -0.95, pw, ph))
        lines.append(_smd_pad("2", -px, 0.0, pw, ph))
        lines.append(_smd_pad("3", -px, 0.95, pw, ph))
        lines.append(_smd_pad("4", px, 0.95, pw, ph))
        lines.append(_smd_pad("5", px, -0.95, pw, ph))
    else:
        lines.append(_smd_pad("1", -px, -0.95, pw, ph))
        lines.append(_smd_pad("2", -px, 0.0, pw, ph))
        lines.append(_smd_pad("3", -px, 0.95, pw, ph))
        lines.append(_smd_pad("4", px, 0.95, pw, ph))
        lines.append(_smd_pad("5", px, 0.0, pw, ph))
        lines.append(_smd_pad("6", px, -0.95, pw, ph))
    lines += _fp_rect_lines(-bw / 2, -bh / 2, bw / 2, bh / 2, "F.Fab", 0.10)
    cx = px + pw / 2 + 0.25
    cy = bh / 2 + 0.25
    lines += _fp_rect_lines(-cx, -cy, cx, cy, "F.CrtYd", 0.05)
    lines.append(f'\t(fp_line (start {_f(-bw / 2)} {_f(-bh / 2 - 0.12)}) (end {_f(bw / 2)} {_f(-bh / 2 - 0.12)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    lines.append(f'\t(fp_line (start {_f(-bw / 2)} {_f(bh / 2 + 0.12)}) (end {_f(bw / 2)} {_f(bh / 2 + 0.12)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    return _finish_fp(lines)


def _gen_sot223(fp_name: str, tab_pin: str = "2") -> str:
    lines = _fp_header(fp_name, "SOT-223-3 SMD", "SOT-223", ["smd"], ref_y=-4.3, val_y=4.3)
    lines.append(_smd_pad("1", -3.15, -2.30, 2.00, 0.95))
    lines.append(_smd_pad("2", -3.15, 0.00, 2.00, 0.95))
    lines.append(_smd_pad("3", -3.15, 2.30, 2.00, 0.95))
    lines.append(_smd_pad(tab_pin, 3.15, 0.00, 2.00, 3.80))
    lines += _fp_rect_lines(-1.75, -3.25, 1.75, 3.25, "F.Fab", 0.10)
    lines += _fp_rect_lines(-4.40, -3.60, 4.40, 3.60, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-1.85, -3.35, 1.85, 3.35, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_dual_row_ic(fp_name: str, pins: int, pitch: float, body_w: float, body_h: float, pad_x: float, pad_w: float, pad_h: float) -> str:
    half = pins // 2
    y0 = -0.5 * (half - 1) * pitch
    lines = _fp_header(fp_name, f"{fp_name} {pins}-pin gull-wing IC", "IC SMD", ["smd"], ref_y=-(body_h / 2 + 1.2), val_y=(body_h / 2 + 1.2))
    for i in range(half):
        lines.append(_smd_pad(str(i + 1), -pad_x, y0 + i * pitch, pad_w, pad_h))
    for i in range(half):
        lines.append(_smd_pad(str(half + i + 1), pad_x, -y0 - i * pitch, pad_w, pad_h))
    lines += _fp_rect_lines(-body_w / 2, -body_h / 2, body_w / 2, body_h / 2, "F.Fab", 0.10)
    cx = pad_x + pad_w / 2 + 0.25
    cy = max(body_h / 2, abs(y0) + pad_h / 2) + 0.25
    lines += _fp_rect_lines(-cx, -cy, cx, cy, "F.CrtYd", 0.05)
    lines.append(_fp_circle(-body_w / 2 + 0.5, -body_h / 2 + 0.5, 0.2, "F.SilkS", 0.12))
    lines.append(f'\t(fp_line (start {_f(-body_w / 2)} {_f(-body_h / 2 - 0.15)}) (end {_f(body_w / 2)} {_f(-body_h / 2 - 0.15)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    lines.append(f'\t(fp_line (start {_f(-body_w / 2)} {_f(body_h / 2 + 0.15)}) (end {_f(body_w / 2)} {_f(body_h / 2 + 0.15)}) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))')
    return _finish_fp(lines)


def _gen_quad_ic(fp_name: str, pins: int, pitch: float, body: float, pad_span: float, pad_len: float, pad_w: float, ep: float = 0.0) -> str:
    side_n = pins // 4
    off0 = -0.5 * (side_n - 1) * pitch
    lines = _fp_header(fp_name, f"{fp_name} {pins}-pin quad IC", "IC quad SMD", ["smd"], ref_y=-(pad_span / 2 + 1.3), val_y=(pad_span / 2 + 1.3))
    r = pad_span / 2.0
    p = 1
    # Left (top to bottom)
    for i in range(side_n):
        lines.append(_smd_pad(str(p), -r, off0 + i * pitch, pad_len, pad_w))
        p += 1
    # Bottom (left to right)
    for i in range(side_n):
        lines.append(_smd_pad(str(p), off0 + i * pitch, r, pad_w, pad_len))
        p += 1
    # Right (bottom to top)
    for i in range(side_n):
        lines.append(_smd_pad(str(p), r, -off0 - i * pitch, pad_len, pad_w))
        p += 1
    # Top (right to left)
    for i in range(side_n):
        lines.append(_smd_pad(str(p), -off0 - i * pitch, -r, pad_w, pad_len))
        p += 1
    if ep > 0.0:
        lines.append(_smd_pad(str(pins + 1), 0.0, 0.0, ep, ep, shape="rect"))
    lines += _fp_rect_lines(-body / 2, -body / 2, body / 2, body / 2, "F.Fab", 0.10)
    c = max(body / 2, r + pad_len / 2) + 0.25
    lines += _fp_rect_lines(-c, -c, c, c, "F.CrtYd", 0.05)
    lines.append(_fp_circle(-c + 0.2, -c + 0.2, 0.2, "F.SilkS", 0.15))
    return _finish_fp(lines)


def _gen_dpak(fp_name: str, is_d2pak: bool = False) -> str:
    if not is_d2pak:
        # TO-252-2 (DPAK)
        lines = _fp_header(fp_name, "TO-252-2 DPAK SMD", "TO-252 DPAK", ["smd"], ref_y=-4.5, val_y=4.5)
        lines.append(_smd_pad("1", -4.85, -2.28, 2.70, 1.50))
        lines.append(_smd_pad("2", 1.55, 0.0, 6.20, 6.20))
        lines.append(_smd_pad("3", -4.85, 2.28, 2.70, 1.50))
        lines += _fp_rect_lines(-2.45, -3.30, 3.65, 3.30, "F.Fab", 0.10)
        lines += _fp_rect_lines(-6.45, -3.60, 4.95, 3.60, "F.CrtYd", 0.05)
    else:
        # TO-263-2 (D2PAK)
        lines = _fp_header(fp_name, "TO-263-2 D2PAK SMD", "TO-263 D2PAK", ["smd"], ref_y=-6.2, val_y=6.2)
        lines.append(_smd_pad("1", -6.575, -2.54, 3.80, 1.60))
        lines.append(_smd_pad("2", 2.975, 0.0, 9.40, 10.80))
        lines.append(_smd_pad("3", -6.575, 2.54, 3.80, 1.60))
        lines += _fp_rect_lines(-3.60, -5.08, 5.40, 5.08, "F.Fab", 0.10)
        lines += _fp_rect_lines(-8.75, -5.65, 7.95, 5.65, "F.CrtYd", 0.05)
    return _finish_fp(lines)


def _gen_to220(fp_name: str, horizontal: bool = False) -> str:
    lines = _fp_header(fp_name, f"TO-220-3 {'Horizontal' if horizontal else 'Vertical'}", "TO-220", ["through_hole"], ref_y=-3.0, val_y=3.5)
    for i in range(3):
        lines.append(_tht_pad(str(i + 1), i * 2.54, 0.0, 1.8, 1.8, 1.0, shape="rect" if i == 0 else "circle"))
    if not horizontal:
        lines += _fp_rect_lines(-2.5, -2.5, 7.6, 2.0, "F.Fab", 0.10)
        lines += _fp_rect_lines(-2.8, -2.8, 7.9, 2.3, "F.CrtYd", 0.05)
        lines += _fp_rect_lines(-2.6, -2.6, 7.7, 2.1, "F.SilkS", 0.12)
    else:
        lines += _fp_rect_lines(-2.5, -18.5, 7.6, -3.5, "F.Fab", 0.10)
        lines += _fp_rect_lines(-2.8, -18.8, 7.9, 1.4, "F.CrtYd", 0.05)
        lines += _fp_rect_lines(-2.6, -18.6, 7.7, -3.4, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_pin_header_1x(fp_name: str, n: int, pitch: float = 2.54, smd: bool = False, horizontal: bool = False) -> str:
    lines = _fp_header(fp_name, f"Pin Header 1x{n} P{pitch}mm", "PinHeader", ["smd" if smd else "through_hole"], ref_y=-2.5, val_y=(n - 1) * pitch + 2.5)
    drill = 1.0 if pitch >= 2.5 else 0.7
    pad = 1.7 if pitch >= 2.5 else 1.15
    for i in range(n):
        if smd:
            side = -1.0 if i % 2 == 0 else 1.0
            lines.append(_smd_pad(str(i + 1), side * 1.8, i * pitch, 2.2, min(1.0, pitch * 0.65)))
        else:
            lines.append(_tht_pad(str(i + 1), 0.0, i * pitch, pad, pad, drill, shape="rect" if i == 0 else "oval"))
    hw = pitch * 0.5
    y0, y1 = -hw, (n - 1) * pitch + hw
    x0, x1 = (-hw, hw) if not horizontal else (-hw, hw + 5.5)
    lines += _fp_rect_lines(x0, y0, x1, y1, "F.Fab", 0.10)
    cx = max(abs(x0), 2.9 if smd else pad / 2) + 0.5
    lines += _fp_rect_lines(-cx, y0 - 0.5, max(x1, cx), y1 + 0.5, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(x0 - 0.06, y0 - 0.06, x1 + 0.06, y1 + 0.06, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_pin_header_2x(fp_name: str, cols: int, pitch: float = 2.54, smd: bool = False) -> str:
    lines = _fp_header(fp_name, f"Pin Header 2x{cols} P{pitch}mm", "PinHeader", ["smd" if smd else "through_hole"], ref_y=-2.5, val_y=(cols - 1) * pitch + 2.5)
    drill = 1.0 if pitch >= 2.0 else 0.65
    pad = 1.7 if pitch >= 2.0 else 1.0
    for i in range(cols):
        y = i * pitch
        if smd:
            lines.append(_smd_pad(str(2 * i + 1), -pitch * 1.15, y, pitch * 1.5, pitch * 0.58))
            lines.append(_smd_pad(str(2 * i + 2), pitch * 1.15, y, pitch * 1.5, pitch * 0.58))
        else:
            lines.append(_tht_pad(str(2 * i + 1), 0.0, y, pad, pad, drill, shape="rect" if i == 0 else "oval"))
            lines.append(_tht_pad(str(2 * i + 2), pitch, y, pad, pad, drill, shape="oval"))
    hw = pitch * 0.5
    y0, y1 = -hw, (cols - 1) * pitch + hw
    x0, x1 = (-pitch * 1.0, pitch * 1.0) if smd else (-hw, pitch + hw)
    lines += _fp_rect_lines(x0, y0, x1, y1, "F.Fab", 0.10)
    cx0 = (-pitch * 1.9 - 0.3) if smd else (x0 - 0.5)
    cx1 = (pitch * 1.9 + 0.3) if smd else (x1 + 0.5)
    lines += _fp_rect_lines(cx0, y0 - 0.5, cx1, y1 + 0.5, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(x0 - 0.06, y0 - 0.06, x1 + 0.06, y1 + 0.06, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_jst_tht(fp_name: str, n: int, pitch: float, drill: float, pad: float, end_pad: float, depth_back: float, depth_front: float) -> str:
    # KiCad JST_XH / JST_PH / JST_VH convention: pin 1 at (0, 0), pin n at ((n-1)*pitch, 0)
    x0, x1 = -end_pad, (n - 1) * pitch + end_pad
    y0, y1 = -depth_back, depth_front
    lines = _fp_header(fp_name, f"JST {n}-pin P{pitch}mm", "JST connector", ["through_hole"], ref_y=y0 - 1.3, val_y=y1 + 1.3)
    for i in range(n):
        lines.append(_tht_pad(str(i + 1), i * pitch, 0.0, pad, pad, drill, shape="rect" if i == 0 else "circle"))
    lines += _fp_rect_lines(x0, y0, x1, y1, "F.Fab", 0.10)
    lines += _fp_rect_lines(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(x0 - 0.11, y0 - 0.11, x1 + 0.11, y1 + 0.11, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_jst_smd(fp_name: str, n: int, pitch: float, body_extra: float, body_depth: float, horizontal: bool = True) -> str:
    # JST-SH (1.0mm), JST-GH (1.25mm), Molex PicoBlade (1.25mm) SMD centered at X=0
    span = (n - 1) * pitch
    x_start = -0.5 * span
    bw = span + 2.0 * body_extra
    pw = max(0.55, pitch * 0.58)
    ph = 1.55 if horizontal else 1.40
    py = -body_depth * 0.42 if horizontal else -body_depth * 0.38
    lines = _fp_header(fp_name, f"SMD {n}-pin P{pitch}mm", "JST SMD connector", ["smd"], ref_y=-(body_depth * 0.65 + 1.1), val_y=(body_depth * 0.65 + 1.1))
    for i in range(n):
        lines.append(_smd_pad(str(i + 1), x_start + i * pitch, py, pw, ph))
    # Mechanical anchor mounting tabs (MP)
    mp_x = span / 2.0 + body_extra * 0.72
    mp_y = body_depth * 0.22
    lines.append(_smd_pad("MP", -mp_x, mp_y, 1.20, 1.80))
    lines.append(_smd_pad("MP", mp_x, mp_y, 1.20, 1.80))
    y0, y1 = -body_depth * 0.35, body_depth * 0.65
    lines += _fp_rect_lines(-bw / 2, y0, bw / 2, y1, "F.Fab", 0.10)
    cx = max(bw / 2, mp_x + 0.6) + 0.35
    cy0 = min(y0, py - ph / 2) - 0.35
    cy1 = max(y1, mp_y + 0.9) + 0.35
    lines += _fp_rect_lines(-cx, cy0, cx, cy1, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-bw / 2 - 0.1, y0 - 0.1, bw / 2 + 0.1, y1 + 0.1, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_molex_fit(fp_name: str, n: int, rows: int, pitch: float, drill: float, pad: float, horizontal: bool = False) -> str:
    cols = max(1, n // rows)
    row_pitch = pitch if rows == 2 else 0.0
    end_pad = pitch * 0.85
    x0, x1 = -end_pad, (cols - 1) * pitch + end_pad
    y0 = -pitch * 0.9 if not horizontal else -pitch * 0.8
    y1 = (row_pitch + pitch * 0.9) if not horizontal else (row_pitch + pitch * 2.4)
    lines = _fp_header(fp_name, f"Molex {n}-pin P{pitch}mm", "Molex connector", ["through_hole"], ref_y=y0 - 1.5, val_y=y1 + 1.5)
    if rows == 1:
        for i in range(cols):
            lines.append(_tht_pad(str(i + 1), i * pitch, 0.0, pad, pad, drill, shape="rect" if i == 0 else "circle"))
    else:
        for i in range(cols):
            lines.append(_tht_pad(str(i + 1), i * pitch, 0.0, pad, pad, drill, shape="rect" if i == 0 else "circle"))
            lines.append(_tht_pad(str(cols + i + 1), i * pitch, row_pitch, pad, pad, drill, shape="circle"))
    lines += _fp_rect_lines(x0, y0, x1, y1, "F.Fab", 0.10)
    lines += _fp_rect_lines(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(x0 - 0.12, y0 - 0.12, x1 + 0.12, y1 + 0.12, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_xt_power(fp_name: str, pitch: float, drill: float, pad: float, bw: float, bd: float, horizontal: bool = False) -> str:
    x0, x1 = -(bw - pitch) / 2, pitch + (bw - pitch) / 2
    y0, y1 = (-bd / 2, bd / 2) if not horizontal else (-bd * 0.25, bd * 0.75)
    lines = _fp_header(fp_name, f"AMASS XT power connector P{pitch}mm", "XT power connector", ["through_hole"], ref_y=y0 - 1.5, val_y=y1 + 1.5)
    lines.append(_tht_pad("1", 0.0, 0.0, pad, pad, drill, shape="rect"))
    lines.append(_tht_pad("2", pitch, 0.0, pad, pad, drill, shape="circle"))
    lines += _fp_rect_lines(x0, y0, x1, y1, "F.Fab", 0.10)
    lines += _fp_rect_lines(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(x0 - 0.12, y0 - 0.12, x1 + 0.12, y1 + 0.12, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_phoenix(fp_name: str, n: int, pitch: float, horizontal: bool = True) -> str:
    drill = 1.2 if pitch < 4.5 else 1.3
    pad = 2.2 if pitch < 4.5 else 2.6
    end_pad = pitch * 0.55
    x0, x1 = -end_pad, (n - 1) * pitch + end_pad
    y0 = -3.8 if pitch < 4.5 else -4.6
    y1 = (5.4 if horizontal else 3.8) if pitch < 4.5 else (5.2 if horizontal else 4.6)
    lines = _fp_header(fp_name, f"Phoenix Terminal Block {n}x P{pitch}mm", "TerminalBlock Phoenix", ["through_hole"], ref_y=y0 - 1.4, val_y=y1 + 1.4)
    for i in range(n):
        lines.append(_tht_pad(str(i + 1), i * pitch, 0.0, pad, pad, drill, shape="rect" if i == 0 else "circle"))
    lines += _fp_rect_lines(x0, y0, x1, y1, "F.Fab", 0.10)
    lines += _fp_rect_lines(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(x0 - 0.12, y0 - 0.12, x1 + 0.12, y1 + 0.12, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_usbc_16p(fp_name: str) -> str:
    # Datasheet-accurate HRO TYPE-C-31-M-12 16-pin USB-C receptacle (rear SMD pins at y=-3.28, plug opens at +Y)
    lines = _fp_header(fp_name, "USB Type-C 16-pin SMD Receptacle (HRO TYPE-C-31-M-12)", "USB-C connector", ["smd"], ref_y=-5.2, val_y=5.2)
    # 12 signal/power SMD pads on rear row (y = -3.28 mm)
    smd_pads = [
        ("A1B12", -3.20, 0.60, 1.15),
        ("A4B9", -2.40, 0.60, 1.15),
        ("B8", -1.75, 0.30, 1.15),
        ("A5", -1.25, 0.30, 1.15),
        ("B7", -0.75, 0.30, 1.15),
        ("A6", -0.25, 0.30, 1.15),
        ("A7", 0.25, 0.30, 1.15),
        ("B6", 0.75, 0.30, 1.15),
        ("A8", 1.25, 0.30, 1.15),
        ("B5", 1.75, 0.30, 1.15),
        ("B4A9", 2.40, 0.60, 1.15),
        ("B1A12", 3.20, 0.60, 1.15),
    ]
    for pnum, px, pw, ph in smd_pads:
        lines.append(_smd_pad(pnum, px, -3.28, pw, ph))
    # 4 slotted THT shield mounting legs
    lines.append(_tht_pad("S1", -4.32, -2.18, 1.10, 2.00, 0.60, shape="oval", drill_y=1.40))
    lines.append(_tht_pad("S1", 4.32, -2.18, 1.10, 2.00, 0.60, shape="oval", drill_y=1.40))
    lines.append(_tht_pad("S1", -4.32, 1.60, 1.10, 2.20, 0.60, shape="oval", drill_y=1.60))
    lines.append(_tht_pad("S1", 4.32, 1.60, 1.10, 2.20, 0.60, shape="oval", drill_y=1.60))
    lines += _fp_rect_lines(-4.47, -3.65, 4.47, 3.65, "F.Fab", 0.10)
    lines += _fp_rect_lines(-5.20, -4.20, 5.20, 4.10, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-4.55, -3.70, 4.55, 3.70, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_rj45(fp_name: str) -> str:
    lines = _fp_header(fp_name, "RJ45 Modular Jack Shielded Horizontal", "RJ45 Ethernet", ["through_hole"], ref_y=-9.0, val_y=10.0)
    for i in range(8):
        px = (i - 3.5) * 1.27
        py = -4.45 if i % 2 == 0 else -1.91
        lines.append(_tht_pad(str(i + 1), px, py, 1.50, 1.50, 0.90))
    lines.append(_tht_pad("SH", -7.87, 0.0, 2.40, 2.40, 1.60))
    lines.append(_tht_pad("SH", 7.87, 0.0, 2.40, 2.40, 1.60))
    lines.append(_npth_pad(-5.715, 3.05, 3.25))
    lines.append(_npth_pad(5.715, 3.05, 3.25))
    lines += _fp_rect_lines(-7.95, -7.50, 7.95, 8.20, "F.Fab", 0.10)
    lines += _fp_rect_lines(-9.30, -8.00, 9.30, 8.70, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-8.05, -7.60, 8.05, 8.30, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_sma(fp_name: str, edge: bool = False) -> str:
    if not edge:
        lines = _fp_header(fp_name, "SMA Coaxial Connector Vertical THT", "SMA RF", ["through_hole"], ref_y=-4.5, val_y=4.5)
        lines.append(_tht_pad("1", 0.0, 0.0, 2.1, 2.1, 1.35))
        for sx in (-2.54, 2.54):
            for sy in (-2.54, 2.54):
                lines.append(_tht_pad("2", sx, sy, 2.4, 2.4, 1.65))
        lines += _fp_rect_lines(-3.175, -3.175, 3.175, 3.175, "F.Fab", 0.10)
        lines += _fp_rect_lines(-4.2, -4.2, 4.2, 4.2, "F.CrtYd", 0.05)
        lines += _fp_rect_lines(-3.3, -3.3, 3.3, 3.3, "F.SilkS", 0.12)
    else:
        lines = _fp_header(fp_name, "SMA Coaxial Edge-Launch SMD", "SMA RF Edge", ["smd"], ref_y=-5.0, val_y=5.0)
        lines.append(_smd_pad("1", -2.1, 0.0, 4.2, 1.25))
        lines.append(_smd_pad("2", -2.1, -2.8, 4.2, 2.4))
        lines.append(_smd_pad("2", -2.1, 2.8, 4.2, 2.4))
        lines += _fp_rect_lines(-4.2, -4.0, 9.5, 4.0, "F.Fab", 0.10)
        lines += _fp_rect_lines(-4.5, -4.3, 9.8, 4.3, "F.CrtYd", 0.05)
        lines += _fp_rect_lines(-4.3, -4.1, 0.0, 4.1, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_mounting_hole(fp_name: str, drill: float, pad_dia: Optional[float] = None) -> str:
    outer = pad_dia if pad_dia else drill * 1.8
    attrs = ["through_hole", "exclude_from_pos_files"] if pad_dia else ["board_only", "exclude_from_bom", "exclude_from_pos_files"]
    lines = _fp_header(fp_name, f"Mounting Hole {drill}mm" + (" Plated" if pad_dia else " NPTH"), "MountingHole", attrs, ref_y=-(outer / 2 + 1.0), val_y=(outer / 2 + 1.0))
    if pad_dia:
        lines.append(_tht_pad("1", 0.0, 0.0, pad_dia, pad_dia, drill, shape="circle"))
    else:
        lines.append(_npth_pad(0.0, 0.0, drill))
    lines.append(_fp_circle(0.0, 0.0, outer / 2, "F.CrtYd", 0.05))
    lines.append(_fp_circle(0.0, 0.0, drill / 2, "F.Fab", 0.10))
    return _finish_fp(lines)


def _gen_fiducial(fp_name: str, dia: float = 1.0, mask_dia: float = 2.0) -> str:
    lines = _fp_header(fp_name, f"Fiducial {dia}mm Mask {mask_dia}mm", "Fiducial", ["smd", "board_only", "exclude_from_bom", "exclude_from_pos_files"], ref_y=-1.8, val_y=1.8)
    m = (mask_dia - dia) / 2.0
    lines.append(f'\t(pad "" smd circle (at 0 0) (size {_f(dia)} {_f(dia)}) (layers "F.Cu" "F.Mask") (solder_mask_margin {_f(m)}))')
    lines.append(_fp_circle(0.0, 0.0, mask_dia / 2 + 0.25, "F.CrtYd", 0.05))
    return _finish_fp(lines)


def _gen_testpoint(fp_name: str, dia: float = 1.5, drill: float = 0.0) -> str:
    lines = _fp_header(fp_name, f"TestPoint {dia}mm", "TestPoint", ["through_hole" if drill else "smd", "exclude_from_pos_files"], ref_y=-(dia / 2 + 1.0), val_y=(dia / 2 + 1.0))
    if drill > 0:
        lines.append(_tht_pad("1", 0.0, 0.0, dia, dia, drill, shape="circle"))
    else:
        lines.append(f'\t(pad "1" smd circle (at 0 0) (size {_f(dia)} {_f(dia)}) (layers "F.Cu" "F.Mask"))')
    lines.append(_fp_circle(0.0, 0.0, dia / 2 + 0.3, "F.CrtYd", 0.05))
    return _finish_fp(lines)


def _gen_tactile_switch(fp_name: str) -> str:
    lines = _fp_header(fp_name, "SMD Tactile Pushbutton Switch 6x6mm", "switch tactile", ["smd"], ref_y=-4.2, val_y=4.2)
    lines.append(_smd_pad("1", -3.45, -2.25, 1.80, 1.20))
    lines.append(_smd_pad("2", 3.45, -2.25, 1.80, 1.20))
    lines.append(_smd_pad("1", -3.45, 2.25, 1.80, 1.20))
    lines.append(_smd_pad("2", 3.45, 2.25, 1.80, 1.20))
    lines += _fp_rect_lines(-3.0, -3.0, 3.0, 3.0, "F.Fab", 0.10)
    lines.append(_fp_circle(0.0, 0.0, 1.75, "F.Fab", 0.10))
    lines += _fp_rect_lines(-4.6, -3.3, 4.6, 3.3, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-3.1, -3.1, 3.1, 3.1, "F.SilkS", 0.12)
    return _finish_fp(lines)


def _gen_crystal_3225(fp_name: str) -> str:
    lines = _fp_header(fp_name, "Crystal SMD 3.2x2.5mm 4-pin", "crystal smd", ["smd"], ref_y=-2.4, val_y=2.4)
    lines.append(_smd_pad("1", -1.1, 0.8, 1.2, 0.95))
    lines.append(_smd_pad("2", 1.1, 0.8, 1.2, 0.95))
    lines.append(_smd_pad("3", 1.1, -0.8, 1.2, 0.95))
    lines.append(_smd_pad("4", -1.1, -0.8, 1.2, 0.95))
    lines += _fp_rect_lines(-1.6, -1.25, 1.6, 1.25, "F.Fab", 0.10)
    lines += _fp_rect_lines(-1.95, -1.55, 1.95, 1.55, "F.CrtYd", 0.05)
    lines += _fp_rect_lines(-1.7, -1.35, 1.7, 1.35, "F.SilkS", 0.12)
    return _finish_fp(lines)


# ==============================================================================
# Parametric Symbol Generators (Valid KiCad `.kicad_sym` Blocks)
# ==============================================================================

def _sym_pin(etype: str, x: float, y: float, angle: float, length: float, name: str, num: str) -> str:
    return (
        f'\t\t\t(pin {etype} line (at {_f(x)} {_f(y)} {_f(angle)}) (length {_f(length)})\n'
        f'\t\t\t\t(name "{name}" (effects (font (size 1.27 1.27))))\n'
        f'\t\t\t\t(number "{num}" (effects (font (size 1.27 1.27))))\n'
        f'\t\t\t)'
    )


def _wrap_symbol(
    lib_id: str,
    ref_prefix: str,
    value: str,
    graphics: List[str],
    pins: List[str],
    *,
    is_power: bool = False,
    in_bom: bool = True,
    on_board: bool = True,
    hide_pin_names: bool = False,
    hide_pin_numbers: bool = False,
) -> str:
    bare = lib_id.split(":", 1)[-1]
    flags: List[str] = []
    if is_power:
        flags.append("\t\t(power)")
    if hide_pin_numbers:
        flags.append("\t\t(pin_numbers hide)")
    if hide_pin_names:
        flags.append("\t\t(pin_names (offset 0) hide)")
    else:
        flags.append("\t\t(pin_names (offset 1.016))")
    flags.append(f'\t\t(in_bom {"yes" if in_bom else "no"})')
    flags.append(f'\t\t(on_board {"yes" if on_board else "no"})')
    g_blk = "\n".join(graphics)
    p_blk = "\n".join(pins)
    return (
        f'(symbol "{lib_id}"\n'
        + "\n".join(flags) + "\n"
        f'\t\t(property "Reference" "{ref_prefix}" (at 2.54 2.54 0) (effects (font (size 1.27 1.27))))\n'
        f'\t\t(property "Value" "{value}" (at 2.54 -2.54 0) (effects (font (size 1.27 1.27))))\n'
        f'\t\t(property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
        f'\t\t(property "Datasheet" "~" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
        f'\t\t(symbol "{bare}_0_1"\n'
        + (g_blk + "\n" if g_blk else "")
        + '\t\t)\n'
        f'\t\t(symbol "{bare}_1_1"\n'
        + (p_blk + "\n" if p_blk else "")
        + '\t\t)\n'
        f'\t)'
    )


def _gen_sym_2pin_vertical(lib_id: str, ref: str, val: str, p1_name: str = "~", p2_name: str = "~", style: str = "R") -> str:
    if style == "C":
        g = [
            '\t\t\t(polyline (pts (xy -2.032 0.762) (xy 2.032 0.762)) (stroke (width 0.508) (type default)) (fill (type none)))',
            '\t\t\t(polyline (pts (xy -2.032 -0.762) (xy 2.032 -0.762)) (stroke (width 0.508) (type default)) (fill (type none)))',
        ]
        pins = [
            _sym_pin("passive", 0.0, 3.81, 270, 3.048, p1_name, "1"),
            _sym_pin("passive", 0.0, -3.81, 90, 3.048, p2_name, "2"),
        ]
    elif style == "L":
        g = ['\t\t\t(rectangle (start -1.016 -2.54) (end 1.016 2.54) (stroke (width 0.254) (type default)) (fill (type none)))']
        pins = [
            _sym_pin("passive", 0.0, 3.81, 270, 1.27, p1_name, "1"),
            _sym_pin("passive", 0.0, -3.81, 90, 1.27, p2_name, "2"),
        ]
    else:
        g = ['\t\t\t(rectangle (start -1.016 -2.54) (end 1.016 2.54) (stroke (width 0.254) (type default)) (fill (type none)))']
        pins = [
            _sym_pin("passive", 0.0, 3.81, 270, 1.27, p1_name, "1"),
            _sym_pin("passive", 0.0, -3.81, 90, 1.27, p2_name, "2"),
        ]
    return _wrap_symbol(lib_id, ref, val, g, pins, hide_pin_names=True)


def _gen_sym_diode(lib_id: str, val: str) -> str:
    # KiCad Device:D / D_Schottky / LED: pin 1 (K) on left at (-3.81, 0), pin 2 (A) on right at (3.81, 0)
    g = [
        '\t\t\t(polyline (pts (xy -1.27 1.27) (xy -1.27 -1.27)) (stroke (width 0.254) (type default)) (fill (type none)))',
        '\t\t\t(polyline (pts (xy 1.27 -1.27) (xy 1.27 1.27) (xy -1.27 0) (xy 1.27 -1.27)) (stroke (width 0.254) (type default)) (fill (type none)))',
    ]
    pins = [
        _sym_pin("passive", -3.81, 0.0, 0, 2.54, "K", "1"),
        _sym_pin("passive", 3.81, 0.0, 180, 2.54, "A", "2"),
    ]
    return _wrap_symbol(lib_id, "D", val, g, pins, hide_pin_names=True)


def _gen_sym_nmos_gsd(lib_id: str, val: str) -> str:
    # KiCad Transistor_FET:AO3400A / Q_NMOS_GSD: 1=G left (-5.08, 0), 2=S bottom (2.54, -5.08), 3=D top (2.54, 5.08)
    g = [
        '\t\t\t(circle (center 0.508 0) (radius 2.794) (stroke (width 0.254) (type default)) (fill (type none)))',
        '\t\t\t(polyline (pts (xy -1.27 1.778) (xy -1.27 -1.778)) (stroke (width 0.254) (type default)) (fill (type none)))',
        '\t\t\t(polyline (pts (xy -0.508 2.032) (xy -0.508 -2.032)) (stroke (width 0.254) (type default)) (fill (type none)))',
    ]
    pins = [
        _sym_pin("input", -5.08, 0.0, 0, 3.81, "G", "1"),
        _sym_pin("passive", 2.54, -5.08, 90, 2.54, "S", "2"),
        _sym_pin("passive", 2.54, 5.08, 270, 2.54, "D", "3"),
    ]
    return _wrap_symbol(lib_id, "Q", val, g, pins)


def _gen_sym_nmos_gds(lib_id: str, val: str) -> str:
    # KiCad Device:Q_NMOS_GDS (JEDEC TO-252/TO-263/TO-220): 1=G left (-5.08, 0), 2=D top (2.54, 5.08), 3=S bottom (2.54, -5.08)
    g = [
        '\t\t\t(circle (center 0.508 0) (radius 2.794) (stroke (width 0.254) (type default)) (fill (type none)))',
        '\t\t\t(polyline (pts (xy -1.27 1.778) (xy -1.27 -1.778)) (stroke (width 0.254) (type default)) (fill (type none)))',
        '\t\t\t(polyline (pts (xy -0.508 2.032) (xy -0.508 -2.032)) (stroke (width 0.254) (type default)) (fill (type none)))',
    ]
    pins = [
        _sym_pin("input", -5.08, 0.0, 0, 3.81, "G", "1"),
        _sym_pin("passive", 2.54, 5.08, 270, 2.54, "D", "2"),
        _sym_pin("passive", 2.54, -5.08, 90, 2.54, "S", "3"),
    ]
    return _wrap_symbol(lib_id, "Q", val, g, pins)


def _gen_sym_ams1117(lib_id: str, val: str) -> str:
    # KiCad Regulator_Linear:AMS1117-3.3: 1=GND bottom (0,-5.08,90), 2=VO right (7.62,0,180), 3=VI left (-7.62,0,0)
    g = ['\t\t\t(rectangle (start -5.08 -2.54) (end 5.08 2.54) (stroke (width 0.254) (type default)) (fill (type background)))']
    pins = [
        _sym_pin("power_in", 0.0, -5.08, 90, 2.54, "GND", "1"),
        _sym_pin("power_out", 7.62, 0.0, 180, 2.54, "VO", "2"),
        _sym_pin("power_in", -7.62, 0.0, 0, 2.54, "VI", "3"),
    ]
    return _wrap_symbol(lib_id, "U", val, g, pins)


def _gen_sym_conn_1x(lib_id: str, n: int) -> str:
    # KiCad Connector_Generic:Conn_01xNN: pins on left at x=-5.08, pointing right (angle=0)
    top_y = round(2.54 * ((n - 1) / 2.0), 4)
    # Snap top_y to 1.27mm grid
    top_y = round(round(top_y / 1.27) * 1.27, 4)
    bot_y = round(top_y - (n - 1) * 2.54, 4)
    g = [f'\t\t\t(rectangle (start -1.27 {_f(bot_y - 1.27)}) (end 1.27 {_f(top_y + 1.27)}) (stroke (width 0.254) (type default)) (fill (type background)))']
    pins = [
        _sym_pin("passive", -5.08, round(top_y - i * 2.54, 4), 0, 3.81, f"Pin_{i + 1}", str(i + 1))
        for i in range(n)
    ]
    return _wrap_symbol(lib_id, "J", f"Conn_01x{n:02d}", g, pins)


def _gen_sym_conn_2x(lib_id: str, cols: int, *, top_bottom: bool = False) -> str:
    top_y = round(round((2.54 * ((cols - 1) / 2.0)) / 1.27) * 1.27, 4)
    bot_y = round(top_y - (cols - 1) * 2.54, 4)
    g = [f'\t\t\t(rectangle (start -2.54 {_f(bot_y - 1.27)}) (end 2.54 {_f(top_y + 1.27)}) (stroke (width 0.254) (type default)) (fill (type background)))']
    pins: List[str] = []
    for i in range(cols):
        y = round(top_y - i * 2.54, 4)
        if top_bottom:
            p_left, p_right = i + 1, cols + i + 1
        else:
            p_left, p_right = 2 * i + 1, 2 * i + 2
        pins.append(_sym_pin("passive", -6.35, y, 0, 3.81, f"Pin_{p_left}", str(p_left)))
        pins.append(_sym_pin("passive", 6.35, y, 180, 3.81, f"Pin_{p_right}", str(p_right)))
    return _wrap_symbol(lib_id, "J", f"Conn_02x{cols:02d}", g, pins)


def _gen_sym_usbc_16p(lib_id: str) -> str:
    pin_spec = [
        ("A1B12", "GND", "passive"),
        ("A4B9", "VBUS", "passive"),
        ("A5", "CC1", "bidirectional"),
        ("B5", "CC2", "bidirectional"),
        ("A6", "D+", "bidirectional"),
        ("B6", "D+", "bidirectional"),
        ("A7", "D-", "bidirectional"),
        ("B7", "D-", "bidirectional"),
        ("A8", "SBU1", "bidirectional"),
        ("B8", "SBU2", "bidirectional"),
        ("B4A9", "VBUS", "passive"),
        ("B1A12", "GND", "passive"),
        ("S1", "SHIELD", "passive"),
    ]
    n = len(pin_spec)
    top_y = round(round((2.54 * ((n - 1) / 2.0)) / 1.27) * 1.27, 4)
    bot_y = round(top_y - (n - 1) * 2.54, 4)
    g = [f'\t\t\t(rectangle (start -5.08 {_f(bot_y - 1.27)}) (end 5.08 {_f(top_y + 1.27)}) (stroke (width 0.254) (type default)) (fill (type background)))']
    pins = [
        _sym_pin(et, -8.89, round(top_y - i * 2.54, 4), 0, 3.81, pname, pnum)
        for i, (pnum, pname, et) in enumerate(pin_spec)
    ]
    return _wrap_symbol(lib_id, "J", "USB_C_Receptacle_USB2.0_16P", g, pins)


def _gen_sym_generic_ic(lib_id: str, n_pins: int, has_ep: bool = False) -> str:
    total = n_pins + (1 if has_ep else 0)
    left_n = (total + 1) // 2
    right_n = total - left_n
    rows = max(left_n, right_n)
    top_y = round(round((2.54 * ((rows - 1) / 2.0)) / 1.27) * 1.27, 4)
    bot_y = round(top_y - (rows - 1) * 2.54, 4)
    w = 7.62
    g = [f'\t\t\t(rectangle (start {_f(-w)} {_f(bot_y - 1.27)}) (end {_f(w)} {_f(top_y + 1.27)}) (stroke (width 0.254) (type default)) (fill (type background)))']
    pins: List[str] = []
    for i in range(left_n):
        y = round(top_y - i * 2.54, 4)
        pins.append(_sym_pin("bidirectional", -(w + 3.81), y, 0, 3.81, f"P{i + 1}", str(i + 1)))
    for i in range(right_n):
        idx = left_n + i + 1
        y = round(top_y - i * 2.54, 4)
        name = "EP" if (has_ep and idx == total) else f"P{idx}"
        pins.append(_sym_pin("bidirectional", w + 3.81, y, 180, 3.81, name, str(idx)))
    return _wrap_symbol(lib_id, "U", lib_id.split(":")[-1], g, pins)


def _gen_sym_power(lib_id: str, sym_name: str) -> str:
    if sym_name == "PWR_FLAG":
        g = ['\t\t\t(polyline (pts (xy 0 0) (xy 0 1.27) (xy -1.016 2.286) (xy 0 3.302) (xy 1.016 2.286) (xy 0 1.27)) (stroke (width 0) (type default)) (fill (type none)))']
        pins = [_sym_pin("power_out", 0.0, 0.0, 90, 0.0, "pwr", "1")]
        return _wrap_symbol(lib_id, "#FLG", "PWR_FLAG", g, pins, is_power=True, hide_pin_names=True, hide_pin_numbers=True)
    is_gnd = sym_name.upper() in ("GND", "GNDPWR", "AGND", "DGND", "PGND", "EARTH", "PROTECTIVE_EARTH")
    if is_gnd:
        g = ['\t\t\t(polyline (pts (xy 0 0) (xy 0 -1.27) (xy 1.27 -1.27) (xy 0 -2.54) (xy -1.27 -1.27) (xy 0 -1.27)) (stroke (width 0) (type default)) (fill (type none)))']
        pins = [_sym_pin("power_in", 0.0, 0.0, 270, 0.0, sym_name, "1")]
    else:
        g = ['\t\t\t(polyline (pts (xy -0.762 1.27) (xy 0 2.54) (xy 0.762 1.27)) (stroke (width 0) (type default)) (fill (type none)))',
             '\t\t\t(polyline (pts (xy 0 0) (xy 0 2.54)) (stroke (width 0) (type default)) (fill (type none)))']
        pins = [_sym_pin("power_in", 0.0, 0.0, 90, 0.0, sym_name, "1")]
    return _wrap_symbol(lib_id, "#PWR", sym_name, g, pins, is_power=True, hide_pin_names=True, hide_pin_numbers=True)


def _gen_sym_mechanical(lib_id: str, plated: bool = False) -> str:
    g = ['\t\t\t(circle (center 0 0) (radius 1.27) (stroke (width 0.254) (type default)) (fill (type none)))']
    pins = [_sym_pin("input", -3.81, 0.0, 0, 2.54, "1", "1")] if plated else []
    ref = "TP" if "TestPoint" in lib_id else "FID" if "Fiducial" in lib_id else "H"
    return _wrap_symbol(lib_id, ref, lib_id.split(":")[-1], g, pins, in_bom=False, on_board=True)


# ==============================================================================
# Curated Catalog Registry (65+ Parts, Connectors, Passives, ICs & Mechanical)
# ==============================================================================

def _build_catalog() -> Dict[str, CatalogPart]:
    items: List[CatalogPart] = []

    def add(part: CatalogPart) -> None:
        items.append(part)

    # --- 1. Connectors (Linked directly to env_core/connectors.py family IDs) ---
    add(CatalogPart(
        id="usb-c-16p", category="connector", description="USB Type-C 16-pin USB 2.0 SMD Receptacle (HRO TYPE-C-31-M-12)",
        symbol_id="Connector:USB_C_Receptacle_USB2.0_16P",
        footprint_id="Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12",
        pin_count=16, connector_family="usb-c", pitch_mm=0.50, rated_amps=3.0, rated_volts=20.0,
        gauge_awg=(20, 30), mating_part="USB-C Plug", height_mm=3.26, jlcpcb_rot_offset=0.0,
        default_mpn="TYPE-C-31-M-12", default_lcsc="C165948",
        pin_names={"A1B12": "GND", "A4B9": "VBUS", "A5": "CC1", "B5": "CC2", "A6": "D+", "B6": "D+", "A7": "D-", "B7": "D-", "A8": "SBU1", "B8": "SBU2", "B4A9": "VBUS", "B1A12": "GND", "S1": "SHIELD"},
        aliases=("usb-c", "usb-c-16", "usbc", "type-c"),
    ))

    for n in range(2, 9):
        add(CatalogPart(
            id=f"jst-sh-{n}", category="connector", description=f"JST SH 1.00mm {n}-pin SMD Horizontal Header (Qwiic/STEMMA)",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"Connector_JST:JST_SH_SM0{n}B-SRSS-TB_1x{n:02d}-1MP_P1.00mm_Horizontal",
            pin_count=n, connector_family="jst-sh", pitch_mm=1.00, rated_amps=1.0, rated_volts=50.0,
            gauge_awg=(28, 32), mating_part=f"SHR-{n:02d}V-S-B", height_mm=2.95, jlcpcb_rot_offset=0.0,
            default_mpn=f"SM0{n}B-SRSS-TB", default_lcsc="C160404" if n == 4 else "",
            aliases=(f"jst-sh-{n}p", f"qwiic-{n}") if n == 4 else (f"jst-sh-{n}p",),
        ))

    for n in range(2, 9):
        add(CatalogPart(
            id=f"jst-gh-{n}", category="connector", description=f"JST GH 1.25mm {n}-pin SMD Locking Header (Pixhawk/Dronecode)",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"Connector_JST:JST_GH_SM0{n}B-GHS-TB_1x{n:02d}-1MP_P1.25mm_Horizontal",
            pin_count=n, connector_family="jst-gh", pitch_mm=1.25, rated_amps=1.0, rated_volts=50.0,
            gauge_awg=(26, 30), mating_part=f"GHR-{n:02d}V-S", height_mm=4.05, jlcpcb_rot_offset=0.0,
            default_mpn=f"SM0{n}B-GHS-TB", default_lcsc="",
            aliases=(f"jst-gh-{n}p",),
        ))

    for n in range(2, 9):
        add(CatalogPart(
            id=f"jst-ph-{n}", category="connector", description=f"JST PH 2.00mm {n}-pin THT Vertical Header",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"Connector_JST:JST_PH_B{n}B-PH-K_1x{n:02d}_P2.00mm_Vertical",
            pin_count=n, connector_family="jst-ph", pitch_mm=2.00, rated_amps=2.0, rated_volts=100.0,
            gauge_awg=(24, 32), mating_part=f"PHR-{n}", height_mm=6.0, jlcpcb_rot_offset=0.0,
            default_mpn=f"B{n}B-PH-K-S", default_lcsc="C131337" if n == 2 else "",
            aliases=(f"jst-ph-{n}p",),
        ))

    for n in range(2, 11):
        add(CatalogPart(
            id=f"jst-xh-{n}", category="connector", description=f"JST XH 2.50mm {n}-pin THT Vertical Header",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"Connector_JST:JST_XH_B{n}B-XH-A_1x{n:02d}_P2.50mm_Vertical",
            pin_count=n, connector_family="jst-xh", pitch_mm=2.50, rated_amps=3.0, rated_volts=250.0,
            gauge_awg=(22, 30), mating_part=f"XHP-{n}", height_mm=7.0, jlcpcb_rot_offset=0.0,
            default_mpn=f"B{n}B-XH-A", default_lcsc="C157993" if n == 2 else "",
            aliases=(f"jst-xh-{n}p",),
        ))

    for n in (2, 4, 6, 8, 10, 12):
        add(CatalogPart(
            id=f"micro-fit-{n}", category="connector", description=f"Molex Micro-Fit 3.0 {n}-pin Dual-Row Vertical Header",
            symbol_id=f"Connector_Generic:Conn_02x{n // 2:02d}_Top_Bottom",
            footprint_id=f"Connector_Molex:Molex_Micro-Fit_3.0_43045-{n:02d}12_2x{n // 2:02d}_P3.00mm_Vertical",
            pin_count=n, connector_family="micro-fit", pitch_mm=3.00, rated_amps=5.0, rated_volts=600.0,
            gauge_awg=(18, 30), mating_part=f"43025-{n:02d}00", height_mm=9.9,
            default_mpn=f"43045-{n:02d}12", aliases=(f"molex-micro-fit-{n}",),
        ))

    for n in (2, 4, 6, 8):
        add(CatalogPart(
            id=f"mini-fit-{n}", category="connector", description=f"Molex Mini-Fit Jr 4.20mm {n}-pin Dual-Row Vertical Header",
            symbol_id=f"Connector_Generic:Conn_02x{n // 2:02d}_Top_Bottom",
            footprint_id=f"Connector_Molex:Molex_Mini-Fit_Jr_5566-{n:02d}A_2x{n // 2:02d}_P4.20mm_Vertical",
            pin_count=n, connector_family="mini-fit", pitch_mm=4.20, rated_amps=9.0, rated_volts=600.0,
            gauge_awg=(16, 24), mating_part=f"39-01-2{n:02d}0", height_mm=12.8,
            default_mpn=f"5566-{n:02d}A", aliases=(f"molex-mini-fit-{n}",),
        ))

    for n in range(2, 9):
        add(CatalogPart(
            id=f"picoblade-{n}", category="connector", description=f"Molex PicoBlade 1.25mm {n}-pin SMD Horizontal Header",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"Connector_Molex:Molex_PicoBlade_53261-{n:02d}71_1x{n:02d}-1MP_P1.25mm_Horizontal",
            pin_count=n, connector_family="molex-picoblade", pitch_mm=1.25, rated_amps=1.0, rated_volts=125.0,
            gauge_awg=(26, 32), mating_part=f"51021-{n:02d}00", height_mm=3.4,
            default_mpn=f"53261-{n:02d}71", aliases=(f"molex-picoblade-{n}",),
        ))

    add(CatalogPart(
        id="xt30", category="connector", description="AMASS XT30U-M 30A High-Current Power Connector",
        symbol_id="Connector_Generic:Conn_01x02",
        footprint_id="Connector_AMASS:AMASS_XT30U-M_1x02_P5.0mm_Vertical",
        pin_count=2, connector_family="xt30", pitch_mm=5.0, rated_amps=15.0, rated_volts=500.0,
        gauge_awg=(16, 20), mating_part="XT30U-F", height_mm=12.4,
        pin_names={"1": "V+", "2": "GND"}, default_mpn="XT30U-M", default_lcsc="C2913283",
        aliases=("xt30-2", "amass-xt30"),
    ))
    add(CatalogPart(
        id="xt60", category="connector", description="AMASS XT60PW-M 60A High-Current Right-Angle Power Connector",
        symbol_id="Connector_Generic:Conn_01x02",
        footprint_id="Connector_AMASS:AMASS_XT60PW-M_1x02_P7.20mm_Horizontal",
        pin_count=2, connector_family="xt60", pitch_mm=7.2, rated_amps=30.0, rated_volts=500.0,
        gauge_awg=(10, 16), mating_part="XT60H-F", height_mm=8.1,
        pin_names={"1": "V+", "2": "GND"}, default_mpn="XT60PW-M", default_lcsc="C2913286",
        aliases=("xt60-2", "amass-xt60", "xt60pw"),
    ))
    add(CatalogPart(
        id="xt90", category="connector", description="AMASS XT90-M 90A High-Current Power Connector",
        symbol_id="Connector_Generic:Conn_01x02",
        footprint_id="Connector_AMASS:AMASS_XT90-M_1x02_P11.00mm_Vertical",
        pin_count=2, connector_family="xt90", pitch_mm=11.0, rated_amps=45.0, rated_volts=500.0,
        gauge_awg=(8, 12), mating_part="XT90-F", height_mm=20.0,
        pin_names={"1": "V+", "2": "GND"}, default_mpn="XT90-M", aliases=("xt90-2", "amass-xt90"),
    ))

    for n in range(2, 9):
        add(CatalogPart(
            id=f"phoenix-3.81-{n}", category="connector", description=f"Phoenix Contact MC 1.5/{n}-G-3.81 {n}-pin 3.81mm Header",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"TerminalBlock_Phoenix:TerminalBlock_Phoenix_MC-1,5-{n}-G-3.81_1x{n:02d}_P3.81mm_Horizontal",
            pin_count=n, connector_family="phoenix-381", pitch_mm=3.81, rated_amps=8.0, rated_volts=160.0,
            gauge_awg=(16, 28), mating_part=f"MC 1,5/{n}-ST-3,81", height_mm=7.25,
            default_mpn=f"1803277-{n}", aliases=(f"terminal-3.81-{n}",),
        ))
        add(CatalogPart(
            id=f"phoenix-5.08-{n}", category="connector", description=f"Phoenix Contact MKDS 1.5/{n}-5.08 {n}-pin 5.08mm Screw Terminal",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-{n}-5.08_1x{n:02d}_P5.08mm_Horizontal",
            pin_count=n, connector_family="mkds-15", pitch_mm=5.08, rated_amps=15.0, rated_volts=300.0,
            gauge_awg=(14, 26), mating_part="Ferrule / bare wire", height_mm=13.8,
            default_mpn=f"MKDS 1,5/{n}-5,08", default_lcsc="C395890" if n == 2 else "",
            aliases=(f"screw-5.08-{n}", f"terminal-5.08-{n}"),
        ))

    for n in (2, 3, 4, 5, 6, 8, 10):
        add(CatalogPart(
            id=f"header-1x{n}", category="connector", description=f"2.54mm Pin Header 1x{n} Vertical",
            symbol_id=f"Connector_Generic:Conn_01x{n:02d}",
            footprint_id=f"Connector_PinHeader_2.54mm:PinHeader_1x{n:02d}_P2.54mm_Vertical",
            pin_count=n, connector_family="pin-header-254", pitch_mm=2.54, rated_amps=3.0, rated_volts=250.0,
            gauge_awg=(22, 28), mating_part=f"DuPont 1x{n}", height_mm=8.6,
            aliases=(f"pinheader-1x{n}", f"dupont-{n}"),
        ))
    for cols in (2, 3, 4, 5, 8, 10):
        add(CatalogPart(
            id=f"header-2x{cols}", category="connector", description=f"2.54mm Pin Header 2x{cols} Vertical",
            symbol_id=f"Connector_Generic:Conn_02x{cols:02d}_Odd_Even",
            footprint_id=f"Connector_PinHeader_2.54mm:PinHeader_2x{cols:02d}_P2.54mm_Vertical",
            pin_count=2 * cols, connector_family="pin-header-254-2r", pitch_mm=2.54, rated_amps=3.0, rated_volts=250.0,
            gauge_awg=(22, 28), mating_part=f"IDC 2x{cols}", height_mm=8.6,
            aliases=(f"pinheader-2x{cols}",),
        ))

    add(CatalogPart(
        id="swd-10", category="connector", description="ARM Cortex-M 10-pin 1.27mm SWD Debug Header",
        symbol_id="Connector_Generic:Conn_02x05_Odd_Even",
        footprint_id="Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical_SMD",
        pin_count=10, connector_family="swd-10", pitch_mm=1.27, rated_amps=1.0, rated_volts=50.0,
        gauge_awg=(28, 30), mating_part="10-pin 1.27mm IDC Ribbon", height_mm=5.1,
        pin_names={"1": "VTREF", "2": "SWDIO", "3": "GND", "4": "SWCLK", "5": "GND", "6": "SWO", "7": "KEY", "8": "NC", "9": "GND", "10": "nRESET"},
        default_mpn="FTSH-105-01-L-DV-K", default_lcsc="C2906249",
        aliases=("cortex-swd", "swd-10p", "jtag-swd-10"),
    ))
    add(CatalogPart(
        id="rj45", category="connector", description="Shielded RJ45 8P8C Ethernet Jack Horizontal",
        symbol_id="Connector_Generic:Conn_01x08",
        footprint_id="Connector_RJ:RJ45_Amphenol_RJHSE5380",
        pin_count=8, connector_family="rj45", pitch_mm=1.27, rated_amps=1.5, rated_volts=125.0,
        gauge_awg=(24, 26), mating_part="RJ45 Cat5e/Cat6 Plug", height_mm=13.5,
        default_mpn="RJHSE5380", aliases=("ethernet", "rj45-8p8c"),
    ))
    add(CatalogPart(
        id="sma", category="connector", description="SMA 50-ohm Vertical RF Coaxial Connector",
        symbol_id="Connector_Generic:Conn_01x02",
        footprint_id="Connector_Coaxial:SMA_Amphenol_132134_Vertical",
        pin_count=2, connector_family="sma", pitch_mm=2.54, rated_amps=1.0, rated_volts=335.0,
        mating_part="SMA Male Coax", height_mm=9.5,
        pin_names={"1": "RF", "2": "GND"}, default_mpn="132134", aliases=("sma-vert", "coax-sma"),
    ))
    add(CatalogPart(
        id="sma-edge", category="connector", description="SMA 50-ohm Edge-Launch SMD RF Coaxial Connector",
        symbol_id="Connector_Generic:Conn_01x02",
        footprint_id="Connector_Coaxial:SMA_Amphenol_132289_EdgeMount",
        pin_count=2, connector_family="sma", pitch_mm=2.54, rated_amps=1.0, rated_volts=335.0,
        mating_part="SMA Male Coax", height_mm=6.35,
        pin_names={"1": "RF", "2": "GND"}, default_mpn="132289", aliases=("sma-horizontal",),
    ))

    # --- 2. Passives & Discretes ---
    for pkg in ("0402", "0603", "0805", "1206", "1210", "2512"):
        met = _CHIP_METRIC[pkg]
        h_r = 0.5 if pkg in ("0402", "0603") else 0.65
        h_c = 0.5 if pkg == "0402" else 0.9 if pkg == "0603" else 1.35 if pkg == "0805" else 2.0
        add(CatalogPart(
            id=f"r-{pkg}", category="passive", description=f"SMD Resistor {pkg} ({met})",
            symbol_id="Device:R", footprint_id=f"Resistor_SMD:R_{pkg}_{met}",
            pin_count=2, pin_names={"1": "A", "2": "B"}, height_mm=h_r,
            aliases=(f"res-{pkg}", f"R_{pkg}"),
        ))
        add(CatalogPart(
            id=f"c-{pkg}", category="passive", description=f"SMD Ceramic Capacitor {pkg} ({met})",
            symbol_id="Device:C", footprint_id=f"Capacitor_SMD:C_{pkg}_{met}",
            pin_count=2, pin_names={"1": "A", "2": "B"}, height_mm=h_c,
            aliases=(f"cap-{pkg}", f"C_{pkg}"),
        ))
        add(CatalogPart(
            id=f"l-{pkg}", category="passive", description=f"SMD Chip Inductor {pkg} ({met})",
            symbol_id="Device:L", footprint_id=f"Inductor_SMD:L_{pkg}_{met}",
            pin_count=2, pin_names={"1": "A", "2": "B"}, height_mm=h_c,
            aliases=(f"ind-{pkg}", f"L_{pkg}"),
        ))
        if pkg in ("0402", "0603", "0805", "1206"):
            add(CatalogPart(
                id=f"led-{pkg}", category="discrete", description=f"SMD LED {pkg} ({met})",
                symbol_id="Device:LED", footprint_id=f"LED_SMD:LED_{pkg}_{met}",
                pin_count=2, pin_names={"1": "K", "2": "A"}, height_mm=0.8, jlcpcb_rot_offset=180.0,
                aliases=(f"LED_{pkg}",),
            ))

    for dkey, h_d, mpn, lcsc in (
        ("D_SMA", 2.3, "SS34", "C8678"),
        ("D_SMB", 2.4, "SMBJ28A", "C113674"),
        ("D_SMC", 2.6, "SMCJ28A", "C123210"),
        ("D_SOD-123", 1.1, "1N5819W", "C8598"),
        ("D_SOD-323", 1.0, "1N4148WS", "C2128"),
    ):
        short = dkey.lower().replace("d_", "diode-")
        add(CatalogPart(
            id=short, category="discrete", description=f"SMD Diode / TVS {dkey}",
            symbol_id="Device:D_Schottky" if dkey == "D_SMA" else "Device:D",
            footprint_id=f"Diode_SMD:{dkey}",
            pin_count=2, pin_names={"1": "K", "2": "A"}, height_mm=h_d, jlcpcb_rot_offset=180.0,
            default_mpn=mpn, default_lcsc=lcsc, aliases=(dkey.lower(),),
        ))

    for dia, ht, pitch in ((6.3, 7.7, 2.50), (8.0, 10.0, 3.50), (10.0, 10.0, 5.00)):
        dtag = f"{dia:g}"
        htag = f"{ht:g}"
        add(CatalogPart(
            id=f"elec-smd-{dtag}mm", category="passive", description=f"SMD Electrolytic Capacitor {dtag}x{htag}mm",
            symbol_id="Device:C_Polarized", footprint_id=f"Capacitor_SMD:CP_Elec_{dtag}x{htag}",
            pin_count=2, pin_names={"1": "+", "2": "-"}, height_mm=ht, jlcpcb_rot_offset=180.0,
            aliases=(f"cp-elec-{dtag}",),
        ))
        add(CatalogPart(
            id=f"elec-tht-{dtag}mm", category="passive", description=f"THT Radial Electrolytic Capacitor D{dtag}mm P{pitch:.2f}mm",
            symbol_id="Device:C_Polarized", footprint_id=f"Capacitor_THT:CP_Radial_D{dia:.1f}mm_P{pitch:.2f}mm",
            pin_count=2, pin_names={"1": "+", "2": "-"}, height_mm=ht + 2.5,
            aliases=(f"cp-radial-{dtag}",),
        ))

    for sz, ht in ((4, 2.0), (6, 4.5), (10, 4.0), (12, 6.0)):
        add(CatalogPart(
            id=f"ind-{sz}x{sz}", category="passive", description=f"Shielded Power Inductor {sz}x{sz}mm H{ht:g}mm",
            symbol_id="Device:L", footprint_id=f"Inductor_SMD:L_{sz}x{sz}_H{ht:g}mm",
            pin_count=2, pin_names={"1": "1", "2": "2"}, height_mm=ht,
            aliases=(f"inductor-{sz}x{sz}",),
        ))

    add(CatalogPart(
        id="tact-switch-6mm", category="discrete", description="SMD Tactile Pushbutton Switch 6x6mm",
        symbol_id="Connector_Generic:Conn_01x02", footprint_id="Button_Switch_SMD:SW_SPST_TL3342",
        pin_count=2, pin_names={"1": "A", "2": "B"}, height_mm=4.3, aliases=("sw-push", "button"),
    ))
    add(CatalogPart(
        id="crystal-3225", category="discrete", description="SMD 3225 4-Pin Quartz Crystal",
        symbol_id="Connector_Generic:Conn_01x04", footprint_id="Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm",
        pin_count=4, pin_names={"1": "X1", "2": "GND", "3": "X2", "4": "GND"}, height_mm=0.8,
        aliases=("xtal-3225",),
    ))

    # --- 3. IC & Transistor Packages ---
    add(CatalogPart(
        id="sot-23", category="discrete", description="SOT-23 3-Pin SMD Transistor/MOSFET",
        symbol_id="Transistor_FET:AO3400A", footprint_id="Package_TO_SOT_SMD:SOT-23",
        pin_count=3, pin_names={"1": "G", "2": "S", "3": "D"}, pitch_mm=0.95, height_mm=1.1,
        jlcpcb_rot_offset=180.0, default_mpn="AO3400A", default_lcsc="C20917",
        aliases=("sot23", "ao3400a", "nmos-sot23"),
    ))
    add(CatalogPart(
        id="sot-23-5", category="ic", description="SOT-23-5 5-Pin SMD Regulator/Op-Amp",
        symbol_id="Package_IC:Generic_5", footprint_id="Package_TO_SOT_SMD:SOT-23-5",
        pin_count=5, pitch_mm=0.95, height_mm=1.2, jlcpcb_rot_offset=180.0, aliases=("sot23-5",),
    ))
    add(CatalogPart(
        id="sot-23-6", category="ic", description="SOT-23-6 6-Pin SMD IC",
        symbol_id="Package_IC:Generic_6", footprint_id="Package_TO_SOT_SMD:SOT-23-6",
        pin_count=6, pitch_mm=0.95, height_mm=1.2, jlcpcb_rot_offset=180.0, aliases=("sot23-6",),
    ))
    add(CatalogPart(
        id="sot-223", category="ic", description="SOT-223-3 LDO / Power Transistor (Tab = Pin 2)",
        symbol_id="Regulator_Linear:AMS1117-3.3", footprint_id="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        pin_count=3, pin_names={"1": "GND", "2": "VO", "3": "VI"}, pitch_mm=2.30, height_mm=1.8,
        jlcpcb_rot_offset=270.0, default_mpn="AMS1117-3.3", default_lcsc="C6186",
        aliases=("sot223", "ams1117-3.3", "ams1117"),
    ))
    add(CatalogPart(
        id="soic-8", category="ic", description="SOIC-8 3.9x4.9mm P1.27mm SMD IC",
        symbol_id="Package_IC:Generic_8", footprint_id="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        pin_count=8, pitch_mm=1.27, height_mm=1.75, jlcpcb_rot_offset=270.0, aliases=("soic8",),
    ))
    add(CatalogPart(
        id="soic-16", category="ic", description="SOIC-16 3.9x9.9mm P1.27mm SMD IC",
        symbol_id="Package_IC:Generic_16", footprint_id="Package_SO:SOIC-16_3.9x9.9mm_P1.27mm",
        pin_count=16, pitch_mm=1.27, height_mm=1.75, jlcpcb_rot_offset=270.0, aliases=("soic16",),
    ))
    add(CatalogPart(
        id="tssop-16", category="ic", description="TSSOP-16 4.4x5mm P0.65mm SMD IC",
        symbol_id="Package_IC:Generic_16", footprint_id="Package_SO:TSSOP-16_4.4x5mm_P0.65mm",
        pin_count=16, pitch_mm=0.65, height_mm=1.2, jlcpcb_rot_offset=270.0, aliases=("tssop16",),
    ))
    add(CatalogPart(
        id="tssop-20", category="ic", description="TSSOP-20 4.4x6.5mm P0.65mm SMD IC",
        symbol_id="Package_IC:Generic_20", footprint_id="Package_SO:TSSOP-20_4.4x6.5mm_P0.65mm",
        pin_count=20, pitch_mm=0.65, height_mm=1.2, jlcpcb_rot_offset=270.0, aliases=("tssop20",),
    ))
    for n, body, ep in ((16, 3, 1.7), (24, 4, 2.6), (32, 5, 3.45), (48, 7, 5.15)):
        add(CatalogPart(
            id=f"qfn-{n}", category="ic", description=f"QFN-{n} {body}x{body}mm P0.5mm Leadless IC with Exposed Thermal Pad",
            symbol_id=f"Package_IC:Generic_{n}_EP",
            footprint_id=f"Package_DFN_QFN:QFN-{n}-1EP_{body}x{body}mm_P0.5mm_EP{ep:g}x{ep:g}mm",
            pin_count=n + 1, pitch_mm=0.50, height_mm=0.9, jlcpcb_rot_offset=270.0,
            aliases=(f"qfn{n}",),
        ))
    for n, body in ((48, 7), (64, 10)):
        add(CatalogPart(
            id=f"lqfp-{n}", category="ic", description=f"LQFP-{n} {body}x{body}mm P0.5mm Quad Flat Package",
            symbol_id=f"Package_IC:Generic_{n}",
            footprint_id=f"Package_QFP:LQFP-{n}_{body}x{body}mm_P0.5mm",
            pin_count=n, pitch_mm=0.50, height_mm=1.6, jlcpcb_rot_offset=270.0,
            aliases=(f"lqfp{n}", f"tqfp-{n}"),
        ))
    add(CatalogPart(
        id="to-252", category="discrete", description="TO-252 (DPAK) Power MOSFET/Regulator",
        symbol_id="Device:Q_NMOS_GDS", footprint_id="Package_TO_SOT_SMD:TO-252-2",
        pin_count=3, pin_names={"1": "G", "2": "D", "3": "S"}, pitch_mm=2.28, height_mm=2.4,
        jlcpcb_rot_offset=270.0, aliases=("dpak", "to252"),
    ))
    add(CatalogPart(
        id="to-263", category="discrete", description="TO-263 (D2PAK) High-Power MOSFET/Regulator",
        symbol_id="Device:Q_NMOS_GDS", footprint_id="Package_TO_SOT_SMD:TO-263-2",
        pin_count=3, pin_names={"1": "G", "2": "D", "3": "S"}, pitch_mm=2.54, height_mm=4.6,
        jlcpcb_rot_offset=270.0, aliases=("d2pak", "to263"),
    ))
    add(CatalogPart(
        id="to-220", category="discrete", description="TO-220-3 Vertical THT Power Transistor",
        symbol_id="Device:Q_NMOS_GDS", footprint_id="Package_TO_SOT_THT:TO-220-3_Vertical",
        pin_count=3, pin_names={"1": "G", "2": "D", "3": "S"}, pitch_mm=2.54, height_mm=19.0,
        aliases=("to220", "to-220-vert"),
    ))
    add(CatalogPart(
        id="to-220-horiz", category="discrete", description="TO-220-3 Horizontal THT Power Transistor",
        symbol_id="Device:Q_NMOS_GDS", footprint_id="Package_TO_SOT_THT:TO-220-3_Horizontal_TabDown",
        pin_count=3, pin_names={"1": "G", "2": "D", "3": "S"}, pitch_mm=2.54, height_mm=4.6,
        aliases=("to220-horiz",),
    ))

    # --- 4. Mechanical (Mounting Holes NPTH + Plated, Fiducials, Test Points) ---
    for mname, drill, pad in (("M2", 2.2, 4.4), ("M2.5", 2.7, 5.4), ("M3", 3.2, 6.0), ("M4", 4.3, 8.0)):
        add(CatalogPart(
            id=f"hole-{mname.lower()}", category="mechanical", description=f"{mname} NPTH Mounting Hole ({drill}mm drill)",
            symbol_id="Mechanical:MountingHole", footprint_id=f"MountingHole:MountingHole_{drill}mm_{mname}",
            pin_count=0, height_mm=0.0, aliases=(f"mounting-{mname.lower()}", f"{mname.lower()}-hole"),
        ))
        add(CatalogPart(
            id=f"hole-{mname.lower()}-pad", category="mechanical", description=f"{mname} Plated Mounting Hole ({drill}mm drill, {pad}mm pad)",
            symbol_id="Mechanical:MountingHole_Pad", footprint_id=f"MountingHole:MountingHole_{drill}mm_{mname}_Pad",
            pin_count=1, pin_names={"1": "GND"}, height_mm=0.0, aliases=(f"{mname.lower()}-pad",),
        ))
    add(CatalogPart(
        id="fiducial-1mm", category="mechanical", description="1.0mm Optical Fiducial with 2.0mm Mask Opening",
        symbol_id="Mechanical:Fiducial", footprint_id="Fiducial:Fiducial_1mm_Mask2mm",
        pin_count=0, height_mm=0.0, aliases=("fiducial", "fid-1mm"),
    ))
    add(CatalogPart(
        id="testpoint-1.5mm", category="mechanical", description="1.5mm SMD Test Point Pad",
        symbol_id="Connector:TestPoint", footprint_id="TestPoint:TestPoint_Pad_D1.5mm",
        pin_count=1, pin_names={"1": "TP"}, height_mm=0.0, aliases=("tp-1.5", "testpoint"),
    ))

    return {p.id: p for p in items}


CATALOG: Dict[str, CatalogPart] = _build_catalog()
_ALIAS_INDEX: Dict[str, CatalogPart] = {}
_FP_INDEX: Dict[str, CatalogPart] = {}
for _p in CATALOG.values():
    _ALIAS_INDEX[_p.id.lower()] = _p
    _FP_INDEX[_p.footprint_id.lower()] = _p
    _FP_INDEX[_p.footprint_id.split(":", 1)[-1].lower()] = _p
    for _al in _p.aliases:
        _ALIAS_INDEX[_al.lower()] = _p


# ==============================================================================
# Public Lookup, Generator & Mapping APIs
# ==============================================================================

def lookup_part(query: Union[str, CatalogPart]) -> Optional[CatalogPart]:
    """Resolve an alias (`'usb-c'`, `'jst-xh-4'`, `'r-0603'`), KiCad footprint ID, or part ID to a `CatalogPart`."""
    if isinstance(query, CatalogPart):
        return query
    if not query:
        return None
    q = str(query).strip().lower()
    if q in _ALIAS_INDEX:
        return _ALIAS_INDEX[q]
    if q in _FP_INDEX:
        return _FP_INDEX[q]
    tail = q.split(":", 1)[-1]
    if tail in _FP_INDEX:
        return _FP_INDEX[tail]
    return None


def list_parts(category: Optional[str] = None, query: Optional[str] = None) -> List[CatalogPart]:
    """List catalog parts filtered optionally by category and/or multi-token substring query."""
    out = list(CATALOG.values())
    if category:
        cat = category.strip().lower()
        out = [p for p in out if p.category.lower() == cat]
    if query:
        toks = [t for t in re.split(r"[\s:_-]+", query.strip().lower()) if t]
        out = [
            p for p in out
            if all(
                tok in f"{p.id} {p.description} {p.footprint_id} {p.symbol_id} {p.connector_family or ''} {' '.join(p.aliases)}".lower()
                for tok in toks
            )
        ]
    return out


def generate_footprint_sexpr(fp_id_or_alias: Union[str, CatalogPart]) -> Optional[str]:
    """Generate a valid datasheet-accurate KiCad `.kicad_mod` S-expression for any catalog or parametric footprint."""
    part = lookup_part(fp_id_or_alias)
    fp_id = part.footprint_id if part else str(fp_id_or_alias)
    _, _, name = fp_id.partition(":") if ":" in fp_id else ("", "", fp_id)
    if not name:
        return None

    # 1. 2-pin SMD chips (R/C/L/LED/Fuse)
    m = re.match(r"^(R|C|L|LED|D|Fuse)_(0402|0603|0805|1206|1210|2512)(?:_|$)", name)
    if m:
        return _gen_chip_2pin(name, m.group(2), polarized=m.group(1) in ("LED", "D"))

    # 2. SMD diodes / TVS
    for dk in _DIODE_DIMS:
        if name == dk or name.startswith(dk + "_"):
            return _gen_diode_smd(name, dk)

    # 3. Electrolytic capacitors (SMD & THT Radial)
    m = re.match(r"^CP_Elec_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)", name)
    if m:
        return _gen_electrolytic_smd(name, float(m.group(1)), float(m.group(2)))
    m = re.match(r"^CP_Radial_D(\d+(?:\.\d+)?)mm_P(\d+(?:\.\d+)?)mm", name)
    if m:
        return _gen_electrolytic_tht(name, float(m.group(1)), float(m.group(2)))

    # 4. Shielded Power Inductors
    m = re.match(r"^L_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)(?:_H(\d+(?:\.\d+)?)(?:mm)?)?", name)
    if m:
        return _gen_inductor_smd(name, float(m.group(1)), float(m.group(3) or 4.0))

    # 5. SOT / TO / DPAK / D2PAK
    if name == "SOT-23":
        return _gen_sot23(name, 3)
    if name == "SOT-23-5":
        return _gen_sot23(name, 5)
    if name == "SOT-23-6":
        return _gen_sot23(name, 6)
    if name.startswith("SOT-223"):
        tab = "2" if "TabPin2" in name else "4"
        return _gen_sot223(name, tab)
    if name.startswith("TO-252"):
        return _gen_dpak(name, is_d2pak=False)
    if name.startswith("TO-263"):
        return _gen_dpak(name, is_d2pak=True)
    if name.startswith("TO-220"):
        return _gen_to220(name, horizontal="Horizontal" in name)

    # 6. SOIC / TSSOP / QFN / LQFP
    m = re.match(r"^SOIC-(\d+)", name)
    if m:
        npin = int(m.group(1))
        bh = 4.9 if npin <= 8 else 9.9 if npin <= 16 else (npin / 2) * 1.27
        return _gen_dual_row_ic(name, npin, 1.27, 3.9, bh, 2.475, 1.95, 0.60)
    m = re.match(r"^TSSOP-(\d+)", name)
    if m:
        npin = int(m.group(1))
        bh = 5.0 if npin <= 16 else 6.5 if npin <= 20 else (npin / 2) * 0.65
        return _gen_dual_row_ic(name, npin, 0.65, 4.4, bh, 2.875, 1.475, 0.42)
    m = re.match(r"^QFN-(\d+)(?:-1EP)?_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)mm_P(\d+(?:\.\d+)?)mm(?:_EP(\d+(?:\.\d+)?)x)?", name)
    if m:
        npin, body, pitch = int(m.group(1)), float(m.group(2)), float(m.group(4))
        ep = float(m.group(5)) if m.group(5) else body * 0.62
        return _gen_quad_ic(name, npin, pitch, body, body - 0.15, 0.80, min(0.28, pitch * 0.56), ep=ep)
    m = re.match(r"^[LT]QFP-(\d+)_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)mm_P(\d+(?:\.\d+)?)mm", name)
    if m:
        npin, body, pitch = int(m.group(1)), float(m.group(2)), float(m.group(4))
        return _gen_quad_ic(name, npin, pitch, body, body + 1.40, 1.45, min(0.30, pitch * 0.58), ep=0.0)

    # 7. USB-C, RJ45, SMA
    if "USB_C_Receptacle" in name:
        return _gen_usbc_16p(name)
    if "RJ45" in name:
        return _gen_rj45(name)
    if name.startswith("SMA_"):
        return _gen_sma(name, edge=("Edge" in name or "Horizontal" in name))

    # 8. JST Connectors (SH, GH, PH, XH, VH)
    m = re.match(r"^JST_SH_.*_1x(\d+)", name)
    if m:
        return _gen_jst_smd(name, int(m.group(1)), 1.00, 1.50, 4.30, horizontal="Vertical" not in name)
    m = re.match(r"^JST_GH_.*_1x(\d+)", name)
    if m:
        return _gen_jst_smd(name, int(m.group(1)), 1.25, 1.65, 4.60, horizontal="Vertical" not in name)
    m = re.match(r"^JST_PH_.*_1x(\d+)", name)
    if m:
        horiz = "Horizontal" in name
        return _gen_jst_tht(name, int(m.group(1)), 2.00, 0.75, 1.35, 1.95, 1.70, 6.20 if horiz else 2.80)
    m = re.match(r"^JST_XH_.*_1x(\d+)", name)
    if m:
        horiz = "Horizontal" in name
        return _gen_jst_tht(name, int(m.group(1)), 2.50, 0.95, 1.70, 2.45, 2.35, 7.70 if horiz else 3.40)
    m = re.match(r"^JST_VH_.*_1x(\d+)", name)
    if m:
        return _gen_jst_tht(name, int(m.group(1)), 3.96, 1.65, 2.75, 1.95, 3.40, 5.10)

    # 9. Molex Micro-Fit, Mini-Fit, PicoBlade
    m = re.match(r"^Molex_Micro-Fit_3\.0_.*_(\d)x(\d+)_P3\.00mm", name)
    if m:
        rows, cols = int(m.group(1)), int(m.group(2))
        return _gen_molex_fit(name, rows * cols, rows, 3.00, 1.02, 1.85, horizontal="Horizontal" in name)
    m = re.match(r"^Molex_Mini-Fit_Jr_.*_(\d)x(\d+)_P4\.20mm", name)
    if m:
        rows, cols = int(m.group(1)), int(m.group(2))
        return _gen_molex_fit(name, rows * cols, rows, 4.20, 1.40, 2.60, horizontal="Horizontal" in name)
    m = re.match(r"^Molex_PicoBlade_.*_1x(\d+)", name)
    if m:
        return _gen_jst_smd(name, int(m.group(1)), 1.25, 1.50, 4.20, horizontal="Vertical" not in name)

    # 10. XT30 / XT60 / XT90
    if "XT30" in name:
        return _gen_xt_power(name, 5.0, 2.1, 3.6, 10.2, 5.2, horizontal=("PW" in name or "Horizontal" in name))
    if "XT60" in name:
        return _gen_xt_power(name, 7.2, 3.3, 5.2, 15.8, 8.1, horizontal=("PW" in name or "Horizontal" in name))
    if "XT90" in name:
        return _gen_xt_power(name, 11.0, 4.6, 7.0, 21.5, 10.5, horizontal=("PW" in name or "Horizontal" in name))

    # 11. Phoenix Terminal Blocks
    m = re.match(r"^TerminalBlock_Phoenix_.*_1x(\d+)_P(\d+(?:\.\d+)?)mm", name)
    if m:
        return _gen_phoenix(name, int(m.group(1)), float(m.group(2)), horizontal="Vertical" not in name)

    # 12. Pin Headers 1xN & 2xN (2.54mm / 1.27mm)
    m = re.match(r"^PinHeader_1x(\d+)_P(\d+(?:\.\d+)?)mm", name)
    if m:
        return _gen_pin_header_1x(name, int(m.group(1)), float(m.group(2)), smd="SMD" in name, horizontal="Horizontal" in name)
    m = re.match(r"^PinHeader_2x(\d+)_P(\d+(?:\.\d+)?)mm", name)
    if m:
        return _gen_pin_header_2x(name, int(m.group(1)), float(m.group(2)), smd="SMD" in name)

    # 13. MountingHole / Fiducial / TestPoint / Switch / Crystal
    m = re.match(r"^MountingHole_(\d+(?:\.\d+)?)mm_(M[\d.]+)(_Pad)?", name)
    if m:
        drill = float(m.group(1))
        pad = round(drill * 1.9, 1) if m.group(3) else None
        return _gen_mounting_hole(name, drill, pad)
    m = re.match(r"^Fiducial_(\d+(?:\.\d+)?)mm_Mask(\d+(?:\.\d+)?)mm", name)
    if m:
        return _gen_fiducial(name, float(m.group(1)), float(m.group(2)))
    m = re.match(r"^TestPoint_(?:THT)?Pad_D(\d+(?:\.\d+)?)mm(?:_Drill(\d+(?:\.\d+)?)mm)?", name)
    if m:
        return _gen_testpoint(name, float(m.group(1)), float(m.group(2) or 0.0))
    if name.startswith("SW_"):
        return _gen_tactile_switch(name)
    if name.startswith("Crystal_SMD"):
        return _gen_crystal_3225(name)

    return None


def generate_symbol_sexpr(sym_id_or_alias: Union[str, CatalogPart]) -> Optional[str]:
    """Generate a valid KiCad `.kicad_sym` `(symbol "Lib:Name" ...)` block for offline/standalone boards."""
    part = lookup_part(sym_id_or_alias)
    if isinstance(sym_id_or_alias, CatalogPart):
        lib_id = sym_id_or_alias.symbol_id
    else:
        lib_id = part.symbol_id if (part and ":" not in sym_id_or_alias) else sym_id_or_alias
    if ":" not in lib_id:
        return None
    lib_name, sym_name = lib_id.split(":", 1)

    # Power symbols (`power:GND`, `power:+24V`, `power:+3V3`, `power:PWR_FLAG`, etc.)
    if lib_name == "power":
        return _gen_sym_power(lib_id, sym_name)

    # Basic Device symbols
    if lib_name == "Device":
        if sym_name in ("R", "R_Small", "R_US"):
            return _gen_sym_2pin_vertical(lib_id, "R", "R", "1", "2", style="R")
        if sym_name in ("C", "C_Small", "C_Polarized", "C_Polarized_Small", "CP"):
            return _gen_sym_2pin_vertical(lib_id, "C", sym_name, "+", "-", style="C")
        if sym_name in ("L", "L_Small", "FerriteBead"):
            return _gen_sym_2pin_vertical(lib_id, "L", sym_name, "1", "2", style="L")
        if sym_name in ("Fuse", "Polyfuse"):
            return _gen_sym_2pin_vertical(lib_id, "F", sym_name, "1", "2", style="R")
        if sym_name in ("D", "D_Schottky", "D_TVS", "D_Zener", "LED", "D_Small"):
            return _gen_sym_diode(lib_id, sym_name)
        if sym_name in ("Q_NMOS_GDS", "Q_PMOS_GDS"):
            return _gen_sym_nmos_gds(lib_id, sym_name)
        if sym_name in ("Q_NMOS_GSD", "Q_PMOS_GSD"):
            return _gen_sym_nmos_gsd(lib_id, sym_name)

    # Transistors & Regulators
    if lib_name == "Transistor_FET" and sym_name in ("AO3400A", "Q_NMOS_GSD", "Q_PMOS_GSD", "BSS138", "2N7002"):
        return _gen_sym_nmos_gsd(lib_id, sym_name)
    if lib_name == "Transistor_FET" and sym_name in ("Q_NMOS_GDS", "Q_PMOS_GDS"):
        return _gen_sym_nmos_gds(lib_id, sym_name)
    if lib_name == "Regulator_Linear" and sym_name.startswith("AMS1117"):
        return _gen_sym_ams1117(lib_id, sym_name)

    # Generic Connectors
    m = re.match(r"^Conn_01x(\d+)(?:_(?:Pin|Socket|Male|Female))?$", sym_name)
    if m and lib_name in ("Connector_Generic", "Connector"):
        return _gen_sym_conn_1x(lib_id, int(m.group(1)))
    m = re.match(r"^Conn_02x(\d+)", sym_name)
    if m and lib_name in ("Connector_Generic", "Connector"):
        return _gen_sym_conn_2x(lib_id, int(m.group(1)), top_bottom=("Top_Bottom" in sym_name))
    m = re.match(r"^Screw_Terminal_01x(\d+)$", sym_name)
    if m and lib_name == "Connector":
        return _gen_sym_conn_1x(lib_id, int(m.group(1)))
    if "USB_C_Receptacle" in sym_name:
        return _gen_sym_usbc_16p(lib_id)
    if sym_name == "TestPoint":
        return _gen_sym_mechanical(lib_id, plated=True)

    # Mechanical
    if lib_name == "Mechanical":
        return _gen_sym_mechanical(lib_id, plated=("Pad" in sym_name))

    # Generic IC symbols (`Package_IC:Generic_32_EP`, etc.)
    m = re.match(r"^Generic_(\d+)(_EP)?$", sym_name)
    if m and lib_name == "Package_IC":
        return _gen_sym_generic_ic(lib_id, int(m.group(1)), has_ep=bool(m.group(2)))

    return None


# ==============================================================================
# Connector Family Bridge (KiCad Footprint <-> `env_core/connectors.py`)
# ==============================================================================

_CONN_FAMILY_PATTERNS: Tuple[Tuple[str, str, float, float, float, Tuple[int, int]], ...] = (
    # (regex, family_id, pitch_mm, rated_amps, rated_volts, gauge_awg)
    (r"USB_C", "usb-c", 0.50, 3.0, 20.0, (20, 30)),
    (r"USB_A", "usb-a", 2.00, 3.0, 5.0, (20, 30)),
    (r"USB_Micro", "usb-micro", 0.65, 1.8, 5.0, (22, 30)),
    (r"USB_B|USB_Mini", "usb-b", 2.50, 1.5, 5.0, (20, 30)),
    (r"JST_SH", "jst-sh", 1.00, 1.0, 50.0, (28, 32)),
    (r"JST_GH", "jst-gh", 1.25, 1.0, 50.0, (26, 30)),
    (r"JST_PH", "jst-ph", 2.00, 2.0, 100.0, (24, 32)),
    (r"JST_XH", "jst-xh", 2.50, 3.0, 250.0, (22, 30)),
    (r"JST_VH", "jst-vh", 3.96, 10.0, 250.0, (16, 22)),
    (r"JST_EH", "jst-eh", 2.50, 3.0, 250.0, (22, 30)),
    (r"Micro-Fit.*_1x", "micro-fit-row", 3.00, 5.0, 600.0, (18, 30)),
    (r"Micro-Fit", "micro-fit", 3.00, 5.0, 600.0, (18, 30)),
    (r"Mini-Fit", "mini-fit", 4.20, 9.0, 600.0, (16, 24)),
    (r"PicoBlade", "molex-picoblade", 1.25, 1.0, 125.0, (26, 32)),
    (r"XT30", "xt30", 5.00, 15.0, 500.0, (16, 20)),
    (r"XT60", "xt60", 7.20, 30.0, 500.0, (10, 16)),
    (r"XT90", "xt90", 11.00, 45.0, 500.0, (8, 12)),
    (r"Phoenix.*3\.81|TerminalBlock.*3\.81", "phoenix-381", 3.81, 8.0, 160.0, (16, 28)),
    (r"Phoenix.*MKDS|MKDS.*5\.08", "mkds-15", 5.08, 15.0, 300.0, (14, 26)),
    (r"Phoenix.*5\.08|TerminalBlock_Phoenix.*5\.08", "phoenix-508", 5.08, 12.0, 320.0, (12, 24)),
    (r"TerminalBlock.*5\.08|TerminalBlock.*5\.00|bornier", "kf301", 5.00, 16.0, 300.0, (14, 22)),
    (r"Screw_Terminal", "mkds-15", 5.08, 15.0, 300.0, (14, 26)),
    (r"PinHeader_2x05_P1\.27mm", "swd-10", 1.27, 1.0, 50.0, (28, 30)),
    (r"(?:PinHeader|PinSocket)_2x", "pin-header-254-2r", 2.54, 3.0, 250.0, (22, 28)),
    (r"PinHeader|PinSocket", "pin-header-254", 2.54, 3.0, 250.0, (22, 28)),
    (r"RJ45", "rj45", 1.27, 1.5, 125.0, (24, 26)),
    (r"SMA_", "sma", 2.54, 1.0, 335.0, (22, 30)),
)


def connector_family_for_footprint(fp_id: str, pin_count: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Map a KiCad connector footprint ID to its canonical `env_core/connectors.py` family ID and ratings."""
    if not fp_id:
        return None
    part = lookup_part(fp_id)
    if part and part.connector_family:
        fam = part.connector_family
        cnt = pin_count or part.pin_count
        type_id = fam if fam in ("xt30", "xt60", "xt90", "usb-c", "usb-a", "usb-b", "usb-micro", "rj45", "sma", "swd-10") else f"{fam}-{cnt}"
        info: Dict[str, Any] = {
            "family": fam,
            "type": type_id,
            "pin_count": cnt,
            "pitch_mm": part.pitch_mm,
            "rated_amps": part.rated_amps,
            "rated_volts": part.rated_volts,
            "gauge_awg": list(part.gauge_awg) if part.gauge_awg else None,
            "mating_part": part.mating_part,
        }
        # Enrich with env_core/connectors.py authoritative specs if family is registered there
        try:
            from env_core import connectors as ec_conn

            ck = ec_conn.kind(type_id, {}) or ec_conn.kind(fam, {})
            if ck:
                info["in_harness_catalog"] = True
                info["harness_label"] = ck["label"]
                if ck.get("part"):
                    info["mating_part"] = ck["part"]
                if ck.get("amps") is not None:
                    info["rated_amps"] = ck["amps"]
                if ck.get("gauge"):
                    info["gauge_awg"] = ck["gauge"]
        except Exception:
            pass
        return info

    # Regex fallback for any KiCad library footprint not in exact catalog keys
    for pat, fam, pitch, amps, volts, gauge in _CONN_FAMILY_PATTERNS:
        if re.search(pat, fp_id, re.I):
            cnt = pin_count
            if cnt is None:
                m2 = re.search(r"(\d+)x(\d+)", fp_id)
                if m2:
                    cnt = int(m2.group(1)) * int(m2.group(2))
                elif fam in ("xt30", "xt60", "xt90", "sma"):
                    cnt = 2
                elif fam == "usb-c":
                    cnt = 16
                elif fam == "usb-micro":
                    cnt = 5
                elif fam == "swd-10":
                    cnt = 10
                elif fam == "rj45":
                    cnt = 8
                else:
                    cnt = 2
            type_id = fam if fam in ("xt30", "xt60", "xt90", "usb-c", "usb-a", "usb-b", "usb-micro", "rj45", "sma", "swd-10") else f"{fam}-{cnt}"
            out: Dict[str, Any] = {
                "family": fam,
                "type": type_id,
                "pin_count": cnt,
                "pitch_mm": pitch,
                "rated_amps": amps,
                "rated_volts": volts,
                "gauge_awg": list(gauge),
                "mating_part": "",
            }
            try:
                from env_core import connectors as ec_conn

                ck = ec_conn.kind(type_id, {}) or ec_conn.kind(fam, {})
                if ck:
                    out["in_harness_catalog"] = True
                    out["harness_label"] = ck["label"]
                    if ck.get("part"):
                        out["mating_part"] = ck["part"]
                    if ck.get("amps") is not None:
                        out["rated_amps"] = ck["amps"]
                    if ck.get("gauge"):
                        out["gauge_awg"] = ck["gauge"]
            except Exception:
                pass
            return out
    return None


def pin_names_for_part(sym_or_fp_or_alias: Union[str, CatalogPart]) -> Dict[str, str]:
    """Return `{pin_number: semantic_name}` for a catalog part or known standard symbol/footprint."""
    part = lookup_part(sym_or_fp_or_alias)
    if part and part.pin_names:
        return dict(part.pin_names)
    low = (sym_or_fp_or_alias.footprint_id if isinstance(sym_or_fp_or_alias, CatalogPart) else (sym_or_fp_or_alias or "")).lower()
    if "nmos_gds" in low or "pmos_gds" in low:
        return {"1": "G", "2": "D", "3": "S"}
    if "ao3400" in low or "nmos_gsd" in low or "pmos_gsd" in low or low.endswith(":sot-23"):
        return {"1": "G", "2": "S", "3": "D"}
    if "ams1117" in low or "sot-223-3_tabpin2" in low:
        return {"1": "GND", "2": "VO", "3": "VI"}
    if "diode" in low or "d_schottky" in low or "d_sma" in low or "d_smb" in low or "d_smc" in low or "led" in low:
        return {"1": "K", "2": "A"}
    if "usb_c" in low:
        return dict(CATALOG["usb-c-16p"].pin_names)
    return {}


# ==============================================================================
# JLCPCB / PCBWay Pick-and-Place CPL Rotation Offset Table (degrees CCW)
# ==============================================================================

_JLCPCB_ROT_RULES: Tuple[Tuple[str, float], ...] = (
    (r"SOT-23($|-|[^0-9])", 180.0),
    (r"SOT-323|SC-70|SOT-363", 180.0),
    (r"SOT-223", 270.0),
    (r"SOT-89", 180.0),
    (r"TO-252|DPAK|TO-263|D2PAK", 270.0),
    (r"SOIC-|SOP-|SSOP-|TSSOP-|MSOP-", 270.0),
    (r"QFN-|DFN-|WSON-|LGA-", 270.0),
    (r"LQFP-|TQFP-|QFP-", 270.0),
    (r"LED_0|LED_1|D_SMA|D_SMB|D_SMC|D_SOD-", 180.0),
    (r"CP_Elec_", 180.0),
    (r"USB_C_Receptacle", 0.0),
    (r"JST_SH|JST_GH|PicoBlade", 0.0),
)


def jlcpcb_rotation_offset(package_or_fp: Union[str, CatalogPart]) -> float:
    """Return standard KiCad -> JLCPCB CPL rotation correction angle in degrees (0, 90, 180, or 270)."""
    part = lookup_part(package_or_fp)
    if part is not None and part.jlcpcb_rot_offset:
        return float(part.jlcpcb_rot_offset)
    raw = package_or_fp.footprint_id if isinstance(package_or_fp, CatalogPart) else (package_or_fp or "")
    name = raw.split(":", 1)[-1]
    for pat, offset in _JLCPCB_ROT_RULES:
        if re.search(pat, name, re.I):
            return offset
    return 0.0


def catalog_footprint_ids() -> List[str]:
    """Return sorted list of all KiCad footprint IDs in the curated catalog."""
    return sorted({p.footprint_id for p in CATALOG.values()})


def catalog_symbol_ids() -> List[str]:
    """Return sorted list of all KiCad symbol IDs in the curated catalog."""
    return sorted({p.symbol_id for p in CATALOG.values()})


__all__ = [
    "CATALOG",
    "CatalogPart",
    "catalog_footprint_ids",
    "catalog_symbol_ids",
    "connector_family_for_footprint",
    "generate_footprint_sexpr",
    "generate_symbol_sexpr",
    "jlcpcb_rotation_offset",
    "list_parts",
    "lookup_part",
    "pin_names_for_part",
]
