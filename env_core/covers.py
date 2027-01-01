"""Which drawn parts a BOM line pays for, so that only what really has no price counts as missing.

A BOM has one line for 80 corner brackets, and the CAD has 80 bodies. Say once, with patterns, what belongs together:

* in the BOM: a column `Covers`, patterns with `;` between them: `frame/Bracket_*; lift_*/Corner_*`
* or in `covers.yaml` beside the BOM, which a script that writes the BOM never touches:

    lines:                               # BOM line -> the bodies it pays for
      Corner bracket: [frame/Bracket_*]
      Holder:                            # a group of the BOM, when two groups have a line with the same name
        Limit switch: {parts: [holder/Switch_*, "+holder/Switch_* (2)"], note: The second body is its roller}
        Screws: {parts: [holder/M3_*], lot: true}
    inside:                              # bodies inside something that is bought whole
      Robot arm: [cell/Arm_*]
    product:                             # what the machine works on, or holds. It's not part of the machine
      The part being made: [Workpiece_*]
    drawn:                               # a room, a path, the same part drawn twice
      Room for the plug: [wrist/Plug_Room]
    later:                               # left out for now, on purpose
      Doors: [frame/Door_*]

A pattern is `file/body`, with the CAD file's name without its ending, or only `body` for any file. `*` stands for
anything. `wire/P0*` covers harnesses by their number. A `+` in front means the body belongs to the line but is not one
of its pieces, so it isn't counted. Without `lot: true` the pieces are counted against the line's quantity, and a
difference is reported. The first match wins: BOM lines first, then inside, product, drawn and later.

Nothing changes for a project that has neither. Once it has one, a drawn screw that no line covers is missing too.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml

FILE = "covers.yaml"
WIRE = "wire"
ASIDE = {"inside": "Part of something bought whole", "product": "Not part of this machine", "drawn": "Drawn, but not a part", "later": "Left out for now"}


def _pattern(text: Any) -> Tuple[str, str, bool]:
    t = str(text).strip()
    extra, t = t.startswith("+"), t.lstrip("+").strip()
    file, _, name = t.rpartition("/")
    return file or "*", name, not extra


class Covers:
    def __init__(self, root: Path):
        from env_core import buying

        self.entries: List[Dict[str, Any]] = []
        self.problems: List[str] = []
        self.open: List[str] = []
        self.lines = buying.bom_lines(root)
        for i, q in enumerate(self.lines):
            if q["part"] and (pats := [p for p in q["covers"].split(";") if p.strip()]):
                self._add("line", q["part"], pats, line=i)
        p = Path(root) / FILE
        if p.is_file():
            try:
                d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
                self.problems.append(f"{FILE} can't be read: {str(exc).splitlines()[0]}")
                d = {}
            if not isinstance(d, dict):
                self.problems.append(f"{FILE} should hold lines, inside, product, drawn or later")
                d = {}
            for name, v in self._items(d, "lines"):
                if isinstance(v, dict) and "parts" not in v:  # a group of the BOM
                    for part, w in v.items():
                        self._line(str(part), w, str(name))
                else:
                    self._line(name, v, "")
            for kind in ASIDE:
                for name, v in self._items(d, kind):
                    self._add(kind, name, v)
            self.problems += [f"{FILE}: nothing reads {k}" for k in d if k not in ("lines", *ASIDE)]

    def _items(self, d: Mapping[str, Any], key: str) -> List[Tuple[str, Any]]:
        v = d.get(key) or {}
        if not isinstance(v, dict):
            self.problems.append(f"{FILE}: {key} should be names with patterns")
            return []
        return [(str(a), b) for a, b in v.items()]

    def _line(self, name: str, v: Any, group: str) -> None:
        from env_core import buying

        hit = [i for i, q in enumerate(self.lines) if q["part"] and q["qty"] and (not group or q["group"] == group) and name in (q["part"], q["sku"], buying.key_of(q["sku"], q["part"]))]
        if not hit:
            self.problems.append(f"The BOM has no line called {name}" + (f" in {group}" if group else ""))
            return
        if len(hit) > 1:
            self.problems.append(f"The BOM has {len(hit)} lines called {name}. The first one counts. Put it under its group in {FILE}")
        self._add("line", self.lines[hit[0]]["part"], v, line=hit[0])

    def _add(self, by: str, name: str, v: Any, line: Optional[int] = None) -> None:
        say = v if isinstance(v, dict) else {"parts": v}
        pats = say.get("parts")
        pats = [pats] if isinstance(pats, str) else pats
        if not isinstance(pats, list) or not pats:
            self.problems.append(f"{name} needs a list of patterns")
            return
        q = self.lines[line] if line is not None else {}
        self.entries.append({"by": by, "name": name, "line": line, "pats": [_pattern(p) for p in pats], "lot": bool(say.get("lot")), "note": str(say.get("note") or "")[:300], "hit": set(),
                             "bodies": [], "wires": [], "count": 0, "group": q.get("group", ""), "made": bool(q and made_here(q)), "process": q.get("process", ""), "material": q.get("material", "")})  # fmt: skip

    def find(self, file: str, *names: str) -> Optional[Tuple[int, bool]]:
        """Which entry has this body, and whether it is one of the pieces. Remembers it for the count."""
        for i, e in enumerate(self.entries):
            for k, (f, n, counts) in enumerate(e["pats"]):
                if fnmatchcase(file, f) and any(fnmatchcase(x, n) for x in names):
                    e["hit"].add(k)
                    e["count"] += counts
                    e["wires" if file == WIRE else "bodies"].append(names[-1])
                    return i, counts
        self.open.append(names[-1])
        return None

    def report(self, copies: int = 1) -> Dict[str, Any]:
        """The list with its counts, and what doesn't fit."""
        from env_core import buying

        out, bad = [], list(self.problems)
        for e in self.entries:
            r = {k: v for k, v in e.items() if k not in ("pats", "hit")}
            r["count"] *= copies
            if e["line"] is not None:
                r["qty"] = buying.number(self.lines[e["line"]]["qty"]) or 1
                r["differs"] = bool(not e["lot"] and e["count"] and r["count"] != r["qty"])
            bad += [f"Nothing in the CAD is called {'' if f == '*' else f + '/'}{n} ({e['name']})" for k, (f, n, _) in enumerate(e["pats"]) if k not in e["hit"]]
            out.append(r)
        return {"entries": out, "open": self.open, "problems": bad}


