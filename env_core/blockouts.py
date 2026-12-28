"""Rough options for the design, side by side and scored against the requirements (`env-blockout`).

One file for each option, `blockouts/<id>.yaml`. Its CAD sits beside it. Keep it rough: boxes and cylinders at the real outer
sizes of the real parts, enough to see the layout, and no fillets or screws.

    title: Belt drive on two rails
    idea: One motor at the end pulls the carriage. Light and fast, but the belt stretches.
    model: blockouts/belt.sc          # .sc or .step. It opens in 3D
    picture: blockouts/belt.webp      # instead, when there is no CAD yet
    numbers:                          # by requirement id. A word such as unknown is fine, and shows as a gap
      travel: 620
      moving_mass: {value: 0.8, how: rail and motor data sheets}
    good: [Quiet, Cheap]
    bad: [Belt needs tensioning]
    shapes:                           # rough CAD the quick way. env-blockout draw writes the .sc from it. Sizes in mm
      - {name: Rail, box: [700, 20, 20], at: [0, 0, 0], color: "#9aa3ad"}            # at: its lowest corner
      - {name: Motor, cylinder: [42, 40], at: [20, 10, 20], axis: Z}                 # across, long. at: the middle of its base
    state: open                       # open, picked or dropped. The person picks, in the workbench
    because: ''                       # why it was picked or dropped
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence
import uuid

import yaml

from env_core import goals

DIR = "blockouts"
STATES = ("open", "picked", "dropped")
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def _list(v: Any) -> List[str]:
    return [str(x).strip() for x in v if str(x).strip()][:8] if isinstance(v, list) else [str(v).strip()] if v else []


def _file(root: Path, rel: Any, kinds: Sequence[str]) -> str:
    if not isinstance(rel, str) or not rel.lower().endswith(tuple(kinds)):
        return ""
    p = (root / rel).resolve()
    return p.relative_to(root).as_posix() if p.is_relative_to(root) and p.is_file() else ""


def _meets(op: str, v: float, limit: float) -> bool:
    return v >= limit if op == ">=" else v <= limit if op == "<=" else abs(v - limit) <= 1e-9 * max(1.0, abs(limit))


def read(root: Path, path: Path, wanted: Sequence[Mapping[str, Any]], push: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    out: Dict[str, Any] = {"id": path.stem, "title": path.stem.replace("-", " ").capitalize(), "idea": "", "model": "", "picture": "", "good": [], "bad": [], "state": "open", "because": "", "scores": {}, "problems": []}
    try:
        d = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(d, dict):
            raise ValueError("it isn't a list of fields")
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        return {**out, "problems": [f"{path.name} can't be read: {str(exc).splitlines()[0]}"]}
    out.update(title=str(d.get("title") or out["title"]), idea=str(d.get("idea") or "").strip(), good=_list(d.get("good")), bad=_list(d.get("bad")), because=str(d.get("because") or "").strip())
    state = str(d.get("state") or "open")
    out["state"] = state if state in STATES else "open"
    bad = out["problems"].append
    if state not in STATES:
        bad(f"state is {state!r}. Use open, picked or dropped")
    out["model"] = _file(root, d.get("model"), (".sc", ".step", ".stp"))
    out["picture"] = _file(root, d.get("picture"), (".webp", ".png", ".jpg", ".jpeg"))
    for k in ("model", "picture"):
        if d.get(k) and not out[k]:
            bad(f"{d[k]} isn't there")
    nums = d.get("numbers") if isinstance(d.get("numbers"), dict) else {}
    ids = {r["id"]: r for r in [*wanted, *push]}
    for k in nums:
        if k not in ids:
            bad(f"{k} isn't a requirement. Run env-goals list for the ids")
    for rid, r in ids.items():
        raw = nums.get(rid)
        how = str(raw.get("how") or "") if isinstance(raw, dict) else ""
        v = goals.number(raw.get("value") if isinstance(raw, dict) else raw)
        limit = r.get("value")
        out["scores"][rid] = {"value": v, "how": how, "ok": _meets(r["op"], v, limit) if v is not None and limit is not None and "op" in r else None}
    return out


def load(root: Path, g: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Every option, and the requirements they are compared on. The picked one comes first. Requirements in words aren't scored."""
    root = Path(root).resolve()
    if g is None:
        g = goals.load(root)
    rows = [r for r in g["rows"] if r["value"] is not None]
    found = [read(root, p, rows, g["push"]) for p in sorted((root / DIR).glob("*.yaml"))]
    found.sort(key=lambda b: ("picked", "open", "dropped").index(b["state"]))
    return {"rows": rows, "push": g["push"], "options": found}


