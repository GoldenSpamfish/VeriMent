"""Everything a board house needs from a KiCad board, without KiCad.

    env-pcb-export board.kicad_pcb                  # writes exports/ beside the board
    env-pcb-export board.kicad_pcb --view PROJECT   # and adds the board to that project's workbench

Gerbers with layer, pad and net names (X2), `.gbrjob` stackup descriptor, Excellon `METRIC,TZ` drill files,
a zip to upload, JLCPCB/PCBWay rotation-corrected placement list (CPL), DNP-filtered BOM CSV, and a picture of each side.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import html
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import zipfile

from cad_adapters.kicad import board_check as bc, catalog as _catalog
from cad_adapters.kicad.sexpr import (
    Sym,
    child_float,
    child_val,
    first_child,
    iter_children,
    parse_sexpr,
    parse_sexpr_file,
    parse_sexpr_file_with_meta,
    tag_name,
)
from cad_adapters.kicad.stackup import solder_mask_palette

NAMES = {"F.Silkscreen": "F.SilkS", "B.Silkscreen": "B.SilkS"}
FILES = {
    "F.Paste": ("F_Paste", "gtp", "Paste,Top", "Positive"),
    "B.Paste": ("B_Paste", "gbp", "Paste,Bot", "Positive"),
    "F.SilkS": ("F_Silkscreen", "gto", "Legend,Top", "Positive"),
    "B.SilkS": ("B_Silkscreen", "gbo", "Legend,Bot", "Positive"),
    "F.Mask": ("F_Mask", "gts", "Soldermask,Top", "Negative"),
    "B.Mask": ("B_Mask", "gbs", "Soldermask,Bot", "Negative"),
    "Edge.Cuts": ("Edge_Cuts", "gm1", "Profile,NP", "Positive"),
}
_NUM_RE = re.compile(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_GERBER_ESC_RE = re.compile(r"[%*,\\]")
_FAB_LOCK = threading.Lock()
_FAB_CACHE: Dict[str, Tuple[int, int, bytes, "Fab"]] = {}
_MAX_FAB_CACHE = 8
_FRESH_MTIME_GUARD_NS = 50_000_000


def _nat_key(ref: str) -> Tuple[Any, ...]:
    return tuple(int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(ref)))


# --- Lettering: one stroke wide, on a grid 4 wide and 6 high ------------------------------------
_L = """A 00 26 40;12 32|B 00 06 36 45 44 33 03;33 42 41 30 00|C 45 36 16 05 01 10 30 41|D 00 06 26 44 42 20 00|E 46 06 00 40;03 33|F 46 06 00;03 33|G 45 36 16 05 01 10 30 41 43 23|H 00 06;40 46;03 43|I 16 36;26 20;10 30|J 46 41 30 10 01
K 00 06;46 02;13 40|L 06 00 40|M 00 06 23 46 40|N 00 06 40 46|O 10 01 05 16 36 45 41 30 10|P 00 06 36 45 44 33 03|Q 10 01 05 16 36 45 41 30 10;22 40|R 00 06 36 45 44 33 03;23 40|S 45 36 16 05 04 13 33 42 41 30 10 01|T 06 46;26 20
U 06 01 10 30 41 46|V 06 20 46|W 06 10 23 30 46|X 00 46;06 40|Y 06 23 46;23 20|Z 06 46 00 40|0 10 01 05 16 36 45 41 30 10;11 35|1 04 26 20;10 30|2 05 16 36 45 44 00 40|3 05 16 36 45 44 33 13;33 42 41 30 10 01|4 30 36 02 42|5 46 06 03 33 42 41 30 10 01
6 45 36 16 05 01 10 30 41 42 33 03|7 06 46 10|8 13 04 05 16 36 45 44 33 13 02 01 10 30 41 42 33|9 01 10 30 41 45 36 16 05 04 13 43|a 14 34 43 40 10 01 12 42|b 06 00 30 41 43 34 04|c 43 34 14 03 01 10 30 41|d 46 40 10 01 03 14 44|e 02 42 43 34 14 03 01 10 30 41|f 36 26 15 10;03 33|g 40 10 01 03 14 44 4a 3b 1b|h 00 06;04 34 43 40
i 24 20;26 25|j 24 2a 1b 0b;26 25|k 06 00;44 02;13 40|l 16 26 20;10 30|m 00 04 14 23 20;23 34 43 40|n 00 04 34 43 40|o 10 01 03 14 34 43 41 30 10|p 04 0b;04 34 43 41 30 00|q 44 4b;44 14 03 01 10 40|r 00 04;02 14 34|s 43 34 14 03 12 32 41 30 10 01|t 16 11 20 30;04 34
u 04 01 10 40;44 40|v 04 20 44|w 04 10 23 30 44|x 00 44;04 40|y 04 20;44 1b 0b|z 04 44 00 40|. 20 21|, 21 20 1a|: 20 21;23 24|; 21 20 1a;23 24|! 26 22;20 21|? 05 16 36 45 44 22;20 21|- 03 43|+ 03 43;25 21|= 02 42;04 44|_ 00 40|/ 00 46|\\ 06 40|( 36 25 21 30|) 16 25 21 10|[ 36 16 10 30|] 16 36 30 10
{ 36 25 24 13 22 21 30|} 16 25 24 33 22 21 10|< 45 03 41|> 05 43 01|* 24 22;14 32;34 12|# 10 16;30 36;02 42;04 44|% 00 46;05 16;30 41|& 40 05 16 25 01 10 20 42|' 26 24|" 16 14;36 34|@ 32 12 14 34 32 42 45 36 16 05 01 10 40|~ 03 14 32 43|^ 04 26 44|$ 45 05 03 43 41 01;26 20|µ 04 0b;01 10 30 41;44 40|° 16 05 14 25 16|± 04 44;26 22;00 40|Ω 00 10 12 04 16 36 44 32 30 40|| 26 2a"""


def _glyphs() -> Dict[str, List[List[Tuple[float, float]]]]:
    deep = {"a": -1, "b": -2}
    out: Dict[str, List[List[Tuple[float, float]]]] = {}
    for row in _L.split("\n"):
        for g in re.split(r"\|(?=\S )", row):
            out[g[0]] = [[(int(p[0]), deep.get(p[1]) if p[1] in deep else int(p[1])) for p in s.split()] for s in g[2:].split(";")] if g[0] != ";" else [[(2, 1), (2, 0), (1, -1)], [(2, 3), (2, 4)]]
    return out


GLYPHS = _glyphs()


def letters(text: str, at: Tuple[float, float], size: Tuple[float, float], deg: float = 0.0, just: Sequence[str] = (), mirror: bool = False) -> List[List[Tuple[float, float]]]:
    """The strokes of a text, in board coordinates (y down)."""
    out = []
    sx, sy, step = size[0] / 6.6, size[1] / 6, 5.7
    lines = text.replace("\\n", "\n").split("\n")
    for k, line in enumerate(lines):
        w = max(len(line) * step - 1.7, 0)
        x0 = 0.0 if "left" in just else -w if "right" in just else -w / 2
        drop = 6 if "top" in just else 0 if "bottom" in just else 3
        y0 = drop + k * 9.7 - (0 if "top" in just else (len(lines) - 1) * 9.7 * (1 if "bottom" in just else 0.5))
        for i, ch in enumerate(line):
            for s in GLYPHS.get(ch) or GLYPHS.get({"μ": "µ", "–": "-", "—": "-", "×": "x"}.get(ch, ch)) or ([] if ch.isspace() else GLYPHS["?"]):
                row = []
                for x, y in s:
                    p = ((x0 + i * step + x) * sx * (-1 if mirror else 1), (y0 - y) * sy)
                    q = bc._turn(p, deg)
                    row.append((at[0] + q[0], at[1] + q[1]))
                out.append(row)
    return out


