"""Everything a board house needs from a KiCad board, without KiCad.

    env-pcb-export board.kicad_pcb                  # writes exports/ beside the board
    env-pcb-export board.kicad_pcb --view PROJECT   # and adds the board to that project's workbench

Gerbers with layer, pad and net names (X2), `.gbrjob` stackup descriptor, Excellon `METRIC,TZ` drill files,
a zip to upload, JLCPCB/PCBWay rotation-corrected placement list (CPL), DNP-filtered BOM CSV, and a picture of each side.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import html
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import zipfile

from cad_adapters.kicad import board_check as bc, catalog as _catalog
from cad_adapters.kicad.sexpr import Sym, child_float, child_val, first_child, iter_children, parse_sexpr, tag_name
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


class Fab:
    def __init__(self, pcb: Path, *, tree: Optional[Any] = None, board: Optional[bc.Board] = None) -> None:
        from shapely import affinity

        self.path = Path(pcb)
        if tree is None:
            tree = board.tree if (board is not None and hasattr(board, "tree")) else parse_sexpr(self.path.read_text(encoding="utf-8"), coerce_numbers=True)
        self.tree = tree
        self.board = board if board is not None else bc.Board(self.path, tree=tree)
        if self.board.outline is None:
            raise ValueError(f"{self.path.name} has no closed outline on Edge.Cuts")
        self.layers: Dict[str, Layer] = {n: Layer() for n in [*self.board.layers, *FILES]}
        self.drills: List[Tuple[float, Tuple[float, float], Tuple[float, float], bool, str]] = []
        self.places: List[Dict[str, Any]] = []
        self.bom_rows: List[Dict[str, Any]] = []
        self.mask_color: str = _mask_color_from_tree(tree)
        self.thick_mm: float = child_float(first_child(tree, "general") or [None], "thickness", 1.6)
        setup = first_child(tree, "setup") or []
        mask0, paste0, ratio0 = (child_float(setup, k, 0.0) for k in ("pad_to_mask_clearance", "pad_to_paste_clearance", "pad_to_paste_clearance_ratio"))
        self.web = child_float(setup, "solder_mask_min_width", 0.0)
        nets = {str(n[1]): str(n[2]) for n in iter_children(tree, "net") if len(n) > 2}

        def net(node: Any) -> str:
            c = first_child(node, "net")
            return "" if not c or len(c) < 2 else str(c[2]) if len(c) > 2 else nets.get(str(c[1]), str(c[1]))

        for g in tree[1:]:
            t = tag_name(g)
            if t in ("segment", "arc") and str(child_val(g, "layer")) in self.layers:
                a, b = bc._pt(g, "start"), bc._pt(g, "end")
                self.layers[str(child_val(g, "layer"))].lines.append(([a, b] if t == "segment" else bc._arc(a, bc._pt(g, "mid"), b), child_float(g, "width"), "Conductor", net(g)))
            elif t == "via":
                from shapely.geometry import Point

                at, d = bc._pt(g, "at"), child_float(g, "drill")
                ends = [str(x) for x in (first_child(g, "layers") or [None, "F.Cu", "B.Cu"])[1:]]
                if {"F.Cu", "B.Cu"} - set(ends):
                    raise ValueError("Blind and buried vias can't be exported here. Use KiCad for this board")
                disc = Point(0, 0).buffer(child_float(g, "size") / 2, bc.ROUND)
                for ly in self.board.layers:
                    self.layers[ly].flashes.append((disc, at, "ViaPad", net(g), ""))
                self.drills.append((d, at, at, True, "ViaDrill"))
            elif t and t.startswith("gr_"):
                self._draw(g, (0.0, 0.0), 0.0)
            elif t == "footprint":
                self._footprint(g, net, mask0, paste0, ratio0, affinity)
        for it in self.board.items:
            if it.type in ("Zone", "Graphic"):
                for ly, s in it.shapes.items():
                    self.layers[ly].areas.append((s, "Conductor", it.net))
        if self.web > 0:
            self._webs()

    def _footprint(self, g: Any, net: Any, mask0: float, paste0: float, ratio0: float, affinity: Any) -> None:
        fa = first_child(g, "at")
        at, rot = (float(fa[1]), float(fa[2])), float(fa[3]) if len(fa) > 3 else 0.0
        words = {str(q[1]).lower(): str(q[2]) for q in [*iter_children(g, "property"), *iter_children(g, "fp_text")] if len(q) > 2}
        ref, value = words.get("reference", ""), words.get("value", "")
        attr = [str(q) for q in (first_child(g, "attr") or [None])[1:]]
        back = str(child_val(g, "layer", "F.Cu")) == "B.Cu"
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

        def pick(p: Any, key: str, base: Optional[float]) -> Optional[float]:
            for n in (p, g):
                v = _float(n, key)
                if v is not None:
                    return v
            return base

        for q in g[1:]:
            t = tag_name(q)
            if t == "pad":
                num, kind, shape = str(q[1]), str(q[2]), str(q[3])
                pa, sz, d = first_child(q, "at"), first_child(q, "size"), first_child(q, "drill")
                w, h = float(sz[1]), float(sz[2])
                dx, dy = bc._turn((float(pa[1]), float(pa[2])), rot)
                spot, spin = (at[0] + dx, at[1] + dy), float(pa[3]) if len(pa) > 3 else 0.0
                off = first_child(d, "offset") if d else None
                hole = None
                nums = [float(str(z)) for z in (d or [None])[1:] if not isinstance(z, list) and _NUM_RE.fullmatch(str(z))]
                if nums and kind != "smd":
                    hw, hh = nums[0], nums[1] if len(nums) > 1 else nums[0]
                    reach = abs(hw - hh) / 2
                    ex, ey = bc._turn((reach, 0.0) if hw > hh else (0.0, reach), spin)
                    hole = min(hw, hh)
                    self.drills.append((hole, (spot[0] - ex, spot[1] - ey), (spot[0] + ex, spot[1] + ey), kind != "np_thru_hole", "ComponentDrill"))

                def made(grow: float = 0.0, gx: float = 0.0, gy: float = 0.0) -> Any:
                    s = bc._pad_shape(q, shape, w, h)
                    if gx or gy:
                        s = affinity.scale(s, (w + 2 * gx) / w, (h + 2 * gy) / h, origin=(0, 0))
                    if grow:
                        s = s.buffer(grow, bc.ROUND)
                    if off:
                        s = affinity.translate(s, float(off[1]), float(off[2]))
                    return affinity.rotate(s, -spin, origin=(0, 0))

                names = [str(z) for z in (first_child(q, "layers") or [None])[1:]]
                bare = kind == "np_thru_hole" and hole is not None and max(w, h) <= max(nums) * 1.01
                n = net(q)
                fn = "ComponentPad" if kind == "thru_hole" else "SMDPad,CuDef" if kind != "np_thru_hole" else "WasherPad"
                if not bare:
                    s = made()
                    for ly in self.board.layers:
                        if _on(names, ly):
                            self.layers[ly].flashes.append((s, spot, fn, n, f"{ref},{num}"))
                m = pick(q, "solder_mask_margin", mask0)
                pm = pick(q, "solder_paste_margin", paste0)
                # Explicit `is not None` check so `0.0` pad override isn't treated as falsy (KICAD-21)
                pr = pick(q, "solder_paste_margin_ratio", None)
                if pr is None:
                    pr = pick(q, "solder_paste_ratio", ratio0)
                m = 0.0 if m is None else m
                pm = 0.0 if pm is None else pm
                pr = 0.0 if pr is None else pr
                for side in "FB":
                    if _on(names, f"{side}.Mask"):
                        s = made(m)
                        if not s.is_empty:
                            self.layers[f"{side}.Mask"].flashes.append((s, spot, "Material", "", ""))
                    if _on(names, f"{side}.Paste") and w + 2 * (pm + pr * w) > 0 and h + 2 * (pm + pr * h) > 0:
                        self.layers[f"{side}.Paste"].flashes.append((made(0.0, pm + pr * w, pm + pr * h), spot, "Material", "", ""))
            elif t and (t.startswith("fp_") or t == "property"):
                self._draw(q, at, rot, {"${REFERENCE}": ref, "${VALUE}": value})

    def _draw(self, g: Any, at: Tuple[float, float], rot: float, words: Optional[Dict[str, str]] = None) -> None:
        ly = NAMES.get(str(child_val(g, "layer", "")), str(child_val(g, "layer", "")))
        if ly not in FILES:
            return
        L, t = self.layers[ly], tag_name(g)

        def put(p: Tuple[float, float]) -> Tuple[float, float]:
            q = bc._turn(p, rot)
            return (at[0] + q[0], at[1] + q[1])

        if t in ("fp_text", "gr_text", "property"):
            eff = first_child(g, "effects") or []
            if _yes(g, "hide") or _yes(eff, "hide"):
                return
            text = str(g[2] if t in ("fp_text", "property") else g[1])
            for k, v in (words or {}).items():
                text = text.replace(k, v)
            f = first_child(eff, "font") or []
            sz = first_child(f, "size")
            h, w = (float(sz[1]), float(sz[2])) if sz else (1.0, 1.0)
            pen = child_float(f, "thickness", 0.0) or 0.15 * h
            just = [str(x) for x in (first_child(eff, "justify") or [None])[1:]]
            a = first_child(g, "at")
            deg = float(a[3]) if len(a) > 3 and isinstance(a[3], (int, float)) else 0.0
            if t != "gr_text" and not _yes(g, "unlocked"):
                deg = (deg + 90) % 180 - 90 or 0.0
                deg = 90.0 if deg == -90 else deg
            for s in letters(text, put((float(a[1]), float(a[2]))), (w, h), deg, just, "mirror" in just):
                L.lines.append((s, pen, "Other", ""))
            return
        st = first_child(g, "stroke")
        pen = child_float(st, "width", 0.0) if st else child_float(g, "width", 0.0)
        kind = t.split("_", 1)[1]
        fill = str(child_val(g, "fill", "no")) in ("yes", "solid")
        s = bc._graphic(g) if fill else None
        if s is not None and not s.is_empty:
            from shapely import affinity

            L.areas.append((affinity.translate(affinity.rotate(s, -rot, origin=(0, 0)), *at), "Other", ""))
            return
        pen = pen or 0.1
        if kind == "line":
            L.lines.append(([put(bc._pt(g, "start")), put(bc._pt(g, "end"))], pen, "Other", ""))
        elif kind == "arc":
            L.arcs.append((put(bc._pt(g, "start")), put(bc._pt(g, "mid")), put(bc._pt(g, "end")), pen))
        elif kind == "circle":
            c, e = bc._pt(g, "center"), bc._pt(g, "end")
            r = math.dist(c, e)
            p = [put((c[0] + r * x, c[1] + r * y)) for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1))]
            L.arcs += [(p[0], p[1], p[2], pen), (p[2], p[3], p[0], pen)]
        elif kind == "rect":
            (a, b), (c, d) = bc._pt(g, "start"), bc._pt(g, "end")
            L.lines.append(([put(x) for x in ((a, b), (c, b), (c, d), (a, d), (a, b))], pen, "Other", ""))
        elif kind == "poly":
            p = [put(x) for x in bc._pts(g)]
            if len(p) > 1:
                L.lines.append(([*p, p[0]], pen, "Other", ""))

    def _webs(self) -> None:
        from shapely.ops import unary_union

        for side in ("F.Mask", "B.Mask"):
            s = self.shape(side)
            if not s.is_empty:
                more = s.buffer(self.web / 2, 16).buffer(-self.web / 2, 16).difference(s.buffer(1e-4)).buffer(-0.002).buffer(0.003)
                for p in getattr(more, "geoms", [more]):
                    if not p.is_empty and p.area > 1e-3 and unary_union([x for x in getattr(s, "geoms", [s]) if x.distance(p) < 0.01]).geom_type == "MultiPolygon":
                        self.layers[side].areas.append((p, "Other", ""))

    def shape(self, layer: str) -> Any:
        from shapely import affinity
        from shapely.geometry import LineString
        from shapely.ops import unary_union

        L = self.layers[layer]
        out = [affinity.translate(s, *p) for s, p, *_ in L.flashes] + [s for s, *_ in L.areas]
        out += [LineString(p).buffer(w / 2, 12) for p, w, *_ in L.lines if len(p) > 1] + [LineString(bc._arc(a, m, b)).buffer(w / 2, 12) for a, m, b, w in L.arcs]
        return unary_union(out)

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

        def about(net: str, pin: str) -> None:
            if not copper or (state["net"], state["pin"]) == (net, pin):
                return
            esc = lambda s: re.sub(r"[%*,\\]", lambda m: f"\\u{ord(m[0]):04X}", s)  # noqa: E731
            if state["net"] or state["pin"]:
                body.append("%TD*%")
            if pin:
                body.append("%TO.P," + ",".join(esc(x) for x in pin.split(",", 1)) + "*%")
            if net or pin:
                body.append(f"%TO.N,{esc(net)}*%")
            state["net"], state["pin"] = net, pin

        def pen(w: float, fn: str) -> None:
            tool(("C", round(w, 6)), lambda d: [f"%ADD{d}C,{w:.6f}*%"], fn)

        def region(p: Any) -> None:
            from cad_adapters.kicad.board_writer import _polys, one_ring

            for q in _polys(p):
                ring = one_ring(q)
                body.append("G36*")
                body.append(f"{xy(ring[0])}D02*")
                body.extend(f"{xy(z)}D01*" for z in [*ring[1:], ring[0]])
                body.append("G37*")

        for s, _, net in L.areas:
            about(net, "")
            region(s)
        for pts, w, fn, net in L.lines:
            about(net, "")
            pen(w, fn if copper else "Profile" if layer == "Edge.Cuts" else "Other")
            body.append(f"{xy(pts[0])}D02*")
            body.extend(f"{xy(p)}D01*" for p in pts[1:])
        for a, m, b, w in L.arcs:
            pen(w, "Profile" if layer == "Edge.Cuts" else "Other")
            ux, uy = _middle(a, m, b)
            turn = (m[0] - a[0]) * (b[1] - a[1]) - (m[1] - a[1]) * (b[0] - a[0])
            if abs(turn) < 1e-12:
                turn = (a[0] - ux) * (m[1] - uy) - (a[1] - uy) * (m[0] - ux)
            body += [f"{xy(a)}D02*", "G02*" if turn > 0 else "G03*", f"{xy(b)}I{c(ux - a[0])}J{c(-(uy - a[1]))}D01*", "G01*"]
        for s, at, fn, net, pin in L.flashes:
            about(net, pin)
            x0, y0, x1, y1 = s.bounds
            w, h = x1 - x0, y1 - y0
            mid = max(abs(x0 + x1), abs(y0 + y1)) < 1e-6
            if mid and abs(w - h) < 1e-6 and abs(s.area / (math.pi * w * w / 4) - 1) < 2e-3 and len(s.interiors if hasattr(s, "interiors") else [1]) == 0:
                tool(("C", round(w, 6)), lambda d: [f"%ADD{d}C,{w:.6f}*%"], fn)
            elif mid and abs(s.area - w * h) < 1e-9:
                tool(("R", round(w, 6), round(h, 6)), lambda d: [f"%ADD{d}R,{w:.6f}X{h:.6f}*%"], fn)
            elif s.geom_type == "Polygon" and not s.interiors and len(s.exterior.coords) < 1000:
                ring = [(round(x, 6) + 0.0, round(-y, 6) + 0.0) for x, y in s.exterior.coords]
                tool(tuple(ring), lambda d: [f"%AMP{d}*", f"4,1,{len(ring) - 1},", *[f"{x:.6f},{y:.6f}," for x, y in ring], "0*%", f"%ADD{d}P{d}*%"], fn)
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

    def picture(self, side: str = "F") -> str:
        """The board from above, or from below as you see it once it's turned over (honors stackup mask color)."""
        from shapely.geometry import LineString
        from shapely.ops import unary_union

        edge = self.board.outline
        x0, y0, x1, y1 = edge.bounds
        m = 2.0
        copper, mask, silk = self.shape(f"{side}.Cu").intersection(edge), self.shape(f"{side}.Mask"), self.shape(f"{side}.SilkS").intersection(edge)
        holes = unary_union([LineString([a, (b[0] + 1e-6, b[1])]).buffer(d / 2, 12) for d, a, b, _, _ in self.drills]) if self.drills else edge.difference(edge)

        def path(g: Any) -> str:
            from cad_adapters.kicad.board_writer import _polys

            return "".join("M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in r.coords[:-1]) + "Z" for p in _polys(g.simplify(0.012)) for r in (p.exterior, *p.interiors))

        _, _, board_hex, cu_hex = solder_mask_palette(self.mask_color)
        layers = [(edge, board_hex), (copper.difference(mask), cu_hex), (copper.intersection(mask), "#d9b45b"), (silk.difference(mask), "#f4f4ee"), (holes, "#17191c")]
        flip = f' transform="translate({x0 + x1:.3f} 0) scale(-1 1)"' if side == "B" else ""
        title = html.escape(f"{self.path.stem}, {'top' if side == 'F' else 'bottom'}")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0 - m:.2f} {y0 - m:.2f} {x1 - x0 + 2 * m:.2f} {y1 - y0 + 2 * m:.2f}" width="{(x1 - x0 + 2 * m) * 10:.0f}" height="{(y1 - y0 + 2 * m) * 10:.0f}" role="img" aria-label="{title}"><title>{title}</title><g fill-rule="evenodd"{flip}>'
            + "".join(f'<path fill="{c}" d="{path(g)}"/>' for g, c in layers if not g.is_empty)
            + "</g></svg>\n"
        )


