"""Everything a project needs to be made, in one folder (`env-make`).

    env-make PROJECT                    # into PROJECT/make
    env-make PROJECT --sets 4           # four of it
    env-make PROJECT --only cnc wires   # some of it
    env-make PROJECT --formats step stl 3mf iges
    env-make PROJECT --list             # what there is, without writing files

`parts.yaml` says how each part is made (`process`) and from what. It can also hold what a shop has to know:

    materials:
      - {material: 6061-T6, process: CNC, tolerance: ISO 2768-mK, finish: Clear anodize, parts: [Bracket_*],
         fits: {8.0: H7}, threads: {2.5: M3}, notes: [Deburr inside the bore]}
      - {material: 2020 extrusion, process: Cut, stock_mm: 1000, parts: [Rail_*]}

`copies: 4` at the top of that file says the machine has four of this assembly. Boards and wires are counted for the whole machine.

| process | what comes out |
| 3D print | 3MF, sliced for your Bambu printer if Bambu Studio is here (`agcad-bambu` sends it), and STEP |
| CNC, Lathe | STEP and a drawing with sizes, holes and tolerances |
| Sheet metal, Laser, Waterjet | STEP, a drawing, and a flat DXF where the part has one bend or none |
| Cut | a cut list, packed onto stock lengths, and STEP |
| Bought | a shopping list, checked against your inventory |

Boards come with Gerbers, drill files, placement and parts lists, and wires with a drawing for each harness and a cut list.
"""

from __future__ import annotations

import argparse
import csv
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid
import zipfile

import yaml

KINDS = {"print": "3D print", "cnc": "Machine", "sheet": "Sheet", "cut": "Cut to length", "other": "Other", "undecided": "Not decided yet", "boards": "Circuit boards", "wires": "Wires", "buy": "Buy"}
_WORDS = {"step": "STEP", "stl": "STL", "3mf": "3MF", "obj": "OBJ", "iges": "IGES", "glb": "GLB", "3dm": "3DM", "usdz": "USDZ"}
FORMATS = ("step", "stl", "3mf", "obj", "iges", "glb", "3dm", "usdz")
_KIND = (("print", r"print|fdm|fff|sla|sls|mjf"), ("cnc", r"cnc|mill|lathe|turn|machin"), ("sheet", r"sheet|laser|water ?jet|plasma|bend|bent"), ("cut", r"\bcut\b|saw|extru|tube|stock"), ("buy", r"bought|buy|cots|purchas|off.the.shelf"))
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_GMSH_MISSING_RE = re.compile(r"no module named ['\"]?gmsh['\"]?", re.I)


def _is_gmsh_missing(exc: BaseException) -> bool:
    return isinstance(exc, ImportError) and (getattr(exc, "name", None) == "gmsh" or "gmsh" in str(exc).lower())


def kind_of(process: str, material: str = "") -> str:
    text = (process or ("bought" if re.search(r"bought|cots", material, re.I) else "")).lower()
    return next((k for k, pat in _KIND if re.search(pat, text)), "other" if text else "undecided")


_HARDWARE = re.compile(r"(^|_)(bolt|screw|nut|washer|insert|bearing|dowel|pin|shcs|bhcs|fhcs|rivet|clip|magnet)s?(_|\d|$)|^M\d+(x|_|$)", re.I)


def _name(x: str) -> str:
    return _SAFE.sub("_", x).strip("_") or "part"


def _rules(root: Path) -> List[Tuple[Dict[str, Any], List[str]]]:
    try:
        d = yaml.safe_load((root / "parts.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    return [(m, [str(p) for p in m.get("parts") or []]) for m in d.get("materials") or [] if isinstance(m, dict)]


def _copies(root: Path) -> int:
    """How many of this assembly the whole machine has: `copies` in parts.yaml, for CAD that shows one of several alike."""
    try:
        return max(1, int((yaml.safe_load((root / "parts.yaml").read_text(encoding="utf-8")) or {}).get("copies") or 1))
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        return 1


def machines() -> List[Dict[str, Any]]:
    """The tools in your workshop profile (`env-setup`), with the size they take."""
    from env_core import user_profile

    try:
        have = ((user_profile.load_profile().get("manufacturing") or {}).get("in_house_equipment")) or []
    except (OSError, ValueError):
        return []
    known = {m["id"]: m for c in user_profile.EQUIPMENT_CATEGORIES for m in c["machines"]}
    out = []
    for e in have:
        e = {"id": e} if isinstance(e, str) else dict(e)
        m = {**known.get(str(e.get("id")), {}), **{k: v for k, v in e.items() if v}}
        size = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(m.get("envelope_mm") or ""))[:3]]
        out.append({"name": str(m.get("name") or m.get("id") or ""), "kind": str(m.get("kind") or ""), "size": size if len(size) == 3 else []})
    return out


def _fits(size: Sequence[float], tools: Sequence[Mapping[str, Any]], word: str) -> Tuple[str, bool]:
    """The first tool of this kind that takes the part, and whether any tool of the kind is known."""
    mine = [t for t in tools if word in t["kind"]]
    ok = next((t["name"] for t in mine if not t["size"] or all(a <= b for a, b in zip(sorted(size), sorted(t["size"])))), "")
    return ok, bool(mine)


def assembly(root: Path) -> Optional[Path]:
    """The project's main CAD file: the one its build plan names, the one `parts.yaml` describes best, or the first the workbench shows."""
    from env_core import assembly as builds, cad_model, workbench_modes

    named = str(builds.read(root)[0].get("model") or "").replace("\\", "/")
    files = [m["path"] for m in cad_model.find_models(root) if str(m["path"]).endswith(".sc")]
    if named and (own := next((f for f in files if f.as_posix().endswith(named)), None)):
        return own
    pats = [x for _, p in _rules(root) for x in p]
    best, most = files[0] if files else None, 0
    for f in files if pats else []:
        try:
            n = sum(any(fnmatchcase(t["name"], x) for x in pats) for t in workbench_modes.product_tree(root, f))
        except (OSError, ValueError, KeyError, RuntimeError):
            continue
        if n > most:
            best, most = f, n
    return best


_LONG = (3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100)


