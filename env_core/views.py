"""Views a project adds to the workbench: a wiring or fluid diagram, a calculator, anything its agents need (`env-view`).

A view is one file, `views/<id>.yaml`, kept in the project's repo. The best kind is a `diagram`: say what the boxes and
lines are, and the workbench draws them in its own style, in light and dark, with search, selection and links to the 3D
model. When boxes and lines can't show it, a `page` view brings its own HTML, which gets the workbench's colors and controls.

    title: Fluid system
    area: Propulsion            # the line of work, so people can show only theirs
    kind: diagram               # or page
    tab: fluid                  # optional. Views with the same tab share it. "wiring" is the built-in Wiring tab
    folder: analysis            # the folder it sits in: requirements, blockout, design, analysis, build or one of the project's own (env-folders)
    order: 20                   # optional. Lower comes first
    summary: One sentence that says what this shows.
    nodes:
      - {id: tank, label: Water tank, symbol: tank, note: 5 L, col: 1, parts: [Tank_Shell]}
    links:
      - {id: L1, from: tank, to: valve, label: Feed line, colors: [BLU], note: 3/8 in tube, parts: [Tube_Feed]}
    # kind: board shows a KiCad board (layers, parts in 3D, schematic, heat): see cad_adapters/kicad/board_model.py
    board: eda/spine/spine.kicad_pcb
    # kind: play plays a recorded run of the machine on the 3D model: see env_core/play.py
    # kind: harness draws a real wiring drawing: board pictures, wires landing on pins, and bundles by type
    images: {board: {file: img/board.webp, pins: {CAN_1: [0.05, 0.42]}}}    # PORT_pin, as fractions of the picture
    harnesses:
      - {id: H-CAN, type: twisted, colors: [YLW, GRN], length: 880 mm, pins: [{color: YLW, a: spine_hat.CAN_Q1.1, b: board.CAN.4}]}
    devices: {board: {label: SKR 3 EZ, ports: {CAN: {type: jst-xh-6, pins: {4: CAN_H}}}}}    # ports and signals: see env_core/connectors.py
    sheets:
      - title: Whole machine
        boxes: [{id: q1, image: board, at: [400, 200, 380, 340], label: Quadrant board, note: SKR 3 EZ, text: [590, 180, middle]}]
        runs:                     # trunk is the bundle's path. a and b are its ends: where it opens, on which side, and each wire
          - harness: H-CAN
            trunk: [[200, 300], [360, 300]]
            b: {at: [360, 300, R], wires: [{to: q1.CAN_1, dir: L, color: YLW}]}
        wires: [{harness: H-CAN, color: BLU, path: [[200, 320], [400, 320]]}]     # single wires that aren't in a bundle
        # An end with no pins leaves the sheet: it gets an arrow and the name of what is there, found on the other sheets. leads: "Air inlet" names it yourself
    page: injector.html         # for kind: page. A file beside this one
    layout: card                # for kind: page. card floats over the 3D model (the default), full takes the whole tab

    method: {solver: CalculiX 2.21, analysis: Static structural, mesh: 3 mm ten-node tets}   # how the numbers were solved
    hand: [{what: Tip deflection, by_hand: 0.16, solved: 0.17, unit: mm, how: F L³ / 3 E I}]   # and a check by hand

Every view with solved numbers says how (`method`) and backs them with a hand calculation where one applies (`hand`). A solver
can pass both to `write_values`. Fields and helpers: `env_core/method.py`. A page puts them where it has an element with
`data-method`, or at its end.

`parts` are CAD body names. A solver keeps its numbers out of the drawing: it calls `write_values`, which makes
`views/<id>.values.json` with fingerprints of the files it read, so the page can say when a number is out of date.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import html
import json
from pathlib import Path
import re
import sys
import threading
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import unquote

import yaml

from env_core import connectors, method as how

DIR = "views"
KINDS = ("diagram", "harness", "page", "board", "play")
BUNDLES = ("braid", "ribbon", "twisted", "shielded", "mains", "heatshrink", "flex", "hose", "plain")
PICTURES = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
SYMBOLS = ("board", "supply", "motor", "sensor", "switch", "heater", "fan", "camera", "tank", "valve", "regulator", "relief", "check", "filter", "pump", "nozzle", "connector")
COLORS = ("RED", "ORG", "YLW", "GRN", "BLU", "VIO", "BRN", "BLK", "WHT", "GRY", "PNK", "PE")
WHOLE = "Whole project"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MAX_ITEMS = 400


def _text(v: Any, most: int = 400) -> str:
    return "" if v is None or isinstance(v, (dict, list)) else str(v).strip()[:most]


def _names(v: Any) -> List[str]:
    return [str(x) for x in v if isinstance(x, (str, int))][:200] if isinstance(v, list) else [v] if isinstance(v, str) else []


_CACHE_LOCK = threading.Lock()
_SHA_CACHE: Dict[str, Tuple[int, int, str]] = {}
_VIEW_CACHE: Dict[Tuple[str, str], Tuple[List[Tuple[str, int, int]], Dict[str, Any]]] = {}
_ASSET_CACHE: Dict[str, Tuple[int, int, str]] = {}
_IMG_B64_CACHE: Dict[str, Tuple[int, int, str]] = {}
_PAGE_IMG_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}
_PAGE_IMG_SRC = re.compile(
    r"""(<img\b[^>]*?\bsrc\s*=\s*)(["'])([^"'<>]+?\.(?:png|jpe?g|webp|gif|svg)(?:\?[^"'<>]*)?)\2""",
    re.IGNORECASE,
)
_PAGE_IMG_MAX_BYTES = 24 * 1024 * 1024


def _stat_sig(p: Path) -> Tuple[int, int]:
    try:
        st = p.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (-1, -1)


def _sha(p: Path) -> str:
    key = str(p)
    mt, sz = _stat_sig(p)
    if mt >= 0:
        with _CACHE_LOCK:
            hit = _SHA_CACHE.get(key)
            if hit is not None and hit[0] == mt and hit[1] == sz:
                return hit[2]
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    digest = h.hexdigest()
    if mt >= 0:
        with _CACHE_LOCK:
            if len(_SHA_CACHE) >= 1024:
                _SHA_CACHE.clear()
            _SHA_CACHE[key] = (mt, sz, digest)
    return digest


def _inside(root: Path, rel: str) -> Optional[Path]:
    """The file `rel` names, or None when it is missing or outside the project."""
    try:
        p = (root / rel).resolve()
        p.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    return p if p.is_file() else None


def _values(root: Path, vid: str, deps: Optional[List[Tuple[str, int, int]]] = None) -> Dict[str, Any]:
    val_path = root / DIR / f"{vid}.values.json"
    if deps is not None:
        deps.append((str(val_path), *_stat_sig(val_path)))
    p = _inside(root, f"{DIR}/{vid}.values.json")
    if p is None:
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"problem": f"{p.name} can't be read"}
    if not isinstance(d, dict):
        return {"problem": f"{p.name} can't be read"}
    old = []
    for rel, sha in (d.get("made_from") or {}).items():
        f = _inside(root, str(rel))
        if deps is not None:
            cand = f if f is not None else (root / str(rel))
            deps.append((str(cand), *_stat_sig(cand)))
        if f is None or _sha(f) != sha:
            old.append(rel)
    return {"items": d.get("items") if isinstance(d.get("items"), dict) else {}, "headline": d.get("headline") if isinstance(d.get("headline"), dict) else None, "made_by": _text(d.get("made_by")), "old": old, "method": how.clean(d.get("method")), "hand": how.clean_hand(d.get("hand"))}


def read(root: Path, path: Path) -> Dict[str, Any]:
    """One view, checked. Problems are listed for the page to show, and what is usable is still drawn."""
    root = Path(root).resolve()
    path = Path(path).resolve()
    cache_key = (str(root), str(path))
    with _CACHE_LOCK:
        cached = _VIEW_CACHE.get(cache_key)
    if cached is not None:
        deps_prev, out_prev = cached
        if all(_stat_sig(Path(dp)) == (mt, sz) for dp, mt, sz in deps_prev):
            return copy.deepcopy(out_prev)

    deps: List[Tuple[str, int, int]] = [(str(path), *_stat_sig(path))]
    views_root = (root / DIR).resolve()
    vid = path.stem
    out: Dict[str, Any] = {"id": vid, "title": vid.replace("-", " ").capitalize(), "area": WHOLE, "kind": "diagram", "tab": vid, "group": "", "folder": "", "order": 50, "summary": "", "nodes": [], "links": [], "problems": []}
    bad = out["problems"].append
    try:
        raw = path.read_bytes()
        d = yaml.safe_load(raw) or {}
    except (OSError, yaml.YAMLError) as exc:
        bad(f"{path.name} can't be read: {str(exc).splitlines()[0]}")
        return {**out, "stamp": "unreadable"}
    if not isinstance(d, dict):
        bad(f"{path.name} should be a list of named fields")
        d = {}
    if not ID.fullmatch(vid):
        bad(f"{path.name}: use lower-case letters, digits and hyphens in the file name")
    for k in ("title", "area", "group", "folder", "summary", "source"):
        if _text(d.get(k)):
            out[k] = _text(d[k])
    if isinstance(d.get("order"), (int, float)) and not isinstance(d.get("order"), bool):
        out["order"] = d["order"]
    if out["kind"] == "page" or d.get("kind") == "page":
        out["layout"] = "full" if d.get("layout") == "full" else "card"
    if ID.fullmatch(_text(d.get("tab"))):
        out["tab"] = _text(d["tab"])
    if d.get("kind", "diagram") not in KINDS:
        bad(f"kind should be one of: {', '.join(KINDS)}")
    else:
        out["kind"] = d.get("kind", "diagram")
    stamp = hashlib.sha256(raw)

    seen: set = set()

    def items(key: str) -> List[Dict[str, Any]]:
        rows = d.get(key) or []
        if not isinstance(rows, list):
            bad(f"{key} should be a list")
            return []
        if len(rows) > MAX_ITEMS:
            bad(f"Only the first {MAX_ITEMS} {key} are drawn")
        good = []
        for r in rows[:MAX_ITEMS]:
            rid = _text(r.get("id"), 60) if isinstance(r, dict) else ""
            if not rid:
                bad(f"One of the {key} has no id")
            elif rid in seen:
                bad(f"The id {rid} is used twice")
            else:
                seen.add(rid)
                good.append({**r, "id": rid})
        return good

    if out["kind"] == "diagram":
        for n in items("nodes"):
            sym = _text(n.get("symbol"))
            if sym and sym not in SYMBOLS:
                bad(f"{n['id']}: there is no symbol called {sym}")
                sym = ""
            out["nodes"].append({"id": n["id"], "label": _text(n.get("label"), 80) or n["id"], "note": _text(n.get("note")), "symbol": sym, "count": _text(n.get("count"), 12), "col": n["col"] if type(n.get("col")) is int and 0 < n["col"] < 40 else None, "parts": _names(n.get("parts"))})
        have = {n["id"] for n in out["nodes"]}
        for l in items("links"):
            ends = [_text(l.get(k), 60) for k in ("from", "to")]
            lost = [e or "nothing" for e in ends if e not in have]
            if lost:
                bad(f"{l['id']} connects to {' and '.join(lost)}, which is not in nodes")
                continue
            colors = [c.upper() for c in _names(l.get("colors"))]
            if wrong := [c for c in colors if c not in COLORS]:
                bad(f"{l['id']}: unknown color {', '.join(wrong)}")
            out["links"].append({"id": l["id"], "from": ends[0], "to": ends[1], "label": _text(l.get("label"), 80), "note": _text(l.get("note")), "warn": _text(l.get("warn")), "count": _text(l.get("count"), 12), "colors": [c for c in colors if c in COLORS][:8], "parts": _names(l.get("parts"))})
        if not out["nodes"]:
            bad("There is nothing to draw yet: add nodes")
    elif out["kind"] == "board":
        pcb = _inside(root, _text(d.get("board")))
        if pcb is None or pcb.suffix != ".kicad_pcb":
            bad("Say which board: `board:` is a .kicad_pcb file in this project")
        else:
            out["board"] = _text(d["board"])
            out.update({k: d[k] for k in ("power_w", "volts", "amps", "plugs", "air_c", "limit_c") if k in d})
            for f in (pcb, *(pcb.with_suffix(e) for e in (".kicad_sch", ".kicad_pro", ".kicad_dru")), root / "system.yaml"):
                deps.append((str(f), *_stat_sig(f)))
                stamp.update(_sha(f).encode("ascii") if f.is_file() else b"-")
    elif out["kind"] == "harness":
        _harness(root, d, out, items)
        for im in (out.get("images") or {}).values():
            if im.get("file"):
                fp = views_root / im["file"]
                deps.append((str(fp), *_stat_sig(fp)))
    elif out["kind"] == "play":
        from env_core import play

        play_rel = _text(d.get("play")) or f"{vid}.play.json"
        run = _inside(views_root, play_rel)
        if run is None or run.suffix != ".json":
            deps.append((str(views_root / play_rel), *_stat_sig(views_root / play_rel)))
            bad("The run is missing. `play:` is a file in the views folder, written with env_core.play")
        else:
            run_sig = _stat_sig(run)
            deps.append((str(run), *run_sig))
            got, wrong = play.read(run)
            if wrong:
                bad(wrong)
                stamp.update(f"bad:{run_sig[0]}:{run_sig[1]}".encode("ascii"))
            else:
                out.update(play=run.relative_to(views_root).as_posix(), layout="card", speed=d["speed"] if type(d.get("speed")) is int else 10)
                cam = d.get("camera") if isinstance(d.get("camera"), dict) else {}
                if all(isinstance(cam.get(k), list) and len(cam[k]) == 3 and all(type(x) in (int, float) for x in cam[k]) for k in ("from", "at")):
                    out["camera"] = {k: cam[k] for k in ("from", "at")}
                old = []
                for r, sha in (got.get("made_from") or {}).items():
                    f = _inside(root, str(r))
                    deps.append((str(f if f is not None else (root / str(r))), *_stat_sig(f if f is not None else (root / str(r)))))
                    if f is None or _sha(f) != sha:
                        old.append(r)
                if old:
                    bad(f"This run is out of date: {', '.join(old)} changed since it was made")
                stamp.update(_sha(run).encode("ascii"))
    else:
        page_rel = _text(d.get("page")) or f"{vid}.html"
        page = _inside(views_root, page_rel)
        if page is None or page.suffix.lower() not in (".html", ".htm"):
            deps.append((str(views_root / page_rel), *_stat_sig(views_root / page_rel)))
            bad("The page file is missing. It has to be an HTML file in the views folder")
        else:
            deps.append((str(page), *_stat_sig(page)))
            out["page"] = page.relative_to(views_root).as_posix()
            stamp.update(_sha(page).encode("ascii"))
    vals = _values(root, vid, deps=deps)
    if vals.get("problem"):
        bad(vals["problem"])
    for x in how.problems(d.get("method"), d.get("hand")):
        bad(x)
    # What the solver wrote wins, since it knows what it ran
    out["method"] = {**how.clean(d.get("method")), **(vals.get("method") or {})}
    out["hand"] = (vals.get("hand") or []) or how.clean_hand(d.get("hand"))
    out["values"] = vals
    stamp.update(json.dumps([vals.get("items"), vals.get("headline"), vals.get("method"), vals.get("hand")], sort_keys=True).encode())
    result = {**out, "stamp": stamp.hexdigest()[:16]}
    with _CACHE_LOCK:
        if len(_VIEW_CACHE) >= 256:
            _VIEW_CACHE.clear()
        _VIEW_CACHE[cache_key] = (deps, copy.deepcopy(result))
    return result


def read_one(root: Path, vid: str) -> Optional[Dict[str, Any]]:
    """Read a single view by ID without scanning the whole views/ directory."""
    if not ID.fullmatch(str(vid or "")):
        return None
    root = Path(root).resolve()
    p = _inside(root, f"{DIR}/{vid}.yaml")
    return read(root, p) if p is not None else None


def _list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else []


def _points(v: Any) -> List[List[float]]:
    ok = lambda p: isinstance(p, list) and len(p) == 2 and all(type(x) in (int, float) and abs(x) < 1e5 for x in p)  # noqa: E731
    return v if isinstance(v, list) and 0 < len(v) < 200 and all(ok(p) for p in v) else []


def picture(root: Path, name: str) -> Optional[Path]:
    """A picture in the views folder, or None."""
    p = _inside(Path(root).resolve() / DIR, name)
    return p if p and p.suffix.lower() in PICTURES else None


def _same(h: Dict[str, Any], at: Mapping[str, Any], to: str, color: str, sheet: str) -> None:
    """The drawing and the pin list have to agree."""
    b, _, name = to.partition(".")
    port, _, pin = name.rpartition("_")
    pl = next((p for p in h["plugs"] if p["device"] == at[b]["device"] and port in p["ports"]), None)
    has = next((q for q in pl["pins"] if q["n"] == pin), None) if pl else None
    text = ""
    if h["pins"] and pl is None:
        text = f"The drawing takes a {color} wire to {at[b]['label']} {port}, which isn't in its pin list"
    elif pl and has is None:
        text = f"The drawing has a {color} wire on {pl['name']} pin {pin}, which isn't in its pin list"
    elif has and color and color not in {q["color"] for q in pl["pins"] if q["n"] == pin}:
        text = f"{pl['name']} pin {pin} is {has['color']} in the pin list and {color} in the drawing"
    if text and all(c["text"] != text for c in h["checks"]):
        h["checks"].insert(0, {"level": "fail", "text": text})


def _harness(root: Path, d: Dict[str, Any], out: Dict[str, Any], items: Any) -> None:
    """Check a harness drawing. What can't be placed is named and left out."""
    bad = out["problems"].append
    images: Dict[str, Any] = {}
    for k, v in (d.get("images") if isinstance(d.get("images"), dict) else {}).items():
        v = v if isinstance(v, dict) else {}
        if picture(root, _text(v.get("file"))) is None:
            bad(f"The picture for {k} is missing")
        pins = {str(n): p for n, p in (v.get("pins") if isinstance(v.get("pins"), dict) else {}).items() if _points([p])}
        images[str(k)] = {"file": _text(v.get("file")) if picture(root, _text(v.get("file"))) else "", "pins": pins}
    for h in items("harnesses"):
        t = _text(h.get("type")) or "plain"
        if t not in BUNDLES:
            bad(f"{h['id']}: there is no bundle type called {t}")
            t = "plain"
        pins = [{**{k: _text(p.get(k)) for k in ("color", "from", "to", "a", "b", "gauge", "wire")}, "od": p["od"] if type(p.get("od")) in (int, float) else None, "amps": p["amps"] if type(p.get("amps")) in (int, float) else None, "pair": p.get("pair") is True} for p in (h.get("pins") if isinstance(h.get("pins"), list) else []) if isinstance(p, dict)]
        out["links"].append({"id": h["id"], "label": _text(h.get("label"), 80), "type": t, "note": _text(h.get("note"), 900), "warn": _text(h.get("warn")), "count": _text(h.get("count"), 12), "gauge": _text(h.get("gauge"), 80), "wire": _text(h.get("wire"), 60), "od": h["od"] if type(h.get("od")) in (int, float) else None, "length": _text(h.get("length"), 80), "protection": _text(h.get("protection")), "ends": _names(h.get("ends"))[:2], "colors": [c.upper() for c in _names(h.get("colors")) if c.upper() in COLORS][:12], "pins": pins[:80], "amps": h["amps"] if type(h.get("amps")) in (int, float) else None, "parts": _names(h.get("parts"))})
    extra = d.get("connectors") if isinstance(d.get("connectors"), dict) else {}
    out["devices"] = connectors.devices(d.get("devices"), extra, out["problems"])
    for h in out["links"]:
        connectors.check(h, out["devices"])
    by = {h["id"]: h for h in out["links"]}
    known, boxes, sheets = {h["id"] for h in out["links"]}, {}, []
    for i, s in enumerate((d.get("sheets") if isinstance(d.get("sheets"), list) else [])[:20]):
        if not isinstance(s, dict):
            continue
        sh: Dict[str, Any] = {"title": _text(s.get("title"), 60) or f"Sheet {i + 1}", "boxes": [], "runs": [], "wires": []}
        at: Dict[str, Any] = {}
        for b in _list(s.get("boxes")):
            r = b.get("at") if isinstance(b, dict) else None
            if not isinstance(r, list) or len(r) != 4 or not all(type(x) in (int, float) for x in r) or not _text(b.get("id")):
                bad(f"{sh['title']}: a box needs an id and at: [x, y, width, height]")
                continue
            if _text(b.get("image")) and b["image"] not in images:
                bad(f"{b['id']}: there is no picture called {b['image']}")
            tx = b.get("text") if isinstance(b.get("text"), list) and len(b["text"]) == 3 and _points([b["text"][:2]]) else None
            box = {"id": _text(b["id"], 60), "image": _text(b.get("image")), "device": _text(b.get("device")) or _text(b.get("image")), "at": r, "label": _text(b.get("label"), 80) or _text(b["id"], 60), "note": _text(b.get("note")), "text": tx, "parts": _names(b.get("parts"))}
            at[box["id"]] = box
            sh["boxes"].append(box)
            boxes.setdefault(box["id"], {"id": box["id"], "label": box["label"], "note": box["note"], "symbol": "", "count": "", "col": None, "parts": box["parts"]})

        def place(to: Any, who: str) -> Any:
            if _points([to]):
                return to
            b, _, pin = _text(to).partition(".")
            if b in at and pin in images.get(at[b]["image"], {}).get("pins", {}):
                return _text(to)
            bad(f"{who}: there is no pin {_text(to) or 'given'} on {sh['title']}")
            return None

        def end(e: Any, who: str) -> Optional[Dict[str, Any]]:
            if not isinstance(e, dict) or not isinstance(e.get("at"), list) or len(e["at"]) != 3 or not _points([e["at"][:2]]) or e["at"][2] not in ("L", "R", "U", "D"):
                return None
            ws = []
            for w in _list(e.get("wires")):
                to = place(w.get("to"), who) if isinstance(w, dict) else None
                if to is not None:
                    if isinstance(to, str) and out["devices"]:
                        _same(by[who], at, to, _text(w.get("color")).upper(), sh["title"]) if who in by else None
                    ws.append({"to": to, "dir": w.get("dir") if w.get("dir") in ("L", "R", "U", "D") else "", "color": _text(w.get("color")).upper(), "via": _points(w.get("via"))})
            return {"at": e["at"], "wires": ws}

        for kind in ("runs", "wires"):
            for r in _list(s.get(kind)):
                who = _text(r.get("harness")) if isinstance(r, dict) else ""
                path = _points(r.get("trunk" if kind == "runs" else "path")) if who else []
                if who not in known or len(path) < 2:
                    bad(f"{sh['title']}: {who or 'a run'} needs a harness from the list and a path of two or more points")
                    continue
                sh[kind].append({"harness": who, "trunk": path, "a": end(r.get("a"), who), "b": end(r.get("b"), who), "leads": _text(r.get("leads"), 60)} if kind == "runs" else {"harness": who, "path": path, "color": _text(r.get("color")).upper(), "leads": _text(r.get("leads"), 60)})
        if not sh["boxes"]:
            bad(f"{sh['title']}: there is nothing to draw yet, add boxes")
        sheets.append(sh)
    if not sheets:
        bad("There is nothing to draw yet: add sheets")
    out.update(images=images, sheets=sheets, nodes=list(boxes.values()))