def _middle(a: Sequence[float], m: Sequence[float], b: Sequence[float]) -> Tuple[float, float]:
    ax, ay, bx, by, cx, cy = *a, *m, *b
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return ((ax + cx) / 2, (ay + cy) / 2)
    return (
        ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d,
        ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d,
    )


def export(pcb: Path, out: Optional[Path] = None) -> Dict[str, str]:
    """Write Gerbers, `.gbrjob`, `METRIC,TZ` drills, JLCPCB rotation-corrected CPL, BOM CSV, and SVGs."""
    pcb = Path(pcb)
    out = Path(out) if out else pcb.parent / "exports"
    fab, name = Fab(pcb), pcb.stem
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

    wrote: List[Path] = []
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
        p = gerb / f"{name}-{base}.{ext}"
        p.write_text(fab.gerber(ly), encoding="utf-8")
        wrote.append(p)
        job_files.append((p.name, role, pol))

    for plated in (True, False):
        if any(d[3] == plated for d in fab.drills):
            p = gerb / f"{name}-{'PTH' if plated else 'NPTH'}.drl"
            p.write_text(fab.drill(plated), encoding="utf-8")
            wrote.append(p)

    # Emit Gerber `.gbrjob` file (KICAD-20)
    gbrjob_p = gerb / f"{name}-job.gbrjob"
    gbrjob_p.write_text(fab.gbrjob(name, job_files), encoding="utf-8")
    wrote.append(gbrjob_p)

    zp = out / f"{name}_gerbers.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for p in wrote:
            z.write(p, p.name)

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
