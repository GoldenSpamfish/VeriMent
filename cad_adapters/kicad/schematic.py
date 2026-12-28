"""Declarative KiCad 10 Schematic, Project (.kicad_pro), DRC Rules (.kicad_dru) & BOM Builder."""

from __future__ import annotations

import csv
import datetime
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

from cad_adapters.kicad import catalog as _catalog
from cad_adapters.kicad.libraries import SymbolDef, SymbolLibraryCache
from cad_adapters.kicad.sexpr import escape_str


def _u() -> str:
    return str(uuid.uuid4())


def _nat_key(ref: str) -> Tuple[Any, ...]:
    """Natural designator sort key: R1, R2, R10 (instead of R1, R10, R2)."""
    return tuple(int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(ref)))


def snap_grid(v: float, grid: float = 1.27) -> float:
    """Snap schematic coordinate onto KiCad's standard 50-mil (1.27 mm) grid."""
    if grid <= 0.0:
        return round(float(v), 4)
    return round(round(float(v) / grid) * grid, 4)


def sym_pin_world(
    sx: float,
    sy: float,
    rot_deg: float,
    px: float,
    py: float,
    mirror: str = "",
) -> Tuple[float, float]:
    """Convert symbol-local pin `(px, py)` [Y-up] to schematic canvas `(x, y)` [Y-down].

    Matches KiCad eeschema transform order: rotate CCW first, then mirror (`x` flips Y, `y` flips X).
    """
    x, y = float(px), float(py)
    r = rot_deg % 360.0
    if abs(r) < 1e-6:
        rx, ry = x, y
    elif abs(r - 90.0) < 1e-6:
        rx, ry = -y, x
    elif abs(r - 180.0) < 1e-6:
        rx, ry = -x, -y
    elif abs(r - 270.0) < 1e-6:
        rx, ry = y, -x
    else:
        rad = math.radians(r)
        rx = x * math.cos(rad) - y * math.sin(rad)
        ry = x * math.sin(rad) + y * math.cos(rad)
    if mirror == "x":
        ry = -ry
    elif mirror == "y":
        rx = -rx
    return round(sx + rx, 4), round(sy - ry, 4)


@dataclass
class NetClassSpec:
    name: str
    clearance: float = 0.15
    track_width: float = 0.25
    via_diameter: float = 0.60
    via_drill: float = 0.30
    diff_pair_width: float = 0.25
    diff_pair_gap: float = 0.18
    diff_pair_via_gap: float = 0.25
    pcb_color: str = "rgba(0, 0, 0, 0.000)"
    schematic_color: str = "rgba(0, 0, 0, 0.000)"
    patterns: List[str] = field(default_factory=list)
    priority: int = 0


@dataclass
class CustomDRCRule:
    name: str
    condition: str
    constraints: List[str]
    severity: str = "error"


@dataclass
class PlacedComponent:
    ref: str
    lib_id: str
    value: str
    footprint: str
    unit: int
    pins: Dict[str, Tuple[float, float]]
    elec_types: Dict[str, str]
    pin_out_dirs: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    pin_names: Dict[str, str] = field(default_factory=dict)
    fields: Dict[str, str] = field(default_factory=dict)
    dnp: bool = False
    in_bom: bool = True
    on_board: bool = True

    def pin_number(self, pin_or_name: str) -> str:
        """Resolve a pin number OR semantic pin name (e.g., `'G'`, `'GATE'`, `'K'`, `'VBUS'`) to its pin number."""
        key = str(pin_or_name)
        if key in self.pins:
            return key
        kl = key.strip().lower()
        # Exact pin name match (case-insensitive)
        for pnum, pname in self.pin_names.items():
            if pname and pname.strip().lower() == kl:
                return pnum
        # Common semantic aliases (MOSFET G/S/D, Diode A/K, Regulator VI/VO)
        aliases = {
            "gate": "g", "source": "s", "drain": "d",
            "anode": "a", "cathode": "k",
            "vin": "vi", "vout": "vo", "in": "vi", "out": "vo",
        }
        alt = aliases.get(kl)
        if alt:
            for pnum, pname in self.pin_names.items():
                if pname and pname.strip().lower() == alt:
                    return pnum
        raise KeyError(f"Pin {pin_or_name!r} not found on {self.ref} (pins: {self.pin_names or list(self.pins)})")

    def pin(self, pin_or_name: str) -> Tuple[float, float]:
        """Return world `(x, y)` schematic coordinates of a pin by number or semantic name."""
        return self.pins[self.pin_number(pin_or_name)]