# --- What is drawn on each layer ----------------------------------------------------------------


class Layer:
    """Things to draw: strokes with a round pen, and closed shapes (flashed when they repeat)."""

    def __init__(self) -> None:
        self.lines: List[Tuple[List[Tuple[float, float]], float, str, str]] = []
        self.arcs: List[Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float], float]] = []
        self.flashes: List[Tuple[Any, Tuple[float, float], str, str, str]] = []
        self.areas: List[Tuple[Any, str, str]] = []


def _on(names: Iterable[str], layer: str) -> bool:
    side, kind = layer.split(".", 1)
    return any(n == layer or n == f"*.{kind}" or (n == f"F&B.{kind}" and side in "FB") for n in names)


def _float(node: Any, tag: str) -> Optional[float]:
    v = child_val(node, tag, None)
    return float(v) if isinstance(v, (int, float)) else None


def _yes(node: Any, tag: str) -> bool:
    return any((isinstance(x, Sym) and str(x) == tag) or (tag_name(x) == tag and (len(x) == 1 or str(x[1]) == "yes")) for x in node)


def _mask_color_from_tree(tree: Any) -> str:
    setup = first_child(tree, "setup") or []
    stack = first_child(setup, "stackup") or []
    for ly in iter_children(stack, "layer"):
        if str(ly[1]) in ("F.Mask", "B.Mask"):
            col = str(child_val(ly, "color", "") or "")
            if col:
                return col
    return "Green"


def _val_str(v: Any) -> str:
    return v.name if type(v) is Sym else str(v)


def _val_float_opt(v: Any) -> Optional[float]:
    tv = type(v)
    if tv is float:
        return v
    if tv is int:
        return float(v)
    return None