def load(root: Path) -> List[Dict[str, Any]]:
    d = Path(root).resolve() / DIR
    if not d.is_dir():
        return []
    return sorted((read(Path(root).resolve(), p) for p in sorted(d.glob("*.yaml"))[:60]), key=lambda v: (v["order"], v["title"].lower()))


def write_values(root: Path, vid: str, items: Mapping[str, Mapping[str, Any]], *, uses: Sequence[str], made_by: str = "", headline: Optional[Mapping[str, Any]] = None, method: Optional[Mapping[str, str]] = None, hand: Optional[Sequence[Mapping[str, Any]]] = None) -> Path:
    """For solvers. `items` maps a node or link id to `{"text": "12.1 bar", "state": "ok" | "warn" | "bad"}`.

    `uses` lists every file the numbers depend on, relative to the project. When one changes, the view says so.
    """
    root = Path(root).resolve()
    if wrong := how.problems(method, hand):
        raise ValueError(". ".join(wrong))
    if not ID.fullmatch(vid):
        raise ValueError(f"{vid!r} is not a view id")
    prints = {}
    for rel in uses:
        f = _inside(root, rel)
        if f is None:
            raise FileNotFoundError(f"{rel} is not a file in this project")
        prints[Path(rel).as_posix()] = _sha(f)
    p = root / DIR / f"{vid}.values.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"made_by": made_by, "made_from": prints, "headline": headline, "method": how.clean(method), "hand": how.clean_hand(hand), "items": items}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