def screws(root: Path) -> Dict[str, str]:
    """Body name to what to order, such as `M3 × 10 cap screw`, measured by the Build tab. Empty until the workbench has drawn the model."""
    from env_core import assembly as builds
    from env_core.live_viewer import resolve_project_live_dir

    try:
        r = builds.Project(root, resolve_project_live_dir(root)).result()
    except (LookupError, OSError, ValueError, KeyError, AttributeError):
        return {}
    out = {}
    for q in (x for st in r.get("steps") or [] for x in st.get("screws") or []):
        if q.get("size") and q.get("length"):
            under = q["length"] - (0 if q.get("headless") or q.get("style") in ("flat", "countersunk") else q.get("tall") or 0)
            word = {"cap": "socket head cap screw", "button": "button head screw", "flat": "countersunk screw"}.get(q.get("style"), "screw")
            out[q["body"]] = f"{q['size']} × {min(_LONG, key=lambda v: abs(v - under))} {word}"
    return out


def plan(root: Path, model: Optional[Path] = None, sets: int = 1) -> Dict[str, Any]:
    """What there is to make and buy. Reads files only, so it's quick."""
    from env_core import cad_context, harnesses, parts_info, views, workbench_modes

    root = Path(root).resolve()
    model = model or assembly(root)
    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if model:
        copies = _copies(root)
        sized = screws(root)
        tree = workbench_modes.product_tree(root, model)
        parts_info.describe(root, tree, {})
        rules = _rules(root)
        for t in tree:
            names_for_rule = [t["name"], *(t.get("bodies") or ())]
            say = next((m for m, pats in rules if any(fnmatchcase(n, x) for x in pats for n in names_for_rule)), {})
            whole = kind_of(t.get("process") or "", t.get("material") or "") == "buy"  # a bought unit is one thing, however many bodies it has
            for b in [(t["bodies"] or [t["name"]])[0]] if whole else t["bodies"] or [t["name"]]:
                if harnesses.is_wire(b):
                    continue  # wires have their own drawings
                at = cad_context.find_part(root, model, b) or {}
                src = Path(at["file"]) if at.get("file") else model
                key = (str(src), str(at.get("body") or b))
                hard = not whole and not t.get("process") and (b in sized or bool(_HARDWARE.search(b)) or bool(re.search(r"hardware|fastener", t["name"], re.I)))
                if whole:
                    key = (str(src), t["name"]) if src == model else (str(src), re.sub(r"^(\d+_)?(ref_)?", "", src.stem).replace("_", " "))
                if hard:
                    key = ("hardware", sized.get(b) or re.sub(r"[_ ]*\(?\d*\)?$", "", b).replace("_", " "))
                r = rows.setdefault(key, {"file": src.relative_to(root).as_posix() if src.is_relative_to(root) else src.name, "body": key[1], "used_as": [], "bodies": [], "qty": 0,
                                          "material": t.get("material") or "", "process": t.get("process") or "", "kind": kind_of(t.get("process") or "", t.get("material") or ""), "say": {k: v for k, v in say.items() if k != "parts"}})  # fmt: skip
                if hard:
                    r["kind"] = "buy"
                r["qty"] += sets * copies
                r["used_as"].append(t["name"])
                r["bodies"] += t["bodies"] if whole else [b]
    parts = sorted(rows.values(), key=lambda r: (list(KINDS).index(r["kind"]), r["body"]))
    boards = []
    seen_pcbs: set[str] = set()
    skip_dirs = {".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache", "backups"}
    for eda_base in (root / "eda", root / "electronics"):
        if not eda_base.is_dir():
            continue
        stack: List[Tuple[Path, int]] = [(eda_base, 0)]
        found_pcbs: List[Path] = []
        while stack:
            cur, depth = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for ent in it:
                        nm = ent.name
                        if nm.startswith("."):
                            continue
                        if ent.is_dir(follow_symlinks=False):
                            if depth < 3 and nm not in skip_dirs:
                                stack.append((Path(ent.path), depth + 1))
                        elif ent.is_file(follow_symlinks=False) and nm.lower().endswith(".kicad_pcb") and not nm.startswith("_autosave"):
                            found_pcbs.append(Path(ent.path))
            except OSError:
                continue
        for pcb in sorted(found_pcbs):
            rel = pcb.relative_to(root).as_posix()
            if rel not in seen_pcbs:
                seen_pcbs.add(rel)
                boards.append({"file": rel, "name": pcb.stem.replace("_", " "), "qty": sets})
    wires = []
    for f in sorted((root / views.DIR).glob("*.yaml")):
        try:
            v = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        for h in (v.get("harnesses") or []) if isinstance(v, dict) and v.get("kind") == "harness" else []:
            wires.append({k: h.get(k) for k in ("id", "label", "gauge", "length", "colors", "ends", "protection", "pins", "note")} | {"qty": sets})
    return {"model": model.relative_to(root).as_posix() if model else "", "sets": sets, "parts": parts, "boards": boards, "wires": wires, "sized": bool(model and sized)}


# --- Cut lists ------------------------------------------------------------------------------


def nest(lengths: Sequence[Tuple[float, str]], stock: float, kerf: float = 3.0) -> List[List[Tuple[float, str]]]:
    """Longest first, each onto the first bar it fits."""
    bars: List[List[Tuple[float, str]]] = []
    for length, name in sorted(lengths, reverse=True):
        if length > stock:
            raise ValueError(f"{name} is {length:g} mm, longer than the {stock:g} mm stock")
        for bar in bars:
            if sum(x + kerf for x, _ in bar) + length <= stock:
                bar.append((length, name))
                break
        else:
            bars.append([(length, name)])
    return bars


# --- Wires ----------------------------------------------------------------------------------

_INK = {"RED": "#d23b3b", "BLK": "#222222", "WHT": "#bdbdbd", "GRN": "#2f9e58", "BLU": "#2f6fd6", "YLW": "#d8ae00", "ORG": "#ee7a1c", "VIO": "#7d4cc9", "BRN": "#7a5230", "GRY": "#808080", "PNK": "#e38bb0", "PE": "#2f9e58"}