class Fab:
    def __init__(self, pcb: Path, *, tree: Optional[Any] = None, board: Optional[bc.Board] = None) -> None:
        from shapely import affinity

        self.path = Path(pcb)
        if board is None and tree is None:
            self.board = bc.load_board(self.path)
            tree = self.board.tree
        else:
            if tree is None:
                tree = board.tree if (board is not None and hasattr(board, "tree")) else parse_sexpr_file(self.path, coerce_numbers=True)
            self.board = board if board is not None else bc.Board(self.path, tree=tree)
        self.tree = tree
        if self.board.outline is None:
            raise ValueError(f"{self.path.name} has no closed outline on Edge.Cuts")
        self.layers: Dict[str, Layer] = {n: Layer() for n in [*self.board.layers, *FILES]}
        self._shape_cache: Dict[str, Any] = {}
        self._side_vis_cache: Dict[str, Tuple[Any, Any, Any]] = {}
        self._holes_shape: Any = None
        self._svg_edge_path: Optional[str] = None
        self._svg_holes_path: Optional[str] = None
        self._pad_cache: Dict[Any, Any] = {}
        self._gerber_flash_spec: Dict[int, Any] = {}
        self.drills: List[Tuple[float, Tuple[float, float], Tuple[float, float], bool, str]] = []
        self.places: List[Dict[str, Any]] = []
        self.bom_rows: List[Dict[str, Any]] = []
        self.mask_color: str = "Green"
        self.thick_mm: float = 1.6
        mask0, paste0, ratio0 = 0.0, 0.0, 0.0
        self.web: float = 0.0
        nets: Dict[str, str] = {}
        body_nodes: List[Tuple[str, List[Any]]] = []

        sym_cls = Sym
        list_cls = list
        for g in tree[1:]:
            if type(g) is list_cls and g:
                h = g[0]
                t = h.name if type(h) is sym_cls else str(h)
                if t == "net" and len(g) > 2:
                    nets[str(g[1])] = str(g[2])
                elif t == "general":
                    self.thick_mm = child_float(g, "thickness", 1.6)
                elif t == "setup":
                    for ch in g[1:]:
                        if type(ch) is list_cls and ch:
                            ch0 = ch[0]
                            ct = ch0.name if type(ch0) is sym_cls else str(ch0)
                            if ct == "pad_to_mask_clearance" and len(ch) > 1:
                                mask0 = bc._val_float(ch[1], 0.0)
                            elif ct == "pad_to_paste_clearance" and len(ch) > 1:
                                paste0 = bc._val_float(ch[1], 0.0)
                            elif ct == "pad_to_paste_clearance_ratio" and len(ch) > 1:
                                ratio0 = bc._val_float(ch[1], 0.0)
                            elif ct == "solder_mask_min_width" and len(ch) > 1:
                                self.web = bc._val_float(ch[1], 0.0)
                            elif ct == "stackup":
                                for ly in iter_children(ch, "layer"):
                                    if str(ly[1]) in ("F.Mask", "B.Mask"):
                                        col = str(child_val(ly, "color", "") or "")
                                        if col:
                                            self.mask_color = col
                                            break
                elif t in ("segment", "arc", "via", "footprint") or t.startswith("gr_"):
                    body_nodes.append((t, g))

        def net_from_node(c: Optional[List[Any]]) -> str:
            if not c or len(c) < 2:
                return ""
            return str(c[2]) if len(c) > 2 else nets.get(str(c[1]), str(c[1]))

        def net(node: Any) -> str:
            return net_from_node(first_child(node, "net"))

        layers_dict = self.layers
        board_layers = self.board.layers
        for t, g in body_nodes:
            if t == "segment" or t == "arc":
                a = (0.0, 0.0)
                b = (0.0, 0.0)
                mid = (0.0, 0.0)
                w = 0.0
                ly = ""
                n = ""
                for ch in g[1:]:
                    if type(ch) is list_cls and ch:
                        ch0 = ch[0]
                        ct = ch0.name if type(ch0) is sym_cls else str(ch0)
                        if ct == "start":
                            a = (float(ch[1]), float(ch[2]))
                        elif ct == "end":
                            b = (float(ch[1]), float(ch[2]))
                        elif ct == "mid":
                            mid = (float(ch[1]), float(ch[2]))
                        elif ct == "width" and len(ch) > 1:
                            w = bc._val_float(ch[1], 0.0)
                        elif ct == "layer" and len(ch) > 1:
                            ly = _val_str(ch[1])
                        elif ct == "net":
                            n = net_from_node(ch)
                if ly in layers_dict:
                    layers_dict[ly].lines.append(([a, b] if t == "segment" else bc._arc(a, mid, b), w, "Conductor", n))
            elif t == "via":
                at = (0.0, 0.0)
                d = 0.0
                vsize = 0.0
                n = ""
                ends: List[str] = ["F.Cu", "B.Cu"]
                for ch in g[1:]:
                    if type(ch) is list_cls and ch:
                        ch0 = ch[0]
                        ct = ch0.name if type(ch0) is sym_cls else str(ch0)
                        if ct == "at":
                            at = (float(ch[1]), float(ch[2]))
                        elif ct == "drill" and len(ch) > 1:
                            d = bc._val_float(ch[1], 0.0)
                        elif ct == "size" and len(ch) > 1:
                            vsize = bc._val_float(ch[1], 0.0)
                        elif ct == "net":
                            n = net_from_node(ch)
                        elif ct == "layers":
                            ends = [_val_str(x) for x in ch[1:]]
                if {"F.Cu", "B.Cu"} - set(ends):
                    raise ValueError("Blind and buried vias can't be exported here. Use KiCad for this board")
                disc = bc._disc_cached(round(vsize / 2, 6), bc.ROUND)
                for ly in board_layers:
                    layers_dict[ly].flashes.append((disc, at, "ViaPad", n, ""))
                self.drills.append((d, at, at, True, "ViaDrill"))
            elif t == "footprint":
                self._footprint(g, net_from_node, mask0, paste0, ratio0, affinity)
            elif t.startswith("gr_"):
                self._draw(g, (0.0, 0.0), 0.0)
        for it in self.board.items:
            if it.type in ("Zone", "Graphic"):
                for ly, s in it.shapes.items():
                    layers_dict[ly].areas.append((s, "Conductor", it.net))
        if self.web > 0:
            self._webs()

    def _footprint(self, g: Any, net_from_node: Any, mask0: float, paste0: float, ratio0: float, affinity: Any) -> None:
        sym_cls = Sym
        list_cls = list
        at = (0.0, 0.0)
        rot = 0.0
        words: Dict[str, str] = {}
        fp_texts: List[Tuple[str, str]] = []
        attr: List[str] = []
        back = False
        fp_mask: Optional[float] = None
        fp_paste: Optional[float] = None
        fp_paste_mr: Optional[float] = None
        fp_paste_r: Optional[float] = None
        pad_nodes: List[List[Any]] = []
        draw_nodes: List[List[Any]] = []

        for q in g[1:]:
            if type(q) is list_cls and q:
                h = q[0]
                t = h.name if type(h) is sym_cls else str(h)
                if t == "pad":
                    pad_nodes.append(q)
                elif t == "at":
                    at = (float(q[1]), float(q[2]))
                    rot = float(q[3]) if len(q) > 3 else 0.0
                elif t == "property":
                    if len(q) > 2:
                        words[str(q[1]).lower()] = str(q[2])
                    draw_nodes.append(q)
                elif t == "fp_text":
                    if len(q) > 2:
                        fp_texts.append((str(q[1]).lower(), str(q[2])))
                    draw_nodes.append(q)
                elif t.startswith("fp_"):
                    draw_nodes.append(q)
                elif t == "attr":
                    attr = [_val_str(z) for z in q[1:]]
                elif t == "layer" and len(q) > 1:
                    back = _val_str(q[1]) == "B.Cu"
                elif t == "solder_mask_margin" and len(q) > 1:
                    fp_mask = _val_float_opt(q[1])
                elif t == "solder_paste_margin" and len(q) > 1:
                    fp_paste = _val_float_opt(q[1])
                elif t == "solder_paste_margin_ratio" and len(q) > 1:
                    fp_paste_mr = _val_float_opt(q[1])
                elif t == "solder_paste_ratio" and len(q) > 1:
                    fp_paste_r = _val_float_opt(q[1])
        for k, v in fp_texts:
            words[k] = v

        ref, value = words.get("reference", ""), words.get("value", "")
        fp_full = str(g[1])
        pkg = fp_full.split(":")[-1]
        is_dnp = ("dnp" in attr) or (words.get("dnp", "").lower() in ("yes", "true", "1"))
        is_board_only = "board_only" in attr
        if not is_dnp and not is_board_only and "exclude_from_bom" not in attr:
            self.bom_rows.append({
                "ref": ref,
                "value": value,
                "package": pkg,
                "fp": fp_full,
                "mpn": words.get("mpn", ""),
                "lcsc": words.get("lcsc", ""),
            })
        if "exclude_from_pos_files" not in attr and not is_dnp and not is_board_only:
            # Normalize B.Cu rotation (KiCad stores B.Cu mirrored by 180-rot) & apply JLCPCB package rotation offset (KICAD-20)
            kicad_rot = ((180.0 - rot) % 360.0) if back else (rot % 360.0)
            offset = _catalog.jlcpcb_rotation_offset(fp_full)
            jlc_rot = (kicad_rot + offset) % 360.0
            self.places.append({
                "ref": ref,
                "value": value,
                "package": pkg,
                "x": at[0],
                "y": -at[1],
                "rot": kicad_rot,
                "jlc_rot": jlc_rot,
                "side": "bottom" if back else "top",
                "mpn": words.get("mpn", ""),
                "lcsc": words.get("lcsc", ""),
            })

        base_m = fp_mask if fp_mask is not None else mask0
        base_pm = fp_paste if fp_paste is not None else paste0
        board_layers = self.board.layers
        layers_dict = self.layers
        pad_cache = self._pad_cache

        for q in pad_nodes:
            num, kind, shape = str(q[1]), _val_str(q[2]), _val_str(q[3])
            px, py, spin = 0.0, 0.0, 0.0
            w, h = 0.0, 0.0
            d_node = None
            names: List[str] = []
            n = ""
            p_m: Optional[float] = None
            p_pm: Optional[float] = None
            p_pr_mr: Optional[float] = None
            p_pr_r: Optional[float] = None
            rratio = 0.25
            cratio = 0.0
            ch_node = None
            rect_d = (0.0, 0.0)
            for ch in q[4:]:
                if type(ch) is list_cls and ch:
                    ch0 = ch[0]
                    ct = ch0.name if type(ch0) is sym_cls else str(ch0)
                    if ct == "at":
                        px, py = float(ch[1]), float(ch[2])
                        spin = float(ch[3]) if len(ch) > 3 else 0.0
                    elif ct == "size":
                        w, h = float(ch[1]), float(ch[2])
                    elif ct == "drill":
                        d_node = ch
                    elif ct == "layers":
                        names = [_val_str(z) for z in ch[1:]]
                    elif ct == "net":
                        n = net_from_node(ch)
                    elif ct == "solder_mask_margin" and len(ch) > 1:
                        p_m = _val_float_opt(ch[1])
                    elif ct == "solder_paste_margin" and len(ch) > 1:
                        p_pm = _val_float_opt(ch[1])
                    elif ct == "solder_paste_margin_ratio" and len(ch) > 1:
                        p_pr_mr = _val_float_opt(ch[1])
                    elif ct == "solder_paste_ratio" and len(ch) > 1:
                        p_pr_r = _val_float_opt(ch[1])
                    elif ct == "roundrect_rratio" and len(ch) > 1:
                        rratio = bc._val_float(ch[1], 0.25)
                    elif ct == "chamfer_ratio" and len(ch) > 1:
                        cratio = bc._val_float(ch[1], 0.0)
                    elif ct == "chamfer":
                        ch_node = ch
                    elif ct == "rect_delta" and len(ch) > 2:
                        rect_d = (float(ch[1]), float(ch[2]))

            dx, dy = bc._turn((px, py), rot)
            spot = (at[0] + dx, at[1] + dy)
            off = None
            hole = None
            nums: List[float] = []
            if d_node is not None:
                for z in d_node[1:]:
                    tz = type(z)
                    if tz is float:
                        nums.append(z)
                    elif tz is int:
                        nums.append(float(z))
                    elif tz is list_cls:
                        if z and (z[0].name if type(z[0]) is sym_cls else str(z[0])) == "offset":
                            off = z
                    else:
                        zs = _val_str(z)
                        if _NUM_RE.fullmatch(zs):
                            nums.append(float(zs))
            if nums and kind != "smd":
                hw, hh = nums[0], nums[1] if len(nums) > 1 else nums[0]
                reach = abs(hw - hh) / 2
                ex, ey = bc._turn((reach, 0.0) if hw > hh else (0.0, reach), spin)
                hole = min(hw, hh)
                self.drills.append((hole, (spot[0] - ex, spot[1] - ey), (spot[0] + ex, spot[1] + ey), kind != "np_thru_hole", "ComponentDrill"))

            off_xy = (round(float(off[1]), 6), round(float(off[2]), 6)) if off else (0.0, 0.0)
            chamfers = tuple(_val_str(x) for x in ch_node[1:]) if (shape == "roundrect" and cratio and ch_node) else ()
            if shape == "custom":
                base_raw = bc._pad_shape(q, shape, w, h)
            elif shape == "roundrect":
                base_raw = bc._pad_shape_cached(shape, round(w, 6), round(h, 6), round(rratio, 6), round(cratio, 6), chamfers)
            elif shape == "trapezoid":
                base_raw = bc._pad_shape_cached(shape, round(w, 6), round(h, 6), 0.25, 0.0, (), round(rect_d[0], 6), round(rect_d[1], 6))
            else:
                base_raw = bc._pad_shape_cached(shape, round(w, 6), round(h, 6))
            spin_key = round(spin % 360.0, 4)

            def made(grow: float = 0.0, gx: float = 0.0, gy: float = 0.0) -> Any:
                ckey = (id(base_raw), spin_key, off_xy, round(grow, 6), round(gx, 6), round(gy, 6))
                hit = pad_cache.get(ckey)
                if hit is not None:
                    return hit
                s = None
                if grow and not gx and not gy:
                    # Exact analytic Minkowski sum for standard pad shapes (half the vertices & zero polygon-buffer cost!)
                    w2, h2 = w + 2.0 * grow, h + 2.0 * grow
                    if w2 > 1e-9 and h2 > 1e-9:
                        if shape == "circle":
                            s = bc._pad_shape_cached("circle", round(w2, 6), round(h2, 6))
                        elif shape == "oval":
                            s = bc._pad_shape_cached("oval", round(w2, 6), round(h2, 6))
                        elif shape == "rect":
                            if grow > 0.0:
                                s = bc._pad_shape_cached("roundrect", round(w2, 6), round(h2, 6), round(grow / min(w2, h2), 6))
                            else:
                                s = bc._pad_shape_cached("rect", round(w2, 6), round(h2, 6))
                        elif shape == "roundrect" and grow > 0.0 and not chamfers:
                            r_new = rratio * min(w, h) + grow
                            s = bc._pad_shape_cached("roundrect", round(w2, 6), round(h2, 6), round(r_new / min(w2, h2), 6))
                if s is None:
                    s = base_raw
                    if gx or gy:
                        s = affinity.scale(s, (w + 2 * gx) / w, (h + 2 * gy) / h, origin=(0, 0))
                    if grow:
                        s = s.buffer(grow, bc.ROUND)
                if off:
                    s = affinity.translate(s, float(off[1]), float(off[2]))
                if spin_key:
                    s = affinity.rotate(s, -spin, origin=(0, 0))
                pad_cache[ckey] = s
                return s

            bare = kind == "np_thru_hole" and hole is not None and max(w, h) <= max(nums) * 1.01
            fn = "ComponentPad" if kind == "thru_hole" else "SMDPad,CuDef" if kind != "np_thru_hole" else "WasherPad"
            base_s = None
            if not bare:
                base_s = made()
                for ly in board_layers:
                    if _on(names, ly):
                        layers_dict[ly].flashes.append((base_s, spot, fn, n, f"{ref},{num}"))
            m = p_m if p_m is not None else base_m
            pm = p_pm if p_pm is not None else base_pm
            # Explicit `is not None` check so `0.0` pad override isn't treated as falsy (KICAD-21)
            pr = p_pr_mr if p_pr_mr is not None else fp_paste_mr
            if pr is None:
                pr = p_pr_r if p_pr_r is not None else (fp_paste_r if fp_paste_r is not None else ratio0)
            for side in "FB":
                if _on(names, f"{side}.Mask"):
                    s = base_s if (m == 0.0 and base_s is not None) else made(m)
                    if not s.is_empty:
                        layers_dict[f"{side}.Mask"].flashes.append((s, spot, "Material", "", ""))
                if _on(names, f"{side}.Paste") and w + 2 * (pm + pr * w) > 0 and h + 2 * (pm + pr * h) > 0:
                    pgx, pgy = pm + pr * w, pm + pr * h
                    ps = base_s if (pgx == 0.0 and pgy == 0.0 and base_s is not None) else made(0.0, pgx, pgy)
                    layers_dict[f"{side}.Paste"].flashes.append((ps, spot, "Material", "", ""))

        word_map = {"${REFERENCE}": ref, "${VALUE}": value}
        for q in draw_nodes:
            self._draw(q, at, rot, word_map)

    def _draw(self, g: Any, at: Tuple[float, float], rot: float, words: Optional[Dict[str, str]] = None) -> None:
        sym_cls = Sym
        list_cls = list
        ly_raw = ""
        eff = None
        at_node = None
        stroke_node = None
        width_val = 0.0
        fill_val = "no"
        start = (0.0, 0.0)
        end = (0.0, 0.0)
        mid = (0.0, 0.0)
        center = (0.0, 0.0)
        hide_flag = False
        unlocked_flag = False
        for ch in g[1:]:
            if type(ch) is list_cls and ch:
                h = ch[0]
                ct = h.name if type(h) is sym_cls else str(h)
                if ct == "layer" and len(ch) > 1:
                    ly_raw = _val_str(ch[1])
                elif ct == "effects":
                    eff = ch
                elif ct == "at":
                    at_node = ch
                elif ct == "stroke":
                    stroke_node = ch
                elif ct == "width" and len(ch) > 1:
                    width_val = bc._val_float(ch[1], 0.0)
                elif ct == "fill" and len(ch) > 1:
                    fill_val = _val_str(ch[1])
                elif ct == "start" and len(ch) > 2:
                    start = (float(ch[1]), float(ch[2]))
                elif ct == "end" and len(ch) > 2:
                    end = (float(ch[1]), float(ch[2]))
                elif ct == "mid" and len(ch) > 2:
                    mid = (float(ch[1]), float(ch[2]))
                elif ct == "center" and len(ch) > 2:
                    center = (float(ch[1]), float(ch[2]))
                elif ct == "hide" and (len(ch) == 1 or _val_str(ch[1]) == "yes"):
                    hide_flag = True
                elif ct == "unlocked" and (len(ch) == 1 or _val_str(ch[1]) == "yes"):
                    unlocked_flag = True
            elif type(ch) is sym_cls:
                cn = ch.name
                if cn == "hide":
                    hide_flag = True
                elif cn == "unlocked":
                    unlocked_flag = True

        ly = NAMES.get(ly_raw, ly_raw)
        if ly not in FILES:
            return
        L, t = self.layers[ly], tag_name(g)

        def put(p: Tuple[float, float]) -> Tuple[float, float]:
            q = bc._turn(p, rot)
            return (at[0] + q[0], at[1] + q[1])

        if t in ("fp_text", "gr_text", "property"):
            if hide_flag or (eff is not None and _yes(eff, "hide")):
                return
            text = str(g[2] if t in ("fp_text", "property") else g[1])
            if words:
                for k, v in words.items():
                    if k in text:
                        text = text.replace(k, v)
            f = first_child(eff, "font") if eff is not None else None
            sz = first_child(f, "size") if f is not None else None
            h, w = (float(sz[1]), float(sz[2])) if sz else (1.0, 1.0)
            pen = (child_float(f, "thickness", 0.0) if f is not None else 0.0) or 0.15 * h
            just = [_val_str(x) for x in (first_child(eff, "justify") or [None])[1:]] if eff is not None else []
            deg = float(at_node[3]) if at_node and len(at_node) > 3 and isinstance(at_node[3], (int, float)) else 0.0
            if t != "gr_text" and not unlocked_flag:
                deg = (deg + 90) % 180 - 90 or 0.0
                deg = 90.0 if deg == -90 else deg
            for s in letters(text, put((float(at_node[1]), float(at_node[2]))), (w, h), deg, just, "mirror" in just):
                L.lines.append((s, pen, "Other", ""))
            return
        pen = child_float(stroke_node, "width", 0.0) if stroke_node is not None else width_val
        kind = t.split("_", 1)[1]
        fill = fill_val in ("yes", "solid")
        s = bc._graphic(g) if fill else None
        if s is not None and not s.is_empty:
            from shapely import affinity

            L.areas.append((affinity.translate(affinity.rotate(s, -rot, origin=(0, 0)), *at), "Other", ""))
            return
        pen = pen or 0.1
        if kind == "line":
            L.lines.append(([put(start), put(end)], pen, "Other", ""))
        elif kind == "arc":
            L.arcs.append((put(start), put(mid), put(end), pen))
        elif kind == "circle":
            r = math.dist(center, end)
            p = [put((center[0] + r * x, center[1] + r * y)) for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1))]
            L.arcs += [(p[0], p[1], p[2], pen), (p[2], p[3], p[0], pen)]
        elif kind == "rect":
            a, b = start
            c, d = end
            L.lines.append(([put(x) for x in ((a, b), (c, b), (c, d), (a, d), (a, b))], pen, "Other", ""))
        elif kind == "poly":
            p = [put(x) for x in bc._pts(g)]
            if len(p) > 1:
                L.lines.append(([*p, p[0]], pen, "Other", ""))

    def _webs(self) -> None:
        from shapely import STRtree
        from shapely.ops import unary_union

        for side in ("F.Mask", "B.Mask"):
            s = self.shape(side)
            if s.is_empty:
                continue
            geoms = list(getattr(s, "geoms", [s]))
            if len(geoms) < 2:
                continue
            ix, iy = STRtree(geoms).query(geoms, predicate="dwithin", distance=self.web + 0.01)
            close: set[int] = set()
            for a_i, b_i in zip(ix, iy):
                if a_i < b_i:
                    close.add(int(a_i))
                    close.add(int(b_i))
            if not close:
                continue
            sub_geoms = [geoms[i] for i in sorted(close)]
            sub = unary_union(sub_geoms)
            more = sub.buffer(self.web / 2, 6).buffer(-self.web / 2, 6).difference(sub.buffer(1e-4, 4)).buffer(-0.002, 4).buffer(0.003, 4)
            added = False
            for p in getattr(more, "geoms", [more]):
                if not p.is_empty and p.area > 1e-3 and unary_union([x for x in sub_geoms if x.distance(p) < 0.01]).geom_type == "MultiPolygon":
                    self.layers[side].areas.append((p, "Other", ""))
                    added = True
            if added:
                self._shape_cache.pop(side, None)

    def shape(self, layer: str) -> Any:
        hit = self._shape_cache.get(layer)
        if hit is not None:
            return hit
        from shapely import affinity
        from shapely.geometry import LineString, MultiLineString

        L = self.layers[layer]
        is_silk = layer.endswith(".SilkS")
        qsegs = 2 if is_silk else 6
        if L.flashes:
            # Simplify unique flash templates (3 um tolerance) before translating/unioning for visual/web shapes.
            # Never mutates L.flashes so Gerber aperture recognition remains 100% exact.
            simp_cache: Dict[int, Any] = {}
            out = []
            for s, p, *_ in L.flashes:
                sid = id(s)
                ss = simp_cache.get(sid)
                if ss is None:
                    ss = s.simplify(0.003, preserve_topology=False)
                    simp_cache[sid] = ss
                out.append(affinity.translate(ss, p[0], p[1]))
            if L.areas:
                out.extend(s for s, *_ in L.areas)
        else:
            out = [s for s, *_ in L.areas]
        by_w: Dict[float, List[Any]] = {}
        for p, w, *_ in L.lines:
            if len(p) > 1:
                by_w.setdefault(round(w, 6), []).append(p)
        for a, m, b, w in L.arcs:
            by_w.setdefault(round(w, 6), []).append(bc._arc(a, m, b, 24))
        for w_val, paths in by_w.items():
            if len(paths) == 1:
                out.append(LineString(paths[0]).buffer(w_val / 2, qsegs))
            else:
                out.append(MultiLineString(paths).buffer(w_val / 2, qsegs))
        res = _fast_union(out)
        self._shape_cache[layer] = res
        return res

    # --- Gerber & Job File ----------------------------------------------------------------------

    def gerber(self, layer: str) -> str:
        L = self.layers[layer]
        n = len(self.board.layers)
        if layer in FILES:
            _, _, role, pol = FILES[layer]
        else:
            i = self.board.layers.index(layer) + 1
            role, pol = f"Copper,L{i},{'Top' if i == 1 else 'Bot' if i == n else 'Inr'}", "Positive"
        head = [
            "%TF.GenerationSoftware,Veriment,env-pcb-export,1*%",
            f"%TF.CreationDate,{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00')}*%",
            "%TF.SameCoordinates,Original*%",
            f"%TF.FileFunction,{role}*%",
            *([] if layer == "Edge.Cuts" else [f"%TF.FilePolarity,{pol}*%"]),
            "%FSLAX46Y46*%", "%MOMM*%", "%LPD*%", "G01*", "G75*",
        ]
        defs: List[str] = []
        known: Dict[Any, int] = {}
        body: List[str] = []
        state = {"net": "", "pin": "", "tool": 0}
        copper = layer.endswith(".Cu")

        def c(v: float) -> int:
            return int(round(v * 1e6))

        def xy(p: Sequence[float]) -> str:
            return f"X{c(p[0])}Y{c(-p[1])}"

        def tool(key: Any, make: Any, fn: str) -> None:
            k = (key, fn)
            if k not in known:
                known[k] = 10 + len(known)
                if fn != "Other":
                    defs.append(f"%TA.AperFunction,{fn}*%")
                defs.extend(make(known[k]))
                if fn != "Other":
                    defs.append("%TD*%")
            if state["tool"] != known[k]:
                body.append(f"D{known[k]}*")
                state["tool"] = known[k]

        def _esc_cb(m: re.Match[str]) -> str:
            return f"\\u{ord(m[0]):04X}"

        def about(net: str, pin: str) -> None:
            if not copper or (state["net"], state["pin"]) == (net, pin):
                return
            if state["net"] or state["pin"]:
                body.append("%TD*%")
            if pin:
                p_esc = ",".join(x if not _GERBER_ESC_RE.search(x) else _GERBER_ESC_RE.sub(_esc_cb, x) for x in pin.split(",", 1))
                body.append(f"%TO.P,{p_esc}*%")
            if net or pin:
                n_esc = net if not _GERBER_ESC_RE.search(net) else _GERBER_ESC_RE.sub(_esc_cb, net)
                body.append(f"%TO.N,{n_esc}*%")
            state["net"], state["pin"] = net, pin

        def pen(w: float, fn: str) -> None:
            tool(("C", round(w, 6)), lambda d: [f"%ADD{d}C,{w:.6f}*%"], fn)

        def region(p: Any) -> None:
            from cad_adapters.kicad.board_writer import _polys, one_ring

            _round = round
            for q in _polys(p):
                ring = one_ring(q)
                body.append("G36*")
                r0 = ring[0]
                body.append(f"X{int(_round(r0[0] * 1e6))}Y{int(_round(-r0[1] * 1e6))}D02*")
                body.extend(f"X{int(_round(z[0] * 1e6))}Y{int(_round(-z[1] * 1e6))}D01*" for z in ring[1:])
                body.append(f"X{int(_round(r0[0] * 1e6))}Y{int(_round(-r0[1] * 1e6))}D01*")
                body.append("G37*")

        _round = round
        for s, _, net in L.areas:
            about(net, "")
            region(s)
        for pts, w, fn, net in L.lines:
            about(net, "")
            pen(w, fn if copper else "Profile" if layer == "Edge.Cuts" else "Other")
            p0 = pts[0]
            body.append(f"X{int(_round(p0[0] * 1e6))}Y{int(_round(-p0[1] * 1e6))}D02*")
            body.extend(f"X{int(_round(p[0] * 1e6))}Y{int(_round(-p[1] * 1e6))}D01*" for p in pts[1:])
        for a, m, b, w in L.arcs:
            pen(w, "Profile" if layer == "Edge.Cuts" else "Other")
            ux, uy = _middle(a, m, b)
            turn = (m[0] - a[0]) * (b[1] - a[1]) - (m[1] - a[1]) * (b[0] - a[0])
            if abs(turn) < 1e-12:
                turn = (a[0] - ux) * (m[1] - uy) - (a[1] - uy) * (m[0] - ux)
            body += [f"{xy(a)}D02*", "G02*" if turn > 0 else "G03*", f"{xy(b)}I{c(ux - a[0])}J{c(-(uy - a[1]))}D01*", "G01*"]
        import shapely

        flash_spec_cache = self._gerber_flash_spec
        for s, at, fn, net, pin in L.flashes:
            about(net, pin)
            sid = id(s)
            spec = flash_spec_cache.get(sid)
            if spec is None:
                x0, y0, x1, y1 = s.bounds
                w, h = x1 - x0, y1 - y0
                mid = max(abs(x0 + x1), abs(y0 + y1)) < 1e-6
                if mid and abs(w - h) < 1e-6 and abs(s.area / (math.pi * w * w / 4) - 1) < 2e-3 and len(s.interiors if hasattr(s, "interiors") else [1]) == 0:
                    spec = ("C", ("C", round(w, 6)), f"{w:.6f}", None)
                elif mid and abs(s.area - w * h) < 1e-9:
                    spec = ("R", ("R", round(w, 6), round(h, 6)), f"{w:.6f}X{h:.6f}", None)
                elif s.geom_type == "Polygon" and not s.interiors and shapely.get_num_coordinates(s.exterior) < 1000:
                    arr = shapely.get_coordinates(s.exterior)
                    ring_key = tuple((round(x, 6) + 0.0, round(-y, 6) + 0.0) for x, y in arr.tolist())
                    coord_lines = [f"{x:.6f},{y:.6f}," for x, y in ring_key]
                    spec = ("P", ring_key, len(ring_key) - 1, coord_lines)
                else:
                    spec = ("REG", None, None, None)
                flash_spec_cache[sid] = spec
            kind_s = spec[0]
            if kind_s == "C":
                w_str = spec[2]
                tool(spec[1], lambda d, w_str=w_str: [f"%ADD{d}C,{w_str}*%"], fn)
            elif kind_s == "R":
                wh_str = spec[2]
                tool(spec[1], lambda d, wh_str=wh_str: [f"%ADD{d}R,{wh_str}*%"], fn)
            elif kind_s == "P":
                n_pts, coord_lines = spec[2], spec[3]
                tool(spec[1], lambda d, n_pts=n_pts, coord_lines=coord_lines: [f"%AMP{d}*", f"4,1,{n_pts},", *coord_lines, "0*%", f"%ADD{d}P{d}*%"], fn)
            else:
                from shapely import affinity

                region(affinity.translate(s, *at))
                continue
            body.append(f"{xy(at)}D03*")
        about("", "")
        return "\n".join([*head, *defs, *body, "M02*"]) + "\n"

    def gbrjob(self, name: str, files: Sequence[Tuple[str, str, str]]) -> str:
        """Generate standard Gerber X2 `.gbrjob` JSON descriptor with board size, layer count, thickness & mask color (KICAD-20)."""
        x0, y0, x1, y1 = self.board.outline.bounds
        job = {
            "Header": {
                "GenerationSoftware": {"Vendor": "Veriment", "Application": "env-pcb-export", "Version": "1.0"},
                "CreationDate": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
            },
            "GeneralSpecs": {
                "ProjectId": {"Name": name, "GUID": "", "Revision": "1.0"},
                "Size": {"X": round(x1 - x0, 3), "Y": round(y1 - y0, 3)},
                "LayerNumber": len(self.board.layers),
                "BoardThickness": round(self.thick_mm, 3),
                "Finish": "ENIG",
            },
            "FilesAttributes": [
                {"Path": fname, "FileFunction": role, "FilePolarity": pol}
                for fname, role, pol in files
            ],
            "MaterialStackup": [
                {"Type": "Top Silk Screen", "Name": "Top Silk Screen"},
                {"Type": "Top Solder Mask", "Color": self.mask_color, "Name": "Top Solder Mask"},
                *[{"Type": "Copper", "Name": ly} for ly in self.board.layers],
                {"Type": "Bottom Solder Mask", "Color": self.mask_color, "Name": "Bottom Solder Mask"},
                {"Type": "Bottom Silk Screen", "Name": "Bottom Silk Screen"},
            ],
        }
        return json.dumps(job, indent=2) + "\n"

    def drill(self, plated: bool) -> str:
        rows = [d for d in self.drills if d[3] == plated]
        tools = sorted({(round(d[0], 3), d[4]) for d in rows})
        n = len(self.board.layers)
        out = [
            "M48",
            "; DRILL file Veriment",
            "; FORMAT={-:-/ absolute / metric / decimal}",
            f"; #@! TF.FileFunction,{'Plated' if plated else 'NonPlated'},1,{n},{'PTH' if plated else 'NPTH'}",
            "FMAT,2",
            "METRIC,TZ",
        ]
        for i, (d, k) in enumerate(tools, 1):
            out += [f"; #@! TA.AperFunction,{'Plated,PTH' if plated else 'NonPlated,NPTH'},{k}", f"T{i}C{d:.3f}"]
        out += ["%", "G90", "G05"]
        f = lambda v: f"{v + 0.0:.3f}"  # noqa: E731
        for i, key in enumerate(tools, 1):
            out.append(f"T{i}")
            for _, a, b, _, _ in sorted(d for d in rows if (round(d[0], 3), d[4]) == key):
                out.append(f"X{f(a[0])}Y{f(-a[1])}" + (f"G85X{f(b[0])}Y{f(-b[1])}" if math.dist(a, b) > 1e-6 else ""))
                if math.dist(a, b) > 1e-6:
                    out.append("G05")
        return "\n".join([*out, "M30"]) + "\n"

    # --- A picture ------------------------------------------------------------------------------

    def side_visual_layers(self, side: str) -> Tuple[Any, Any, Any]:
        """Cached `(cu_masked, cu_open, silk_vis)` clipped to `board.outline`, shared by `picture()` and `board_model.scene()`."""
        hit = self._side_vis_cache.get(side)
        if hit is not None:
            return hit
        import shapely

        edge = self.board.outline
        shapely.prepare(edge)
        cu_ly = self.board.layers[0] if side == "F" else self.board.layers[-1]
        cu_raw = self.shape(cu_ly)
        if cu_raw.is_empty:
            copper = cu_raw
        elif edge.contains(cu_raw):
            copper = cu_raw
        else:
            copper = cu_raw.intersection(edge)
        mask = self.shape(f"{side}.Mask")
        silk_raw = self.shape(f"{side}.SilkS")
        if silk_raw.is_empty:
            silk = silk_raw
        elif edge.contains(silk_raw):
            silk = silk_raw
        else:
            silk = silk_raw.intersection(edge)
        empty = edge.difference(edge)
        cu_masked = copper if (copper.is_empty or mask.is_empty) else copper.difference(mask)
        cu_open = empty if (copper.is_empty or mask.is_empty) else copper.intersection(mask)
        silk_vis = silk if (silk.is_empty or mask.is_empty) else silk.difference(mask)
        res = (cu_masked, cu_open, silk_vis)
        self._side_vis_cache[side] = res
        return res

    def picture(self, side: str = "F") -> str:
        """The board from above, or from below as you see it once it's turned over (honors stackup mask color)."""
        import shapely
        from shapely.geometry import LineString, Point
        from cad_adapters.kicad.board_writer import _polys

        edge = self.board.outline
        x0, y0, x1, y1 = edge.bounds
        m = 2.0
        cu_masked, cu_open, silk_vis = self.side_visual_layers(side)
        if self._holes_shape is None:
            if self.drills:
                hole_geoms = [
                    Point(a).buffer(d / 2, 6) if a == b else LineString([a, b]).buffer(d / 2, 6)
                    for d, a, b, _, _ in self.drills
                ]
                self._holes_shape = _fast_union(hole_geoms)
            else:
                self._holes_shape = edge.difference(edge)
        holes = self._holes_shape

        def path(g: Any) -> str:
            parts: List[str] = []
            for p in _polys(g.simplify(0.012, preserve_topology=False)):
                for r in (p.exterior, *p.interiors):
                    pts = shapely.get_coordinates(r)[:-1]
                    if len(pts):
                        parts.append("M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in pts.tolist()) + "Z")
            return "".join(parts)

        if self._svg_edge_path is None:
            self._svg_edge_path = "" if edge.is_empty else path(edge)
        if self._svg_holes_path is None:
            self._svg_holes_path = "" if holes.is_empty else path(holes)

        _, _, board_hex, cu_hex = solder_mask_palette(self.mask_color)
        svg_paths: List[str] = []
        if self._svg_edge_path:
            svg_paths.append(f'<path fill="{board_hex}" d="{self._svg_edge_path}"/>')
        for g, c in ((cu_masked, cu_hex), (cu_open, "#d9b45b"), (silk_vis, "#f4f4ee")):
            if not g.is_empty:
                d_str = path(g)
                if d_str:
                    svg_paths.append(f'<path fill="{c}" d="{d_str}"/>')
        if self._svg_holes_path:
            svg_paths.append(f'<path fill="#17191c" d="{self._svg_holes_path}"/>')
        flip = f' transform="translate({x0 + x1:.3f} 0) scale(-1 1)"' if side == "B" else ""
        title = html.escape(f"{self.path.stem}, {'top' if side == 'F' else 'bottom'}")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0 - m:.2f} {y0 - m:.2f} {x1 - x0 + 2 * m:.2f} {y1 - y0 + 2 * m:.2f}" width="{(x1 - x0 + 2 * m) * 10:.0f}" height="{(y1 - y0 + 2 * m) * 10:.0f}" role="img" aria-label="{title}"><title>{title}</title><g fill-rule="evenodd"{flip}>'
            + "".join(svg_paths)
            + "</g></svg>\n"
        )


