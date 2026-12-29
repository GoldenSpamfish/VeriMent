"""What the project has to do: its goal, its requirements and the questions still open (`env-goals`).

Requirements live in `system.yaml`, as before. This module is the short way to read and change them, for the workbench's
Requirements tab and for agents. Every requirement says who it came from:

    source: user_primary     the person said it, or agreed to it
    source: ai_inferred      the agent's guess. It stays marked as a guess until the person agrees

One that isn't a number has its goal in words (`target`). One with `status: open` hasn't been decided. What shows that a
requirement is met is in env_core/requirement_checks.py.

Questions for the person live in `requirements/questions.yaml`. Ask there instead of guessing, and the workbench shows them:

    - {id: q1, ask: How heavy is the heaviest camera?, why: It sets the motor and the rail, options: [1 kg, 2 kg], answer: ''}

When the design can't meet a requirement, the agent doesn't loosen it. It proposes a change with the reason, and the person
says yes or no. Those live in `requirements/changes.yaml` and stay there as the record of what moved and why.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence
import uuid

import yaml

QUESTIONS = "requirements/questions.yaml"
CHANGES = "requirements/changes.yaml"
STARTER = "Short one-line description of what this machine does."
SIGNS = {">=": "at least", "<=": "at most", "==": "exactly"}


def _doc(root: Path) -> Dict[str, Any]:
    try:
        d = yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return d if isinstance(d, dict) else {}


def _slug(t: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(t).strip().lower()).strip("_")[:48] or "requirement"


def _rows(v: Any) -> List[Dict[str, Any]]:
    return [dict(x) for x in v if isinstance(x, Mapping)] if isinstance(v, list) else []


def number(v: Any) -> Optional[float]:
    """A plain number, or None. True and words are not numbers."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v == v and abs(v) != float("inf") else None