def _mm(text: Any) -> Optional[float]:
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(mm|cm|m|in)?\b", str(text or ""))
    return float(m[1].replace(",", ".")) * {"cm": 10, "m": 1000, "in": 25.4}.get(m[2] or "mm", 1) if m else None


def wire_files(wires: Sequence[Mapping[str, Any]], out: Path) -> Dict[str, Any]:
    """A page for each harness with every wire from pin to pin, and one list of every wire to cut."""
    import textwrap

    from matplotlib.backends.backend_pdf import FigureCanvasPdf, PdfPages
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    out.mkdir(parents=True, exist_ok=True)
    rows, bare = [], []
    with PdfPages(out / "harness_drawings.pdf") as pdf:
        for h in wires:
            pins = h.get("pins") or []
            ends = [str(x) for x in (h.get("ends") or ["", ""])] + ["", ""]
            each = re.sub(r"^\s*\d+\s*[x×]\s*", "", str(h.get("gauge") or ""))
            if not pins:
                bare.append(h["id"])
            for i, p in enumerate(pins or [{"color": c, "a": "", "b": ""} for c in h.get("colors") or []]):
                rows.append([h["id"], i + 1, each, p.get("color", ""), _mm(h.get("length")) or "", p.get("a", ""), p.get("b", ""), h.get("qty", 1)])
            for start in range(0, max(1, len(pins)), 24):
                some = pins[start : start + 24]
                fig = Figure(figsize=(11.69, 8.27))
                FigureCanvasPdf(fig)
                ax = fig.add_axes((0, 0, 1, 1))
                ax.set(xlim=(0, 297), ylim=(0, 210))
                ax.axis("off")
                ax.add_patch(Rectangle((10, 10), 277, 190, fill=False, lw=1))
                ax.text(16, 189, h["id"], size=17, weight="bold", va="center")
                ax.text(16, 181, "\n".join(textwrap.wrap(str(h.get("label") or ""), 120)[:2]), size=9, va="top")
                for x, word, val in ((16, "Wire", h.get("gauge")), (90, "Cut length", h.get("length")), (150, "Make", h.get("qty", 1)), (180, "Protection", "\n".join(textwrap.wrap(str(h.get("protection") or "None"), 62)[:3]))):
                    ax.text(x, 169, word, size=7, color="#666")
                    ax.text(x, 164.5, str(val or "Not given"), size=9, va="top")
                gap = min(9.0, 108 / max(1, len(some)))
                top = 140
                for k, p in enumerate(some):
                    y, ink = top - k * gap, _INK.get(str(p.get("color")), "#555555")
                    ax.plot([92, 205], [y, y], color=ink, lw=2.4, solid_capstyle="butt")
                    ax.text(148.5, y + 1, f"{p.get('color', '')}", size=7, ha="center", va="bottom")
                    ax.text(88, y, str(p.get("a", "")), size=8, ha="right", va="center")
                    ax.text(209, y, str(p.get("b", "")), size=8, va="center")
                low = top - max(0, len(some) - 1) * gap - 5
                for x in (22, 205):
                    ax.add_patch(Rectangle((x, low), 70, top - low + 5, fill=False, lw=0.8, color="#444"))
                for x, word, val in ((22, "End A", ends[0]), (205, "End B", ends[1])):
                    ax.text(x, top + 7, word, size=9, weight="bold")
                    ax.text(x, low - 3, "\n".join(textwrap.wrap(val, 46)[:4]), size=7, va="top")
                if not pins:
                    ax.text(148.5, 130, "This harness has no pin list yet. Add `pins` to it in the wiring view.", ha="center", size=9, color="#a33")
                if h.get("note"):
                    ax.text(16, 22, "\n".join(textwrap.wrap(str(h["note"]), 190)[:3]), size=6.5, va="center")
                pdf.savefig(fig)
                fig.clear()
    with open(out / "wire_cut_list.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Harness", "Wire", "Gauge", "Color", "Cut length mm", "From", "To", "Quantity"])
        w.writerows(rows)
    return {"harnesses": len(wires), "wires": len(rows), "without_pins": bare}


# --- Everything -----------------------------------------------------------------------------


def _stock(name: str) -> List[Dict[str, Any]]:
    """What your inventory has that matches a bought part's name."""
    from env_core import user_profile

    try:
        inv = user_profile.load_profile().get("inventory") or {}
        if not inv.get("enabled") or not inv.get("path"):
            return []
        from inventory_core.store import InventoryStore

        words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if len(w) > 2 and w not in ("ref", "q1", "the")]
        store = InventoryStore(inv["path"])
        hits = [i for i in store.search_items(words[0])] if words else []
        return [{"name": i.name, "quantity": i.quantity, "where": store.format_location_path(i.location_id)} for i in hits if all(w in f"{i.name} {' '.join(i.tags)} {i.mpn}".lower() for w in words)][:3]
    except (OSError, ValueError, KeyError):
        return []


def _out_names(parts: Sequence[Mapping[str, Any]]) -> Dict[Tuple[str, str], str]:
    """Disambiguate output file stems when different .sc files contain same-named bodies."""
    counts: Dict[Tuple[str, str], int] = {}
    for r in parts:
        if r.get("kind") == "buy":
            continue
        key = (str(r.get("kind") or ""), _name(str(r.get("body") or "")))
        counts[key] = counts.get(key, 0) + 1
    used: Dict[str, set[str]] = {}
    out: Dict[Tuple[str, str], str] = {}
    for r in parts:
        if r.get("kind") == "buy":
            continue
        kind = str(r.get("kind") or "")
        base = _name(str(r.get("body") or ""))
        if counts.get((kind, base), 0) > 1:
            stem = _name(Path(str(r.get("file") or "")).stem)
            cand = f"{stem}__{base}" if stem and stem.lower() != base.lower() else base
        else:
            cand = base
        taken = used.setdefault(kind, set())
        final = cand
        i = 2
        while final.lower() in taken:
            final = f"{cand}_{i}"
            i += 1
        taken.add(final.lower())
        out[(str(r.get("file") or ""), str(r.get("body") or ""))] = final
    return out