def _fast_union(geoms: Sequence[Any]) -> Any:
    """Exact Shapely union with fast paths for 0, 1, and strictly bounding-box-disjoint polygons."""
    from shapely import STRtree
    from shapely.geometry import GeometryCollection, MultiPolygon
    from shapely.ops import unary_union

    valid = [g for g in geoms if g is not None and not g.is_empty]
    n = len(valid)
    if n == 0:
        return GeometryCollection()
    if n == 1:
        return valid[0]
    if n <= 3:
        bnds = [g.bounds for g in valid]
        disjoint = True
        for i in range(n):
            bi = bnds[i]
            for j in range(i + 1, n):
                bj = bnds[j]
                if not (bi[2] < bj[0] or bj[2] < bi[0] or bi[3] < bj[1] or bj[3] < bi[1]):
                    disjoint = False
                    break
            if not disjoint:
                break
        if disjoint:
            polys: List[Any] = []
            for g in valid:
                gt = g.geom_type
                if gt == "Polygon":
                    polys.append(g)
                elif gt == "MultiPolygon":
                    polys.extend(g.geoms)
                else:
                    return unary_union(valid)
            return MultiPolygon(polys) if len(polys) > 1 else polys[0]
        return unary_union(valid)

    tree = STRtree(valid)
    ix, iy = tree.query(valid)
    overlapping: set[int] = set()
    for a, b in zip(ix.tolist(), iy.tolist()):
        if a < b:
            overlapping.add(a)
            overlapping.add(b)
    if not overlapping:
        polys = []
        for g in valid:
            gt = g.geom_type
            if gt == "Polygon":
                polys.append(g)
            elif gt == "MultiPolygon":
                polys.extend(g.geoms)
            else:
                return unary_union(valid)
        return MultiPolygon(polys) if len(polys) > 1 else polys[0]
    if len(overlapping) < n:
        solo_polys: List[Any] = []
        for i, g in enumerate(valid):
            if i not in overlapping:
                gt = g.geom_type
                if gt == "Polygon":
                    solo_polys.append(g)
                elif gt == "MultiPolygon":
                    solo_polys.extend(g.geoms)
                else:
                    return unary_union(valid)
        merged = unary_union([valid[i] for i in sorted(overlapping)])
        if not merged.is_empty:
            mt = merged.geom_type
            if mt == "Polygon":
                solo_polys.append(merged)
            elif mt == "MultiPolygon":
                solo_polys.extend(merged.geoms)
            else:
                return unary_union([*solo_polys, merged])
        return MultiPolygon(solo_polys) if len(solo_polys) > 1 else (solo_polys[0] if solo_polys else GeometryCollection())
    return unary_union(valid)