_TOKENS = re.compile(r"^:root\{color-scheme:light dark;.*$|^:root\[data-theme=light\].*$", re.M)
KIT = """*{box-sizing:border-box}html{height:100%}body{margin:0;padding:20px 20px 36px;min-height:100%;background:var(--view);color:var(--ink);font:14px/1.45 Inter,Segoe UI,system-ui,sans-serif}
h1{font-size:20px;line-height:1.25;margin:0 0 4px;padding-right:96px}h2{font-size:15px;margin:20px 0 8px}p{margin:0 0 10px;color:var(--ink2);max-width:70ch}
img{max-width:100%;height:auto}
button,select,input,textarea{font:inherit;color:inherit}button,select,input:not([type=range]):not([type=checkbox]){min-height:34px;padding:0 12px;border:1px solid var(--line);border-radius:7px;background:var(--panel)}button:hover{background:var(--raise)}button.main{background:var(--accent);border-color:transparent;color:#fff}
input[type=range],input[type=checkbox]{accent-color:var(--accent)}label{color:var(--ink2)}label output{float:right;color:var(--ink);font-variant-numeric:tabular-nums}label input[type=range]{display:block;width:100%;margin:6px 0 14px}
table{border-collapse:collapse;max-width:100%}th,td{text-align:left;padding:6px 14px 6px 0;border-bottom:1px solid var(--line)}th{color:var(--ink3);font-weight:400}.panel{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:16px 18px;overflow-x:auto}
.big{font-size:20px;font-weight:600}.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}:focus-visible{outline:2px solid var(--accent);outline-offset:1px}"""
# A page talks to the 3D view through `window.veriment`:
#   show([names])            light these parts and fade the rest. show() puts the model back
#   paint({name: '#d62f2f'}) give parts a color each
#   onSelect = (name) => {}  the person clicked a part
#   onModel = (parts) => {}  every part: name, label, bodies, material, process, group, volume_cm3
#   values                   what a solver wrote for this view
BRIDGE = """const _post=(d)=>parent.postMessage(d,'*');window.veriment={onSelect:null,onModel:null,show:(parts)=>_post({veriment:'show',parts:[].concat(parts||[]).map(String)}),paint:(colors)=>_post({veriment:'paint',colors:colors||{}})};
if(self.ResizeObserver)addEventListener('DOMContentLoaded',()=>new ResizeObserver(()=>_post({veriment:'height',height:Math.ceil(document.body.getBoundingClientRect().height)})).observe(document.body));
addEventListener('message',(e)=>{if(e.source!==parent||!e.data)return;if(e.data.veriment==='theme')document.documentElement.dataset.theme=e.data.theme;if(e.data.veriment==='select'&&veriment.onSelect)veriment.onSelect(e.data.part);if(e.data.veriment==='model'&&veriment.onModel)veriment.onModel(e.data.parts)});"""
PAGE_CSP = "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:"


