"""What each part is made of, how it is made and which subassembly it belongs to: `parts.yaml` in the project folder.

    groups:                       # subassemblies, in the order the parts list shows them
      - {name: Frame, parts: [Q1_Frame_*, Q1_Top_Crown_Arch]}
    materials:
      - {material: ASA, process: 3D print, parts: [Q1_Frame_*]}

Names are part names in the assembly, and `*` stands for anything. The first match wins. A material set in SolidCraft is
used when this file has none. Parts in no group are listed last, sorted by kind.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import yaml

FILE = "parts.yaml"


def _rules(raw: Any, key: str, bad: List[str]) -> List[Tuple[Dict[str, str], List[str]]]:
    out = []
    for r in raw if isinstance(raw, list) else []:
        parts = r.get("parts") if isinstance(r, dict) else None
        if not isinstance(r, dict) or not str(r.get(key) or "").strip() or not isinstance(parts, list):
            bad.append(f"Each entry needs {key} and parts")
            continue
        out.append(({k: str(v)[:60] for k, v in r.items() if k != "parts" and v is not None}, [str(p) for p in parts]))
    return out


def describe(root: Path, tree: List[Dict[str, Any]], cad: Mapping[str, str]) -> Dict[str, Any]:
    """Add material, process and group to each part of `tree`. `cad` maps body names to SolidCraft materials."""
    bad: List[str] = []
    p = Path(root) / FILE
    d: Any = {}
    if p.is_file():
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            bad.append(f"{FILE} can't be read: {str(exc).splitlines()[0]}")
        if not isinstance(d, dict):
            d = {}
            bad.append(f"{FILE} should hold groups and materials")
    groups, mats = _rules(d.get("groups"), "name", bad), _rules(d.get("materials"), "material", bad)
    names = [t["name"] for t in tree]
    for _, pats in (*groups, *mats):
        bad += [f"No part is called {x}" for x in pats if not any(fnmatchcase(n, x) for n in names)]
    find = lambda rules, n: next((r for r, pats in rules if any(fnmatchcase(n, x) for x in pats)), {})  # noqa: E731
    for t in tree:
        m, g = find(mats, t["name"]), find(groups, t["name"])
        own = {cad.get(b, "") for b in t["bodies"]} - {"", "Default"}
        t.update(material=m.get("material") or (own.pop() if len(own) == 1 else ""), process=m.get("process", ""), group=g.get("name", ""))
    return {"groups": [g["name"] for g, _ in groups], "problems": bad if names else []}