def _replace_with_retry(src: Path, dst: Path) -> None:
    last_exc: Optional[OSError] = None
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.005 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def build(root: Path, out: Optional[Path] = None, *, only: Sequence[str] = (), formats: Sequence[str] = ("step",), sets: int = 1, model: Optional[Path] = None, tell=lambda _t: None) -> Dict[str, Any]:
    """Write the folder. A part that can't be written is listed with the reason, never left out quietly."""
    root = Path(root).resolve()
    out = Path(out).resolve() if out else root / "make"
    if bad := [f for f in formats if f not in FORMATS]:
        raise ValueError(f"Unknown format {', '.join(bad)}. Choose from {', '.join(FORMATS)}")
    want = set(only or KINDS)
    d = plan(root, model, sets)
    out_names = _out_names(d["parts"])
    out.mkdir(parents=True, exist_ok=True)
    for old in ("print", "cnc", "sheet", "cut", "other", "undecided", "boards", "wires"):
        if old in want and (out / old / ".made-by-veriment").is_file():
            shutil.rmtree(out / old)  # so a part that's gone doesn't stay in the folder

    def folder(kind: str) -> Path:
        (out / kind).mkdir(exist_ok=True)
        (out / kind / ".made-by-veriment").touch()
        return out / kind

    tools = machines()
    cached_measures = _live_scene_measures(root, d.get("model") or "")
    cuts: Dict[Tuple[str, float], List[Tuple[float, str]]] = {}
    todo = sorted((r for r in d["parts"] if r["kind"] in want and r["kind"] != "buy"), key=lambda r: r["file"])
    open_: Dict[str, Any] = {}

    def cad(file: str) -> Any:  # one CAD session per file, since opening a large one takes seconds
        if file not in open_:
            for old in open_.values():
                old.close()
            open_.clear()
            open_[file] = SolidCraftSession(root / file)
        return open_[file]

    from cad_adapters.solidcraft.engine.sc_client import SolidCraftSession

    try:
        for n, r in enumerate(todo):
            tell(f"{n + 1} of {len(todo)}: {r['body']}")
            r["files"], r["problems"] = [], []
            try:
                _part(cad(r["file"]), r, folder(r["kind"]), formats, tools, cuts, out_name=out_names.get((r["file"], r["body"])), cached=cached_measures.get(r["body"]))
            except Exception as exc:  # noqa: BLE001 - one bad part mustn't lose the rest, and it's reported
                r["problems"].append(str(exc).splitlines()[0][:240] if str(exc) else type(exc).__name__)
    finally:
        for old in open_.values():
            try:
                old.close()
            except Exception:
                pass
        open_.clear()
    if cuts:
        _cut_list(cuts, folder("cut"), d)
    if "boards" in want:
        from cad_adapters.kicad import board_check, fab

        for b in d["boards"]:
            tell(f"Board: {b['name']}")
            pcb, b["problems"] = root / b["file"], []
            to = folder("boards") / _name(pcb.stem)
            try:
                fab.export(pcb, to)
                for f in pcb.parent.glob("*_bom.csv"):
                    shutil.copy(f, to / f.name)
                from cad_adapters.kicad import board_step

                board_step.write(pcb, to / f"{_name(pcb.stem)}.step")
            except Exception as exc:  # noqa: BLE001
                b["problems"].append(str(exc).splitlines()[0][:240])
            b["files"] = sorted(p.relative_to(out).as_posix() for p in to.glob("*") if p.is_file())
    if "wires" in want and d["wires"]:
        tell("Wires")
        d["wire_files"] = wire_files(d["wires"], folder("wires"))
    buy = [r for r in d["parts"] if r["kind"] == "buy"]
    from env_core import buying

    bom = buying.rows(root, sets) if "buy" in want else []
    if not bom and "buy" in want:
        bom = _buying_rows_from_yaml(root, sets)
    if bom:  # the project's own BOM knows the real part numbers
        with open(out / "shopping_list.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Part", "Part number", "Quantity", "Shop", "Link", "Link checked", "To sort out"])
            for b in bom:
                q = next((q for q in b["links"] if q["checked"]), {})
                w.writerow([b["part"], b["sku"], b["qty"], q.get("shop") or b["shop"], q.get("url", ""), q.get("checked", ""), b["wrong"]])
    elif "buy" in want and buy:
        with open(out / "shopping_list.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Part", "Quantity", "In your inventory", "Where"])
            for r in buy:
                r["have"] = _stock(r["used_as"][0])
                w.writerow([r["body"], r["qty"], "; ".join(f"{h['name']} ({h['quantity'] if h['quantity'] is not None else 'amount not known'})" for h in r["have"]), "; ".join(h["where"] for h in r["have"])])
    with open(out / "parts.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Part", "Quantity", "How", "Material", "Files", "To sort out"])
        for r in d["parts"]:
            w.writerow([r["body"], r["qty"], KINDS[r["kind"]], r["material"], " ".join(r.get("files") or []), "; ".join(r.get("problems") or [])])
    was = last(root) if out == root / "make" and only else {}  # writing some of it keeps what's known about the rest
    old_parts = {(r["file"], r["body"]): r for r in was.get("parts") or []}
    for r in d["parts"]:
        if r["kind"] not in want:
            r.update({k: v for k, v in old_parts.get((r["file"], r["body"]), {}).items() if k in ("files", "problems", "size_mm", "thickness_mm", "tool", "have")})
    for b in d["boards"] if "boards" not in want else []:
        b.update({k: v for o in was.get("boards") or [] if o["file"] == b["file"] for k, v in o.items() if k in ("files", "problems")})
    slim = json.loads(json.dumps(d, default=str))
    mj = out / "make.json"
    tmp_mj = out / f".make.json.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp_mj.write_text(json.dumps(slim, indent=1) + "\n", encoding="utf-8")
        _replace_with_retry(tmp_mj, mj)
    except Exception:
        tmp_mj.unlink(missing_ok=True)
        raise
    d["out"] = str(out)
    return d