_HERE = re.compile(r"\s*(made (by us|here|in.?house)|in.?house|self.?made|ourselves)\s*", re.I)


def made_here(q: Mapping[str, str]) -> bool:
    """A BOM line that says in its supplier column that you make it yourself."""
    return bool(_HERE.fullmatch(q.get("shop") or ""))


def read(root: Path) -> Optional[Covers]:
    """None when the project doesn't say, so that nothing changes for it."""
    c = Covers(Path(root))
    return c if c.entries or c.problems else None


def describe(rep: Mapping[str, Any]) -> List[str]:
    """Plain lines for the command line: what is where, and which counts differ."""
    ents = rep.get("entries") or []
    lines = [e for e in ents if e["by"] == "line" and e["bodies"]]
    out = [f"{sum(len(e['bodies']) for e in lines)} drawn parts are on {len(lines)} BOM lines"]
    for kind, word in ASIDE.items():
        some = [e for e in ents if e["by"] == kind and e["bodies"]]
        if some:
            out.append(f"{sum(len(e['bodies']) for e in some)}: {word.lower()} ({', '.join(e['name'] for e in some)})")
    out.append(f"{len(rep.get('open') or [])} are on no line" + (":" if rep.get("open") else ""))
    out += [f"  {n}" for n in rep.get("open") or []]
    out += [f"Counts differ: {e['name']}{' in ' + e['group'] if e['group'] else ''}, {e['qty']:g} in the BOM, {e['count']:g} drawn" + (f". {e['note']}" if e["note"] else "") for e in lines if e.get("differs")]
    return out + [f"To sort out: {p}" for p in rep.get("problems") or []]
