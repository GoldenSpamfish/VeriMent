"""KiCad 10 Installation Discovery, Symbol Library Loader & Footprint Geometry Parser."""

from __future__ import annotations

from dataclasses import dataclass, field
import functools
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple

from cad_adapters.kicad.sexpr import (
    Sym,
    child_val,
    dump_sexpr,
    extract_balanced_block,
    find_direct_child_blocks,
    iter_children,
    parse_sexpr,
    tag_name,
)


def _version_key(path: Path) -> Tuple[int, ...]:
    nums = [int(m) for m in re.findall(r"\d+", path.parent.name)]
    return tuple(nums) if nums else (0,)


def _detect_kicad_ver_dir_name() -> str:
    kb = find_kicad_bin()
    if kb is not None:
        m = re.match(r"(\d+\.\d+)", kb.parent.name)
        if m:
            return m.group(1)
    cli = find_kicad_cli()
    if cli is not None:
        import subprocess
        try:
            out = subprocess.check_output([str(cli), "version"], text=True, timeout=10).strip()
            m = re.search(r"(\d+\.\d+)", out)
            if m:
                return m.group(1)
        except Exception:
            pass
    return "10.0"


def ensure_kicad_lib_tables() -> Optional[Path]:
    """Ensure KiCad user `fp-lib-table` & `sym-lib-table` exist so CLI ERC/DRC has 0 lib warnings."""
    sh = find_kicad_share()
    if not sh:
        return None
    tmpl = sh / "template"
    if not tmpl.is_dir():
        return None

    ver = _detect_kicad_ver_dir_name()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "kicad" / ver
    elif os.name == "posix" and os.uname().sysname.lower() == "darwin":
        base = Path.home() / "Library" / "Preferences" / "kicad" / ver
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kicad" / ver

    try:
        base.mkdir(parents=True, exist_ok=True)
        for fname in ("fp-lib-table", "sym-lib-table"):
            src = tmpl / fname
            dst = base / fname
            if src.is_file() and not dst.exists():
                shutil.copy2(src, dst)
        return base
    except Exception:
        return None