def _cached_asset_text(path: Path, transform: Any = None) -> Tuple[str, Tuple[int, int]]:
    key = f"{path}:{id(transform) if transform else 0}"
    mt, sz = _stat_sig(path)
    with _CACHE_LOCK:
        hit = _ASSET_CACHE.get(key)
        if hit is not None and hit[0] == mt and hit[1] == sz:
            return hit[2], (mt, sz)
    raw = path.read_text(encoding="utf-8")
    val = transform(raw) if transform else raw
    with _CACHE_LOCK:
        _ASSET_CACHE[key] = (mt, sz, val)
    return val, (mt, sz)


def _inline_page_images(body: str, page_file: Path, views_root: Path) -> Tuple[str, List[Tuple[str, int, int]]]:
    """Inline relative local images inside `views/` as data URIs so sandboxed pages render with zero CSP errors."""
    vroot = views_root.resolve()
    left = _PAGE_IMG_MAX_BYTES
    sigs: List[Tuple[str, int, int]] = []

    def put(m: "re.Match[str]") -> str:
        nonlocal left
        raw = unquote(html.unescape(m[3])).split("?", 1)[0]
        if re.match(r"[a-z][a-z0-9+.-]*:|[/\\]", raw, re.IGNORECASE):
            return m[0]
        try:
            cand = (page_file.parent / raw).resolve()
            cand.relative_to(vroot)
        except (OSError, ValueError):
            return m[0]
        mime = _PAGE_IMG_MIMES.get(cand.suffix.lower())
        if not mime or not cand.is_file():
            return m[0]
        mt, sz = _stat_sig(cand)
        if mt < 0 or sz < 0 or sz > left:
            return m[0]
        key = str(cand)
        b64: Optional[str] = None
        with _CACHE_LOCK:
            hit = _IMG_B64_CACHE.get(key)
            if hit is not None and hit[0] == mt and hit[1] == sz:
                b64 = hit[2]
        if b64 is None:
            try:
                data = cand.read_bytes()
            except OSError:
                return m[0]
            if len(data) > left:
                return m[0]
            b64 = base64.b64encode(data).decode("ascii")
            with _CACHE_LOCK:
                if len(_IMG_B64_CACHE) >= 128:
                    _IMG_B64_CACHE.clear()
                _IMG_B64_CACHE[key] = (mt, sz, b64)
        left -= sz
        sigs.append((key, mt, sz))
        return f"{m[1]}{m[2]}data:{mime};base64,{b64}{m[2]}"

    return _PAGE_IMG_SRC.sub(put, body), sigs


