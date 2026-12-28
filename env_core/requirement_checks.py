"""Is the design what was asked for? Every requirement of a project, and what shows that it is met.

Requirements live in `system.yaml`, all of them, including the ones that aren't numbers:

    requirements:
      custom_requirements:
        - {id: D4, name: "Parts cost at 20", operator: "<=", value: 300, unit: USD, status: fixed, check: "Quotes", group: Drone, source: user_primary}
        - {id: D10, name: "Material", target: "ASA", status: fixed, check: "Inspection", group: Frame, source: user_primary}
        - {id: D25, name: "Remote ID", target: "Built in, add-on, or not needed", status: open, check: "Decision", group: Board, source: ai_inferred}

    target   the goal in words. Leave it out when operator and value say it all
    status   fixed (the user said so), flexible (may move), open (nobody has decided)
    check    what will show that it is met, in a few words: "Scale", "Tap test", "10 builds in a row"
    by_check a Veriment check that settles it, such as mech.fea_heavy_modal. Its result is used by itself

Evidence lives in `evidence.yaml` beside it, so writing down a result never touches a locked requirement. `env-reqs --record` writes it:

    evidence:
      - {id: D4, how: calculation, result: 250, says: "Reference parts plus 15%", files: {../calc/budget.py: 1f0c...}, date: "2026-12-27"}

    how      calculation, cad, simulation, test, measurement, inspection, quote or user
    result   the number found, in the requirement's own unit. The limit decides, not the person recording
    met      true or false, only for a requirement whose target is words
    final    true only when the check named in the requirement was really done. Otherwise it is an estimate
    files    what it came from. If one changes, the result is marked as old

An estimate never counts as met.
"""

from __future__ import annotations

import csv
from datetime import date
import io
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence

import yaml

from env_core import fast_yaml

FILE = "evidence.yaml"
STATUSES = ("fixed", "flexible", "open")
HOW = ("calculation", "cad", "simulation", "test", "measurement", "inspection", "quote", "user")
WORD = {"failed": "Not met", "failed_paper": "Misses on paper", "open": "Not decided", "not_checked": "Not checked", "paper": "On paper", "met": "Met"}
NONE_WRITTEN = "No requirements are written in system.yaml, so nothing can say whether the design is what was asked for."
_SIGN = {"<=": "or less", ">=": "or more", "<": "less than", ">": "more than"}


def _yaml(p: Path) -> Dict[str, Any]:
    try:
        d = fast_yaml.load_yaml_file(p, copy_result=False) if p.is_file() else None
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return {}
    return d if isinstance(d, dict) else {}


def number(v: Any) -> Optional[float]:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _with_unit(x: float, r: Dict[str, Any]) -> str:
    u = str(r.get("unit") or "")
    return f"{x:g}{'' if u in ('', '%', '°') else ' '}{u}"


def target_text(r: Dict[str, Any]) -> str:
    """The goal as a person would say it: "300 USD or less"."""
    if r.get("target"):
        return str(r["target"])
    v = number(r.get("value"))
    if v is None:
        return ""
    return " ".join(x for x in (_with_unit(v, r), _SIGN.get(str(r.get("operator") or ">="), "")) if x)


def _status(r: Dict[str, Any]) -> str:
    s = str(r.get("status") or "").strip().lower()
    return s if s in STATUSES else "fixed"


def holds(r: Dict[str, Any], result: Any) -> Optional[bool]:
    """Whether a number meets a requirement. None when either isn't a number."""
    v, x = number(r.get("value")), number(result)
    if v is None or x is None:
        return None
    op = str(r.get("operator") or ">=").strip()
    if op == ">=":
        return x >= v
    if op == "<=":
        return x <= v
    if op == ">":
        return x > v
    if op == "<":
        return x < v
    if op == "!=":
        return abs(x - v) > 1e-6 * max(1.0, abs(v))
    return abs(x - v) <= 1e-6 * max(1.0, abs(v))


def _sha(p: Path) -> str:
    from env_core import check_freshness

    return check_freshness._sha(p)[:12]


def _changed(root: Path, files: Any) -> List[str]:
    out = []
    for f, sha in (files.items() if isinstance(files, dict) else []):
        p = root / str(f)
        if not p.is_file() or (sha and _sha(p) != str(sha)):
            out.append(str(f))
    return out