def _part(s: Any, r: Dict[str, Any], to: Path, formats: Sequence[str], tools: Sequence[Mapping[str, Any]], cuts: Dict[Tuple[str, float], List[Tuple[float, str]]], *, out_name: Optional[str] = None, cached: Optional[Mapping[str, Any]] = None) -> None:
    from env_core import drawings

    name, kind, say = out_name or _name(r["body"]), r["kind"], dict(r["say"])
    step = to / f"{name}.step"
    s.call_command("file.export", {"path": str(step), "bodies": [r["body"]]})
    for f in dict.fromkeys([*formats, *(["3mf"] if kind == "print" else [])]):
        if f != "step":
            s.call_command("file.export", {"path": str(to / f"{name}.{f}"), "bodies": [r["body"]]})
    stl = to / f"{name}.stl"
    size, volume = _size(step, session=s, body=r["body"], stl=stl if stl.is_file() else None, cached=cached)
    r["size_mm"], r["volume_cm3"] = [round(x, 1) for x in size], round(volume / 1000, 2)
    if kind in ("cnc", "sheet"):
        try:
            got = drawings.draw(s, step, to / name, title=r["body"].replace("_", " "), number=Path(r["file"]).stem, body=r["body"], say={**say, "material": r["material"], "process": r["process"]}, qty=r["qty"])
            r["problems"] += [f"Drawing: {m}" for m in got["missed"]]
        except ImportError as exc:
            if _is_gmsh_missing(exc):
                r["problems"].append("2D drawing skipped: install optional 'gmsh' package for dimensioned PDF/SVG drawings")
            else:
                raise
    if kind == "sheet":
        try:
            r["problems"] += _flat(step, to / f"{name}_flat.dxf", r, min(size), stl=stl if stl.is_file() else None, cached=cached)
        except Exception as exc:  # noqa: BLE001
            r["problems"].append(f"No flat DXF: {str(exc).splitlines()[0][:160]}")
    if kind == "cut":
        cuts.setdefault((r["material"] or "Stock", float(say.get("stock_mm") or 0)), []).extend([(round(max(size), 1), r["body"])] * r["qty"])
    word = {"print": "printer", "cnc": "cnc"}.get(kind)
    if word:
        r["tool"], known = _fits(size, tools, word)
        if known and not r["tool"]:
            r["problems"].append(f"Too big for the {'printers' if kind == 'print' else 'mills'} in your workshop: {' × '.join(f'{x:.0f}' for x in size)} mm")
    r["files"] = sorted(p.relative_to(to.parent).as_posix() for p in to.glob(f"{name}*") if p.stem in (name, f"{name}_flat"))


def _measure_mesh(mesh_path: Path) -> Optional[Tuple[List[float], float, float]]:
    """Measure bounding box (mm), volume (mm^3), and surface area (mm^2) from an STL/mesh via trimesh."""
    try:
        import math
        import trimesh

        mesh = trimesh.load(str(mesh_path), force="mesh")
        if mesh is None or getattr(mesh, "is_empty", True):
            return None
        ext = [float(x) for x in mesh.extents]
        if len(ext) != 3 or not all(math.isfinite(x) and x >= 0 for x in ext):
            return None
        vol = abs(float(getattr(mesh, "volume", 0.0) or 0.0))
        area = abs(float(getattr(mesh, "area", 0.0) or 0.0))
        return ext, vol if math.isfinite(vol) else 0.0, area if math.isfinite(area) else 0.0
    except Exception:
        return None


def _live_scene_measures(root: Path, model_rel: str = "") -> Dict[str, Dict[str, Any]]:
    """Read cached per-body bounding-box & volume measurements from the workbench live scene JSON, if present."""
    try:
        from env_core.live_viewer import resolve_project_live_dir

        models_dir = Path(resolve_project_live_dir(root)) / "models"
        if not models_dir.is_dir():
            return {}
        norm_rel = str(model_rel or "").replace("\\", "/").lower()
        candidates = sorted(models_dir.glob("*.scene.json"))
        # Prefer the scene whose source_file matches the main assembly model
        ordered: List[Path] = []
        others: List[Path] = []
        for p in candidates:
            if norm_rel and Path(norm_rel).stem.lower() in p.name.lower():
                ordered.append(p)
            else:
                others.append(p)
        for p in [*ordered, *others]:
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            src = str(doc.get("source_file") or "").replace("\\", "/").lower()
            if norm_rel and src and not src.endswith(norm_rel) and ordered:
                continue
            out: Dict[str, Dict[str, Any]] = {}
            for b in doc.get("bodies") or []:
                if isinstance(b, dict) and b.get("name") and isinstance(b.get("measure"), dict):
                    out[str(b["name"])] = b["measure"]
            if out:
                return out
    except Exception:
        pass
    return {}


def _measure_from_session(s: Any, body: str) -> Optional[Tuple[List[float], float]]:
    """Measure one body from an open SolidCraft session without gmsh (B-Rep measure or temp STL via trimesh)."""
    if s is None or not body:
        return None
    if hasattr(s, "measure"):
        try:
            res = s.measure(body=body)
            entries = res.get("bodies") if isinstance(res, dict) and isinstance(res.get("bodies"), list) else ([res] if isinstance(res, dict) else [])
            for item in entries:
                if not isinstance(item, dict):
                    continue
                if item.get("name") and str(item["name"]) != body:
                    continue
                size: Optional[List[float]] = None
                if isinstance(item.get("size_mm"), list) and len(item["size_mm"]) == 3:
                    size = [float(x) for x in item["size_mm"]]
                elif isinstance(item.get("bbox"), dict):
                    bb = item["bbox"]
                    lo, hi = bb.get("min"), bb.get("max")
                    if isinstance(lo, list) and isinstance(hi, list) and len(lo) == 3 and len(hi) == 3:
                        size = [abs(float(hi[i]) - float(lo[i])) for i in range(3)]
                elif isinstance(item.get("bounds"), list) and len(item["bounds"]) == 6:
                    b6 = item["bounds"]
                    size = [abs(float(b6[i + 3]) - float(b6[i])) for i in range(3)]
                vol = item.get("volume_mm3")
                if size is not None and vol is not None:
                    return size, abs(float(vol))
        except Exception:
            pass
    if hasattr(s, "call_command"):
        try:
            with tempfile.TemporaryDirectory(prefix="veriment_size_") as td:
                tmp_stl = Path(td) / "part.stl"
                s.call_command("file.export", {"path": str(tmp_stl), "bodies": [body]})
                if tmp_stl.is_file():
                    got = _measure_mesh(tmp_stl)
                    if got is not None:
                        return got[0], got[1]
        except Exception:
            pass
    return None