def _middle(a: Sequence[float], m: Sequence[float], b: Sequence[float]) -> Tuple[float, float]:
    ax, ay, bx, by, cx, cy = *a, *m, *b
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return ((ax + cx) / 2, (ay + cy) / 2)
    return (
        ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d,
        ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d,
    )


def load_fab(pcb: Path) -> Fab:
    """Thread-safe mtime+size keyed `Fab` cache so `board_model` and `fab.export` share layer shapes & board geometry."""
    p = Path(pcb)
    try:
        tree, key, mtime_ns, size, digest = parse_sexpr_file_with_meta(p, coerce_numbers=True)
    except OSError:
        return Fab(p)

    with _FAB_LOCK:
        hit = _FAB_CACHE.get(key)
    if hit is not None and hit[0] == mtime_ns and hit[1] == size and hit[2] == digest:
        return hit[3]

    b = bc.load_board(p)
    f = Fab(p, tree=b.tree, board=b)
    with _FAB_LOCK:
        if len(_FAB_CACHE) >= _MAX_FAB_CACHE:
            _FAB_CACHE.pop(next(iter(_FAB_CACHE)))
        _FAB_CACHE[key] = (mtime_ns, size, digest, f)
    return f


def clear_fab_cache() -> None:
    """Clear the cached `Fab` objects (primarily for tests)."""
    with _FAB_LOCK:
        _FAB_CACHE.clear()