def page_html_with_etag(root: Path, vid: str) -> Optional[Tuple[str, str]]:
    """Like `page_html`, returning `(html, etag)` with cached workbench tokens/method.js."""
    root = Path(root).resolve()
    v = read_one(root, vid) or {}
    f = _inside(root / DIR, v["page"]) if v.get("page") else None
    if f is None:
        return None
    wb_path = Path(__file__).with_name("workbench.html")
    tokens, wb_sig = _cached_asset_text(wb_path, lambda s: "\n".join(_TOKENS.findall(s)))
    data = json.dumps({**(v.get("values") or {}), "method": v.get("method"), "hand": v.get("hand")}).replace("<", "\\u003c")
    block = ""
    mjs_sig = (0, 0)
    if v.get("method") or v.get("hand"):
        mjs_path = Path(__file__).with_name("assets") / "method.js"
        mjs, mjs_sig = _cached_asset_text(mjs_path)
        block = f"<script>{mjs}addEventListener('DOMContentLoaded',()=>{{const m=VMMethod.make(veriment.values);if(m)(document.querySelector('[data-method]')||document.body).append(m)}});</script>"
    card = "body{padding:16px 18px;min-height:0;background:transparent}html{background:transparent}h1{padding-right:0}" if v.get("layout") == "card" else ""
    head = f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><style>{tokens}\n{KIT}{card}</style><script>{BRIDGE}window.veriment.values={data};</script>{block}</head>"
    body = re.sub(r"(?is)^\s*<!doctype[^>]*>", "", f.read_text(encoding="utf-8", errors="replace"))
    body, img_sigs = _inline_page_images(body, f, root / DIR)
    img_part = ";".join(f"{p}:{mt}:{sz}" for p, mt, sz in img_sigs)
    etag_src = f"{v.get('stamp','')}:{wb_sig[0]}:{wb_sig[1]}:{mjs_sig[0]}:{mjs_sig[1]}:{img_part}"
    etag = f'"{hashlib.sha256(etag_src.encode()).hexdigest()[:16]}"'
    return head + body, etag


