"""Pure-Python KiCad 8/9/10 `.kicad_pcb` S-Expression Geometry & Stackup Extractor.

Parses real board geometry directly from native KiCad PCB files (Zero external binary
calls required) into strongly-typed structures for multi-physics IR-drop, 2.5D thermal,
high-voltage clearance/creepage, 2D FEM EM cross-section, SI/TDR/Eye, and PDN solvers:
  - `Edge.Cuts` closed board outline polygon (`gr_line`, `gr_arc`, `gr_rect`, `gr_circle`, `gr_poly`)
  - Physical `(setup (stackup ...))` copper + dielectric layers (or inferred stackup fallback)
  - Copper `segment` + tessellated `arc` tracks
  - Through-hole, blind/buried, and micro-via geometry with physical stub-length calculation
  - Copper pour `(zone ...)` with BOTH outlines AND actual `(filled_polygon ...)` contours + keepouts
  - Placed footprints & board-space transformed pads (`F.Cu` & `B.Cu`, any rotation)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from matplotlib.path import Path as MplPath
import numpy as np

from cad_adapters.kicad.sexpr import (
    Sym,
    child_val,
    iter_children,
    parse_sexpr,
    tag_name,
)
from cad_adapters.kicad.stackup import STACKUP_PRESETS, StackupLayer, StackupSpec


# ==============================================================================
# Dataclasses
# ==============================================================================

@dataclass
class TrackSeg:
    x1: float
    y1: float
    x2: float
    y2: float
    width_mm: float
    layer: str
    net_name: str
    net_id: int = 0

    @property
    def length_mm(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass
class ViaGeom:
    x: float
    y: float
    size_mm: float
    drill_mm: float
    layers: Tuple[str, ...]
    net_name: str
    net_id: int = 0
    roundrect_rratio: float = 0.25
    via_type: str = "through"  # "through" | "blind_buried" | "micro"

    @property
    def is_through(self) -> bool:
        return self.via_type == "through" or (
            len(self.layers) >= 2 and {"F.Cu", "B.Cu"}.issubset(set(self.layers))
        )


@dataclass
class ZoneGeom:
    layer: str
    net_name: str
    net_id: int = 0
    is_keepout: bool = False
    keepout_copper: bool = False
    keepout_tracks: bool = False
    keepout_vias: bool = False
    keepout_pads: bool = False
    keepout_footprints: bool = False
    clearance_mm: float = 0.30
    outline_pts: List[Tuple[float, float]] = field(default_factory=list)
    filled_polygons: Dict[str, List[List[Tuple[float, float]]]] = field(default_factory=dict)
    _paths_cache: Dict[str, List[MplPath]] = field(default_factory=dict, repr=False)

    def paths_for_layer(self, layer: str) -> List[MplPath]:
        if layer in self._paths_cache:
            return self._paths_cache[layer]
        polys = self.filled_polygons.get(layer, [])
        if not polys and self.layer == layer and len(self.outline_pts) >= 3 and self.net_name:
            # Fallback to outline only if board zones have not been filled at all
            polys = []
        paths = [MplPath(np.asarray(p, dtype=float)) for p in polys if len(p) >= 3]
        self._paths_cache[layer] = paths
        return paths


@dataclass
class PadGeom:
    ref: str
    number: str
    pad_type: str      # "smd" | "thru_hole" | "np_thru_hole" | "connect"
    shape: str         # "rect" | "roundrect" | "circle" | "oval" | "trapezoid"
    x: float
    y: float
    angle_deg: float
    size_x: float
    size_y: float
    drill_x: float
    drill_y: float
    layers: Tuple[str, ...]
    net_name: str
    net_id: int = 0
    roundrect_rratio: float = 0.25

    @property
    def drill_mm(self) -> float:
        return max(self.drill_x, self.drill_y)

    @property
    def is_tht(self) -> bool:
        return self.pad_type in ("thru_hole", "np_thru_hole")


@dataclass
class FootprintGeom:
    ref: str
    value: str
    fp_id: str
    x: float
    y: float
    angle_deg: float
    layer: str
    pads: List[PadGeom] = field(default_factory=list)


@dataclass
class PCBGeometry:
    path: Path
    board_outline: List[Tuple[float, float]]
    bbox_mm: Tuple[float, float, float, float]
    thickness_mm: float
    stackup: StackupSpec
    stackup_inferred: bool
    copper_layer_names: Tuple[str, ...]
    nets: Dict[int, str]
    tracks: List[TrackSeg]
    vias: List[ViaGeom]
    zones: List[ZoneGeom]
    footprints: List[FootprintGeom]
    zones_filled: bool = True
    cutouts_mm: List[List[Tuple[float, float]]] = field(default_factory=list)

    @property
    def width_mm(self) -> float:
        return max(0.0, self.bbox_mm[2] - self.bbox_mm[0])

    @property
    def height_mm(self) -> float:
        return max(0.0, self.bbox_mm[3] - self.bbox_mm[1])

    def footprint_by_ref(self, ref: str) -> Optional[FootprintGeom]:
        for fp in self.footprints:
            if fp.ref == ref:
                return fp
        return None

    def pads_for_net(self, net_name: str) -> List[PadGeom]:
        return [p for fp in self.footprints for p in fp.pads if p.net_name == net_name]

    def tracks_for_net(self, net_name: str) -> List[TrackSeg]:
        return [t for t in self.tracks if t.net_name == net_name]

    def vias_for_net(self, net_name: str) -> List[ViaGeom]:
        return [v for v in self.vias if v.net_name == net_name]

    def find_pad(self, ref: str, pad_num: Optional[str] = None) -> List[PadGeom]:
        fp = self.footprint_by_ref(ref)
        if fp is None:
            return []
        if pad_num is None:
            return list(fp.pads)
        return [p for p in fp.pads if p.number == str(pad_num)]

    def filled_zones_for(self, layer: str, net_name: Optional[str] = None) -> List[ZoneGeom]:
        out = []
        for z in self.zones:
            if z.is_keepout:
                continue
            if net_name is not None and z.net_name != net_name:
                continue
            if layer in z.filled_polygons and z.filled_polygons[layer]:
                out.append(z)
        return out

    def points_in_filled_zone(
        self,
        pts_xy: np.ndarray,
        layer: str,
        net_name: Optional[str] = None,
        *,
        radius: float = 0.0,
    ) -> np.ndarray:
        """Return boolean mask `len(pts_xy)` where points lie inside a filled copper zone on `layer`."""
        mask = np.zeros(len(pts_xy), dtype=bool)
        if len(pts_xy) == 0:
            return mask
        for z in self.filled_zones_for(layer, net_name):
            for path in z.paths_for_layer(layer):
                mask |= path.contains_points(pts_xy, radius=radius)
        return mask

    def copper_thickness_mm(self, layer: str) -> float:
        for ly in self.stackup.copper_layers:
            if ly.name == layer:
                return ly.thickness_mm
        return 0.035

    def trace_layers_for_net(self, net_name: str) -> List[str]:
        return sorted({t.layer for t in self.tracks if t.net_name == net_name})

    def via_connected_layers(self, via: ViaGeom, tol_mm: float = 0.15) -> List[str]:
        """Determine which copper layers actually connect to `via` via tracks, zones, or SMD pads."""
        conn: set[str] = set()
        r_chk = via.size_mm * 0.5 + tol_mm
        # Check tracks touching via
        for t in self.tracks:
            if t.net_name != via.net_name:
                continue
            if _point_to_seg_dist(via.x, via.y, t.x1, t.y1, t.x2, t.y2) <= r_chk + t.width_mm * 0.5:
                conn.add(t.layer)
        # Check filled zones containing via
        pt_arr = np.array([[via.x, via.y]], dtype=float)
        for cu in self.copper_layer_names:
            if self.points_in_filled_zone(pt_arr, cu, via.net_name)[0]:
                conn.add(cu)
        # Check SMD pads overlapping via
        for fp in self.footprints:
            for p in fp.pads:
                if p.net_name == via.net_name and not p.is_tht:
                    if math.hypot(p.x - via.x, p.y - via.y) <= max(p.size_x, p.size_y) * 0.5 + r_chk:
                        for ly in p.layers:
                            if ly in self.copper_layer_names:
                                conn.add(ly)
        if not conn:
            conn.update(ly for ly in via.layers if ly in self.copper_layer_names)
        return sorted(conn)

    def via_stub_length_mm(self, via: ViaGeom, connected_layers: Optional[Sequence[str]] = None) -> float:
        """Compute exact physical open via stub (mm) from KiCad stackup Z-coordinates."""
        if not via.is_through and len(via.layers) >= 2:
            # Blind/buried/microvia spans only its declared layer interval -> no unbridged open barrel tail
            return 0.0
        used = list(connected_layers) if connected_layers is not None else self.via_connected_layers(via)
        if len(used) < 1:
            return 0.0
        spans = self.stackup.copper_z_spans_mm()
        z_mins = [spans[ly][0] for ly in used if ly in spans]
        z_maxs = [spans[ly][1] for ly in used if ly in spans]
        if not z_mins:
            return 0.0
        board_bot = max(v[1] for v in spans.values())
        stub_top = min(z_mins)
        stub_bot = max(0.0, board_bot - max(z_maxs))
        return max(stub_top, stub_bot)


# ==============================================================================
# Internal Helpers
# ==============================================================================

def _point_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _tessellate_arc_3pt(
    p_start: Tuple[float, float],
    p_mid: Tuple[float, float],
    p_end: Tuple[float, float],
    segments: int = 12,
) -> List[Tuple[float, float]]:
    """Convert KiCad 3-point arc `(start, mid, end)` into ordered polyline vertices."""
    x1, y1 = p_start
    x2, y2 = p_mid
    x3, y3 = p_end
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-9:
        return [p_start, p_mid, p_end]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1 = math.atan2(y1 - uy, x1 - ux)
    a2 = math.atan2(y2 - uy, x2 - ux)
    a3 = math.atan2(y3 - uy, x3 - ux)

    # Choose sweep direction a1 -> a3 passing through a2
    def _norm(a: float) -> float:
        return a % (2.0 * math.pi)

    ccw_13 = _norm(a3 - a1)
    ccw_12 = _norm(a2 - a1)
    if ccw_12 <= ccw_13:
        sweep = ccw_13
    else:
        sweep = -(2.0 * math.pi - ccw_13)

    pts = [p_start]
    for k in range(1, segments):
        ang = a1 + sweep * (k / segments)
        pts.append((ux + r * math.cos(ang), uy + r * math.sin(ang)))
    pts.append(p_end)
    return pts


def _parse_net_field(node: List[Any], net_id_to_name: Dict[int, str]) -> Tuple[int, str]:
    """Handle both `(net 1 "GND")` and KiCad 10 `(net "GND")` or `(net 1)`."""
    n = None
    for ch in iter_children(node, "net"):
        n = ch
        break
    if not n or len(n) < 2:
        return 0, ""
    if len(n) >= 3 and isinstance(n[1], (int, float)):
        nid = int(n[1])
        return nid, str(n[2])
    v = n[1]
    if isinstance(v, (int, float)):
        nid = int(v)
        return nid, net_id_to_name.get(nid, "")
    name = str(v)
    return 0, name


def _extract_pts(pts_node: List[Any]) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for ch in pts_node[1:]:
        if isinstance(ch, list) and tag_name(ch) == "xy" and len(ch) >= 3:
            pts.append((float(ch[1]), float(ch[2])))
    return pts


def _parse_stackup(
    tree: List[Any],
    copper_names: Sequence[str],
    nominal_thickness: float,
    copper_roles: Optional[Dict[str, str]] = None,
) -> Tuple[StackupSpec, bool]:
    tb_node = next(iter_children(tree, "title_block"), None)
    rough_map: Dict[str, float] = {}
    if tb_node is not None:
        for cm in iter_children(tb_node, "comment"):
            if len(cm) >= 3 and str(cm[2]).startswith("veriment_roughness_um:"):
                raw_rm = str(cm[2]).split(":", 1)[1]
                for tok in raw_rm.split(","):
                    if "=" in tok:
                        k_ly, v_um = tok.split("=", 1)
                        try:
                            rough_map[k_ly.strip()] = float(v_um)
                        except ValueError:
                            pass

    setup = next(iter_children(tree, "setup"), None)
    su_node = next(iter_children(setup, "stackup"), None) if setup else None
    if su_node is not None:
        layers: List[StackupLayer] = []
        copper_set = set(copper_names)
        for ch in iter_children(su_node, "layer"):
            if len(ch) < 2:
                continue
            lname = str(ch[1])
            ltype = str(child_val(ch, "type", "")).lower()
            thick = float(child_val(ch, "thickness", 0.035) or 0.035)
            er = float(child_val(ch, "epsilon_r", 4.5) or 4.5)
            tand = float(child_val(ch, "loss_tangent", 0.02) or 0.02)
            mat = str(child_val(ch, "material", "FR4") or "FR4")
            if ltype == "copper" or lname in copper_set:
                if copper_roles and lname in copper_roles:
                    role = copper_roles[lname]
                else:
                    role = "signal" if lname in ("F.Cu", "B.Cu") else "plane"
                r_um = rough_map.get(lname, 1.0 if thick >= 0.06 else 0.7)
                layers.append(StackupLayer(lname, "copper", thick, roughness_um=r_um, role=role, material="Copper"))
            elif ltype in ("core", "prepreg"):
                layers.append(StackupLayer(lname, ltype, thick, er=er, tan_d=tand, material=mat))
            elif "solder mask" in ltype:
                layers.append(StackupLayer(lname, "mask", thick, er=er, tan_d=tand, material=mat))
        if any(ly.kind == "copper" for ly in layers):
            finish = str(child_val(su_node, "copper_finish", "ENIG") or "ENIG")
            return StackupSpec("ExtractedStackup", "Parsed from .kicad_pcb (setup (stackup ...))", tuple(layers), finish, nominal_thickness), False

    # Fallback heuristic from copper layer count
    n_cu = len(copper_names)
    if n_cu <= 2:
        preset = STACKUP_PRESETS["JLC_2L_1OZ"]
    elif n_cu == 4:
        preset = STACKUP_PRESETS["JLC_4L_7628_1OZ"]
    else:
        preset = STACKUP_PRESETS["JLC_6L_3313_HS"]
    if copper_roles and n_cu > 2:
        adj_layers = tuple(
            StackupLayer(
                ly.name, ly.kind, ly.thickness_mm, er=ly.er, tan_d=ly.tan_d,
                material=ly.material, roughness_um=ly.roughness_um,
                role=copper_roles.get(ly.name, ly.role) if ly.kind == "copper" and ly.name not in ("F.Cu", "B.Cu") else ly.role,
                color=ly.color,
            )
            for ly in preset.layers
        )
        return StackupSpec(preset.name, preset.description, adj_layers, preset.copper_finish, preset.board_thickness_nominal_mm), True
    return preset, True


def _poly_abs_area(poly: Sequence[Tuple[float, float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    a = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return abs(a) * 0.5


def _stitch_outline_chains(chains: List[List[Tuple[float, float]]]) -> List[List[Tuple[float, float]]]:
    """Stitch Edge.Cuts primitives into all closed loops, sorted largest-area-first."""
    if not chains:
        return []
    pool = [list(c) for c in chains if len(c) >= 2]
    if not pool:
        return []
    loops: List[List[Tuple[float, float]]] = []
    while pool:
        poly = list(pool.pop(0))
        while pool:
            if len(poly) >= 3 and math.hypot(poly[0][0] - poly[-1][0], poly[0][1] - poly[-1][1]) < 0.05:
                break
            end_x, end_y = poly[-1]
            best_i = -1
            best_rev = False
            best_d = 1e9
            for idx, ch in enumerate(pool):
                if len(ch) >= 3 and math.hypot(ch[0][0] - ch[-1][0], ch[0][1] - ch[-1][1]) < 0.05:
                    continue
                d0 = math.hypot(ch[0][0] - end_x, ch[0][1] - end_y)
                d1 = math.hypot(ch[-1][0] - end_x, ch[-1][1] - end_y)
                if d0 < best_d:
                    best_d, best_i, best_rev = d0, idx, False
                if d1 < best_d:
                    best_d, best_i, best_rev = d1, idx, True
            if best_i < 0 or best_d > 5.0:
                break
            nxt = pool.pop(best_i)
            if best_rev:
                nxt.reverse()
            poly.extend(nxt[1:] if math.hypot(nxt[0][0] - end_x, nxt[0][1] - end_y) < 0.05 else nxt)
        if len(poly) >= 2 and math.hypot(poly[0][0] - poly[-1][0], poly[0][1] - poly[-1][1]) < 0.05:
            poly.pop()
        if len(poly) >= 3:
            loops.append(poly)
    loops.sort(key=_poly_abs_area, reverse=True)
    return loops


def _fp_board_point(fx: float, fy: float, fp_rot_deg: float, lx: float, ly: float) -> Tuple[float, float]:
    """Convert point inside `.kicad_pcb` `(footprint ...)` block to board space.

    Empirical verification on KiCad 10 shows flipped footprints in `.kicad_pcb` already store
    X-mirrored local coordinates relative to `(footprint ... (at fx fy rot))`, so applying CCW
    rotation `rot` matches `pcbnew.FOOTPRINT.Pads()[i].GetPosition()` identically for both F.Cu and B.Cu!
    """
    rad = math.radians(fp_rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return (fx + lx * ca + ly * sa, fy - lx * sa + ly * ca)


# ==============================================================================
# Main Extractor Entry Point
# ==============================================================================

def extract_pcb_geometry(pcb_path: Path | str) -> PCBGeometry:
    """Parse any KiCad `.kicad_pcb` file into a complete `PCBGeometry` model."""
    p = Path(pcb_path).resolve()
    text = p.read_text(encoding="utf-8")
    tree = parse_sexpr(text, coerce_numbers=True)

    # 1. Board thickness & declared layers
    gen_node = next(iter_children(tree, "general"), None)
    thick = float(child_val(gen_node, "thickness", 1.6) or 1.6) if gen_node else 1.6

    copper_names: List[str] = []
    copper_roles: Dict[str, str] = {}
    layers_node = next(iter_children(tree, "layers"), None)
    if layers_node:
        cu_items: List[Tuple[int, str, str]] = []
        for ch in layers_node[1:]:
            if isinstance(ch, list) and len(ch) >= 3:
                lid = int(ch[0]) if isinstance(ch[0], (int, float)) else 99
                lname = str(ch[1])
                lkind = str(ch[2]).lower() if isinstance(ch[2], (str, Sym)) else ""
                if lname.endswith(".Cu") or lkind in ("signal", "power", "mixed", "jumper"):
                    if lkind in ("power", "plane"):
                        role = "plane"
                    elif lkind == "mixed":
                        role = "mixed"
                    elif lkind in ("signal", "jumper"):
                        role = "signal"
                    else:
                        role = "signal" if lname in ("F.Cu", "B.Cu") else "plane"
                    cu_items.append((lid, lname, role))
        cu_items.sort(key=lambda t: t[0])
        copper_names = [nm for _, nm, _ in cu_items]
        copper_roles = {nm: rl for _, nm, rl in cu_items}
    if not copper_names:
        copper_names = ["F.Cu", "B.Cu"]

    stackup, stackup_inferred = _parse_stackup(tree, copper_names, thick, copper_roles=copper_roles)
    copper_names = [ly.name for ly in stackup.copper_layers] or copper_names

    # 2. Top-level net table (for older KiCad integer-id files too)
    net_map: Dict[int, str] = {}
    for ch in iter_children(tree, "net"):
        if len(ch) >= 3 and isinstance(ch[1], (int, float)):
            net_map[int(ch[1])] = str(ch[2])

    # 3. Traverse items
    outline_chains: List[List[Tuple[float, float]]] = []
    tracks: List[TrackSeg] = []
    vias: List[ViaGeom] = []
    zones: List[ZoneGeom] = []
    footprints: List[FootprintGeom] = []
    any_zone_filled = False

    for item in tree[1:]:
        if not isinstance(item, list):
            continue
        t = tag_name(item)

        if t in ("gr_line", "gr_arc", "gr_rect", "gr_circle", "gr_poly"):
            ly = str(child_val(item, "layer", ""))
            if ly != "Edge.Cuts":
                continue
            if t == "gr_line":
                st = next(iter_children(item, "start"), None)
                en = next(iter_children(item, "end"), None)
                if st and en and len(st) >= 3 and len(en) >= 3:
                    outline_chains.append([(float(st[1]), float(st[2])), (float(en[1]), float(en[2]))])
            elif t == "gr_arc":
                st = next(iter_children(item, "start"), None)
                md = next(iter_children(item, "mid"), None)
                en = next(iter_children(item, "end"), None)
                if st and md and en and len(st) >= 3 and len(md) >= 3 and len(en) >= 3:
                    outline_chains.append(
                        _tessellate_arc_3pt(
                            (float(st[1]), float(st[2])),
                            (float(md[1]), float(md[2])),
                            (float(en[1]), float(en[2])),
                        )
                    )
            elif t == "gr_rect":
                st = next(iter_children(item, "start"), None)
                en = next(iter_children(item, "end"), None)
                if st and en and len(st) >= 3 and len(en) >= 3:
                    x1, y1 = float(st[1]), float(st[2])
                    x2, y2 = float(en[1]), float(en[2])
                    outline_chains.append([(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)])
            elif t == "gr_circle":
                ct = next(iter_children(item, "center"), None)
                en = next(iter_children(item, "end"), None)
                if ct and en and len(ct) >= 3 and len(en) >= 3:
                    cx, cy = float(ct[1]), float(ct[2])
                    r = math.hypot(float(en[1]) - cx, float(en[2]) - cy)
                    cpts = [
                        (cx + r * math.cos(2.0 * math.pi * k / 32), cy + r * math.sin(2.0 * math.pi * k / 32))
                        for k in range(32)
                    ]
                    cpts.append(cpts[0])
                    outline_chains.append(cpts)
            elif t == "gr_poly":
                pn = next(iter_children(item, "pts"), None)
                if pn:
                    ppts = _extract_pts(pn)
                    if len(ppts) >= 3 and math.hypot(ppts[0][0] - ppts[-1][0], ppts[0][1] - ppts[-1][1]) >= 0.05:
                        ppts.append(ppts[0])
                    outline_chains.append(ppts)

        elif t == "segment":
            st = next(iter_children(item, "start"), None)
            en = next(iter_children(item, "end"), None)
            w = float(child_val(item, "width", 0.25) or 0.25)
            ly = str(child_val(item, "layer", "F.Cu"))
            nid, nname = _parse_net_field(item, net_map)
            if st and en and len(st) >= 3 and len(en) >= 3:
                tracks.append(TrackSeg(float(st[1]), float(st[2]), float(en[1]), float(en[2]), w, ly, nname, nid))

        elif t == "arc":
            st = next(iter_children(item, "start"), None)
            md = next(iter_children(item, "mid"), None)
            en = next(iter_children(item, "end"), None)
            w = float(child_val(item, "width", 0.25) or 0.25)
            ly = str(child_val(item, "layer", "F.Cu"))
            nid, nname = _parse_net_field(item, net_map)
            if st and md and en and len(st) >= 3 and len(md) >= 3 and len(en) >= 3:
                pts = _tessellate_arc_3pt(
                    (float(st[1]), float(st[2])),
                    (float(md[1]), float(md[2])),
                    (float(en[1]), float(en[2])),
                    segments=8,
                )
                for k in range(len(pts) - 1):
                    tracks.append(TrackSeg(pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1], w, ly, nname, nid))

        elif t == "via":
            at = next(iter_children(item, "at"), None)
            sz = float(child_val(item, "size", 0.6) or 0.6)
            dr = float(child_val(item, "drill", 0.3) or 0.3)
            ly_n = next(iter_children(item, "layers"), None)
            lys = tuple(str(v) for v in ly_n[1:]) if ly_n else ("F.Cu", "B.Cu")
            nid, nname = _parse_net_field(item, net_map)
            vtype = "through"
            if any(isinstance(a, Sym) and a.name in ("blind", "buried") for a in item[1:3]):
                vtype = "blind_buried"
            elif any(isinstance(a, Sym) and a.name == "micro" for a in item[1:3]):
                vtype = "micro"
            if at and len(at) >= 3:
                vias.append(ViaGeom(float(at[1]), float(at[2]), sz, dr, lys, nname, nid, vtype))

        elif t == "zone":
            nid, nname = _parse_net_field(item, net_map)
            if not nname:
                nn_s = child_val(item, "net_name", "")
                if nn_s:
                    nname = str(nn_s)
            ly = str(child_val(item, "layer", ""))
            if not ly:
                lys_n = next(iter_children(item, "layers"), None)
                if lys_n and len(lys_n) >= 2:
                    ly = str(lys_n[1])
            ko_n = next(iter_children(item, "keepout"), None)
            is_ko = ko_n is not None
            ko_cu = ko_tr = ko_vi = ko_pa = ko_fp = False
            if ko_n is not None:
                ko_tr = str(child_val(ko_n, "tracks", "allowed")) == "not_allowed"
                ko_vi = str(child_val(ko_n, "vias", "allowed")) == "not_allowed"
                ko_pa = str(child_val(ko_n, "pads", "allowed")) == "not_allowed"
                ko_cu = str(child_val(ko_n, "copperpour", "allowed")) == "not_allowed"
                ko_fp = str(child_val(ko_n, "footprints", "allowed")) == "not_allowed"

            poly_n = next(iter_children(item, "polygon"), None)
            pts_n = next(iter_children(poly_n, "pts"), None) if poly_n else None
            outline = _extract_pts(pts_n) if pts_n else []

            filled: Dict[str, List[List[Tuple[float, float]]]] = {}
            for fp_n in iter_children(item, "filled_polygon"):
                fly = str(child_val(fp_n, "layer", ly or "F.Cu"))
                fpts_n = next(iter_children(fp_n, "pts"), None)
                if fpts_n:
                    fpts = _extract_pts(fpts_n)
                    if len(fpts) >= 3:
                        filled.setdefault(fly, []).append(fpts)
                        any_zone_filled = True

            cp_n = next(iter_children(item, "connect_pads"), None)
            cp_clr = child_val(cp_n, "clearance", None) if cp_n else None
            z_level_clr = child_val(item, "clearance", None)
            z_clr = float(z_level_clr if z_level_clr is not None else (cp_clr if cp_clr is not None else 0.30))
            if cp_clr is not None and z_level_clr is not None:
                z_clr = max(float(z_level_clr), float(cp_clr))

            zones.append(
                ZoneGeom(
                    layer=ly,
                    net_name=nname,
                    net_id=nid,
                    is_keepout=is_ko,
                    keepout_copper=ko_cu,
                    keepout_tracks=ko_tr,
                    keepout_vias=ko_vi,
                    keepout_pads=ko_pa,
                    keepout_footprints=ko_fp,
                    clearance_mm=z_clr,
                    outline_pts=outline,
                    filled_polygons=filled,
                )
            )

        elif t == "footprint":
            fp_id = str(item[1]) if len(item) > 1 else ""
            fp_layer = str(child_val(item, "layer", "F.Cu"))
            at = next(iter_children(item, "at"), None)
            fx = float(at[1]) if at and len(at) >= 3 else 0.0
            fy = float(at[2]) if at and len(at) >= 3 else 0.0
            frot = float(at[3]) if at and len(at) >= 4 else 0.0

            ref = ""
            val = ""
            for pr in iter_children(item, "property"):
                if len(pr) >= 3:
                    pk = str(pr[1])
                    if pk == "Reference":
                        ref = str(pr[2])
                    elif pk == "Value":
                        val = str(pr[2])
            if not ref or not val:
                for ft in iter_children(item, "fp_text"):
                    if len(ft) >= 3:
                        tk = str(ft[1])
                        if tk == "reference" and not ref:
                            ref = str(ft[2])
                        elif tk == "value" and not val:
                            val = str(ft[2])

            pads: List[PadGeom] = []
            for pd in iter_children(item, "pad"):
                pnum = str(pd[1]) if len(pd) > 1 else ""
                ptype = str(pd[2]) if len(pd) > 2 else "smd"
                pshape = str(pd[3]) if len(pd) > 3 else "rect"
                pat = next(iter_children(pd, "at"), None)
                lx = float(pat[1]) if pat and len(pat) >= 3 else 0.0
                ly = float(pat[2]) if pat and len(pat) >= 3 else 0.0
                pang = float(pat[3]) if pat and len(pat) >= 4 else 0.0
                bx, by = _fp_board_point(fx, fy, frot, lx, ly)
                sz = next(iter_children(pd, "size"), None)
                sx = float(sz[1]) if sz and len(sz) >= 2 else 0.5
                sy = float(sz[2]) if sz and len(sz) >= 3 else sx
                dr = next(iter_children(pd, "drill"), None)
                dx = dy = 0.0
                if dr:
                    nums = [float(v) for v in dr[1:] if isinstance(v, (int, float))]
                    if len(nums) == 1:
                        dx = dy = nums[0]
                    elif len(nums) >= 2:
                        dx, dy = nums[0], nums[1]
                ly_n = next(iter_children(pd, "layers"), None)
                raw_lys = [str(v) for v in ly_n[1:]] if ly_n else [fp_layer]
                exp_lys: List[str] = []
                for rly in raw_lys:
                    if rly == "*.Cu":
                        exp_lys.extend(copper_names)
                    elif rly == "F&B.Cu":
                        outer = [cly for cly in ("F.Cu", "B.Cu") if cly in copper_names]
                        if not outer and len(copper_names) >= 2:
                            outer = [copper_names[0], copper_names[-1]]
                        exp_lys.extend(outer or ["F.Cu", "B.Cu"])
                    elif rly in copper_names or rly.endswith(".Cu"):
                        exp_lys.append(rly)
                pnid, pnname = _parse_net_field(pd, net_map)
                rr_val = float(child_val(pd, "roundrect_rratio", 0.25) or 0.25)
                pads.append(
                    PadGeom(
                        ref=ref,
                        number=pnum,
                        pad_type=ptype,
                        shape=pshape,
                        x=bx,
                        y=by,
                        angle_deg=pang,
                        size_x=sx,
                        size_y=sy,
                        drill_x=dx,
                        drill_y=dy,
                        layers=tuple(dict.fromkeys(exp_lys)),
                        net_name=pnname,
                        net_id=pnid,
                        roundrect_rratio=rr_val,
                    )
                )

            footprints.append(FootprintGeom(ref=ref, value=val, fp_id=fp_id, x=fx, y=fy, angle_deg=frot, layer=fp_layer, pads=pads))

    outline_loops = _stitch_outline_chains(outline_chains)
    board_poly = outline_loops[0] if outline_loops else []
    cutouts_mm = outline_loops[1:] if len(outline_loops) > 1 else []
    if not board_poly:
        # Derive conservative bounding box from copper if Edge.Cuts absent
        xs = [t.x1 for t in tracks] + [t.x2 for t in tracks] + [p.x for fp in footprints for p in fp.pads]
        ys = [t.y1 for t in tracks] + [t.y2 for t in tracks] + [p.y for fp in footprints for p in fp.pads]
        if xs and ys:
            x0, y0, x1, y1 = min(xs) - 2.0, min(ys) - 2.0, max(xs) + 2.0, max(ys) + 2.0
        else:
            x0, y0, x1, y1 = 0.0, 0.0, 50.0, 50.0
        board_poly = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        cutouts_mm = []

    xs_b = [pt[0] for pt in board_poly]
    ys_b = [pt[1] for pt in board_poly]
    bbox = (min(xs_b), min(ys_b), max(xs_b), max(ys_b))

    copper_zones = [z for z in zones if (not z.is_keepout and z.net_name)]
    all_cu_zones_filled = all(bool(z.filled_polygons) for z in copper_zones)

    return PCBGeometry(
        path=p,
        board_outline=board_poly,
        bbox_mm=bbox,
        thickness_mm=stackup.total_thickness_mm,
        stackup=stackup,
        stackup_inferred=stackup_inferred,
        copper_layer_names=tuple(copper_names),
        nets=net_map,
        tracks=tracks,
        vias=vias,
        zones=zones,
        footprints=footprints,
        zones_filled=all_cu_zones_filled,
        cutouts_mm=cutouts_mm,
    )
