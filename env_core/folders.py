"""Folders for a project's tabs and files, in the order the work happens (`env-folders`).

Every project has five. Each has a color, a rule for what goes in it, and a short list that says when it is done:

    Requirements   Blockout   Design   Analysis   Build

A project can rename or recolor them and add its own. Then it has a `folders.yaml`, which people change by clicking in the
workbench and agents change with `env-folders`. A project without one uses the five as they are here.

    - {id: requirements, name: Requirements, color: violet, tabs: [goals]}
    - {id: gripper, name: Gripper, color: rose, for: Everything about the gripper, files: [cad/gripper/], tabs: ["view:grip-force"]}

A tab is in one folder. `tabs` places it. Otherwise a view's own `folder:` line does, and otherwise its kind decides.
The guide in docs/FOLDERS.md is written from this file: `env-folders guide > docs/FOLDERS.md`.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence
import uuid

import yaml

from env_core import blockouts, goals

FILE = "folders.yaml"
COLORS = ("violet", "amber", "blue", "teal", "green", "rose", "gray")
SYMBOLS = ("list", "shapes", "cube", "gauge", "wrench", "folder", "chip", "bolt", "drop", "flame", "gear", "star")  # drawn in assets/modes.js
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")

# `ask`: what only the person decides here. `agent`: how the agent works in this folder.
BASE: List[Dict[str, Any]] = [
    {"id": "requirements", "name": "Requirements", "symbol": "list", "color": "violet", "tabs": ["goals", "changes"], "files": ["system.yaml", "requirements/"],
     "for": "What it has to do.",
     "holds": "The goal in one sentence, the requirements, open questions, what was learned from data sheets, and the record of what changed since.",
     "not": "How it works. A motor or a material is a design choice, unless the person insists on it.",
     "ask": "Every number is the person's to agree to, and only they lock them.",
     "agent": "Start here. Talk the idea through first: say it back in your own words, ask what it is for and what would make it a failure, and say what looks hard. Then ask up to three questions at a time with env-goals ask, and say what each answer changes. Add each one with env-goals add, in words if it isn't a number, and name the check that will settle it. One the person didn't give is a guess and stays marked as one. Five to ten requirements are plenty to begin with."},
    {"id": "blockout", "name": "Blockout", "symbol": "shapes", "color": "amber", "tabs": ["blockouts"], "files": ["blockouts/"],
     "for": "Rough options, side by side.",
     "holds": "Two to four different ways to do it, each with rough CAD and an estimate for every requirement.",
     "not": "Fillets, screws, wiring or finished parts. Two sizes of the same idea are one option.",
     "ask": "The person picks. An agent recommends one and says why.",
     "agent": "Start each with env-blockout new. Use boxes at the real outer size of the real parts, and say where each number comes from. Write unknown when you don't know. Keep dropped options, with the reason. If none meets a requirement, go back and say so. Don't bend the requirement."},
    {"id": "design", "name": "Design", "symbol": "cube", "color": "blue", "tabs": ["design", "wiring"], "files": ["cad/", "eda/", "harness/", "firmware/", "parts.yaml", "interfaces.yaml"],
     "for": "The real thing: CAD, boards and wiring.",
     "holds": "The 3D model, circuit boards, wiring, fluid and signal diagrams, materials and firmware.",
     "not": "Results. Anything that answers whether it works goes in Analysis.",
     "ask": "The person decides on anything that changes the picked layout, its cost or its looks.",
     "agent": "Build what was picked. Put the main assembly in system.yaml so it opens in 3D. Settle where parts meet before you detail them."},
    {"id": "analysis", "name": "Analysis", "symbol": "gauge", "color": "teal", "tabs": ["checks"], "files": ["sim/", "fea/", "cfd/", "reports/", "views/"],
     "for": "Does it work, and how do we know?",
     "holds": "Checks, simulations, calculators, charts and test results.",
     "not": "Inputs somebody edits by hand. Those belong with the design.",
     "ask": "The person decides whether a result is good enough and what to test for real.",
     "agent": "Each view answers one question and leads with the answer. Say how it was solved and check it by hand. Record each result with env-reqs --record. When something fails, change the design and check again. If you have tried and it still can't be met, don't loosen the requirement: propose a change with env-goals propose, saying what you tried and what keeping it would take, and carry on with what doesn't depend on it."},
    {"id": "build", "name": "Build", "symbol": "wrench", "color": "green", "tabs": ["build", "make"], "files": ["assembly.yaml", "buying.yaml", "prices.yaml", "make/"],
     "for": "Making it, step by step.",
     "holds": "Assembly steps, shop drawings, cut files, Gerbers and the shopping list.",
     "not": "Design changes. Make those in Design, then write the files again.",
     "ask": "Only the person orders parts or releases a drawing.",
     "agent": "Write the shop files from the CAD with env-make, never by hand. Open each buy link before you mark it checked. Costs are in the BOM tab. env-price lists the lines with no price, and a price needs a source, such as a quote."},
]
BUILT_IN = [t for f in BASE for t in f["tabs"]]
FIXED = {f["id"] for f in BASE}
OLD_GROUPS = {"electrical": "design", "diagrams": "design", "analysis": "analysis"}  # `group:` from before folders


def _read(root: Path) -> List[Dict[str, Any]]:
    try:
        raw = yaml.safe_load((root / FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return []
    return [x for x in raw if isinstance(x, dict) and ID.fullmatch(str(x.get("id") or ""))] if isinstance(raw, list) else []


def _names(v: Any) -> List[str]:
    return [str(x) for x in v if isinstance(x, (str, int))][:80] if isinstance(v, list) else []


def layout(root: Path) -> List[Dict[str, Any]]:
    """The project's folders in order, with the parts it doesn't mention filled in from the five."""
    base = {f["id"]: f for f in BASE}
    mine, out = _read(root), []
    seen = set()
    for f in mine:
        fid = str(f["id"])
        if fid in seen:
            continue
        seen.add(fid)
        b = base.get(fid, {})
        color = str(f.get("color") or b.get("color") or "gray")
        symbol = str(f.get("symbol") or b.get("symbol") or "folder")
        out.append({**b, "id": fid, "name": str(f.get("name") or b.get("name") or fid.replace("-", " ").capitalize())[:32], "color": color if color in COLORS else "gray", "symbol": symbol if symbol in SYMBOLS else "folder", "for": str(f.get("for") or b.get("for") or ""), "files": _names(f.get("files")) or b.get("files", []), "tabs": _names(f.get("tabs")), "own": fid not in FIXED})
    for i, b in enumerate(BASE):  # one the file leaves out goes back where it belongs
        if b["id"] not in seen:
            after = [x["id"] for x in BASE[:i]]
            at = max([n + 1 for n, x in enumerate(out) if x["id"] in after] or [0])
            out.insert(at, {**b, "tabs": [], "own": False})
    placed = {t for f in out for t in f["tabs"]}
    for f in out:
        f["tabs"] = f["tabs"] + [t for t in base.get(f["id"], {}).get("tabs", []) if t not in placed]
    return out


def _wants(v: Mapping[str, Any]) -> str:
    """The folder a view asks for in its own file, as an id."""
    if v.get("folder"):
        return re.sub(r"[^a-z0-9]+", "-", str(v["folder"]).lower()).strip("-")
    g = str(v.get("group") or "")
    if g:
        return OLD_GROUPS.get(g.lower()) or re.sub(r"[^a-z0-9]+", "-", g.lower()).strip("-")
    return "design" if v.get("kind") in ("board", "harness", "diagram") else "analysis"


def place(root: Path, found: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The folders with every view in one of them. A folder only a view asks for is made on the spot."""
    out = layout(root)
    known = {f["id"]: f for f in out}
    placed = {t for f in out for t in f["tabs"]}
    for v in found:
        t = f"view:{v['tab']}"
        if v["tab"] == "wiring" or t in placed:
            continue
        placed.add(t)
        want = _wants(v)
        f = known.get(want) or next((x for x in out if x["name"].lower() == want.replace("-", " ")), None)
        if f is None:
            label = str(v.get("folder") or v.get("group") or want)
            f = {"id": want or "other", "name": label[:32], "color": "gray", "symbol": "folder", "for": "", "files": [], "tabs": [], "own": True}
            known[f["id"]] = f
            out.append(f)
        f["tabs"].append(t)
    return out