class SchematicBuilder:
    """Builds KiCad 10 `.kicad_sch`, `.kicad_pro`, `.kicad_dru`, and BOM CSV."""

    def __init__(
        self,
        project_name: str,
        *,
        title: str = "",
        rev: str = "1.0",
        company: str = "",
        date: str = "",
        paper: str = "A3",
        comments: Sequence[str] = (),
        sym_cache: Optional[SymbolLibraryCache] = None,
        snap_to_grid: bool = True,
        grid_mm: float = 1.27,
    ) -> None:
        self.project_name = project_name
        self.title = title or project_name
        self.rev = rev
        self.company = company
        self.date = date or datetime.date.today().isoformat()
        self.paper = paper
        self.comments = list(comments)
        self.sym_cache = sym_cache or SymbolLibraryCache()
        self.snap_to_grid = bool(snap_to_grid)
        self.grid_mm = float(grid_mm)

        self.root_uuid = _u()
        self.lib_symbols: Dict[str, str] = {}
        self.sym_defs: Dict[str, SymbolDef] = {}
        self.items: List[str] = []
        self.pwr_idx = 1

        self.components: List[PlacedComponent] = []
        self.wires: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
        self.junctions: List[Tuple[float, float]] = []
        self.labels: List[Tuple[str, float, float]] = []
        self.ncs: List[Tuple[float, float]] = []
        self.pwr_pins: List[Tuple[str, float, float]] = []
        self.sub_sheets: Dict[str, "SchematicBuilder"] = {}

        self.netclasses: List[NetClassSpec] = [
            NetClassSpec("Default", clearance=0.15, track_width=0.25, via_diameter=0.55, via_drill=0.25, priority=2147483647),
        ]
        self.design_rules: Dict[str, Any] = {
            "min_clearance": 0.15,
            "min_copper_edge_clearance": 0.40,
            "min_hole_clearance": 0.25,
            "min_hole_to_hole": 0.40,
            "min_silk_clearance": 0.12,
            "min_through_hole_diameter": 0.25,
            "min_track_width": 0.15,
            "min_via_annular_width": 0.13,
            "min_via_diameter": 0.50,
            "solder_mask_min_width": 0.05,
            "solder_mask_clearance": 0.03,
            "use_height_for_length_calcs": True,
        }
        self.custom_drc_rules: List[CustomDRCRule] = []

    def ensure_sym(self, lib_id: str) -> SymbolDef:
        if lib_id not in self.sym_defs:
            sdef = self.sym_cache.load(lib_id)
            self.sym_defs[lib_id] = sdef
            self.sym_defs[sdef.lib_id] = sdef
            self.lib_symbols[sdef.lib_id] = sdef.qualified_sexpr
        return self.sym_defs[lib_id]

    def add_netclass(self, spec: NetClassSpec) -> None:
        self.netclasses = [nc for nc in self.netclasses if nc.name != spec.name]
        self.netclasses.append(spec)

    def add_drc_rule(self, rule: CustomDRCRule) -> None:
        self.custom_drc_rules.append(rule)

    def add_section_box(self, x1: float, y1: float, x2: float, y2: float, title: str) -> None:
        self.items.append(
            f'\t(rectangle (start {x1:.4f} {y1:.4f}) (end {x2:.4f} {y2:.4f}) '
            f'(stroke (width 0.254) (type dash) (color 40 90 160 1)) '
            f'(fill (type none)) (uuid "{_u()}"))'
        )
        self.items.append(
            f'\t(text "{escape_str(title)}" (exclude_from_sim no) (at {x1 + 2.54:.4f} {y1 - 1.5:.4f} 0) '
            f'(effects (font (size 2.0 2.0) (thickness 0.3) (bold yes) (color 20 60 130 1)) '
            f'(justify left bottom)) (uuid "{_u()}"))'
        )

    def add_note(
        self,
        x: float,
        y: float,
        text: str,
        size: float = 1.4,
        bold: bool = False,
        color: str = "50 60 75 1",
    ) -> None:
        b = " (bold yes)" if bold else ""
        self.items.append(
            f'\t(text "{escape_str(text)}" (exclude_from_sim no) (at {x:.4f} {y:.4f} 0) '
            f'(effects (font (size {size} {size}){b} (color {color})) (justify left top)) (uuid "{_u()}"))'
        )

    def _snap_pt(self, x: float, y: float) -> Tuple[float, float]:
        if not self.snap_to_grid:
            return round(float(x), 4), round(float(y), 4)
        return snap_grid(x, self.grid_mm), snap_grid(y, self.grid_mm)

    def add_wire(self, x1: float, y1: float, x2: float, y2: float) -> None:
        p1 = self._snap_pt(x1, y1)
        p2 = self._snap_pt(x2, y2)
        if abs(p1[0] - p2[0]) < 1e-4 and abs(p1[1] - p2[1]) < 1e-4:
            return
        self.wires.append((p1, p2))
        self.items.append(
            f'\t(wire (pts (xy {p1[0]:.4f} {p1[1]:.4f}) (xy {p2[0]:.4f} {p2[1]:.4f})) '
            f'(stroke (width 0) (type default)) (uuid "{_u()}"))'
        )

    def add_wire_orthogonal(
        self,
        p1: Tuple[float, float],
        p2: Tuple[float, float],
        mode: str = "hv",
    ) -> None:
        x1, y1 = self._snap_pt(p1[0], p1[1])
        x2, y2 = self._snap_pt(p2[0], p2[1])
        if abs(x1 - x2) < 1e-4 or abs(y1 - y2) < 1e-4:
            self.add_wire(x1, y1, x2, y2)
            return
        if mode == "hv":
            self.add_wire(x1, y1, x2, y1)
            self.add_wire(x2, y1, x2, y2)
        else:
            self.add_wire(x1, y1, x1, y2)
            self.add_wire(x1, y2, x2, y2)

    def add_junction(self, x: float, y: float) -> None:
        px, py = self._snap_pt(x, y)
        self.junctions.append((px, py))
        self.items.append(f'\t(junction (at {px:.4f} {py:.4f}) (diameter 0) (color 0 0 0 0) (uuid "{_u()}"))')

    def add_nc(self, x: float, y: float) -> None:
        pt = self._snap_pt(x, y)
        self.ncs.append(pt)
        self.items.append(f'\t(no_connect (at {pt[0]:.4f} {pt[1]:.4f}) (uuid "{_u()}"))')

    def add_label(self, name: str, x: float, y: float, rot: int = 0, just: Optional[str] = None) -> None:
        if just is None:
            just = "right" if rot in (180, 270) else "left"
        px, py = self._snap_pt(x, y)
        self.labels.append((name, px, py))
        self.items.append(
            f'\t(label "{escape_str(name)}" (at {px:.4f} {py:.4f} {rot}) (fields_autoplaced yes) '
            f'(effects (font (size 1.27 1.27)) (justify {just} bottom)) (uuid "{_u()}"))'
        )

    def add_global_label(
        self,
        name: str,
        x: float,
        y: float,
        rot: int = 0,
        shape: str = "bidirectional",
        just: Optional[str] = None,
    ) -> None:
        if just is None:
            just = "right" if rot in (180, 270) else "left"
        px, py = self._snap_pt(x, y)
        self.labels.append((name, px, py))
        self.items.append(
            f'\t(global_label "{escape_str(name)}" (shape {shape}) (at {px:.4f} {py:.4f} {rot}) (fields_autoplaced yes) '
            f'(effects (font (size 1.27 1.27)) (justify {just})) (uuid "{_u()}"))'
        )

    def add_hierarchical_label(
        self,
        name: str,
        x: float,
        y: float,
        rot: int = 0,
        shape: str = "bidirectional",
        just: Optional[str] = None,
    ) -> None:
        """Add a hierarchical sheet port label to this schematic sheet."""
        if just is None:
            just = "right" if rot in (180, 270) else "left"
        px, py = self._snap_pt(x, y)
        self.labels.append((name, px, py))
        self.items.append(
            f'\t(hierarchical_label "{escape_str(name)}" (shape {shape}) (at {px:.4f} {py:.4f} {rot}) (fields_autoplaced yes) '
            f'(effects (font (size 1.27 1.27)) (justify {just})) (uuid "{_u()}"))'
        )

    def add_sheet(
        self,
        name: str,
        filename: str,
        x: float,
        y: float,
        w: float = 25.4,
        h: float = 15.24,
        pins: Sequence[Tuple[str, str, float, float, int]] = (),
        sub_builder: Optional["SchematicBuilder"] = None,
    ) -> Dict[str, Tuple[float, float]]:
        """Add a hierarchical sub-sheet block with pins `(pin_name, shape, px, py, rot)`."""
        sx, sy = self._snap_pt(x, y)
        uid = _u()
        pin_lines: List[str] = []
        pin_pts: Dict[str, Tuple[float, float]] = {}
        for pname, shape, px, py, prot in pins:
            ppx, ppy = self._snap_pt(px, py)
            pin_pts[pname] = (ppx, ppy)
            pin_lines.append(
                f'\t\t(pin "{escape_str(pname)}" {shape} (at {ppx:.4f} {ppy:.4f} {prot}) '
                f'(effects (font (size 1.27 1.27))) (uuid "{_u()}"))'
            )
        self.items.append(
            f'\t(sheet (at {sx:.4f} {sy:.4f}) (size {w:.4f} {h:.4f})\n'
            f'\t\t(stroke (width 0.1524) (type solid)) (fill (color 0 0 0 0.0000))\n'
            f'\t\t(uuid "{uid}")\n'
            f'\t\t(property "Sheetname" "{escape_str(name)}" (at {sx:.4f} {sy - 0.7:.4f} 0) (effects (font (size 1.27 1.27)) (justify left bottom)))\n'
            f'\t\t(property "Sheetfile" "{escape_str(filename)}" (at {sx:.4f} {sy + h + 0.6:.4f} 0) (effects (font (size 1.27 1.27)) (justify left top)))\n'
            + ("\n".join(pin_lines) + "\n" if pin_lines else "")
            + f'\t)'
        )
        if sub_builder is not None:
            self.sub_sheets[filename] = sub_builder
        return pin_pts

    def add_pwr(self, sym_name: str, x: float, y: float, rot: int = 0) -> None:
        lib_id = f"power:{sym_name}"
        self.ensure_sym(lib_id)
        ref = f"#PWR{self.pwr_idx:03d}" if sym_name != "PWR_FLAG" else f"#FLG{self.pwr_idx:03d}"
        self.pwr_idx += 1
        uid = _u()
        px, py = self._snap_pt(x, y)
        self.pwr_pins.append((sym_name, px, py))
        is_gnd = sym_name in ("GND", "GNDPWR", "AGND", "DGND", "PGND", "Earth", "Protective_Earth")
        local_dy = -1.0 if is_gnd else 1.0
        ox, oy = sym_pin_world(0.0, 0.0, rot, 0.0, local_dy)
        val_x = px + ox * 3.81
        val_y = py + oy * 3.81
        self.items.append(
            f'\t(symbol (lib_id "{lib_id}") (at {px:.4f} {py:.4f} {rot}) (unit 1)\n'
            f'\t\t(exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) (fields_autoplaced yes)\n'
            f'\t\t(uuid "{uid}")\n'
            f'\t\t(property "Reference" "{ref}" (at {px:.4f} {py:.4f} 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
            f'\t\t(property "Value" "{escape_str(sym_name)}" (at {val_x:.4f} {val_y:.4f} 0) (effects (font (size 1.27 1.27))))\n'
            f'\t\t(property "Footprint" "" (at {px:.4f} {py:.4f} 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
            f'\t\t(property "Datasheet" "" (at {px:.4f} {py:.4f} 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
            f'\t\t(pin "1" (uuid "{_u()}"))\n'
            f'\t\t(instances (project "{escape_str(self.project_name)}" (path "/{self.root_uuid}" (reference "{ref}") (unit 1))))\n'
            f'\t)'
        )

    def place_catalog(
        self,
        part_alias: str,
        ref: str,
        val: str,
        x: float,
        y: float,
        rot: int = 0,
        **kw: Any,
    ) -> PlacedComponent:
        """Place a part using a concise `catalog.py` alias (e.g., `'usb-c-16p'`, `'jst-xh-2'`, `'r-0603'`, `'sot-23'`)."""
        part = _catalog.lookup_part(part_alias)
        if part is None:
            raise KeyError(f"Unknown catalog part alias {part_alias!r}")
        kw.setdefault("mpn", part.default_mpn)
        kw.setdefault("lcsc", part.default_lcsc)
        kw.setdefault("desc", part.description)
        if part.category == "mechanical" and part.pin_count == 0:
            kw.setdefault("in_bom", False)
        self.place(part.symbol_id, ref, val, part.footprint_id, x, y, rot=rot, **kw)
        return self.components[-1]

    def place(
        self,
        lib_id: str,
        ref: str,
        val: str,
        fp: str,
        x: float,
        y: float,
        rot: int = 0,
        unit: int = 1,
        *,
        mpn: str = "",
        lcsc: str = "",
        datasheet: str = "~",
        desc: str = "",
        fields: Optional[Dict[str, str]] = None,
        ref_off: Tuple[float, float] = (0.0, -5.08),
        val_off: Tuple[float, float] = (0.0, 5.08),
        mirror: str = "",
        dnp: bool = False,
        in_bom: bool = True,
        on_board: bool = True,
    ) -> Dict[str, Tuple[float, float]]:
        # Resolve catalog aliases for `lib_id` or `fp` transparently
        if ":" not in lib_id:
            cp = _catalog.lookup_part(lib_id)
            if cp is not None:
                lib_id = cp.symbol_id
        if fp and ":" not in fp:
            cp = _catalog.lookup_part(fp)
            if cp is not None:
                fp = cp.footprint_id

        sdef = self.ensure_sym(lib_id)
        lib_id = sdef.lib_id
        x, y = self._snap_pt(x, y)
        uid = _u()
        unit_pins = sdef.pins_for_unit(unit)
        cat_pin_names = _catalog.pin_names_for_part(fp or lib_id)

        world_pins: Dict[str, Tuple[float, float]] = {}
        elec_types: Dict[str, str] = {}
        pin_out_dirs: Dict[str, Tuple[float, float]] = {}
        pin_names: Dict[str, str] = {}
        pin_lines: List[str] = []
        for pnum, sp in unit_pins.items():
            world_pins[pnum] = sym_pin_world(x, y, rot, sp.x, sp.y, mirror)
            elec_types[pnum] = sp.elec_type
            ang_rad = math.radians(sp.angle)
            ox, oy = sym_pin_world(0.0, 0.0, rot, -math.cos(ang_rad), -math.sin(ang_rad), mirror)
            pin_out_dirs[pnum] = (round(ox, 4), round(oy, 4))
            pname = sp.name if sp.name and sp.name != "~" else cat_pin_names.get(pnum, "")
            if pname:
                pin_names[pnum] = pname
            pin_lines.append(f'\t\t(pin "{escape_str(pnum)}" (uuid "{_u()}"))')

        mir_s = f" (mirror {mirror})" if mirror else ""
        merged_fields: Dict[str, str] = {}
        if mpn:
            merged_fields["MPN"] = mpn
        if lcsc:
            merged_fields["LCSC"] = lcsc
        if desc:
            merged_fields["Description"] = desc
        if fields:
            merged_fields.update(fields)

        extra_props = ""
        for fk, fv in merged_fields.items():
            if fv:
                extra_props += (
                    f'\t\t(property "{escape_str(fk)}" "{escape_str(fv)}" '
                    f'(at {x:.4f} {y:.4f} 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
                )

        self.items.append(
            f'\t(symbol (lib_id "{escape_str(lib_id)}") (at {x:.4f} {y:.4f} {rot}){mir_s} (unit {unit})\n'
            f'\t\t(exclude_from_sim no) (in_bom {"yes" if in_bom else "no"}) (on_board {"yes" if on_board else "no"}) (dnp {"yes" if dnp else "no"})\n'
            f'\t\t(uuid "{uid}")\n'
            f'\t\t(property "Reference" "{escape_str(ref)}" (at {x + ref_off[0]:.4f} {y + ref_off[1]:.4f} 0) (effects (font (size 1.27 1.27) (bold yes))))\n'
            f'\t\t(property "Value" "{escape_str(val)}" (at {x + val_off[0]:.4f} {y + val_off[1]:.4f} 0) (effects (font (size 1.27 1.27))))\n'
            f'\t\t(property "Footprint" "{escape_str(fp)}" (at {x:.4f} {y:.4f} 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
            f'\t\t(property "Datasheet" "{escape_str(datasheet)}" (at {x:.4f} {y:.4f} 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
            f'{extra_props}'
            + ("\n".join(pin_lines) + "\n" if pin_lines else "")
            + f'\t\t(instances (project "{escape_str(self.project_name)}" (path "/{self.root_uuid}" (reference "{escape_str(ref)}") (unit {unit}))))\n'
            f'\t)'
        )

        self.components.append(
            PlacedComponent(
                ref=ref,
                lib_id=lib_id,
                value=val,
                footprint=fp,
                unit=unit,
                pins=world_pins,
                elec_types=elec_types,
                pin_out_dirs=pin_out_dirs,
                pin_names=pin_names,
                fields=merged_fields,
                dnp=dnp,
                in_bom=in_bom,
                on_board=on_board,
            )
        )
        return world_pins

    def stub_label(self, pt: Tuple[float, float], dx: float, dy: float, name: str, *, global_label: bool = True) -> Tuple[float, float]:
        x1, y1 = self._snap_pt(pt[0], pt[1])
        x2, y2 = self._snap_pt(x1 + dx, y1 + dy)
        self.add_wire(x1, y1, x2, y2)
        ddx, ddy = x2 - x1, y2 - y1
        if abs(ddx) >= abs(ddy):
            rot = 180 if ddx < 0 else 0
            just = "right" if ddx < 0 else "left"
        else:
            rot = 270 if ddy > 0 else 90
            just = "right" if ddy > 0 else "left"
        if global_label:
            self.add_global_label(name, x2, y2, rot=rot, just=just)
        else:
            self.add_label(name, x2, y2, rot=rot, just=just)
        return (x2, y2)

    def stub_pwr(self, pt: Tuple[float, float], dx: float, dy: float, sym_name: str, rot: int = 0) -> Tuple[float, float]:
        x1, y1 = self._snap_pt(pt[0], pt[1])
        x2, y2 = self._snap_pt(x1 + dx, y1 + dy)
        self.add_wire(x1, y1, x2, y2)
        self.add_pwr(sym_name, x2, y2, rot=rot)
        return (x2, y2)

    def _find_comp_pin(
        self,
        comp_ref: str,
        pin: str,
        unit: Optional[int] = None,
    ) -> Tuple[PlacedComponent, Tuple[float, float], Tuple[float, float]]:
        pkey = str(pin)
        # First pass: exact pin number match
        for comp in self.components:
            if comp.ref != comp_ref:
                continue
            if unit is not None and comp.unit != unit:
                continue
            if pkey in comp.pins:
                return comp, comp.pins[pkey], comp.pin_out_dirs.get(pkey, (1.0, 0.0))
        # Second pass: pin-by-name lookup (`"G"`, `"GATE"`, `"D"`, `"S"`, `"A"`, `"K"`, `"VBUS"`, etc.)
        for comp in self.components:
            if comp.ref != comp_ref:
                continue
            if unit is not None and comp.unit != unit:
                continue
            try:
                resolved = comp.pin_number(pkey)
                return comp, comp.pins[resolved], comp.pin_out_dirs.get(resolved, (1.0, 0.0))
            except KeyError:
                continue
        raise KeyError(f"Component pin not found: {comp_ref}.{pkey} (unit={unit})")

    def auto_stub_label(
        self,
        comp_ref: str,
        pin: str,
        name: str,
        length: float = 7.62,
        *,
        unit: Optional[int] = None,
        global_label: bool = True,
    ) -> Tuple[float, float]:
        """Extend a wire strictly outward along the symbol pin vector and terminate with a net label.

        Accepts either pin number (`"1"`) OR semantic pin name (`"GATE"`, `"CC1"`, `"VBUS"`).
        """
        _, (x1, y1), (ox, oy) = self._find_comp_pin(comp_ref, pin, unit=unit)
        x1s, y1s = self._snap_pt(x1, y1)
        x2s, y2s = self._snap_pt(x1s + ox * length, y1s + oy * length)
        if abs(x2s - x1s) < 1e-4 and abs(y2s - y1s) < 1e-4:
            step = self.grid_mm if self.snap_to_grid else 2.54
            x2s, y2s = self._snap_pt(x1s + (step if ox >= 0 else -step), y1s)
        self.add_wire(x1s, y1s, x2s, y2s)
        if abs(ox) >= abs(oy):
            rot = 0 if ox >= 0 else 180
            just = "left" if ox >= 0 else "right"
        else:
            rot = 270 if oy >= 0 else 90
            just = "right" if oy >= 0 else "left"
        if global_label:
            self.add_global_label(name, x2s, y2s, rot=rot, just=just)
        else:
            self.add_label(name, x2s, y2s, rot=rot, just=just)
        return (x2s, y2s)

    def auto_stub_pwr(
        self,
        comp_ref: str,
        pin: str,
        sym_name: str,
        length: float = 7.62,
        *,
        unit: Optional[int] = None,
        rot: Optional[int] = None,
    ) -> Tuple[float, float]:
        """Extend a wire strictly outward along the symbol pin vector and terminate with a power symbol."""
        _, (x1, y1), (ox, oy) = self._find_comp_pin(comp_ref, pin, unit=unit)
        x1s, y1s = self._snap_pt(x1, y1)
        x2s, y2s = self._snap_pt(x1s + ox * length, y1s + oy * length)
        self.add_wire(x1s, y1s, x2s, y2s)
        if rot is None:
            is_gnd = sym_name in ("GND", "GNDPWR", "AGND", "DGND", "PGND", "Earth", "Protective_Earth")
            if abs(ox) >= abs(oy):
                rot = (90 if ox >= 0 else 270) if is_gnd else (270 if ox >= 0 else 90)
            else:
                rot = (0 if oy >= 0 else 180) if is_gnd else (180 if oy >= 0 else 0)
        self.add_pwr(sym_name, x2s, y2s, rot=rot)
        return (x2s, y2s)

    def _connected_point_set(self) -> Tuple[set[Tuple[float, float]], Dict[Tuple[float, float], int]]:
        """Collect all explicitly terminated points AND pin-to-pin abutting counts."""
        conn_pts: set[Tuple[float, float]] = set()
        for p1, p2 in self.wires:
            conn_pts.add((round(p1[0], 2), round(p1[1], 2)))
            conn_pts.add((round(p2[0], 2), round(p2[1], 2)))
        for _, lx, ly in self.labels:
            conn_pts.add((round(lx, 2), round(ly, 2)))
        for nx, ny in self.ncs:
            conn_pts.add((round(nx, 2), round(ny, 2)))
        for _, px, py in self.pwr_pins:
            conn_pts.add((round(px, 2), round(py, 2)))
        for jx, jy in self.junctions:
            conn_pts.add((round(jx, 2), round(jy, 2)))
        pin_counts: Dict[Tuple[float, float], int] = {}
        for comp in self.components:
            for _, (px, py) in comp.pins.items():
                k = (round(px, 2), round(py, 2))
                pin_counts[k] = pin_counts.get(k, 0) + 1
        return conn_pts, pin_counts

    def _is_pin_connected(self, pt_k: Tuple[float, float], conn_pts: set[Tuple[float, float]], pin_counts: Dict[Tuple[float, float], int]) -> bool:
        if pt_k in conn_pts or pin_counts.get(pt_k, 0) >= 2:
            return True
        # Also connected if a junction sits on a wire passing through pt_k (already in conn_pts via junctions)
        return False

    def auto_nc_unused(self, comp_ref: str, *, unit: Optional[int] = None) -> List[str]:
        """Place `(no_connect ...)` markers on all unconnected pins of `comp_ref` and return their pin numbers."""
        conn_pts, pin_counts = self._connected_point_set()
        marked: List[str] = []
        for comp in self.components:
            if comp.ref != comp_ref:
                continue
            if unit is not None and comp.unit != unit:
                continue
            for pnum, (px, py) in comp.pins.items():
                pt_k = (round(px, 2), round(py, 2))
                if not self._is_pin_connected(pt_k, conn_pts, pin_counts):
                    self.add_nc(px, py)
                    conn_pts.add(pt_k)
                    marked.append(pnum)
        return marked

    def pre_erc_check(self) -> List[str]:
        """Fast static pre-ERC validation before invoking `kicad-cli`."""
        issues: List[str] = []
        seen_ref_unit: set[Tuple[str, int]] = set()
        conn_pts, pin_counts = self._connected_point_set()

        all_pins: List[Tuple[str, str, Tuple[float, float]]] = []
        for comp in self.components:
            key = (comp.ref, comp.unit)
            if key in seen_ref_unit:
                issues.append(f"Duplicate reference+unit: {comp.ref} unit {comp.unit}")
            seen_ref_unit.add(key)
            if comp.on_board and not comp.footprint:
                issues.append(f"Component {comp.ref} missing footprint")
            for pnum, (px, py) in comp.pins.items():
                pt_k = (round(px, 2), round(py, 2))
                all_pins.append((comp.ref, pnum, pt_k))
                if not self._is_pin_connected(pt_k, conn_pts, pin_counts):
                    issues.append(f"Unconnected pin: {comp.ref}.{pnum} at ({px:.2f}, {py:.2f})")

        # Union-find over wire endpoints + junctions + labels to catch wires passing through pins or shorting nets
        parent: Dict[Tuple[float, float], Tuple[float, float]] = {}

        def find(pt: Tuple[float, float]) -> Tuple[float, float]:
            parent.setdefault(pt, pt)
            while parent[pt] != pt:
                parent[pt] = parent[parent[pt]]
                pt = parent[pt]
            return pt

        def union(a: Tuple[float, float], b: Tuple[float, float]) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        wire_segs: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
        t_pts: set[Tuple[float, float]] = set()
        for p1, p2 in self.wires:
            a = (round(p1[0], 2), round(p1[1], 2))
            b = (round(p2[0], 2), round(p2[1], 2))
            union(a, b)
            wire_segs.append((a, b))
            t_pts.add(a)
            t_pts.add(b)
        for jx, jy in self.junctions:
            t_pts.add((round(jx, 2), round(jy, 2)))
        for _, lx, ly in self.labels:
            t_pts.add((round(lx, 2), round(ly, 2)))
        for _, px, py in self.pwr_pins:
            t_pts.add((round(px, 2), round(py, 2)))

        for a, b in wire_segs:
            vx, vy = b[0] - a[0], b[1] - a[1]
            v2 = vx * vx + vy * vy
            if v2 <= 1e-8:
                continue
            min_x, max_x = min(a[0], b[0]) - 0.05, max(a[0], b[0]) + 0.05
            min_y, max_y = min(a[1], b[1]) - 0.05, max(a[1], b[1]) + 0.05
            for pt in t_pts:
                if pt == a or pt == b:
                    continue
                if not (min_x <= pt[0] <= max_x and min_y <= pt[1] <= max_y):
                    continue
                t = ((pt[0] - a[0]) * vx + (pt[1] - a[1]) * vy) / v2
                if 0.0 < t < 1.0:
                    qx = a[0] + t * vx
                    qy = a[1] + t * vy
                    if math.hypot(pt[0] - qx, pt[1] - qy) <= 0.05:
                        union(a, pt)
            for cref, pnum, pk in all_pins:
                if pk == a or pk == b:
                    continue
                if not (min_x <= pk[0] <= max_x and min_y <= pk[1] <= max_y):
                    continue
                t = ((pk[0] - a[0]) * vx + (pk[1] - a[1]) * vy) / v2
                if 0.0 < t < 1.0:
                    qx = a[0] + t * vx
                    qy = a[1] + t * vy
                    if math.hypot(pk[0] - qx, pk[1] - qy) <= 0.05:
                        union(a, pk)
                        issues.append(
                            f"Wire segment {a}->{b} passes through pin {cref}.{pnum} at {pk}"
                        )

        net_names_by_root: Dict[Tuple[float, float], set[str]] = {}
        pins_by_root: Dict[Tuple[float, float], List[str]] = {}
        for name, lx, ly in self.labels:
            r = find((round(lx, 2), round(ly, 2)))
            net_names_by_root.setdefault(r, set()).add(name)
        for pwr_name, px, py in self.pwr_pins:
            if pwr_name == "PWR_FLAG":
                continue
            r = find((round(px, 2), round(py, 2)))
            net_names_by_root.setdefault(r, set()).add(pwr_name)
        for cref, pnum, pk in all_pins:
            r = find(pk)
            pins_by_root.setdefault(r, []).append(f"{cref}.{pnum}")
        for r, names in net_names_by_root.items():
            if len(names) > 1:
                touched = ", ".join(pins_by_root.get(r, [])[:6])
                issues.append(f"Shorted nets in schematic: {sorted(names)} (pins: {touched})")
        return issues

    def render_schematic(self) -> str:
        libs_str = "\n".join("\t\t" + s.replace("\n", "\n\t\t") for s in self.lib_symbols.values())
        items_str = "\n".join(self.items)
        comment_lines = "\n".join(
            f'\t\t(comment {i + 1} "{escape_str(c)}")' for i, c in enumerate(self.comments[:9])
        )
        tb_extras = f"\n{comment_lines}" if comment_lines else ""
        return (
            f'(kicad_sch\n'
            f'\t(version 20260101)\n'
            f'\t(generator "eeschema")\n'
            f'\t(generator_version "10.0")\n'
            f'\t(uuid "{self.root_uuid}")\n'
            f'\t(paper "{self.paper}")\n'
            f'\t(title_block\n'
            f'\t\t(title "{escape_str(self.title)}")\n'
            f'\t\t(date "{escape_str(self.date)}")\n'
            f'\t\t(rev "{escape_str(self.rev)}")\n'
            f'\t\t(company "{escape_str(self.company)}")'
            f'{tb_extras}\n'
            f'\t)\n'
            f'\t(lib_symbols\n'
            f'{libs_str}\n'
            f'\t)\n'
            f'{items_str}\n'
            f'\t(sheet_instances\n'
            f'\t\t(path "/"\n'
            f'\t\t\t(page "1")\n'
            f'\t\t)\n'
            f'\t)\n'
            f'\t(embedded_fonts no)\n'
            f')\n'
        )

    def build_project_dict(self) -> Dict[str, Any]:
        classes_json = []
        patterns_json = []
        sorted_nc = sorted(self.netclasses, key=lambda c: c.priority)
        for nc in sorted_nc:
            classes_json.append({
                "bus_width": 12,
                "clearance": nc.clearance,
                "diff_pair_gap": nc.diff_pair_gap,
                "diff_pair_via_gap": nc.diff_pair_via_gap,
                "diff_pair_width": nc.diff_pair_width,
                "line_style": 0,
                "microvia_diameter": 0.3,
                "microvia_drill": 0.1,
                "name": nc.name,
                "pcb_color": nc.pcb_color,
                "priority": nc.priority,
                "schematic_color": nc.schematic_color,
                "track_width": nc.track_width,
                "tuning_profile": "",
                "via_diameter": nc.via_diameter,
                "via_drill": nc.via_drill,
                "wire_width": 6,
            })
            for pat in nc.patterns:
                patterns_json.append({"netclass": nc.name, "pattern": pat})

        return {
            "board": {
                "3dviewports": [],
                "design_settings": {
                    "defaults": {
                        "board_outline_line_width": 0.1,
                        "copper_line_width": 0.25,
                        "courtyard_line_width": 0.05,
                        "fab_line_width": 0.1,
                        "silk_line_width": 0.12,
                        "silk_text_size_h": 1.0,
                        "silk_text_size_v": 1.0,
                        "silk_text_thickness": 0.15,
                        "zones": {"min_clearance": 0.2},
                    },
                    "diff_pair_dimensions": [{"gap": 0.18, "via_gap": 0.25, "width": 0.25}],
                    "meta": {"version": 2},
                    "rule_severities": {
                        "annular_width": "error",
                        "clearance": "error",
                        "copper_edge_clearance": "error",
                        "courtyards_overlap": "error",
                        "hole_clearance": "error",
                        "hole_to_hole": "error",
                        "shorting_items": "error",
                        "silk_over_copper": "warning",
                        "silk_overlap": "warning",
                        "solder_mask_bridge": "error",
                        "starved_thermal": "warning",
                        "track_dangling": "error",
                        "track_width": "error",
                        "unconnected_items": "error",
                        "via_dangling": "error",
                        "via_diameter": "error",
                        "via_hole_diameter": "error",
                        "footprint_type_mismatch": "error",
                        "footprint_filters_mismatch": "warning",
                        "missing_courtyard": "warning",
                    },
                    "rules": dict(self.design_rules),
                },
                "ipc2581": {"dist": "", "distpn": "", "internal_id": "", "mfg": "", "mpn": ""},
                "layer_presets": [],
                "viewports": [],
            },
            "boards": [],
            "cvpcb": {"equivalence_files": []},
            "erc": {
                "erc_exclusions": [],
                "meta": {"version": 0},
                "pin_map": [
                    [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 2],
                    [0, 2, 0, 1, 0, 0, 1, 0, 2, 2, 2, 2],
                    [0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 1, 2],
                    [0, 1, 0, 0, 0, 0, 1, 1, 2, 1, 1, 2],
                    [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 2],
                    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2],
                    [1, 1, 1, 1, 1, 0, 1, 1, 1, 1, 1, 2],
                    [0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0, 2],
                    [0, 2, 1, 2, 0, 0, 1, 0, 2, 2, 2, 2],
                    [0, 2, 0, 1, 0, 0, 1, 0, 2, 0, 0, 2],
                    [0, 2, 1, 1, 0, 0, 1, 0, 2, 0, 0, 2],
                    [2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2],
                ],
                "rule_severities": {
                    "duplicate_reference": "error",
                    "label_dangling": "error",
                    "missing_power_pin": "error",
                    "pin_not_connected": "error",
                    "pin_not_driven": "error",
                    "pin_to_pin": "error",
                    "power_pin_not_driven": "error",
                    "unannotated": "error",
                    "wire_dangling": "error",
                    "footprint_filter": "warning",
                    "lib_symbol_issues": "ignore",
                    "lib_symbol_mismatch": "error",
                    "simulation_model_issue": "ignore",
                    "single_global_label": "error",
                },
            },
            "libraries": {"pinned_footprint_libs": [], "pinned_symbol_libs": []},
            "meta": {"filename": f"{self.project_name}.kicad_pro", "version": 3},
            "net_settings": {
                "classes": classes_json,
                "meta": {"version": 5},
                "net_colors": {},
                "netclass_assignments": None,
                "netclass_patterns": patterns_json,
            },
            "pcbnew": {"last_paths": {}, "page_layout_descr_file": ""},
            "schematic": {"legacy_lib_dir": "", "legacy_lib_list": [], "meta": {"version": 1}, "ngspice": {"fix_include_paths": True}},
            "sheets": [],
            "text_variables": {},
        }

    def render_drc_rules(self) -> str:
        lines = ["(version 1)"]
        for rule in self.custom_drc_rules:
            lines.append(f'(rule "{escape_str(rule.name)}"')
            if rule.severity:
                lines.append(f'\t(severity {rule.severity})')
            if rule.condition:
                lines.append(f'\t(condition "{escape_str(rule.condition)}")')
            for c in rule.constraints:
                lines.append(f"\t(constraint {c})")
            lines.append(")")
        return "\n".join(lines) + "\n"

    def export_bom_csv(self, out_csv: Path, *, include_dnp: bool = False, jlcpcb: bool = False) -> Path:
        """Write naturally sorted BOM CSV (excludes DNP parts by default; supports JLCPCB column format)."""
        grouped: Dict[Tuple[str, str, str, str, bool], List[str]] = {}
        seen_refs: set[str] = set()
        for comp in self.components:
            if not comp.in_bom or comp.ref in seen_refs:
                continue
            if comp.dnp and not include_dnp:
                continue
            seen_refs.add(comp.ref)
            key = (
                comp.value,
                comp.footprint,
                comp.fields.get("MPN", ""),
                comp.fields.get("LCSC", ""),
                comp.dnp,
            )
            grouped.setdefault(key, []).append(comp.ref)

        out_csv.parent.mkdir(parents=True, exist_ok=True)
        with out_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if jlcpcb:
                w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #", "MPN", "Qty"])
                for (val, fp, mpn, lcsc, _dnp), refs in sorted(grouped.items(), key=lambda kv: _nat_key(sorted(kv[1], key=_nat_key)[0])):
                    refs_sorted = sorted(refs, key=_nat_key)
                    w.writerow([val, ",".join(refs_sorted), fp.split(":", 1)[-1], lcsc, mpn, len(refs_sorted)])
            else:
                w.writerow(["Designator", "Qty", "Value", "Footprint", "MPN", "LCSC", "DNP"])
                for (val, fp, mpn, lcsc, dnp), refs in sorted(grouped.items(), key=lambda kv: _nat_key(sorted(kv[1], key=_nat_key)[0])):
                    refs_sorted = sorted(refs, key=_nat_key)
                    w.writerow([", ".join(refs_sorted), len(refs_sorted), val, fp, mpn, lcsc, "YES" if dnp else "NO"])
        return out_csv

    def write(self, out_dir: Path) -> Dict[str, Path]:
        out_dir = Path(out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        pro_p = out_dir / f"{self.project_name}.kicad_pro"
        sch_p = out_dir / f"{self.project_name}.kicad_sch"
        dru_p = out_dir / f"{self.project_name}.kicad_dru"
        bom_p = out_dir / f"{self.project_name}_bom.csv"

        pro_p.write_text(json.dumps(self.build_project_dict(), indent=2), encoding="utf-8")
        sch_p.write_text(self.render_schematic(), encoding="utf-8")
        for fname, sub in self.sub_sheets.items():
            (out_dir / fname).write_text(sub.render_schematic(), encoding="utf-8")
        if self.custom_drc_rules:
            dru_p.write_text(self.render_drc_rules(), encoding="utf-8")
        elif dru_p.exists():
            # Remove stale .kicad_dru left from earlier builds when rules are cleared (KICAD-31)
            dru_p.unlink()
        self.export_bom_csv(bom_p)
        return {"pro": pro_p, "sch": sch_p, "dru": dru_p, "bom": bom_p}