def models(root: Path) -> List[Dict[str, Any]]:
    """The CAD of each option, in the form `cad_model.find_models` uses, so the workbench can draw it."""
    from env_core.live_viewer import _sanitize_id

    root = Path(root).resolve()
    out: List[Dict[str, Any]] = []
    if not (root / DIR).is_dir():
        return out
    for b in load(root)["options"]:
        if b["model"] and not any(m["rel_path"] == b["model"] for m in out):
            out.append({"id": _sanitize_id(f"cad_blockout_{b['id']}", "cad_model"), "path": root / b["model"], "rel_path": b["model"], "blockout": b["id"]})
    return out


def _put(path: Path, **new: str) -> None:
    """Change simple top-level fields and keep the rest of the file, comments included."""
    lines = path.read_text(encoding="utf-8").splitlines()
    for k, v in new.items():
        val = str(v)
        encoded = val if (val and val.isalnum() and val.lower() not in ("true", "false", "null", "yes", "no", "on", "off")) else json.dumps(val, ensure_ascii=False)
        line = f"{k}: {encoded}"
        # Find top-level key at column 0 (ignoring lines inside block scalars of earlier keys)
        at = None
        i = 0
        key_pat = re.compile(rf"^{re.escape(k)}\s*:")
        while i < len(lines):
            l = lines[i]
            if not l or l[0].isspace() or l[0] == "#":
                i += 1
                continue
            if key_pat.match(l):
                at = i
                break
            # Skip any indented block lines belonging to another top-level key
            i += 1
            while i < len(lines):
                ln = lines[i]
                if not ln.strip():
                    nxt = i + 1
                    while nxt < len(lines) and not lines[nxt].strip():
                        nxt += 1
                    if nxt < len(lines) and lines[nxt][:1].isspace():
                        i = nxt
                        continue
                    break
                if ln[:1].isspace():
                    i += 1
                    continue
                break
        if at is None:
            lines.append(line)
        else:
            end = at + 1
            while end < len(lines):
                ln = lines[end]
                if not ln.strip():
                    nxt = end + 1
                    while nxt < len(lines) and not lines[nxt].strip():
                        nxt += 1
                    if nxt < len(lines) and lines[nxt][:1].isspace():
                        end = nxt + 1
                        continue
                    break
                if ln[:1].isspace():
                    end += 1
                    continue
                break
            lines[at:end] = [line]
    text = "\n".join(lines) + "\n"
    yaml.safe_load(text)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        last_exc: Optional[OSError] = None
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.005 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def decide(root: Path, bid: str, state: str, because: str = "") -> Dict[str, Any]:
    """Pick, drop or reopen an option. Picking one reopens whatever was picked before; it isn't dropped for you."""
    root = Path(root).resolve()
    if state not in STATES:
        raise ValueError("Use open, picked or dropped")
    p = root / DIR / f"{bid}.yaml"
    if not ID.fullmatch(bid or "") or not p.is_file():
        raise ValueError(f"There is no blockout called {bid!r}")
    if state == "picked":
        for b in load(root)["options"]:
            if b["state"] == "picked" and b["id"] != bid:
                _put(root / DIR / f"{b['id']}.yaml", state="open")
    _put(p, state=state, because=because.strip())
    return load(root)