def _size(step: Path, *, session: Any = None, body: Optional[str] = None, stl: Optional[Path] = None, cached: Optional[Mapping[str, Any]] = None) -> Tuple[List[float], float]:
    try:
        from env_core.drawings import gmsh_session

        with gmsh_session() as gmsh:
            gmsh.model.occ.importShapes(str(step))
            gmsh.model.occ.synchronize()
            solids = gmsh.model.getEntities(3)
            if not solids:
                raise ValueError("the part isn't a closed solid")
            x = gmsh.model.getBoundingBox(-1, -1)
            return [x[k + 3] - x[k] for k in range(3)], sum(gmsh.model.occ.getMass(3, t) for _, t in solids)
    except ImportError as exc:
        if not _is_gmsh_missing(exc):
            raise
    for cand in (stl, step.with_suffix(".stl")):
        if cand is not None and cand.is_file():
            got = _measure_mesh(cand)
            if got is not None:
                return got[0], got[1]
    if cached and isinstance(cached.get("size_mm"), list) and len(cached["size_mm"]) == 3:
        return [float(x) for x in cached["size_mm"]], abs(float(cached.get("volume_mm3") or 0.0))
    got_s = _measure_from_session(session, body or "")
    if got_s is not None:
        return got_s
    raise ValueError("could not measure part dimensions (gmsh not installed and no STL/mesh available)")


def _flat(step: Path, dxf: Path, r: Dict[str, Any], _thin: float, *, stl: Optional[Path] = None, cached: Optional[Mapping[str, Any]] = None) -> List[str]:
    from cad_adapters.solidcraft.engine import sheetmetal_dfm as sm

    thick = _thickness(step, stl=stl, size=[_thin], cached=cached)
    if thick > 0:
        r["thickness_mm"] = round(thick, 2)
    try:
        if _plate(step, thick, dxf):
            return []
        alloy = re.match(r"\s*(\d{3,4})\b", r["material"] or "")
        known = {"5052": "5052 Aluminum", "304": "304 Stainless Steel", "316": "316 Stainless Steel", "4130": "4130 Chromoly"}
        sm.audit_sendcutsend_sheetmetal(step, known.get(alloy[1], r["material"]) if alloy else r["material"] or "5052 Aluminum", thick / 25.4, export_dxf_path=dxf)
        return [] if dxf.is_file() else ["No flat DXF, because it has more than one bend. Send the STEP file, which bending shops take, or unfold it in CAD"]
    except ImportError as exc:
        if _is_gmsh_missing(exc):
            return ["Flat DXF skipped: install optional 'gmsh' package for 2D flat-pattern DXF"]
        raise


def _plate(step: Path, thick: float, dxf: Path) -> bool:
    """A part with no bends: its largest face is what gets cut. False when it isn't one."""
    from env_core.drawings import gmsh_session

    with gmsh_session() as gmsh:
        gmsh.model.occ.importShapes(str(step))
        gmsh.model.occ.synchronize()
        solids = gmsh.model.getEntities(3)
        planes = [(gmsh.model.occ.getMass(2, t), t) for _, t in gmsh.model.getEntities(2) if gmsh.model.getType(2, t) == "Plane"]
        if not planes or len(solids) != 1 or thick <= 0:
            return False
        area, face = max(planes)
        if area <= 0 or abs(gmsh.model.occ.getMass(3, solids[0][1]) - area * thick) > 0.004 * area * thick:
            return False
        lo, hi = gmsh.model.getParametrizationBounds(2, face)
        n, o = gmsh.model.getNormal(face, [(a + b) / 2 for a, b in zip(lo, hi)]), gmsh.model.getValue(2, face, [0, 0])
        x = [a - b for a, b in zip(gmsh.model.getValue(2, face, [1, 0]), o)]
        k = sum(q * q for q in x) ** 0.5
        if k <= 1e-12:
            return False
        x = [q / k for q in x]
        y = [n[1] * x[2] - n[2] * x[1], n[2] * x[0] - n[0] * x[2], n[0] * x[1] - n[1] * x[0]]
        flat = lambda p: (sum(a * (b - c) for a, b, c in zip(x, p, o)), sum(a * (b - c) for a, b, c in zip(y, p, o)))  # noqa: E731
        out = ["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
        for _, e in gmsh.model.getBoundary([(2, face)], oriented=False):
            (a,), (b,) = gmsh.model.getParametrizationBounds(1, e)
            kind = gmsh.model.getType(1, e)
            at = lambda t: flat(gmsh.model.getValue(1, e, [t]))  # noqa: B023, E731 - used right here
            if kind == "Circle" and abs(b - a) > 6.2831:
                (x1, y1), (x2, y2) = at(a), at((a + b) / 2)
                out += ["0", "CIRCLE", "8", "CUT", "10", f"{(x1 + x2) / 2:.5f}", "20", f"{(y1 + y2) / 2:.5f}", "40", f"{((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5 / 2:.5f}"]
                continue
            steps = 1 if kind == "Line" else max(8, int(gmsh.model.occ.getMass(1, e) / 0.25))  # a curve as short lines, within a few microns
            pts = [at(a + (b - a) * i / steps) for i in range(steps + 1)]
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                out += ["0", "LINE", "8", "CUT", "10", f"{x1:.5f}", "20", f"{y1:.5f}", "11", f"{x2:.5f}", "21", f"{y2:.5f}"]
        dxf.write_text("\n".join([*out, "0", "ENDSEC", "0", "EOF"]) + "\n", encoding="ascii")
        return True


def _thickness(step: Path, *, stl: Optional[Path] = None, size: Optional[Sequence[float]] = None, cached: Optional[Mapping[str, Any]] = None) -> float:
    """Sheet thickness: twice the volume over the area of its two faces, nearly exact for sheet."""
    try:
        from env_core.drawings import gmsh_session

        with gmsh_session() as gmsh:
            gmsh.model.occ.importShapes(str(step))
            gmsh.model.occ.synchronize()
            v = sum(gmsh.model.occ.getMass(3, t) for _, t in gmsh.model.getEntities(3))
            total_area = sum(gmsh.model.occ.getMass(2, t) for _, t in gmsh.model.getEntities(2))
            if total_area <= 0:
                return 0.0
            guess = 2 * v / total_area
            flat = sorted((gmsh.model.occ.getMass(2, t), t) for _, t in gmsh.model.getEntities(2) if gmsh.model.getType(2, t) == "Plane")
            if not flat:
                return guess
            t = flat[-1][1]
            box = gmsh.model.getParametrizationBounds(2, t)
            mid = [(a + b) / 2 for a, b in zip(*box)]
            n, p = gmsh.model.getNormal(t, mid), gmsh.model.getValue(2, t, mid)
            away = []
            for _, u in flat[:-1]:
                umid = [(a + b) / 2 for a, b in zip(*gmsh.model.getParametrizationBounds(2, u))]
                nu = gmsh.model.getNormal(u, umid)
                if abs(abs(sum(a * b for a, b in zip(nu, n))) - 1) < 1e-6:
                    pu = gmsh.model.getValue(2, u, umid)
                    away.append(abs(sum((q - w) * m for q, w, m in zip(pu, p, n))))
            near = [a for a in away if a > 0.2 and abs(a - guess) < 0.35 * guess]
            return min(near, key=lambda a: abs(a - guess)) if near else guess
    except ImportError as exc:
        if not _is_gmsh_missing(exc):
            raise
    for cand in (stl, step.with_suffix(".stl")):
        if cand is not None and cand.is_file():
            got = _measure_mesh(cand)
            if got is not None:
                ext, vol, area = got
                thin = min(ext) if ext else 0.0
                if area > 0 and vol > 0:
                    est = 2.0 * vol / area
                    return thin if thin > 0 and abs(thin - est) < 0.35 * max(thin, est) else est
                return thin
    if cached:
        sz = cached.get("size_mm")
        thin = min(float(x) for x in sz) if isinstance(sz, list) and len(sz) == 3 else 0.0
        vol = abs(float(cached.get("volume_mm3") or 0.0))
        area = abs(float(cached.get("area_mm2") or 0.0))
        if area > 0 and vol > 0:
            est = 2.0 * vol / area
            return thin if thin > 0 and abs(thin - est) < 0.35 * max(thin, est) else est
        if thin > 0:
            return thin
    return float(min(size)) if size else 0.0


def _cut_list(cuts: Mapping[Tuple[str, float], List[Tuple[float, str]]], to: Path, d: Dict[str, Any]) -> None:
    rows, plan_ = [], []
    for (stock, length), items in sorted(cuts.items()):
        for size, name in sorted(set(items), reverse=True):
            rows.append([stock, name, size, items.count((size, name))])
        if length:
            for i, bar in enumerate(nest(items, length)):
                left = length - sum(x + 3 for x, _ in bar)
                plan_.append([stock, i + 1, " + ".join(f"{x:g} ({n})" for x, n in bar), round(max(0, left), 1)])
    with open(to / "cut_list.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Stock", "Part", "Length mm", "Quantity"])
        w.writerows(rows)
        if plan_:
            w.writerow([])
            w.writerow(["Stock", "Bar", "Cuts, 3 mm between them", "Left over mm"])
            w.writerows(plan_)
    d["bars"] = len(plan_)


