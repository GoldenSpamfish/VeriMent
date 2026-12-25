"""Views a project adds to the workbench: a wiring or fluid diagram, a calculator, anything its agents need (`env-view`).

A view is one file, `views/<id>.yaml`, kept in the project's repo. The best kind is a `diagram`: say what the boxes and
lines are, and the workbench draws them in its own style, in light and dark, with search, selection and links to the 3D
model. When boxes and lines can't show it, a `page` view brings its own HTML, which gets the workbench's colors and controls.

    title: Fluid system
    area: Propulsion            # the line of work, so people can show only theirs
    kind: diagram               # or page
    tab: fluid                  # optional. Views with the same tab share it. "wiring" is the built-in Wiring tab
    order: 20                   # optional. Lower comes first
    summary: One sentence that says what this shows.
    nodes:
      - {id: tank, label: Water tank, symbol: tank, note: 5 L, col: 1, parts: [Tank_Shell]}
    links:
      - {id: L1, from: tank, to: valve, label: Feed line, colors: [BLU], note: 3/8 in tube, parts: [Tube_Feed]}
    page: injector.html         # for kind: page. A file beside this one
    layout: card                # for kind: page. card floats over the 3D model (the default), full takes the whole tab

`parts` are CAD body names. A solver keeps its numbers out of the drawing: it calls `write_values`, which makes
`views/<id>.values.json` with fingerprints of the files it read, so the page can say when a number is out of date.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence

import yaml

DIR = "views"
KINDS = ("diagram", "page")
SYMBOLS = ("board", "supply", "motor", "sensor", "switch", "heater", "fan", "camera", "tank", "valve", "regulator", "relief", "check", "filter", "pump", "nozzle", "connector")
COLORS = ("RED", "ORG", "YLW", "GRN", "BLU", "VIO", "BRN", "BLK", "WHT", "GRY", "PNK", "PE")
WHOLE = "Whole project"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MAX_ITEMS = 400


def _text(v: Any, most: int = 400) -> str:
    return "" if v is None or isinstance(v, (dict, list)) else str(v).strip()[:most]


def _names(v: Any) -> List[str]:
    return [str(x) for x in v if isinstance(x, (str, int))][:200] if isinstance(v, list) else [v] if isinstance(v, str) else []


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _inside(root: Path, rel: str) -> Optional[Path]:
    """The file `rel` names, or None when it is missing or outside the project."""
    try:
        p = (root / rel).resolve()
        p.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    return p if p.is_file() else None


def _values(root: Path, vid: str) -> Dict[str, Any]:
    p = _inside(root, f"{DIR}/{vid}.values.json")
    if p is None:
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"problem": f"{p.name} can't be read"}
    if not isinstance(d, dict):
        return {"problem": f"{p.name} can't be read"}
    old = [rel for rel, sha in (d.get("made_from") or {}).items() if (f := _inside(root, str(rel))) is None or _sha(f) != sha]
    return {"items": d.get("items") if isinstance(d.get("items"), dict) else {}, "headline": d.get("headline") if isinstance(d.get("headline"), dict) else None, "made_by": _text(d.get("made_by")), "old": old}


def read(root: Path, path: Path) -> Dict[str, Any]:
    """One view, checked. Problems are listed for the page to show, and what is usable is still drawn."""
    vid = path.stem
    out: Dict[str, Any] = {"id": vid, "title": vid.replace("-", " ").capitalize(), "area": WHOLE, "kind": "diagram", "tab": vid, "order": 50, "summary": "", "nodes": [], "links": [], "problems": []}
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
    for k in ("title", "area", "summary", "source"):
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
    else:
        page = _inside(root / DIR, _text(d.get("page")) or f"{vid}.html")
        if page is None or page.suffix.lower() not in (".html", ".htm"):
            bad("The page file is missing. It has to be an HTML file in the views folder")
        else:
            out["page"] = page.name
            stamp.update(page.read_bytes())
    vals = _values(root, vid)
    if vals.get("problem"):
        bad(vals["problem"])
    out["values"] = vals
    stamp.update(json.dumps([vals.get("items"), vals.get("headline")], sort_keys=True).encode())
    return {**out, "stamp": stamp.hexdigest()[:16]}


def load(root: Path) -> List[Dict[str, Any]]:
    d = Path(root).resolve() / DIR
    if not d.is_dir():
        return []
    return sorted((read(Path(root).resolve(), p) for p in sorted(d.glob("*.yaml"))[:60]), key=lambda v: (v["order"], v["title"].lower()))


def write_values(root: Path, vid: str, items: Mapping[str, Mapping[str, Any]], *, uses: Sequence[str], made_by: str = "", headline: Optional[Mapping[str, Any]] = None) -> Path:
    """For solvers. `items` maps a node or link id to `{"text": "12.1 bar", "state": "ok" | "warn" | "bad"}`.

    `uses` lists every file the numbers depend on, relative to the project. When one changes, the view says so.
    """
    root = Path(root).resolve()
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
    p.write_text(json.dumps({"made_by": made_by, "made_from": prints, "headline": headline, "items": items}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


_TOKENS = re.compile(r"^:root\{color-scheme:light dark;.*$|^:root\[data-theme=light\].*$", re.M)
KIT = """*{box-sizing:border-box}html{height:100%}body{margin:0;padding:20px;min-height:100%;background:var(--view);color:var(--ink);font:14px/1.45 Inter,Segoe UI,system-ui,sans-serif}
h1{font-size:20px;line-height:1.25;margin:0 0 4px}h2{font-size:15px;margin:20px 0 8px}p{margin:0 0 10px;color:var(--ink2);max-width:70ch}
button,select,input,textarea{font:inherit;color:inherit}button,select,input:not([type=range]):not([type=checkbox]){min-height:34px;padding:0 12px;border:1px solid var(--line);border-radius:7px;background:var(--panel)}button:hover{background:var(--raise)}button.main{background:var(--accent);border-color:transparent;color:#fff}
input[type=range],input[type=checkbox]{accent-color:var(--accent)}label{color:var(--ink2)}label output{float:right;color:var(--ink);font-variant-numeric:tabular-nums}label input[type=range]{display:block;width:100%;margin:6px 0 14px}
table{border-collapse:collapse}th,td{text-align:left;padding:6px 14px 6px 0;border-bottom:1px solid var(--line)}th{color:var(--ink3);font-weight:400}.panel{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:16px 18px}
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


def page_html(root: Path, vid: str) -> Optional[str]:
    """A page view with the workbench's colors, controls and `window.veriment` put in front of its own code."""
    root = Path(root).resolve()
    p = _inside(root, f"{DIR}/{vid}.yaml") if ID.fullmatch(vid) else None
    v = read(root, p) if p else {}
    f = _inside(root / DIR, v["page"]) if v.get("page") else None
    if f is None:
        return None
    tokens = "\n".join(_TOKENS.findall((Path(__file__).with_name("workbench.html")).read_text(encoding="utf-8")))
    data = json.dumps(v.get("values") or {}).replace("<", "\\u003c")
    card = "body{padding:16px 18px;min-height:0;background:transparent}html{background:transparent}h1{padding-right:0}" if v.get("layout") == "card" else ""
    head = f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><style>{tokens}\n{KIT}{card}</style><script>{BRIDGE}window.veriment.values={data};</script></head>"
    return head + re.sub(r"(?is)^\s*<!doctype[^>]*>", "", f.read_text(encoding="utf-8", errors="replace"))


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
        head = yaml.safe_dump({"title": a.title, "area": a.area, "kind": a.kind, "summary": "Say in one sentence what this shows."}, sort_keys=False, allow_unicode=True)
        p.write_text(head + STARTER[a.kind].replace("{vid}", a.id), encoding="utf-8")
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
        if (v.get("values") or {}).get("old"):
            print(f"{v['id']}: its numbers are out of date, because these changed: {', '.join(v['values']['old'])}")
    return 1 if a.cmd == "check" and any(v["problems"] for v in found) else 0


if __name__ == "__main__":
    raise SystemExit(main())