def find_kicad_bin() -> Optional[Path]:
    """Locate KiCad `bin/` directory portably across env vars, PATH, user-scope, and system installs."""
    env_bin = os.environ.get("KICAD_BIN")
    if env_bin:
        p = Path(env_bin).expanduser()
        if (p / "kicad-cli.exe").exists() or (p / "kicad-cli").exists() or (p / "ngspice.dll").exists():
            return p.resolve()

    cli = shutil.which("kicad-cli")
    if cli:
        return Path(cli).resolve().parent

    candidates: List[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    for base in (
        Path(local_app) / "Programs" / "KiCad" if local_app else None,
        Path(r"C:\Program Files\KiCad"),
        Path(r"C:\Program Files (x86)\KiCad"),
    ):
        if base and base.is_dir():
            for sub in base.iterdir():
                b = sub / "bin"
                if b.is_dir() and ((b / "kicad-cli.exe").exists() or (b / "ngspice.dll").exists()):
                    candidates.append(b)
    if candidates:
        candidates.sort(key=_version_key, reverse=True)
        return candidates[0].resolve()

    # Linux/macOS fallback
    for unix_bin in (Path("/usr/bin"), Path("/usr/local/bin")):
        if (unix_bin / "kicad-cli").exists():
            return unix_bin
    return None


def find_kicad_cli() -> Optional[Path]:
    kb = find_kicad_bin()
    if kb:
        for name in ("kicad-cli.exe", "kicad-cli"):
            if (kb / name).exists():
                return kb / name
    found = shutil.which("kicad-cli")
    return Path(found) if found else None


def find_kicad_python() -> Optional[Path]:
    kb = find_kicad_bin()
    if kb:
        for name in ("python.exe", "python3"):
            if (kb / name).exists():
                return kb / name
    return None


def kicad_can_build() -> bool:
    """KiCad 10 with its Python is here. If not, Veriment writes the board itself. `VERIMENT_KICAD=off` picks that on purpose."""
    if os.environ.get("VERIMENT_KICAD", "").lower() in ("off", "0", "no"):
        return False
    cli = find_kicad_cli()
    return bool(cli and find_kicad_python()) and _generation(str(cli)) >= 10


@functools.lru_cache(maxsize=4)
def _generation(cli: str) -> int:
    try:
        out = subprocess.run([cli, "version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r"(\d+)\.", out)
    return int(m[1]) if m else 0


LIBRARY_HELP = "KiCad's symbol and footprint libraries aren't on this computer. On Ubuntu or in the cloud the first board fetches them (10 MB, without KiCad itself), so check the internet connection, or run `env-pcb-libraries`. Elsewhere, install KiCad, or set KICAD_SHARE to a folder that holds `symbols` and `footprints`"


def find_ngspice_dll() -> Optional[Path]:
    kb = find_kicad_bin()
    if kb:
        for name in ("ngspice.dll", "libngspice.so", "libngspice.so.0"):
            if (kb / name).exists():
                return kb / name
    # Linux and macOS: the same library as its own package (`libngspice0`, `brew install libngspice`)
    for pat in ("/usr/lib/*/libngspice.so*", "/usr/lib/libngspice.so*", "/usr/local/lib/libngspice.*", "/opt/homebrew/lib/libngspice*.dylib"):
        for hit in sorted(Path("/").glob(pat[1:])):
            return hit
    return None


def find_kicad_share() -> Optional[Path]:
    env_share = os.environ.get("KICAD_SHARE")
    if env_share and Path(env_share).is_dir():
        return Path(env_share).resolve()
    if not kicad_can_build():  # the current libraries on their own (`env-pcb-libraries`), ahead of an old KiCad's
        for own in (Path("/opt/veriment/kicad"), Path.home() / ".veriment" / "kicad"):
            if (own / "parts.zip").is_file() or ((own / "symbols").is_dir() and (own / "footprints").is_dir()):
                return own
    kb = find_kicad_bin()
    if kb:
        cand = kb.parent / "share" / "kicad"
        if cand.is_dir():
            return cand.resolve()
    for unix_share in (Path("/usr/share/kicad"), Path("/usr/local/share/kicad")):
        if unix_share.is_dir():
            return unix_share
    return None


def find_symbol_dir() -> Optional[Path]:
    sh = find_kicad_share()
    if sh and (sh / "symbols").is_dir():
        return sh / "symbols"
    return None


def find_footprint_dir() -> Optional[Path]:
    sh = find_kicad_share()
    if sh and (sh / "footprints").is_dir():
        return sh / "footprints"
    return None


def _pack(get: bool = True):
    """The compressed libraries Veriment keeps for itself, fetched when a board first needs a part. None where KiCad's own are used."""
    if find_symbol_dir() or find_footprint_dir():
        return None
    from cad_adapters.kicad import get_libraries

    return get_libraries.pack(get)


def has_parts(get: bool = False) -> bool:
    """KiCad's symbols and footprints can be read here."""
    return bool(find_symbol_dir() and find_footprint_dir()) or _pack(get) is not None


def packed_footprint(fp_id: str) -> Optional[Path]:
    lib, _, name = fp_id.partition(":")
    box = _pack()
    return box.footprint(lib.removesuffix(".pretty"), name) if box and name else None


# ==============================================================================
# Symbol Parser (Supports multi-level `(extends ...)`, pin types & exact coords)
# ==============================================================================

@dataclass
class SymbolPin:
    number: str
    name: str
    elec_type: str
    graphic_style: str
    x: float
    y: float
    angle: float
    length: float
    unit: int = 1


@dataclass
class SymbolDef:
    lib_id: str
    qualified_sexpr: str
    pins_by_unit: Dict[str, Dict[str, SymbolPin]]
    is_power: bool = False
    unit_count: int = 1

    def pins_for_unit(self, unit: int = 1) -> Dict[str, SymbolPin]:
        out: Dict[str, SymbolPin] = {}
        for k in ("0", str(unit)):
            out.update(self.pins_by_unit.get(k, {}))
        return out


def _hits(index: Dict[str, List[str]], query: str, lib_filter: Optional[str], limit: int) -> List[str]:
    q = query.lower()
    names = (f"{lib}:{n}" for lib in sorted(index) if not lib_filter or lib_filter.lower() in lib.lower() for n in index[lib])
    return [n for n in names if q in n.lower()][:limit]


class SymbolLibraryCache:
    """Caches `.kicad_sym` raw files and flattened `SymbolDef` definitions."""

    def __init__(self, sym_dir: Optional[Path] = None) -> None:
        ensure_kicad_lib_tables()
        self.sym_dir = sym_dir or find_symbol_dir()
        self._file_cache: Dict[str, str] = {}
        self._sym_cache: Dict[str, SymbolDef] = {}

    def _lib_text(self, lib_name: str) -> str:
        if lib_name not in self._file_cache:
            if not self.sym_dir:
                box = _pack()
                if box is None:
                    raise FileNotFoundError(LIBRARY_HELP)
                text = box.symbols(lib_name)
                if text is None:
                    raise FileNotFoundError(f"KiCad symbol library not found: {lib_name}")
                self._file_cache[lib_name] = text
                return text
            p = self.sym_dir / f"{lib_name}.kicad_sym"
            if not p.exists():
                raise FileNotFoundError(f"KiCad symbol library not found: {p}")
            self._file_cache[lib_name] = p.read_text(encoding="utf-8")
        return self._file_cache[lib_name]

    def _resolve_raw_block(self, lib_name: str, sym_name: str, seen: Optional[set[str]] = None) -> str:
        seen = seen or set()
        if sym_name in seen:
            raise ValueError(f"Cyclic symbol inheritance detected for {lib_name}:{sym_name}")
        seen.add(sym_name)

        txt = self._lib_text(lib_name)
        blk = extract_balanced_block(txt, f'(symbol "{sym_name}"')
        if blk is None:
            raise KeyError(f"Symbol '{sym_name}' not found in library '{lib_name}'")

        m_ext = re.search(r'\(extends\s+"([^"]+)"\)', blk)
        if not m_ext:
            return blk

        parent_name = m_ext.group(1)
        p_blk = self._resolve_raw_block(lib_name, parent_name, seen)
        p_subs = [
            s for s in find_direct_child_blocks(p_blk, "symbol")
        ]
        renamed_subs = [s.replace(f'(symbol "{parent_name}_', f'(symbol "{sym_name}_', 1) for s in p_subs]

        # Remove (extends "...") from child block
        blk_clean = re.sub(r'\s*\(extends\s+"[^"]+"\)', "", blk)

        # Inherit key flags if absent in child
        for tag in ("pin_numbers", "pin_names", "power", "exclude_from_sim", "in_bom", "on_board"):
            if f"({tag}" not in blk_clean:
                tag_blk = extract_balanced_block(p_blk, f"({tag}")
                if tag_blk and tag_blk in find_direct_child_blocks(p_blk, tag):
                    blk_clean = blk_clean.replace(f'(symbol "{sym_name}"', f'(symbol "{sym_name}"\n\t\t{tag_blk}', 1)

        # Append parent sub-symbols if child doesn't override them
        existing_subs = find_direct_child_blocks(blk_clean, "symbol")
        if not existing_subs and renamed_subs:
            blk_clean = blk_clean[:-1] + "\n\t\t" + "\n\t\t".join(renamed_subs) + "\n\t)"
        return blk_clean

    def load(self, lib_id: str) -> SymbolDef:
        if lib_id in self._sym_cache:
            return self._sym_cache[lib_id]
        if ":" not in lib_id:
            raise ValueError(f"Expected 'Library:Symbol' lib_id, got {lib_id!r}")
        lib_name, sym_name = lib_id.split(":", 1)
        blk = self._resolve_raw_block(lib_name, sym_name)
        qualified = blk.replace(f'(symbol "{sym_name}"', f'(symbol "{lib_id}"', 1)

        parsed = parse_sexpr(qualified, coerce_numbers=True)
        is_power = any(tag_name(ch) == "power" for ch in parsed[1:] if isinstance(ch, list))
        pins_by_unit: Dict[str, Dict[str, SymbolPin]] = {}
        max_unit = 1

        for sub in iter_children(parsed, "symbol"):
            sub_name = str(sub[1]) if len(sub) > 1 else ""
            m_u = re.search(r"_(\d+)_(\d+)$", sub_name)
            u_id = m_u.group(1) if m_u else "1"
            style_id = int(m_u.group(2)) if m_u else 1
            if style_id > 1:
                # Filter out De Morgan / alternate body style sub-units (e.g. _1_2) so normal style pins aren't overwritten
                continue
            u_int = int(u_id)
            if u_int > max_unit:
                max_unit = u_int
            # KiCad schematic instances share style 0 or 1; store all pins per unit
            for pin_node in iter_children(sub, "pin"):
                elec_type = str(pin_node[1]) if len(pin_node) > 1 else "passive"
                g_style = str(pin_node[2]) if len(pin_node) > 2 else "line"
                at = next(iter_children(pin_node, "at"), None)
                px = float(at[1]) if at and len(at) > 1 else 0.0
                py = float(at[2]) if at and len(at) > 2 else 0.0
                ang = float(at[3]) if at and len(at) > 3 else 0.0
                plen = float(child_val(pin_node, "length", 2.54) or 2.54)
                pname_node = next(iter_children(pin_node, "name"), None)
                pnum_node = next(iter_children(pin_node, "number"), None)
                pname = str(pname_node[1]) if pname_node and len(pname_node) > 1 else ""
                pnum = str(pnum_node[1]) if pnum_node and len(pnum_node) > 1 else ""
                if pnum:
                    pins_by_unit.setdefault(u_id, {})[pnum] = SymbolPin(
                        number=pnum,
                        name=pname,
                        elec_type=elec_type,
                        graphic_style=g_style,
                        x=px,
                        y=py,
                        angle=ang,
                        length=plen,
                        unit=u_int,
                    )

        sdef = SymbolDef(
            lib_id=lib_id,
            qualified_sexpr=qualified,
            pins_by_unit=pins_by_unit,
            is_power=is_power,
            unit_count=max_unit,
        )
        self._sym_cache[lib_id] = sdef
        return sdef

    def search(self, query: str, lib_filter: Optional[str] = None, limit: int = 25) -> List[str]:
        if not self.sym_dir:
            box = _pack()
            return _hits(box.index["symbols"], query, lib_filter, limit) if box else []
        ql = query.lower()
        hits: List[str] = []
        libs = sorted(self.sym_dir.glob("*.kicad_sym"))
        if lib_filter:
            libs = [p for p in libs if lib_filter.lower() in p.stem.lower()]
        for lp in libs:
            txt = self._lib_text(lp.stem)
            for m in re.finditer(r'^\t\(symbol\s+"([^"]+)"', txt, re.M):
                sname = m.group(1)
                if ql in sname.lower() or ql in f"{lp.stem}:{sname}".lower():
                    hits.append(f"{lp.stem}:{sname}")
                    if len(hits) >= limit:
                        return hits
        return hits


# ==============================================================================
# Footprint Parser (Pure-Python `.kicad_mod` geometry extraction)
# ==============================================================================

@dataclass
class PadDef:
    number: str
    pad_type: str        # "smd" | "thru_hole" | "np_thru_hole" | "connect"
    shape: str           # "rect" | "roundrect" | "circle" | "oval" | "trapezoid"
    x: float
    y: float
    angle: float
    size_x: float
    size_y: float
    drill_x: float = 0.0
    drill_y: float = 0.0
    layers: Tuple[str, ...] = ()

    @property
    def drill(self) -> float:
        return max(self.drill_x, self.drill_y)

    @property
    def is_tht(self) -> bool:
        return self.pad_type in ("thru_hole", "np_thru_hole")

    @property
    def is_npth(self) -> bool:
        return self.pad_type == "np_thru_hole"


def _sample_arc_3pt(
    p_start: Tuple[float, float],
    p_mid: Tuple[float, float],
    p_end: Tuple[float, float],
    segments: int = 12,
) -> List[Tuple[float, float]]:
    """Sample intermediate points along a 3-point KiCad arc `(start, mid, end)`."""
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
    ccw_13 = (a3 - a1) % (2.0 * math.pi)
    ccw_12 = (a2 - a1) % (2.0 * math.pi)
    sweep = ccw_13 if ccw_12 <= ccw_13 else -(2.0 * math.pi - ccw_13)
    return [
        (ux + r * math.cos(a1 + sweep * (k / segments)), uy + r * math.sin(a1 + sweep * (k / segments)))
        for k in range(segments + 1)
    ]


@dataclass
class FootprintDef:
    fp_id: str
    pads: List[PadDef]
    courtyard_bbox: Tuple[float, float, float, float]  # local (x1, y1, x2, y2) relative to FP origin (Y-down)
    fab_bbox: Tuple[float, float, float, float]
    models: List[str] = field(default_factory=list)

    def transformed_courtyard(self, fx: float, fy: float, rot_deg: float = 0.0, side: str = "F") -> Tuple[float, float, float, float]:
        """Transform local courtyard bbox to board coordinates `(x1, y1, x2, y2)` matching KiCad `pcbnew.Flip`."""
        x1, y1, x2, y2 = self.courtyard_bbox
        corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        pts = [_fp_local_to_board(fx, fy, rot_deg, cx, cy, side) for cx, cy in corners]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def transformed_pads(self, fx: float, fy: float, rot_deg: float = 0.0, side: str = "F") -> List[PadDef]:
        out: List[PadDef] = []
        for p in self.pads:
            bx, by = _fp_local_to_board(fx, fy, rot_deg, p.x, p.y, side)
            if side == "B":
                # Empirically verified against KiCad 10 fp.Flip(pt, False):
                # mirrors x across fx and maps pad angle -> (180 - p.angle - rot_deg)?
                # Check MSOP-10: p.angle=0, rot=0 -> 180; rot=90 -> 90; rot=180 -> 0; rot=270 -> 270
                ang = (180.0 - rot_deg - p.angle) % 360.0
            else:
                ang = (p.angle + rot_deg) % 360.0
            layers = p.layers
            if side == "B" and not p.is_tht:
                layers = tuple(ly.replace("F.", "B.") if ly.startswith("F.") else ly.replace("B.", "F.") for ly in p.layers)
            out.append(PadDef(
                number=p.number,
                pad_type=p.pad_type,
                shape=p.shape,
                x=bx,
                y=by,
                angle=ang,
                size_x=p.size_x,
                size_y=p.size_y,
                drill_x=p.drill_x,
                drill_y=p.drill_y,
                layers=layers,
            ))
        return out


def _fp_local_to_board(fx: float, fy: float, rot_deg: float, lx: float, ly: float, side: str = "F") -> Tuple[float, float]:
    """Convert footprint-local `(lx, ly)` [KiCad Y-down] to board `(bx, by)`.

    Empirically matched 1:1 to KiCad 10 `pcbnew`:
      - `SetOrientationDegrees(rot_deg)` on `F.Cu` rotates CCW in Y-up (`+rot` turns `+x` toward `-y`)
      - `Flip(pt(fx, fy), False)` mirrors across the vertical line `x = fx` (`bx -> 2*fx - bx`, `by` unchanged).
    """
    rad = math.radians(rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    bx_f = fx + lx * ca + ly * sa
    by_f = fy - lx * sa + ly * ca
    if side == "B":
        return (2.0 * fx - bx_f, by_f)
    return (bx_f, by_f)


class FootprintLibraryCache:
    """Caches parsed `.kicad_mod` footprints without requiring `pcbnew`."""

    def __init__(self, fp_dir: Optional[Path] = None) -> None:
        ensure_kicad_lib_tables()
        self.fp_dir = fp_dir or find_footprint_dir()
        self._cache: Dict[str, FootprintDef] = {}

    def load(self, fp_id: str, extra_search_dirs: Optional[List[Path]] = None) -> FootprintDef:
        if fp_id in self._cache:
            return self._cache[fp_id]
        if ":" not in fp_id:
            raise ValueError(f"Expected 'Lib.pretty:Footprint' or 'Lib:Footprint', got {fp_id!r}")
        lib_name, fp_name = fp_id.split(":", 1)
        pretty_name = lib_name if lib_name.endswith(".pretty") else f"{lib_name}.pretty"

        cand_paths: List[Path] = []
        for d in (extra_search_dirs or []):
            cand_paths.append(Path(d) / pretty_name / f"{fp_name}.kicad_mod")
            cand_paths.append(Path(d) / f"{fp_name}.kicad_mod")
        if self.fp_dir:
            cand_paths.append(self.fp_dir / pretty_name / f"{fp_name}.kicad_mod")

        mod_path = next((p for p in cand_paths if p.exists()), None) or (None if self.fp_dir else packed_footprint(fp_id))
        if mod_path is None:
            raise FileNotFoundError(f"Footprint '{fp_id}' not found in {[str(c) for c in cand_paths]}")

        tree = parse_sexpr(mod_path.read_text(encoding="utf-8"), coerce_numbers=True)
        pads: List[PadDef] = []
        cy_xs: List[float] = []
        cy_ys: List[float] = []
        fab_xs: List[float] = []
        fab_ys: List[float] = []
        models: List[str] = []

        for item in tree[1:]:
            if not isinstance(item, list):
                continue
            t = tag_name(item)
            if t == "pad":
                pnum = str(item[1]) if len(item) > 1 else ""
                ptype = str(item[2]) if len(item) > 2 else "smd"
                pshape = str(item[3]) if len(item) > 3 else "rect"
                at = next(iter_children(item, "at"), None)
                px = float(at[1]) if at and len(at) > 1 else 0.0
                py = float(at[2]) if at and len(at) > 2 else 0.0
                pang = float(at[3]) if at and len(at) > 3 else 0.0
                sz = next(iter_children(item, "size"), None)
                sx = float(sz[1]) if sz and len(sz) > 1 else 0.5
                sy = float(sz[2]) if sz and len(sz) > 2 else sx
                dr = next(iter_children(item, "drill"), None)
                dx = dy = 0.0
                if dr:
                    nums = [float(v) for v in dr[1:] if isinstance(v, (int, float))]
                    if len(nums) == 1:
                        dx = dy = nums[0]
                    elif len(nums) >= 2:
                        dx, dy = nums[0], nums[1]
                ly_node = next(iter_children(item, "layers"), None)
                lys = tuple(str(v) for v in ly_node[1:]) if ly_node else ()
                pads.append(PadDef(pnum, ptype, pshape, px, py, pang, sx, sy, dx, dy, lys))
            elif t in ("fp_line", "fp_rect", "fp_poly", "fp_circle", "fp_arc"):
                ly = str(child_val(item, "layer", ""))
                target_xs = cy_xs if ly in ("F.CrtYd", "B.CrtYd") else (fab_xs if ly in ("F.Fab", "B.Fab") else None)
                target_ys = cy_ys if ly in ("F.CrtYd", "B.CrtYd") else (fab_ys if ly in ("F.Fab", "B.Fab") else None)
                if target_xs is not None and target_ys is not None:
                    for tag in ("start", "mid", "end", "center"):
                        cnode = next(iter_children(item, tag), None)
                        if cnode and len(cnode) >= 3:
                            target_xs.append(float(cnode[1]))
                            target_ys.append(float(cnode[2]))
                    if t == "fp_arc":
                        st_n = next(iter_children(item, "start"), None)
                        md_n = next(iter_children(item, "mid"), None)
                        en_n = next(iter_children(item, "end"), None)
                        if st_n and md_n and en_n and len(st_n) >= 3 and len(md_n) >= 3 and len(en_n) >= 3:
                            for ax, ay in _sample_arc_3pt(
                                (float(st_n[1]), float(st_n[2])),
                                (float(md_n[1]), float(md_n[2])),
                                (float(en_n[1]), float(en_n[2])),
                            ):
                                target_xs.append(ax)
                                target_ys.append(ay)
                    if t == "fp_circle":
                        cnode = next(iter_children(item, "center"), None)
                        enode = next(iter_children(item, "end"), None)
                        if cnode and enode and len(cnode) >= 3 and len(enode) >= 3:
                            cx, cy_ = float(cnode[1]), float(cnode[2])
                            r = math.hypot(float(enode[1]) - cx, float(enode[2]) - cy_)
                            target_xs.extend([cx - r, cx + r])
                            target_ys.extend([cy_ - r, cy_ + r])
                    pts_node = next(iter_children(item, "pts"), None)
                    if pts_node:
                        for xy in iter_children(pts_node, "xy"):
                            if len(xy) >= 3:
                                target_xs.append(float(xy[1]))
                                target_ys.append(float(xy[2]))
            elif t == "model" and len(item) >= 2:
                models.append(str(item[1]))

        # Fallback courtyard from pads if F.CrtYd absent
        if not cy_xs and pads:
            for p in pads:
                cy_xs.extend([p.x - p.size_x * 0.5 - 0.25, p.x + p.size_x * 0.5 + 0.25])
                cy_ys.extend([p.y - p.size_y * 0.5 - 0.25, p.y + p.size_y * 0.5 + 0.25])
        if not fab_xs:
            fab_xs, fab_ys = list(cy_xs), list(cy_ys)

        cy_bbox = (min(cy_xs), min(cy_ys), max(cy_xs), max(cy_ys)) if cy_xs else (0.0, 0.0, 0.0, 0.0)
        fab_bbox = (min(fab_xs), min(fab_ys), max(fab_xs), max(fab_ys)) if fab_xs else cy_bbox

        fdef = FootprintDef(fp_id=fp_id, pads=pads, courtyard_bbox=cy_bbox, fab_bbox=fab_bbox, models=models)
        self._cache[fp_id] = fdef
        return fdef

    def search(self, query: str, lib_filter: Optional[str] = None, limit: int = 25) -> List[str]:
        if not self.fp_dir:
            box = _pack()
            return _hits(box.index["footprints"], query, lib_filter, limit) if box else []
        ql = query.lower()
        hits: List[str] = []
        libs = sorted(self.fp_dir.glob("*.pretty"))
        if lib_filter:
            libs = [p for p in libs if lib_filter.lower() in p.stem.lower()]
        for lp in libs:
            for mp in sorted(lp.glob("*.kicad_mod")):
                full = f"{lp.stem}:{mp.stem}"
                if ql in full.lower():
                    hits.append(full)
                    if len(hits) >= limit:
                        return hits
        return hits