def export(pcb: Path, out: Optional[Path] = None) -> Dict[str, str]:
    """Write Gerbers, `.gbrjob`, `METRIC,TZ` drills, JLCPCB rotation-corrected CPL, BOM CSV, and SVGs."""
    pcb = Path(pcb)
    out = Path(out) if out else pcb.parent / "exports"
    fab, name = load_fab(pcb), pcb.stem
    gerb = out / "gerbers"
    gerb.mkdir(parents=True, exist_ok=True)
    # Parenthesized suffix check so unrelated `.g1`/`.g2` files are NEVER deleted (KICAD-19)
    for old in gerb.iterdir():
        suf = old.suffix.lower()
        if old.is_file() and old.name.startswith(name) and (
            suf in (".gbr", ".gbrjob", ".drl", ".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gbo", ".gtp", ".gbp", ".gm1")
            or bool(re.fullmatch(r"\.g\d+", suf))
        ):
            old.unlink()

    zip_entries: List[Tuple[str, bytes]] = []
    job_files: List[Tuple[str, str, str]] = []
    n_cu = len(fab.board.layers)
    for ly in fab.layers:
        if ly in FILES:
            base, ext, role, pol = FILES[ly]
        else:
            base = ly.replace(".", "_")
            ext = {"F.Cu": "gtl", "B.Cu": "gbl"}.get(ly) or f"g{re.sub(r'[^0-9]', '', ly)}"
            i = fab.board.layers.index(ly) + 1
            role = f"Copper,L{i},{'Top' if i == 1 else 'Bot' if i == n_cu else 'Inr'}"
            pol = "Positive"
        fname = f"{name}-{base}.{ext}"
        data = fab.gerber(ly).encode("utf-8")
        (gerb / fname).write_bytes(data)
        zip_entries.append((fname, data))
        job_files.append((fname, role, pol))

    for plated in (True, False):
        if any(d[3] == plated for d in fab.drills):
            fname = f"{name}-{'PTH' if plated else 'NPTH'}.drl"
            data = fab.drill(plated).encode("utf-8")
            (gerb / fname).write_bytes(data)
            zip_entries.append((fname, data))

    # Emit Gerber `.gbrjob` file (KICAD-20)
    gbrjob_name = f"{name}-job.gbrjob"
    gbrjob_p = gerb / gbrjob_name
    gbrjob_data = fab.gbrjob(name, job_files).encode("utf-8")
    gbrjob_p.write_bytes(gbrjob_data)
    zip_entries.append((gbrjob_name, gbrjob_data))

    zp = out / f"{name}_gerbers.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for fname, data in zip_entries:
            z.writestr(fname, data)

    # JLCPCB/PCBWay rotation-corrected CPL (`Designator,Mid X,Mid Y,Layer,Rotation`, DNP/board_only excluded — KICAD-20)
    cpl = out / f"{name}_cpl.csv"
    with cpl.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation", "Package", "Val"])
        for r in sorted(fab.places, key=lambda row: _nat_key(row["ref"])):
            w.writerow([
                r["ref"],
                f"{r['x']:.4f}mm",
                f"{r['y']:.4f}mm",
                "Top" if r["side"] == "top" else "Bottom",
                f"{r['jlc_rot']:.2f}",
                r["package"],
                r["value"],
            ])

    # JLCPCB-ready BOM CSV (grouped, naturally sorted, DNP excluded — KICAD-20)
    bom = out / f"{name}_bom.csv"
    grouped: Dict[Tuple[str, str, str, str], List[str]] = {}
    for row in fab.bom_rows:
        grouped.setdefault((row["value"], row["package"], row["mpn"], row["lcsc"]), []).append(row["ref"])
    with bom.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #", "MPN", "Qty"])
        for (val, pkg, mpn, lcsc), refs in sorted(grouped.items(), key=lambda kv: _nat_key(sorted(kv[1], key=_nat_key)[0])):
            rs = sorted(refs, key=_nat_key)
            w.writerow([val, ",".join(rs), pkg, lcsc, mpn, len(rs)])

    pics = {}
    for side, word in (("F", "top"), ("B", "bottom")):
        p = out / f"{name}_{word}.svg"
        p.write_text(fab.picture(side), encoding="utf-8")
        pics[word] = str(p)
    return {
        "gerbers_dir": str(gerb),
        "gerbers_zip": str(zp),
        "gbrjob": str(gbrjob_p),
        "cpl_csv": str(cpl),
        "bom_csv": str(bom),
        "picture_top": pics["top"],
        "picture_bottom": pics["bottom"],
    }