def page_html(root: Path, vid: str) -> Optional[str]:
    """A page view with the workbench's colors, controls and `window.veriment` put in front of its own code."""
    got = page_html_with_etag(root, vid)
    return got[0] if got is not None else None


STARTER = {
    "diagram": "nodes:\n  - {id: a, label: First box, col: 1}\n  - {id: b, label: Second box, col: 2}\nlinks:\n  - {id: L1, from: a, to: b, colors: [BLU], note: What runs between them}\n",
    "page": "page: {vid}.html\n",
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-view", description="Add tabs to this project's workbench, and check them.")
    ap.add_argument("--project", default=".", help="project folder (default: here)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="Start a view")
    n.add_argument("id")
    n.add_argument("--title", required=True)
    n.add_argument("--area", required=True, help="line of work, such as Mechanical, Electrical or Propulsion")
    n.add_argument("--kind", choices=KINDS, default="diagram")
    n.add_argument("--folder", default="", help="where it goes. What does it answer? requirements, blockout, design, analysis, build, or one of the project's own")
    sub.add_parser("list", help="List this project's views")
    sub.add_parser("check", help="List what is wrong with them. Exit code 1 if anything is")
    a = ap.parse_args(argv)
    root = Path(a.project).resolve()
    if a.cmd == "new":
        p = root / DIR / f"{a.id}.yaml"
        if not ID.fullmatch(a.id):
            print("error: use lower-case letters, digits and hyphens in the id", file=sys.stderr)
            return 2
        if p.exists():
            print(f"error: {p.name} already exists", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        from env_core import folders

        names = [f["id"] for f in folders.layout(root)]
        if a.folder and a.folder not in names:
            print(f"error: there is no folder called {a.folder!r}. Use {', '.join(names)}, or add one with env-folders new", file=sys.stderr)
            return 2
        head = yaml.safe_dump({"title": a.title, "area": a.area, **({"folder": a.folder} if a.folder else {}), "kind": a.kind, "summary": "Say in one sentence what this shows."}, sort_keys=False, allow_unicode=True)
        p.write_text(head + STARTER.get(a.kind, "").replace("{vid}", a.id), encoding="utf-8")
        page = p.with_suffix(".html")
        if a.kind == "page" and not page.exists():
            page.write_text("<body><h1>Lead with the answer</h1><p>Then the controls. The workbench's colors and controls are already here.</p></body>\n", encoding="utf-8")
        print(p.relative_to(root).as_posix())
        return 0
    found = load(root)
    for v in found:
        if a.cmd == "list":
            print(f"{v['id']:20} {v['kind']:8} {v['area']}: {v['title']}")
        for x in v["problems"]:
            print(f"{v['id']}: {x}")
        if (v.get("values") or {}).get("items") and not v.get("method"):
            print(f"{v['id']}: {how.MISSING}")
        if (v.get("values") or {}).get("old"):
            print(f"{v['id']}: its numbers are out of date, because these changed: {', '.join(v['values']['old'])}")
    return 1 if a.cmd == "check" and any(v["problems"] for v in found) else 0


if __name__ == "__main__":
    raise SystemExit(main())