def questions(root: Path) -> List[Dict[str, Any]]:
    try:
        raw = yaml.safe_load((Path(root) / QUESTIONS).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return []
    out = []
    for i, q in enumerate(_rows(raw)):
        if str(q.get("ask") or "").strip():
            opts = q.get("options") if isinstance(q.get("options"), list) else []
            out.append({"id": str(q.get("id") or f"q{i + 1}"), "ask": str(q["ask"]).strip(), "why": str(q.get("why") or "").strip(), "options": [str(o) for o in opts][:6], "answer": str(q.get("answer") or "").strip()})
    return out


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _save_questions(root: Path, qs: Sequence[Mapping[str, Any]]) -> None:
    p = root / QUESTIONS
    _atomic_write_text(p, yaml.safe_dump([{k: v for k, v in q.items() if v not in ("", [])} for q in qs], sort_keys=False, allow_unicode=True, width=120))


def changes(root: Path) -> List[Dict[str, Any]]:
    """Proposed changes to requirements, oldest first. `state` is waiting, changed or kept."""
    try:
        raw = yaml.safe_load((Path(root) / CHANGES).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return []
    out = []
    for i, c in enumerate(_rows(raw)):
        if c.get("requirement") and c.get("to") not in (None, ""):
            st = str(c.get("state") or "waiting")
            out.append({"id": str(c.get("id") or f"c{i + 1}"), "requirement": str(c["requirement"]), "name": str(c.get("name") or c["requirement"]), "was": str(c.get("was") or ""), "to": c["to"], "becomes": str(c.get("becomes") or c["to"]),
                        "because": str(c.get("because") or ""), "keep": str(c.get("keep") or ""), "state": st if st in ("waiting", "changed", "kept") else "waiting", "said": str(c.get("said") or ""), "on": str(c.get("on") or "")})
    return out


def _save_changes(root: Path, cs: Sequence[Mapping[str, Any]]) -> None:
    p = root / CHANGES
    _atomic_write_text(p, yaml.safe_dump([{k: v for k, v in c.items() if v not in ("", None)} for c in cs], sort_keys=False, allow_unicode=True, width=120))


def _approved_joint_keys(root: Path) -> Optional[List[str]]:
    """Preserve previously human-approved declared joints from requirements.lock.json."""
    from env_core import requirements_lock as rl

    lp = root / rl.LOCK_FILENAME
    if not lp.is_file():
        return None
    try:
        doc = json.loads(lp.read_text(encoding="utf-8"))
        snap = doc.get("snapshot") if isinstance(doc, dict) else None
        if not isinstance(snap, dict):
            return None
        joints = snap.get("retention_declared_joints")
        if not isinstance(joints, list):
            return []
        return [
            f"{j.get('a', '')}|{j.get('b', '')}"
            for j in joints
            if isinstance(j, dict) and (j.get("a") or j.get("b"))
        ]
    except (OSError, ValueError, TypeError):
        return None


def _locked(root: Path) -> Dict[str, Any]:
    """Whether the requirements are locked, and whether they still are what was locked."""
    from env_core import requirements_lock as rl
    from env_core.schema import DesignIR

    p = root / rl.LOCK_FILENAME
    try:
        lock = json.loads(p.read_text(encoding="utf-8"))
        old = lock["snapshot"]
        now = json.loads(json.dumps(rl.extract_lock_snapshot(DesignIR.load(root / "system.yaml")), default=str))
    except (OSError, ValueError, KeyError, TypeError):
        return {"locked": False, "changed": [], "on": ""}
    except Exception:  # noqa: BLE001 - a settings file that can't be read is reported by the checks
        return {"locked": False, "changed": [], "on": ""}
    was = {r.get("id"): (r.get("operator"), r.get("value"), r.get("target")) for r in _rows(old.get("custom_requirements"))}
    new = {r.get("id"): (r.get("operator"), r.get("value"), r.get("target")) for r in _rows(now.get("custom_requirements"))}
    changed = sorted(str(k) for k in set(was) | set(new) if was.get(k) != new.get(k))
    a, b = old.get("requirements") or {}, now.get("requirements") or {}
    changed += sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    return {"locked": True, "changed": changed, "on": str(lock.get("locked_utc") or "")[:10]}


def _rule_op(field: Mapping[str, Any], directions: Mapping[str, str]) -> str:
    """Comparison operator for a built-in numeric limit (`<=` for ceilings, `>=` for floors)."""
    path = str(field.get("path") or "")
    direction = field.get("direction") or directions.get(path)
    if direction == "lower_is_stricter":
        return "<="
    if direction == "higher_is_stricter":
        return ">="
    leaf = path.rsplit(".", 1)[-1].lower()
    label = str(field.get("label") or "").strip().lower()
    if leaf.startswith("max_") or leaf.endswith("_max") or label.startswith("max ") or " max " in f" {label} ":
        return "<="
    return ">="


def load(root: Path) -> Dict[str, Any]:
    """The Requirements tab: goal, requirements, what to push for, questions and the lock."""
    from env_core.reqs_studio import FIELD_CATALOG
    from env_core.requirements_lock import _NUMERIC_DIRECTIONS

    root = Path(root).resolve()
    d = _doc(root)
    req = d.get("requirements") if isinstance(d.get("requirements"), dict) else {}
    proj = d.get("project") if isinstance(d.get("project"), dict) else {}
    about = str(proj.get("description") or "").strip()
    src = req.get("sources") if isinstance(req.get("sources"), dict) else {}
    rows = []
    for r in _rows(req.get("custom_requirements")):
        op = str(r.get("operator") or ">=")
        rows.append({"id": str(r.get("id") or _slug(r.get("name"))), "name": str(r.get("name") or r.get("id") or ""), "op": op if op in SIGNS else ">=", "value": number(r.get("value")), "unit": str(r.get("unit") or ""), "why": str(r.get("notes") or ""), "target": str(r.get("target") or ""), "check": str(r.get("check") or ""), "group": str(r.get("group") or ""), "open": str(r.get("status") or "").lower() == "open", "agreed": str(r.get("source") or "user_primary") == "user_primary" and str(r.get("status") or "").lower() != "open", "built_in": False})
    rules = []
    for f in FIELD_CATALOG:  # numbers Veriment's own checks use
        path = f["path"].split(".")
        at: Any = d
        for k in path:
            at = at.get(k) if isinstance(at, dict) else None
        if number(at) is not None:
            rules.append({"id": f["path"], "name": f["label"], "op": _rule_op(f, _NUMERIC_DIRECTIONS), "value": number(at), "unit": f.get("unit") or "", "why": "", "agreed": src.get(f["path"]) == "user_primary", "built_in": True})
    push = [{"id": str(t.get("id") or _slug(t.get("name"))), "name": str(t.get("name") or t.get("id") or ""), "way": "lower" if str(t.get("direction")).startswith("min") else "higher", "value": number(t.get("reference")), "unit": str(t.get("unit") or ""), "agreed": str(t.get("source") or "user_primary") == "user_primary"} for t in _rows(req.get("optimization_targets"))]
    return {"file": (root / "system.yaml").is_file(), "about": "" if about == STARTER else about, "rows": rows, "rules": rules, "push": push, "questions": questions(root), "changes": changes(root), "lock": _locked(root)}


def _about(root: Path, text: str) -> None:
    """Set project.description in system.yaml and leave every other line alone."""
    p = root / "system.yaml"
    lines = p.read_text(encoding="utf-8").splitlines()
    at = next((i for i, l in enumerate(lines) if re.match(r"project:\s*(#.*)?$", l)), None)
    if at is None:
        raise ValueError("system.yaml has no project section")
    end = next((i for i in range(at + 1, len(lines)) if lines[i] and not lines[i][0].isspace() and lines[i][0] != "#"), len(lines))
    indent = "  "
    for i in range(at + 1, end):
        m = re.match(r"^(\s+)(?![#\s])", lines[i])
        if m:
            indent = m.group(1)
            break
    new = f"{indent}description: " + json.dumps(" ".join(text.split())[:400], ensure_ascii=False)
    hit = next((i for i in range(at + 1, end) if re.match(rf"^{re.escape(indent)}description\s*:", lines[i])), None)
    if hit is None:
        lines.insert(at + 1, new)
    else:
        key_indent = len(indent)
        stop = hit + 1
        while stop < end:
            ln = lines[stop]
            if not ln.strip():
                # Peek ahead: keep skipping blank lines if another indented continuation line follows
                nxt = stop + 1
                while nxt < end and not lines[nxt].strip():
                    nxt += 1
                if nxt < end and (len(lines[nxt]) - len(lines[nxt].lstrip(" \t"))) > key_indent:
                    stop = nxt + 1
                    continue
                break
            if (len(ln) - len(ln.lstrip(" \t"))) > key_indent:
                stop += 1
                continue
            break
        lines[hit:stop] = [new]
    text2 = "\n".join(lines) + "\n"
    yaml.safe_load(text2)
    _atomic_write_text(p, text2)


def change(root: Path, op: str, **a: Any) -> Dict[str, Any]:
    """One change. `op` is about, add, set, agree, remove, ask, answer, propose, decide or lock. Returns the new state."""
    from env_core import reqs_studio, requirements_lock
    from env_core.schema import DesignIR

    root = Path(root).resolve()
    mp = root / "system.yaml"
    if not mp.is_file():
        raise ValueError("This folder has no system.yaml. Start one with env-init")
    req = _doc(root).get("requirements") or {}
    rows = _rows(req.get("custom_requirements"))
    rid = str(a.get("id") or "")
    row = next((r for r in rows if str(r.get("id") or _slug(r.get("name"))) == rid), None)
    save = lambda **k: reqs_studio.save_requirement_edits(mp, scalar_updates=k.pop("scalars", {}), **k)
    if op == "about":
        if not str(a.get("text") or "").strip():
            raise ValueError("Say in a sentence what it does")
        _about(root, str(a["text"]))
    elif op == "add":
        name = str(a.get("name") or "").strip()
        v = number(a.get("value"))
        words = " ".join(str(a.get("target") or "").split())
        if not name or (v is None and not words):
            raise ValueError("A requirement needs a name, and a number or a goal in words")
        if not words and str(a.get("sign") or ">=") not in SIGNS:
            raise ValueError("Use >=, <=, == or is")
        new, n = _slug(a.get("id") or name), 2
        base = new
        while any(str(r.get("id")) == new for r in rows):
            new, n = f"{base}_{n}", n + 1
        rows.append({"id": new, "name": name, **({"target": words} if words else {"operator": str(a.get("sign") or ">="), "value": v, "unit": str(a.get("unit") or "")}), "status": "fixed" if a.get("said") else "flexible", "check": str(a.get("check") or ""), "group": "mission", "source": "user_primary" if a.get("said") else "ai_inferred", "notes": str(a.get("why") or "")})
        save(custom_requirements=rows)
    elif op in ("set", "agree", "remove"):
        built = next((r for r in load(root)["rules"] if r["id"] == rid), None)
        if row is None and built is None:
            raise ValueError(f"There is no requirement called {rid!r}")
        if row is None:
            sources = {k: v for k, v in (req.get("sources") or {}).items()}
            if op == "remove":
                save(removed_scalar_paths=[rid])
            else:
                if op == "set" and number(a.get("value")) is None:
                    raise ValueError("That isn't a number")
                if op == "agree" or a.get("said"):
                    sources[rid] = "user_primary"
                save(scalars={rid: a["value"]} if op == "set" else {}, requirement_sources=sources)
        elif op == "remove":
            save(custom_requirements=[r for r in rows if r is not row])
        else:
            if op == "set":
                for k, to in (("value", "value"), ("name", "name"), ("unit", "unit"), ("why", "notes"), ("sign", "operator")):
                    if a.get(k) is not None:
                        row[to] = a[k]
                if str(a.get("target") or "").strip():
                    row["target"] = " ".join(str(a["target"]).split())
                    row.pop("value", None), row.pop("operator", None)
                elif number(a.get("value")) is not None:
                    row.pop("target", None)
                    row.setdefault("operator", ">=")
                if not row.get("target") and (number(row.get("value")) is None or row.get("operator") not in SIGNS):
                    raise ValueError("That isn't a number")
            if op == "agree" and str(row.get("status") or "").lower() == "open":
                raise ValueError("Nobody has decided this one yet. Set it first")
            if op == "agree" or a.get("said"):
                row["source"] = "user_primary"
                if row.get("status"):
                    row["status"] = "fixed"
            elif op == "set":
                row["source"] = "ai_inferred"  # a number the agent changed is a guess again
            save(custom_requirements=rows)
    elif op == "ask":
        if not str(a.get("ask") or "").strip():
            raise ValueError("What is the question?")
        qs = questions(root)
        used = {q["id"] for q in qs}
        qs.append({"id": next(f"q{i}" for i in range(1, 9999) if f"q{i}" not in used), "ask": str(a["ask"]).strip(), "why": str(a.get("why") or "").strip(), "options": [str(o) for o in a.get("options") or []][:6], "answer": ""})
        _save_questions(root, qs)
    elif op == "answer":
        qs = questions(root)
        q = next((x for x in qs if x["id"] == rid), None)
        if q is None:
            raise ValueError(f"There is no question {rid!r}")
        q["answer"] = str(a.get("text") or "").strip()
        _save_questions(root, qs)
    elif op == "propose":
        now = load(root)
        r = next((r for r in now["rows"] + now["rules"] if r["id"] == rid), None)
        if r is None:
            raise ValueError(f"There is no requirement called {rid!r}")
        because, keep = str(a.get("because") or "").strip(), str(a.get("keep") or "").strip()
        if not because or not keep:
            raise ValueError("Say why it has to change, and what it would take to keep it")
        words = r["value"] is None and bool(r.get("target"))
        to = " ".join(str(a.get("to") or "").split()) if words else _said_number(a.get("to"))
        if to in ("", r.get("target") if words else r["value"]):
            raise ValueError("That is what it says now")
        cs = [c for c in changes(root) if not (c["requirement"] == rid and c["state"] == "waiting")]  # a new proposal replaces the one still waiting
        used = {c["id"] for c in changes(root)}
        cs.append({"id": next(f"c{i}" for i in range(1, 9999) if f"c{i}" not in used), "requirement": rid, "name": r["name"], "was": show(r), "to": to, "becomes": show({**r, "target": to} if words else {**r, "value": to}), "because": because, "keep": keep, "state": "waiting", "on": date.today().isoformat()})
        _save_changes(root, cs)
    elif op == "decide":
        cs = changes(root)
        c = next((x for x in cs if x["id"] == rid and x["state"] == "waiting"), None)
        if c is None:
            raise ValueError(f"Nothing is waiting under {rid!r}")
        if a.get("yes"):
            k = _locked(root)
            approved = _approved_joint_keys(root)
            change(root, "set", id=c["requirement"], said=True, **({"value": c["to"]} if number(c["to"]) is not None else {"target": c["to"]}))
            if a.get("relock") and k["locked"] and not k["changed"]:  # the person just agreed to it, so it is still what they locked
                requirements_lock.write_requirements_lock(DesignIR.load(mp), approved_joint_keys=approved)
        c.update(state="changed" if a.get("yes") else "kept", said=str(a.get("text") or "").strip(), on=date.today().isoformat())
        _save_changes(root, cs)
    elif op == "lock":
        requirements_lock.write_requirements_lock(DesignIR.load(mp), approved_joint_keys=_approved_joint_keys(root))
    else:
        raise ValueError(f"Unknown change {op!r}")
    return load(root)


def show(r: Mapping[str, Any]) -> str:
    v = r.get("value")
    if r.get("target"):
        return str(r["target"])
    return f"{SIGNS.get(r.get('op'), '')} {v:g} {r.get('unit') or ''}".strip() if v is not None else "no number yet"


def _said_number(t: Any) -> float:
    try:
        return float(t)
    except (TypeError, ValueError):
        raise ValueError(f"{t!r} isn't a number. For a goal in words: env-goals add NAME is WORDS") from None


def main(argv: Optional[Sequence[str]] = None) -> int:
    from env_core import folders

    ap = argparse.ArgumentParser(prog="env-goals", description="What the project has to do: goal, requirements and open questions.")
    ap.add_argument("--project", default=".", help="project folder (default: here)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="Goal, requirements, questions and the lock")
    p = sub.add_parser("about", help="Say in one sentence what it does")
    p.add_argument("text")
    p = sub.add_parser("add", help='Add a requirement: env-goals add "Travel" ">=" 600 mm, or in words: env-goals add "Material" is "ASA"')
    p.add_argument("name")
    p.add_argument("sign", choices=[*SIGNS, "is"])
    p.add_argument("value")
    p.add_argument("unit", nargs="?", default="")
    p.add_argument("--check", default="", help='what will show that it is met: "Scale", "Tap test", "Quotes"')
    p.add_argument("--why", default="", help="what it is for, or where the number comes from")
    p.add_argument("--said", action="store_true", help="the person said this number. Without it, it is marked as your guess")
    p = sub.add_parser("set", help="Change a number, or the goal in words")
    p.add_argument("id")
    p.add_argument("value")
    p.add_argument("--said", action="store_true", help="the person asked for this change")
    p = sub.add_parser("agree", help="Record that the person agreed to one. Only with their own words")
    p.add_argument("id")
    p.add_argument("--they-said", required=True, metavar="WORDS", help="what the person wrote")
    p = sub.add_parser("remove", help="Take one out")
    p.add_argument("id")
    p = sub.add_parser("ask", help="Put a question in front of the person")
    p.add_argument("question")
    p.add_argument("--why", default="", help="what the answer changes")
    p.add_argument("--option", action="append", default=[], help="a likely answer. Repeat it for more")
    p = sub.add_parser("propose", help="The design can't meet one: put a change in front of the person")
    p.add_argument("id")
    p.add_argument("to", help="what it should say instead")
    p.add_argument("--because", required=True, help="what was tried, and the result that shows it can't be met")
    p.add_argument("--keep", required=True, help="what it would take to keep it: cost, weight, time, another layout")
    p = sub.add_parser("decide", help="Record what the person said to a proposed change. Only with their own words")
    p.add_argument("id")
    p.add_argument("answer", choices=["yes", "no"])
    p.add_argument("--they-said", required=True, metavar="WORDS", help="what the person wrote")
    a = ap.parse_args(argv)
    root = Path(a.project).resolve()
    try:
        if a.cmd == "about":
            s = change(root, "about", text=a.text)
        elif a.cmd == "add":
            s = change(root, "add", name=a.name, why=a.why, check=a.check, said=a.said, **({"target": a.value} if a.sign == "is" else {"sign": a.sign, "value": _said_number(a.value), "unit": a.unit}))
        elif a.cmd == "set":
            words = any(r["id"] == a.id and r["value"] is None for r in load(root)["rows"])
            s = change(root, "set", id=a.id, said=a.said, **({"target": a.value} if words else {"value": _said_number(a.value)}))
        elif a.cmd == "agree":
            s = change(root, "agree", id=a.id)
        elif a.cmd == "remove":
            s = change(root, "remove", id=a.id)
        elif a.cmd == "ask":
            s = change(root, "ask", ask=a.question, why=a.why, options=a.option)
        elif a.cmd == "propose":
            s = change(root, "propose", id=a.id, to=a.to, because=a.because, keep=a.keep)
        elif a.cmd == "decide":
            s = change(root, "decide", id=a.id, yes=a.answer == "yes", text=a.they_said)
        else:
            s = load(root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Goal: {s['about'] or 'not written yet'}")
    for r in s["rows"] + s["rules"]:
        print(f"  {r['id']:32} {r['name']}: {show(r)}{'' if r['agreed'] else '   (nobody has decided)' if r.get('open') else '   (your guess, not agreed)'}")
    for t in s["push"]:
        print(f"  {t['id']:32} {t['name']}: the {t['way']} the better")
    for q in s["questions"]:
        print(f"  {q['id']}: {q['ask']} {'-> ' + q['answer'] if q['answer'] else '(waiting for the person)'}")
    for c in s["changes"]:
        print(f"  {c['id']}: {c['name']}, {c['was']} -> {c['becomes']} ({ {'waiting': 'waiting for the person', 'changed': 'changed', 'kept': 'kept as it was'}[c['state']]})")
    k = s["lock"]
    print("Not locked." if not k["locked"] else f"Changed since they were locked: {', '.join(k['changed'])}" if k["changed"] else f"Locked on {k['on']}.")
    folders.print_next(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