def commands(shapes: Any) -> List[Dict[str, Any]]:
    """The SolidCraft steps for a list of boxes and cylinders."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for i, s in enumerate(shapes if isinstance(shapes, list) else []):
        name = str((s or {}).get("name") or f"Shape {i + 1}") if isinstance(s, dict) else ""
        size = [goals.number(x) for x in (s.get("box") or s.get("cylinder") or [])] if name else []
        at = [goals.number(x) for x in (s.get("at") or [0, 0, 0])] if name else []
        want = 3 if name and "box" in s else 2
        if not name or len(size) != want or len(at) != 3 or any(x is None for x in size + at) or min(x or 0 for x in size) <= 0:
            raise ValueError(f"Shape {i + 1} needs a name, box: [x, y, z] or cylinder: [across, long], and at: [x, y, z]")
        if name in seen:
            raise ValueError(f"Two shapes are called {name}")
        seen.add(name)
        if want == 3:
            out.append({"command": "solid.box", "params": {"length": size[0], "width": size[1], "height": size[2], "corner": at, "operation": "new", "name": name}})
        else:
            axis = str(s.get("axis") or "Z").upper()
            if axis not in ("X", "Y", "Z"):
                raise ValueError(f"{name}: axis is X, Y or Z")
            out.append({"command": "solid.cylinder", "params": {"diameter": size[0], "height": size[1], "base": at, "axis": axis, "operation": "new", "name": name}})
    if not out:
        raise ValueError("There are no shapes. List some under shapes: in the blockout's file")
    return out


def draw(root: Path, bid: str) -> Path:
    """Write the option's rough CAD from its `shapes`."""
    from env_core.stl_cache import find_solidcraft_cli

    root = Path(root).resolve()
    p = root / DIR / f"{bid}.yaml"
    if not ID.fullmatch(bid or "") or not p.is_file():
        raise ValueError(f"There is no blockout called {bid!r}")
    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    steps = commands(d.get("shapes"))
    cli = find_solidcraft_cli()
    if not cli:
        raise ValueError("SolidCraft isn't installed here. Run scripts/setup_cloud.sh, or point model: at a STEP file")
    out = p.with_suffix(".sc")
    names = [c["params"]["name"] for c in steps]
    paint = [(n, s["color"]) for s, n in zip(d["shapes"], names) if isinstance(s, dict) and s.get("color")]
    steps += [{"command": "body.rename", "params": {"body": f"Body{i + 1}", "name": n}} for i, n in enumerate(names)]
    steps += [{"command": "appearance.assign", "params": {"bodies": [n], "color": str(col)}} for n, col in paint]
    with tempfile.TemporaryDirectory() as t:
        f = Path(t) / "steps.json"
        f.write_text(json.dumps(steps), encoding="utf-8")
        run = subprocess.run([str(cli), "run", str(f), "--save", str(out), "--quiet"], capture_output=True, text=True, timeout=180)
    if run.returncode or not out.is_file():
        raise ValueError(f"SolidCraft couldn't draw it: {(run.stderr or run.stdout).strip()[-300:]}")
    if d.get("model") != f"{DIR}/{out.name}":
        _put(p, model=f"{DIR}/{out.name}")
    return out


def new(root: Path, bid: str, title: str, idea: str = "", model: str = "") -> Path:
    root = Path(root).resolve()
    if not ID.fullmatch(bid):
        raise ValueError("Use lower-case letters, digits and hyphens in the id")
    p = root / DIR / f"{bid}.yaml"
    if p.exists():
        raise ValueError(f"{p.name} already exists")
    p.parent.mkdir(parents=True, exist_ok=True)
    g = goals.load(root)
    rows = [r for r in g["rows"] if r["value"] is not None]
    text = yaml.safe_dump({"title": title, "idea": idea, "model": model or f"{DIR}/{bid}.sc"}, sort_keys=False, allow_unicode=True, width=9999)
    text += "numbers:\n" + "".join(f"  {r['id']}: unknown   # {r['name']}, {goals.show(r)}\n" for r in rows) + "".join(f"  {t['id']}: unknown   # {t['name']}, the {t['way']} the better\n" for t in g["push"]) if rows or g["push"] else "numbers: {}\n"
    p.write_text(text + "good: []\nbad: []\nstate: open\n", encoding="utf-8")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    from env_core import folders

    ap = argparse.ArgumentParser(prog="env-blockout", description="Rough options, compared against the requirements.")
    ap.add_argument("--project", default=".", help="project folder (default: here)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="Start one, with a line for each requirement")
    n.add_argument("id")
    n.add_argument("--title", required=True)
    n.add_argument("--idea", default="", help="how it works and its main trade-off, in a sentence or two")
    n.add_argument("--model", default="")
    sub.add_parser("list", help="Compare them")
    k = sub.add_parser("draw", help="Write its rough CAD from the shapes in its file")
    k.add_argument("id")
    k = sub.add_parser("pick", help="Record the one the person picked. Only with their own words")
    k.add_argument("id")
    k.add_argument("--they-said", required=True, metavar="WORDS")
    k = sub.add_parser("drop", help="Set one aside and say why. It stays in the project")
    k.add_argument("id")
    k.add_argument("--because", required=True)
    a = ap.parse_args(argv)
    root = Path(a.project).resolve()
    try:
        if a.cmd == "new":
            print(new(root, a.id, a.title, a.idea, a.model).relative_to(root).as_posix())
            return 0
        if a.cmd == "draw":
            print(draw(root, a.id).relative_to(root).as_posix())
            return 0
        d = decide(root, a.id, "picked", a.they_said) if a.cmd == "pick" else decide(root, a.id, "dropped", a.because) if a.cmd == "drop" else load(root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for b in d["options"]:
        print(f"{b['id']:20} {b['title']}  [{b['state']}]")
        for r in d["rows"]:
            s = b["scores"][r["id"]]
            print(f"    {r['name']}: {'no number yet' if s['value'] is None else format(s['value'], 'g') + ' ' + r['unit']}  ({goals.show(r)}){'' if s['ok'] is None else '  ok' if s['ok'] else '  MISSES IT'}")
        for x in b["problems"]:
            print(f"    problem: {x}")
    folders.print_next(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