def last(root: Path) -> Dict[str, Any]:
    """What the last run wrote, with whether the CAD or the parts list has changed since."""
    f = Path(root) / "make" / "make.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        t = f.stat().st_mtime
        files = {r["file"] for r in d["parts"] if r["file"] != "hardware"} | {b["file"] for b in d["boards"]} | {"parts.yaml"}
        d["old"] = sorted(x for x in files if (Path(root) / x).is_file() and (Path(root) / x).stat().st_mtime > t)
        return d
    except (OSError, ValueError, KeyError):
        return {}


def _buying_rows_from_yaml(root: Path, sets: int = 1) -> List[Dict[str, Any]]:
    """Fallback bought-parts rows from `buying.yaml` when the project has no separate BOM CSV."""
    from env_core import buying

    book = buying._book(root)
    raw_links = book.get("links")
    if not isinstance(raw_links, dict) or not raw_links:
        return []
    set_prices = buying.prices(root)
    wrong_map = book.get("wrong") if isinstance(book.get("wrong"), dict) else {}
    sets = max(1, int(sets))
    out: List[Dict[str, Any]] = []
    for raw_key in raw_links:
        key = str(raw_key).strip()
        if not key:
            continue
        links = buying._links(book, key)
        if not links:
            continue
        primary = next((q for q in links if q["checked"]), links[0])
        part = primary["title"] or key
        shop = primary["shop"]
        cost = buying.cost_of(set_prices, key, None, links)
        if cost is None and primary["price"] is not None:
            cost = {"by": "bom", "total": round(primary["price"] * sets, 4), "from": shop}
        row: Dict[str, Any] = {
            "part": part,
            "sku": key,
            "key": key,
            "shop": shop,
            "group": "",
            "qty": sets,
            "order": None,
            "cost": cost,
            "note": "",
            "links": links,
            "wrong": str(wrong_map.get(key) or "")[:200],
        }
        row["search"] = {k: buying.search(k, buying.words(row)) for k in buying.SHOPS}
        out.append(row)
    return out


def _recover_part_files(make_dir: Path, kind: str, stem: str) -> List[str]:
    """Find already-exported shop files for a part under `make/<kind>` or `make/undecided`."""
    for sub in dict.fromkeys((kind, "undecided")):
        d = make_dir / sub
        if not d.is_dir():
            continue
        found = sorted(
            p.relative_to(make_dir).as_posix()
            for p in d.glob(f"{stem}*")
            if p.is_file() and p.stem in (stem, f"{stem}_flat")
        )
        if found:
            return found
    return []