def _checks(root: Path) -> Dict[str, int]:
    """How many of the project's checks ran, failed, and never ran."""
    from env_core import workbench_modes

    d = workbench_modes.checks(root, [])
    n = d["requirements"]["count"]
    says = ", ".join(f"{n[k]} {t}" for k, t in (("failed", "not met"), ("failed_paper", "missed on paper"), ("paper", "only on paper"), ("not_checked", "not checked"), ("open", "not decided")) if n[k])
    return {"left": says, "met": d["requirements"]["total"] > 0 and not says, "ran": len(d["checks"]), "failed": sum(1 for c in d["checks"] if c["status"] == "FAIL"), "never": len(d["never"])}


def _n(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def progress(root: Path, g: Optional[Mapping[str, Any]] = None, b: Optional[Mapping[str, Any]] = None) -> Dict[str, List[Dict[str, Any]]]:
    """For each of the five: what has to be true before moving on, and whether it is."""
    from env_core import cad_model

    root = Path(root).resolve()
    if g is None:
        g = goals.load(root)
    if b is None:
        b = blockouts.load(root, g=g)
    live = [o for o in b["options"] if o["state"] != "dropped"]
    ids = [r["id"] for r in b["rows"]]
    gaps = sum(1 for o in live for i in ids if o["scores"].get(i, {}).get("value") is None)
    guesses = sum(1 for r in g["rows"] if not r["agreed"] and not r["open"])
    undecided = sum(1 for r in g["rows"] if r["open"])
    waiting = sum(1 for q in g["questions"] if not q["answer"])
    picked = next((o for o in live if o["state"] == "picked"), None)
    main = cad_model.find_models(root)
    c = _checks(root)
    row = lambda text, ok, left="": {"text": text, "ok": bool(ok), "left": "" if ok else left}
    changed = g["lock"]["changed"]
    return {
        "requirements": [
            row("The goal is written down", g["about"], "Say in a sentence what it does"),
            row("There are requirements", g["rows"], "Add the first few"),
            row("The person agreed to every one", g["rows"] and not guesses and not undecided, "; ".join(x for x in (f"{guesses} still a guess" if guesses else "", f"{undecided} not decided" if undecided else "") if x) or "Nothing to agree to yet"),
            row("No questions are waiting", not waiting, f"{_n(waiting, 'question')} waiting for the person"),
            row("The requirements are locked", g["lock"]["locked"] and not changed, f"Changed since they were locked: {', '.join(changed[:3])}" if changed else "Lock them in the Requirements tab"),
        ],
        "blockout": [
            row("There are options to compare", len(b["options"]) >= 2, "Make at least two that work differently" if not b["options"] else "Make one more that works differently"),
            row("Every option has a number for every requirement", live and ids and not gaps, f"{_n(gaps, 'number')} missing" if gaps else "Needs options and requirements"),
            row("The person picked one", picked, "Pick one in the Blockout tab"),
        ],
        "design": [
            row("The main assembly opens in 3D", main, "Name it under mechanical in system.yaml"),
            row("Parts have materials", (root / "parts.yaml").is_file(), "Write parts.yaml"),
        ],
        "analysis": [
            row("Every check has run", c["ran"] and not c["never"], f"{c['never']} never ran" if c["ran"] else "Run env-grade system.yaml"),
            row("Nothing failed", c["ran"] and not c["failed"], f"{_n(c['failed'], 'check')} failed" if c["ran"] else "Nothing has been checked"),
            row("Every requirement is met", c["met"], c["left"] or "There are no requirements yet"),
        ],
        "build": [
            row("There are assembly steps", (root / "assembly.yaml").is_file(), "Write assembly.yaml"),
            row("The shop files are written", (root / "make").is_dir() and any((root / "make").iterdir()), "Run env-make"),
        ],
    }


def following(d: Mapping[str, Any], g: Mapping[str, Any], b: Mapping[str, Any]) -> Dict[str, str]:
    """The one next step, and whose turn it is: `you` is the person, `ai` their agent, `done` nobody. `d` is what load() has."""
    by = {f["id"]: f for f in d["folders"]}
    ok = lambda fid: [s["ok"] for s in by[fid]["steps"]]
    late = d["at"] in ("design", "analysis", "build")
    turn = lambda who, text, go, ask="": {"who": who, "text": text, "go": go, "ask": ask}
    wait = [c for c in g["changes"] if c["state"] == "waiting"]
    if wait:
        return turn("you", "Your AI wants to change a requirement" if len(wait) == 1 else f"Your AI wants to change {len(wait)} requirements", "goals")
    n = sum(1 for q in g["questions"] if not q["answer"])
    if n:
        return turn("you", f"Answer {_n(n, 'question')} from your AI", "goals")
    if not g["about"] and not late:
        return turn("you", "Say what you're making", "goals")
    if not g["rows"]:
        return turn("ai", "Talk the idea through and agree on what it has to do", "goals", "Let's talk my idea through. Say it back to me, ask what you need to know, and suggest the first requirements with env-goals.")
    if not all(ok("requirements")):
        if not g["about"]:
            return turn("you", "Say what you're making", "goals")
        n = sum(1 for r in g["rows"] if not r["agreed"])
        return turn("you", f"Check {_n(n, 'requirement')} your AI suggested" if n else "Lock the requirements when they're right", "goals")
    if not late or b["options"]:
        s = ok("blockout")
        if not (s[0] and s[1]):
            return turn("ai", "Rough out two to four options", "blockouts", "Make two to four blockouts that work in different ways, with rough CAD and an estimate for every requirement. Use env-blockout. Then recommend one and say why.")
        if not s[2]:
            return turn("you", "Pick a blockout", "blockouts")
    if not ok("design")[0]:
        return turn("ai", "Build the picked option in CAD", "design", "Build the blockout I picked as real CAD, and show me when the layout stands.")
    c = by["analysis"]["steps"]
    if not all(s["ok"] for s in c) or not ok("design")[1]:
        left = "; ".join(s["left"] for s in [by["design"]["steps"][1], *c] if not s["ok"])
        return turn("ai", "Improve the design until every requirement is met", "checks", f"Keep improving the design until every requirement is met and every check passes. Still open: {left}. If a requirement can't be met, propose a change with env-goals propose and I'll decide.")
    if not all(ok("build")):
        return turn("ai", "Write the assembly steps and shop files", "build", "The design is done. Write the assembly steps and the shop files.")
    return turn("done", "Finished. Every requirement is met", "checks")


def print_next(root: Path) -> None:
    """The last line of the planning commands, so an agent sees the next step in a long chat too."""
    n = load(root)["next"]
    print({"you": f"Next, the person's turn: {n['text']}. Ask them, don't answer for them.", "ai": f"Next, your turn: {n['text']}.", "done": f"{n['text']}."}[n["who"]])


def load(root: Path, found: Optional[Sequence[Mapping[str, Any]]] = None) -> Dict[str, Any]:
    """What the workbench's top bar shows. `at` is where the work is: the furthest folder that has begun, or the one after it once that is done."""
    from env_core import views

    root = Path(root).resolve()
    out = place(root, views.load(root) if found is None else found)
    g = goals.load(root)
    b = blockouts.load(root, g=g)
    todo = progress(root, g=g, b=b)
    for f in out:
        f["steps"] = todo.get(f["id"], [])
        f["done"] = bool(f["steps"]) and all(s["ok"] for s in f["steps"])
        f.pop("agent", None)
    order = [f for f in out if f["steps"]]
    begun = max([i for i, f in enumerate(order) if any(s["ok"] for s in f["steps"])] or [0])  # the furthest one with something in it
    at = order[begun + 1 if order[begun]["done"] and begun + 1 < len(order) else begun]["id"]
    d = {"folders": out, "at": at, "colors": list(COLORS), "symbols": list(SYMBOLS)}
    return {**d, "next": following(d, g, b)}


def _save(root: Path, fs: Sequence[Mapping[str, Any]]) -> None:
    base = {f["id"]: f for f in BASE}
    rows = []
    for f in fs:
        b = base.get(f["id"], {})
        r = {"id": f["id"], "name": f["name"], "color": f["color"]}
        if f["symbol"] != b.get("symbol", "folder"):
            r["symbol"] = f["symbol"]
        for k in ("for", "files"):
            if f.get(k) and f.get(k) != b.get(k):
                r[k] = f[k]
        r["tabs"] = list(f["tabs"])
        rows.append(r)
    head = "# The folders on the workbench's top bar. Change them there, or with env-folders. How they are used: env-folders guide\n"
    text = head + "".join("- " + yaml.safe_dump(r, default_flow_style=True, sort_keys=False, allow_unicode=True, width=9999).strip() + "\n" for r in rows)
    dst = root / FILE
    tmp = dst.parent / f".{dst.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        last_exc: Optional[OSError] = None
        for attempt in range(6):
            try:
                os.replace(tmp, dst)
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


def change(root: Path, op: str, **a: Any) -> Dict[str, Any]:
    """One change: new, rename, color, symbol, about, move (a tab), shift (a folder left or right) or remove."""
    from env_core import views

    root = Path(root).resolve()
    found = views.load(root)
    fs = place(root, found)
    fid = str(a.get("id") or "")
    f = next((x for x in fs if x["id"] == fid), None)
    if op == "new":
        name = " ".join(str(a.get("name") or "").split())[:32]
        nid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
        if not nid:
            raise ValueError("Give the folder a name")
        if any(x["id"] == nid or x["name"].lower() == name.lower() for x in fs):
            raise ValueError(f"There is already a folder called {name}")
        color = a.get("color") or next((c for c in ("rose", "gray", *COLORS) if c not in {x["color"] for x in fs}), "gray")
        if color not in COLORS:
            raise ValueError(f"Use one of {', '.join(COLORS)}")
        f = {"id": nid, "name": name, "color": color, "symbol": a.get("symbol") if a.get("symbol") in SYMBOLS else "folder", "for": str(a.get("text") or ""), "files": _names(a.get("files")), "tabs": [], "own": True}
        fs.append(f)
    elif op == "move":
        tab = str(a.get("tab") or "")
        if f is None:
            raise ValueError(f"There is no folder called {fid!r}")
        if tab not in BUILT_IN and tab not in {f"view:{v['tab']}" for v in found}:
            raise ValueError(f"There is no tab called {tab!r}")
        for x in fs:
            x["tabs"] = [t for t in x["tabs"] if t != tab]
        at = a.get("at")
        f["tabs"].insert(at if isinstance(at, int) and 0 <= at <= len(f["tabs"]) else len(f["tabs"]), tab)
    elif f is None:
        raise ValueError(f"There is no folder called {fid!r}")
    elif op == "rename":
        name = " ".join(str(a.get("name") or "").split())[:32]
        if not name or any(x is not f and x["name"].lower() == name.lower() for x in fs):
            raise ValueError("Give it a name no other folder has")
        f["name"] = name
    elif op == "color":
        if a.get("color") not in COLORS:
            raise ValueError(f"Use one of {', '.join(COLORS)}")
        f["color"] = a["color"]
    elif op == "symbol":
        if a.get("symbol") not in SYMBOLS:
            raise ValueError(f"Use one of {', '.join(SYMBOLS)}")
        f["symbol"] = a["symbol"]
    elif op == "about":
        f["for"] = " ".join(str(a.get("text") or "").split())[:200]
    elif op == "shift":
        i = fs.index(f)
        j = max(0, min(len(fs) - 1, i + (-1 if str(a.get("way")) == "left" else 1)))
        fs.insert(j, fs.pop(i))
    elif op == "remove":
        if f["id"] in FIXED:
            raise ValueError(f"{f['name']} is one of the five every project has. Rename it instead")
        if f["tabs"]:
            raise ValueError("Move its tabs to other folders first")
        fs.remove(f)
    else:
        raise ValueError(f"Unknown change {op!r}")
    _save(root, fs)
    return load(root, found)


def brief(root: Path) -> List[str]:
    """What an agent needs to know when it starts: where the project is, what is left and where things go."""
    root = Path(root).resolve()
    d = load(root)
    base = {f["id"]: f for f in BASE}
    say = lambda f: f["name"] + (" (done)" if f["done"] else f" ({sum(not s['ok'] for s in f['steps'])} left)" if f["steps"] else "")
    out = ["Folders, in order of work: " + " > ".join(say(f) for f in d["folders"]) + "."]
    f = next((x for x in d["folders"] if x["id"] == d["at"]), None)
    if f:
        out.append(f"You are at {f['name']}. {base[f['id']]['agent']}")
        left = lambda x: "; ".join(s["left"] or s["text"] for s in x["steps"] if not s["ok"])
        if left(f):
            out.append(f"Left to do: {left(f)}.")
        for x in d["folders"][: d["folders"].index(f)]:
            if x["steps"] and any(s["ok"] for s in x["steps"]) and not x["done"]:
                out.append(f"Still open in {x['name']}: {left(x)}. Bring it up with the person before you build on it.")
    n = d["next"]
    out.append("Finished: every requirement is met." if n["who"] == "done" else f"Next, {'the person' if n['who'] == 'you' else 'you'}: {n['text']}.")
    out.append("If the person wants to work further on, do it, and say in one line what was skipped. Put each new view in a folder with env-view new --folder. All the rules: env-folders guide.")
    return out


LOOP = """## How a project goes

1. **Talk.** Describe the idea, however rough. The AI says it back, asks what it's for and what would make it a failure, and says what looks hard. No CAD yet.
2. **Agree.** The talk turns into requirements. The AI suggests, you change or agree, and you lock them.
3. **Compare.** The AI makes two to four blockouts that work in different ways. You pick one, or say none of them is right and go back to 1 or 2.
4. **Improve.** The AI builds the picked one, checks it against every requirement, fixes what fails and checks again. You see it often and say what you'd change.
5. **Revise.** Sometimes a requirement can't be met, or costs too much. The AI doesn't loosen it. It proposes a change, with what it tried, the result, and what it would take to keep it. You say **Change it** or **Keep it**. Then back to 4. Your own mind may change too, so edit a requirement whenever you like and lock it again.
6. **Finish.** It's done when every folder is ticked: each requirement is shown to be met by the check it names, no check fails, and the build steps and shop files are written.

The workbench always shows the one next step and whose turn it is. Agents see the same line from `env-folders`, `env-goals` and `env-blockout`.

A requirement that is only met on paper isn't met yet. An estimate becomes a result when the named check was really done.
""".splitlines() + [""]


def guide() -> str:
    """docs/FOLDERS.md, so the guide can't drift from what the workbench does."""
    out = ["# Folders", "", "Every project has the same five folders, in the order the work happens. They are on the workbench's top bar, and only the open one shows its tabs. People and agents use the same ones.", "",
           "| Folder | What it's for | Done when |", "|---|---|---|"]
    done = {"requirements": "The person agreed to every one, no question is waiting, and the requirements are locked", "blockout": "At least two options have a number for every requirement, and the person picked one", "design": "The main assembly opens in 3D and its parts have materials", "analysis": "Every check has run, nothing failed, and every requirement is shown to be met", "build": "There are assembly steps and shop files"}
    for f in BASE:
        out.append(f"| **{f['name']}** ({f['color']}) | {f['for']} | {done[f['id']]} |")
    out += ["", "You can go back, and you can skip ahead. The marks only show what's left.", "", *LOOP]
    for f in BASE:
        out += [f"## {f['name']}", "", f"- **Goes in:** {f['holds']}", f"- **Doesn't:** {f['not']}", f"- **Files:** {', '.join('`' + x + '`' for x in f['files'])}", f"- **The person decides:** {f['ask']}", f"- **Agents:** {f['agent']}", ""]
    out += ["## Where a new tab goes", "", "Ask what question it answers.", "", "1. What should it do? **Requirements**", "2. Which way should we do it? **Blockout**", "3. What is it? **Design**", "4. Does it work? **Analysis**", "5. How do we make it? **Build**", "",
            "## Your own folders", "", "Add one when a part of the project has several tabs that people open together, such as a gripper. One or two tabs don't need a folder. Seven folders is about the most that stays easy to read.", "",
            "- **In the workbench:** press the open folder's name. There you can rename it, change its color and symbol, move it, and move its tabs. Dragging a tab onto a folder works too. A folder you are done with can be hidden there. It comes back when there is something to do in it, or from +.", "- **Agents:** `env-folders new`, `move`, `rename`, `color`, `symbol` and `shift`.", "", "Both change the same file, `folders.yaml` in the project.", "",
            "Color says which folder something is in and nothing else. Red and yellow still mean failed and warning.", "", "<!-- Written by `env-folders guide`. Change env_core/folders.py, then write it again. -->", ""]
    return "\n".join(out)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-folders", description="The folders for this project's tabs and files.")
    ap.add_argument("--project", default=".", help="project folder (default: here)")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status", help="Where the project is, and what is left (the default)")
    sub.add_parser("guide", help="What goes in each folder, and who decides what")
    n = sub.add_parser("new", help="Add a folder")
    n.add_argument("name")
    n.add_argument("--for", dest="text", default="", help="what goes in it, in one sentence")
    n.add_argument("--color", choices=COLORS)
    n.add_argument("--files", nargs="*", default=[], help="folders on disk that belong to it")
    m = sub.add_parser("move", help="Put a tab in a folder: env-folders move view:shaper analysis")
    m.add_argument("tab")
    m.add_argument("id")
    r = sub.add_parser("rename")
    r.add_argument("id")
    r.add_argument("name")
    c = sub.add_parser("color")
    c.add_argument("id")
    c.add_argument("color", choices=COLORS)
    c = sub.add_parser("symbol")
    c.add_argument("id")
    c.add_argument("symbol", choices=SYMBOLS)
    s = sub.add_parser("shift", help="Move a folder left or right on the bar")
    s.add_argument("id")
    s.add_argument("way", choices=("left", "right"))
    x = sub.add_parser("remove", help="Remove one of your own folders, once it is empty")
    x.add_argument("id")
    a = ap.parse_args(argv)
    if a.cmd == "guide":
        print(guide(), end="")
        return 0
    root = Path(a.project).resolve()
    try:
        k = {q: v for q, v in vars(a).items() if q not in ("project", "cmd")}
        d = load(root) if a.cmd in (None, "status") else change(root, a.cmd, **k)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for f in d["folders"]:
        print(f"{'>' if f['id'] == d['at'] else ' '} {f['name']}  [{f['id']}, {f['color']}]  {', '.join(f['tabs'])}")
        for q in f["steps"]:
            print(f"      {'x' if q['ok'] else ' '} {q['text']}{': ' + q['left'] if q['left'] else ''}")
    print_next(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