def _entries(root: Path) -> List[Dict[str, Any]]:
    e = _yaml(root / FILE).get("evidence")
    return [x for x in e if isinstance(x, dict) and x.get("id")] if isinstance(e, list) else []


def _raw(root: Path) -> List[Dict[str, Any]]:
    q = _yaml(root / "system.yaml").get("requirements")
    r = q.get("custom_requirements") if isinstance(q, dict) else None
    return [x for x in r if isinstance(x, dict)] if isinstance(r, list) else []


def load(root: Path, cards: Sequence[Dict[str, Any]] = (), outdated: Sequence[str] = ()) -> Dict[str, Any]:
    """Every requirement with where it stands. `cards` are Veriment's own results, for requirements that name one."""
    root = Path(root).resolve()
    has_sys = (root / "system.yaml").is_file()
    reqs = _raw(root) if has_sys else []
    ev = _entries(root)
    ev_by_id: Dict[str, List[Dict[str, Any]]] = {}
    for entry in ev:
        ev_by_id.setdefault(str(entry["id"]).lower(), []).append(entry)
    by_card = {str(c.get("check_id")): c for c in cards if isinstance(c, dict)}
    outdated_set = set(outdated)
    items = []
    for i, r in enumerate(reqs):
        rid = str(r.get("id") or r.get("name") or f"requirement {i + 1}")
        mine = ev_by_id.get(rid.lower()) or ()
        # The real check outranks an estimate, however new the estimate is
        e = next((x for x in reversed(mine) if x.get("final") is True), mine[-1] if mine else None)
        final, met, old, why = False, None, [], ""
        d = {"result": "", "says": "", "how": "", "date": "", "files": []}
        card = by_card.get(str(r.get("by_check") or ""))
        card_st = str(card.get("status") or "").upper() if card else ""
        if card and card_st in ("PASS", "WARN", "MARGINAL", "FAIL", "ERROR"):
            met, final = card_st not in ("FAIL", "ERROR"), True
            if card_st in ("WARN", "MARGINAL"):
                why = f"Veriment check returned {card_st}."
            elif card_st == "ERROR":
                why = "Veriment check crashed with ERROR."
            old = ["the CAD"] if card.get("check_id") in outdated_set else []
            d.update(says=str(card.get("summary") or ""), how="veriment", date=str(card.get("timestamp_utc") or "")[:10])
        elif e:
            final = e.get("final") is True
            files = e.get("files") if isinstance(e.get("files"), dict) else {}
            old = _changed(root, files)
            by_number = number(r.get("value")) is not None
            met = holds(r, e.get("result")) if by_number else e.get("met") if isinstance(e.get("met"), bool) else None
            if met is None:
                why = "The evidence has no number to compare." if by_number else "The evidence doesn't say whether it is met."
            x = number(e.get("result"))
            d.update(result=_with_unit(x, r) if x is not None else str(e.get("result") or ""), says=str(e.get("says") or ""),
                     how=str(e.get("how") or ""), date=str(e.get("date") or ""), files=[str(f) for f in files])
        st = _status(r)
        state = "open" if st == "open" else "not_checked" if met is None else ("met" if final else "paper") if met else ("failed" if final else "failed_paper")
        items.append({
            "id": rid, "name": str(r.get("name") or rid), "target": target_text(r), "status": st, "check": str(r.get("check") or ""), "group": str(r.get("group") or "").strip(),
            "source": str(r.get("source") or "user_primary").lower(), "notes": str(r.get("notes") or ""), "state": state, "word": WORD[state], "outdated": old, "why": why, **d,
        })
    count = {k: sum(1 for x in items if x["state"] == k) for k in WORD}
    return {"items": items, "count": count, "total": len(items), "problems": _problems(root, reqs, ev) if has_sys else []}