def ask(root: Path) -> Dict[str, Any]:
    """For the Make tab: what there is to make, with the files already written for it."""
    from env_core import buying

    root = Path(root).resolve()
    d, was = plan(root), last(root)
    rows = {(r["file"], r["body"]): r for r in was.get("parts") or []}
    cached_measures = _live_scene_measures(root, d.get("model") or "")
    out_names = _out_names(d["parts"])
    make_dir = root / "make"
    for r in d["parts"]:
        prev = rows.get((r["file"], r["body"]), {})
        r.update({k: v for k, v in prev.items() if k in ("files", "problems", "size_mm", "thickness_mm", "tool", "have")})
        if r.get("problems"):
            r["problems"] = [p for p in r["problems"] if not _GMSH_MISSING_RE.search(str(p))]
        if r["kind"] != "buy":
            stem = out_names.get((r["file"], r["body"]), _name(r["body"]))
            if not r.get("files") and make_dir.is_dir():
                r["files"] = _recover_part_files(make_dir, r["kind"], stem)
            if not r.get("size_mm"):
                meas = cached_measures.get(r["body"])
                if meas and isinstance(meas.get("size_mm"), list) and len(meas["size_mm"]) == 3:
                    sz = [round(float(x), 1) for x in meas["size_mm"]]
                    r["size_mm"] = sz
                    if meas.get("volume_mm3") is not None:
                        r["volume_cm3"] = round(abs(float(meas["volume_mm3"])) / 1000.0, 2)
                    if r["kind"] == "sheet" and not r.get("thickness_mm"):
                        r["thickness_mm"] = round(min(sz), 2)
                else:
                    stl_rel = next((f for f in r.get("files") or [] if f.lower().endswith(".stl")), None)
                    if stl_rel and (make_dir / stl_rel).is_file():
                        got = _measure_mesh(make_dir / stl_rel)
                        if got is not None:
                            r["size_mm"] = [round(x, 1) for x in got[0]]
                            r["volume_cm3"] = round(got[1] / 1000.0, 2)
                            if r["kind"] == "sheet" and not r.get("thickness_mm"):
                                r["thickness_mm"] = round(min(got[0]), 2)
        r.pop("say", None)
    for b, o in ((b, o) for b in d["boards"] for o in was.get("boards") or [] if o["file"] == b["file"]):
        b.update({k: o.get(k) for k in ("files", "problems")})
    buy = buying.ask(root)
    if not buy["rows"]:
        yaml_rows = _buying_rows_from_yaml(root)
        if yaml_rows:
            buy["rows"] = yaml_rows
            buy["bom"] = buying.FILE
            buy["checked"] = sum(any(q["checked"] for q in r["links"]) for r in yaml_rows)
    only = buying.add_costs(root, d, buy["rows"])
    return {**d, "only_bom": only, "kinds": KINDS, "formats": FORMATS, "written": bool(was), "old": was.get("old") or [], "wrote_sets": was.get("sets", 1), "machines": [m["name"] for m in machines()], "format_names": _WORDS, "buying": buy, **{k: f for k, f in (("wire_pdf", "wires/harness_drawings.pdf"), ("wire_csv", "wires/wire_cut_list.csv")) if (root / "make" / f).is_file()}}


def one(root: Path, file: str, body: str, fmt: str) -> str:
    """One part in one format, written into `make/` when somebody asks for it. The path inside that folder comes back."""
    root = Path(root).resolve()
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format {fmt}")
    planned = plan(root)["parts"]
    r = next((r for r in planned if r["file"] == file and r["body"] == body and r["kind"] != "buy"), None)
    if not r:
        raise ValueError("That part isn't in the design any more")
    from cad_adapters.solidcraft.engine.sc_client import SolidCraftSession

    to = root / "make" / r["kind"]
    to.mkdir(parents=True, exist_ok=True)
    (to / ".made-by-veriment").touch()
    stem = _out_names(planned).get((file, body), _name(body))
    out = to / f"{stem}.{fmt}"
    s = SolidCraftSession(root / file)
    try:
        s.call_command("file.export", {"path": str(out), "bodies": [body]})
    finally:
        s.close()
    return out.relative_to(root / "make").as_posix()


def pack(out: Path) -> Path:
    """The folder as one zip, cached by max source mtime and written atomically."""
    out = Path(out).resolve()
    to = out.with_suffix(".zip")
    src_files = [f for f in sorted(out.rglob("*")) if f.is_file() and not f.name.startswith(".")]
    max_mtime_ns = 0
    for f in src_files:
        try:
            mt = f.stat().st_mtime_ns
            if mt > max_mtime_ns:
                max_mtime_ns = mt
        except OSError:
            continue
    try:
        if to.is_file() and to.stat().st_mtime_ns >= max_mtime_ns and zipfile.is_zipfile(to):
            return to
    except OSError:
        pass
    tmp = to.parent / f".{to.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in src_files:
                if f.is_file():
                    z.write(f, f"{out.name}/{f.relative_to(out).as_posix()}")
        _replace_with_retry(tmp, to)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return to


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-make", description="Everything a project needs to be made: CAD files, drawings, cut lists, boards, wires and a shopping list.")
    ap.add_argument("project")
    ap.add_argument("--out", help="folder to write (default: PROJECT/make)")
    ap.add_argument("--sets", type=int, default=1, help="how many of the whole thing")
    ap.add_argument("--only", nargs="*", default=[], choices=list(KINDS), help="only these")
    ap.add_argument("--formats", nargs="*", default=["step"], help=f"CAD formats for every part: {', '.join(FORMATS)}")
    ap.add_argument("--list", action="store_true", help="show what there is, and write nothing")
    ap.add_argument("--zip", action="store_true", help="also put it in one zip")
    a = ap.parse_args(argv)
    try:
        d = plan(Path(a.project), sets=a.sets) if a.list else build(Path(a.project), a.out, only=a.only, formats=a.formats, sets=a.sets, tell=lambda t: print(t, file=sys.stderr))
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    for k, word in KINDS.items():
        rows = d["boards"] if k == "boards" else d["wires"] if k == "wires" else [r for r in d["parts"] if r["kind"] == k]
        if rows and (not a.only or k in a.only):
            print(f"{word}: {len(rows)}" + ("" if k in ("boards", "wires") else f" kinds, {sum(r['qty'] for r in rows)} pieces"))
            for r in rows:
                for q in r.get("problems") or []:
                    print(f"  {r.get('body') or r.get('name')}: {q}")
    if not a.list:
        print(f"In {pack(Path(d['out'])) if a.zip else d['out']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