def view(pcb: Path, project: Path) -> Path:
    """Show the board in the project's workbench: its layers, parts in 3D and schematic. It is read from the files each time."""
    pcb, project = Path(pcb).resolve(), Path(project).resolve()
    if project not in pcb.parents:
        raise ValueError("The board has to be inside the project")
    vid = "board-" + re.sub(r"[^a-z0-9]+", "-", pcb.stem.lower()).strip("-")[:30]
    f = project / "views" / f"{vid}.yaml"
    if not f.is_file() or "kind: board" not in f.read_text(encoding="utf-8"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"title: {pcb.stem.replace('_', ' ').capitalize()} board\narea: Electrical\nkind: board\nboard: {pcb.relative_to(project).as_posix()}\ntab: boards\norder: 5\n", encoding="utf-8")
    return f


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="env-pcb-export", description="Gerbers, drill files, placement list, BOM and pictures from a KiCad board, without KiCad.")
    ap.add_argument("board", type=Path)
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--anyway", action="store_true", help="export even if the board check finds errors")
    ap.add_argument("--view", type=Path, metavar="PROJECT", help="also show the board in this project's workbench")
    a = ap.parse_args(argv)
    try:
        rep = bc.check_board(a.board)
        bad = [v for v in rep["violations"] + rep["unconnected_items"] if v["severity"] == "error"]
        if bad and not a.anyway:
            print(f"{len(bad)} errors on the board, so nothing was exported. First: {bad[0]['description']}\nSee them all: env-pcb-check {a.board}", file=sys.stderr)
            return 1
        got = export(a.board, a.out)
        if a.view:
            got["view"] = str(view(a.board, a.view))
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    for k, v in got.items():
        print(f"{k:15} {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