def _problems(root: Path, reqs: List[Dict[str, Any]], ev: List[Dict[str, Any]]) -> List[str]:
    out, seen = [], set()
    if not reqs:
        return [NONE_WRITTEN]
    for r in reqs:
        rid = str(r.get("id") or r.get("name") or "?")
        if rid.lower() in seen:
            out.append(f"{rid} is there twice.")
        seen.add(rid.lower())
        if not target_text(r):
            out.append(f"{rid} has no target.")
        if not (r.get("check") or r.get("by_check") or r.get("metric_key")):
            out.append(f"{rid} doesn't say what will show that it is met (check).")
        if r.get("status") and str(r["status"]).lower() not in STATUSES:
            out.append(f"{rid} has the status {r['status']!r}. Use fixed, flexible or open.")
    for e in ev:
        rid = str(e["id"])
        if rid.lower() not in seen:
            out.append(f"{FILE} has a result for {rid}, which isn't a requirement.")
        if e.get("how") not in HOW:
            out.append(f"{rid}: how was it checked? Use one of {', '.join(HOW)}.")
        if e.get("final") is True and not (e.get("files") or e.get("says")):
            out.append(f"{rid} is marked as checked, with nothing to show for it.")
        for f in e.get("files") if isinstance(e.get("files"), dict) else []:
            if not (root / str(f)).is_file():
                out.append(f"{rid}: {f} is gone.")
    return out


def problems(root: Path) -> List[str]:
    """What keeps the list from being trusted. Empty when it is in order."""
    root = Path(root).resolve()
    if not (root / "system.yaml").is_file():
        return []
    return _problems(root, _raw(root), _entries(root))


def summary(d: Dict[str, Any]) -> str:
    c = d["count"]
    parts = [f"{c['met']} of {d['total']} requirements met"]
    for k, words in (("failed", "not met"), ("failed_paper", "miss on paper"), ("paper", "fine on paper only"), ("not_checked", "not checked"), ("open", "not decided")):
        if c[k]:
            parts.append(f"{c[k]} {words}")
    return ", ".join(parts)


def record(root: Path, rid: str, *, how: str, result: Any = None, met: Optional[bool] = None, says: str = "", files: Sequence[str] = (), final: bool = False) -> Dict[str, Any]:
    """Write one result into evidence.yaml. Refuses anything that couldn't be judged later."""
    root = Path(root).resolve()
    r = next((x for x in _raw(root) if str(x.get("id") or x.get("name")).lower() == rid.lower()), None)
    if r is None:
        raise ValueError(f"No requirement {rid} in system.yaml")
    if how not in HOW:
        raise ValueError(f"how must be one of {', '.join(HOW)}")
    by_number = number(r.get("value")) is not None
    if by_number and number(result) is None:
        raise ValueError(f"{rid} has a number as its limit, so give --result in {r.get('unit') or 'its unit'}")
    if not by_number and met is None:
        raise ValueError(f"{rid} has its target in words, so say --met or --not-met")
    if not (files or says):
        raise ValueError("Give the file it came from (--file) or say what was seen (--says)")
    stamp: Dict[str, str] = {}
    for f in files:
        raw_p = Path(f)
        if raw_p.is_absolute():
            p = raw_p
        else:
            cand = root / raw_p
            p = cand if cand.is_file() else raw_p.resolve()
        if not p.is_file():
            raise ValueError(f"{f} isn't there")
        try:
            rel_key = Path(os.path.relpath(p, root)).as_posix()
        except ValueError:
            rel_key = p.resolve().as_posix()
        stamp[rel_key] = _sha(p)
    e: Dict[str, Any] = {"id": str(r.get("id") or r.get("name")), "how": how}
    if number(result) is not None:
        e["result"] = number(result)
    elif result not in (None, ""):
        e["result"] = str(result)
    if not by_number:
        e["met"] = bool(met)
    if says:
        e["says"] = says
    if stamp:
        e["files"] = stamp
    if final:
        e["final"] = True
    e["date"] = date.today().isoformat()
    kept = [x for x in _entries(root) if not (str(x["id"]).lower() == rid.lower() and (x.get("final") is True) == final)]  # one estimate and one real check each
    (root / FILE).write_text("# What shows that each requirement is met. Written by `env-reqs --record`. Format: env_core/requirement_checks.py\n"
                             + fast_yaml.safe_dump({"evidence": [*kept, e]}, sort_keys=False, allow_unicode=True, width=160), encoding="utf-8")
    return e


# --- Reading a requirements document ----------------------------------------------------

_LIMIT = re.compile(r"^(?:(?P<cur>\$)\s*)?(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<u>[^\d\s][^\d]*?)?\s+or\s+(?P<w>less|more|fewer|lower|higher)$", re.I)
_COLS = {"id": "id", "requirement": "name", "name": "name", "target": "target", "status": "status", "check": "check", "group": "group", "source": "source", "notes": "notes", "note": "notes"}


def _row(cells: Dict[str, str], group: str) -> Dict[str, Any]:
    r: Dict[str, Any] = {"id": cells.get("id", "").strip(), "name": cells.get("name", "").strip()}
    t = cells.get("target", "").strip()
    m = _LIMIT.match(t)
    if m:
        r.update(operator="<=" if m["w"].lower() in ("less", "fewer", "lower") else ">=", value=float(m["n"].replace(",", "")))
        unit = (m["u"] or "").strip() or ("USD" if m["cur"] else "")
        if unit:
            r["unit"] = unit
    else:
        r["target"] = t
    st = cells.get("status", "").strip().lower()
    r["status"] = st if st in STATUSES else "flexible"
    r["check"] = cells.get("check", "").strip()
    r["group"] = cells.get("group", "").strip() or group or "General"
    src = cells.get("source", "").strip().lower()
    r["source"] = src if src in ("user_primary", "ai_inferred") else "user_primary" if r["status"] == "fixed" else "ai_inferred"
    if cells.get("notes"):
        r["notes"] = cells["notes"].strip()
    return r


def read_table(text: str) -> List[Dict[str, Any]]:
    """Requirements from CSV, or from every table in a Markdown document. The heading above a table names its group.
    Needs the columns ID, Requirement, Target, Status and Check. "300 g or less" becomes a limit that can be compared."""
    rows: List[Dict[str, Any]] = []
    if not re.search(r"^\s*\|", text, re.M):
        for d in csv.DictReader(io.StringIO(text)):
            c = {_COLS[k.strip().lower()]: v or "" for k, v in d.items() if k and k.strip().lower() in _COLS}
            if c.get("id"):
                rows.append(_row(c, ""))
        return rows
    group, cols = "", None
    for line in text.splitlines():
        h = re.match(r"^#+\s+(.*?)\s*$", line)
        if h:
            group, cols = h[1], None
        elif not line.lstrip().startswith("|"):
            cols = None
        else:
            cells = [x.strip().replace("\\|", "|") for x in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            if cols is None:
                named = [_COLS.get(x.lower()) for x in cells]
                cols = named if "id" in named and "name" in named else []
            elif cols and not all(re.fullmatch(r":?-+:?", x) for x in cells):
                c = {k: v for k, v in zip(cols, cells) if k}
                if c.get("id"):
                    rows.append(_row(c, group))
    return rows


def write_table(root: Path, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """Put requirements into system.yaml. One with the same ID is replaced; the others stay."""
    from env_core.reqs_studio import save_requirement_edits

    if not rows:
        raise ValueError("No requirements found. The table needs the columns ID, Requirement, Target, Status and Check")
    have = _raw(root)
    new = {str(r["id"]).lower(): r for r in rows}
    if len(new) != len(rows):
        raise ValueError("The same ID is in the table twice")
    old_ids = {str(r.get("id") or r.get("name")).lower() for r in have}
    out = [new.pop(str(r.get("id") or r.get("name")).lower(), r) for r in have] + [r for r in rows if str(r["id"]).lower() not in old_ids]
    save_requirement_edits(Path(root) / "system.yaml", scalar_updates={}, custom_requirements=out)
    return {"read": len(rows), "total": len(out)}


def print_state(root: Path, as_json: bool = False) -> int:
    """List every requirement. 1 when the list has problems or something isn't met, so a script or an agent notices."""
    import sys
    from env_core.workbench_modes import requirements

    d = requirements(root)
    if as_json:
        text = json.dumps(d, indent=1, ensure_ascii=False)
        try:
            print(text)
        except UnicodeEncodeError:
            print(json.dumps(d, indent=1, ensure_ascii=True))
    else:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"

        def _safe_print(line: str) -> None:
            try:
                print(line)
            except UnicodeEncodeError:
                print(line.encode(enc, errors="replace").decode(enc, errors="replace"))

        for x in d["items"]:
            _safe_print(f"  {x['id']:14s} {x['word']:16s} {x['name'][:44]:44s} {x['target'][:44]:44s} {(x['result'] or x['says'])[:40]}{'  (old: ' + ', '.join(x['outdated']) + ' changed)' if x['outdated'] else ''}")
        if d["total"]:
            _safe_print(f"\n{summary(d)}.")
        for p in d["problems"]:
            _safe_print(f"  fix: {p}")
    return 1 if d["problems"] or d["count"]["failed"] or d["count"]["failed_paper"] else 0
