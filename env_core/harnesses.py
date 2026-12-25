"""Harnesses for the workbench: the order sheet's cut length against the wire as routed in CAD.

The order sheet is any CSV with a harness ID column and a length column in mm. Name it in `system.yaml`, or it is found
by its column names. Routes say which wire bodies one harness runs through, because harnesses share bundles:

    harness:
      table: docs/harness_bom.csv
      routes:
        H-MOTOR-Z: [Wire_MotZ]
        H-ENDSTOP: {X: [Wire_EndX, Wire_Trunk], Y: [Wire_EndY, Wire_Trunk]}   # several copies, several paths

Only round wire can be measured. A ribbon cable that bends in all three directions can't be told apart from round wire
and would come out too long, so give ribbon cables no route.

Without a route, wires whose name starts with the harness ID are shown as a guess, and no length is judged.
"""

from __future__ import annotations

import csv
from fnmatch import fnmatchcase
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

import yaml

SEARCH_DIRS = ("", "docs", "eda", "wiring", "harness")
SURE_WITHIN = 0.03  # measured lengths come out about 1 to 2 % off
_ID = re.compile(r"harness[ _]?(id|name)?$|^wire[ _]?id$", re.I)
_LENGTH = re.compile(r"(length|cut).*mm", re.I)
_QTY = re.compile(r"^(qty|quantity|count)", re.I)
_WIRE = re.compile(r"(^|[_\- ])(wire|harness|cable|loom)([_\- ]|$)", re.I)


def tube_length(volume: float, area: float, thinnest: float = math.inf) -> Optional[float]:
    """Length of a round wire from its volume and surface: V = πr²L and S = 2πrL + 2πr². None if it can't be a round wire.

    `thinnest` is the body's smallest outside size: a round wire is never thinner than its own diameter.
    """
    volume, area = abs(volume), abs(area)
    if volume <= 0 or area <= 0:
        return None
    lo, hi = 1e-6, (volume / (2 * math.pi)) ** (1 / 3)

    def over(r: float) -> float:
        return 2 * volume / r + 2 * math.pi * r * r - area

    if over(hi) > 0:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if over(mid) > 0 else (lo, mid)
    length = volume / (math.pi * hi * hi)
    return length if length > 8 * hi and thinnest > 1.9 * hi else None


def _config(root: Path) -> Dict[str, Any]:
    try:
        h = (yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}).get("harness")
        return h if isinstance(h, dict) else {}
    except (OSError, AttributeError, UnicodeDecodeError, yaml.YAMLError):
        return {}


def read_table(path: Path) -> List[Dict[str, Any]]:
    """Harness rows, or [] when the file isn't a harness table."""
    try:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            rows = list(csv.reader(f))
    except (OSError, csv.Error):
        return []
    if len(rows) < 2:
        return []
    head = [h.strip() for h in rows[0]]
    key = next((i for i, h in enumerate(head) if _ID.search(h)), None)
    length = next((i for i, h in enumerate(head) if _LENGTH.search(h)), None)
    if key is None or length is None:
        return []
    qty = next((i for i, h in enumerate(head) if _QTY.search(h)), None)
    out = []
    for r in rows[1:]:
        if len(r) <= max(key, length) or not r[key].strip():
            continue
        m = re.search(r"\d+(\.\d+)?", r[length].replace(",", ""))
        out.append({
            "id": r[key].strip(), "cut_mm": float(m.group()) if m else None,
            "qty": r[qty].strip() if qty is not None and qty < len(r) else "",
            "details": [{"label": h.replace("_", " "), "value": v.strip()} for i, (h, v) in enumerate(zip(head, r)) if i not in (key, length, qty) and v.strip()],
        })
    return out


def find_tables(root: Path, cfg: Dict[str, Any]) -> List[Path]:
    root = Path(root).resolve()
    if cfg.get("table"):
        p = (root / str(cfg["table"])).resolve()
        return [p] if p.is_relative_to(root) and p.is_file() else []
    return [p for d in SEARCH_DIRS for p in sorted((root / d).glob("*.csv")) if read_table(p)]


def _plain(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def is_wire(body: str) -> bool:
    return bool(_WIRE.search(body))


def _routes(cfg: Dict[str, Any], hid: str, wires: List[str], known: List[str]) -> List[Dict[str, Any]]:
    given = (cfg.get("routes") or {}).get(hid) if isinstance(cfg.get("routes"), dict) else None
    if given:
        out = []
        for name, patterns in (given.items() if isinstance(given, dict) else [("", given)]):
            bodies, missing = [], []
            for p in [patterns] if isinstance(patterns, str) else patterns or []:
                hit = [b for b in known if b == p or fnmatchcase(b, str(p))]
                bodies += [b for b in hit if b not in bodies]
                missing += [] if hit else [str(p)]
            out.append({"name": str(name), "bodies": bodies, "missing": missing, "given": True})
        return out
    key = _plain(hid)
    hit = [w for w in wires if len(key) > 3 and _plain(re.sub(r"^(wire|cable|harness)[_\- ]*", "", w, flags=re.I)).startswith(key)]
    return [{"name": "", "bodies": hit, "missing": [], "given": False}] if hit else []


def judge(cut_mm: Optional[float], routed_mm: Optional[float]) -> str:
    """`short`, `close` (inside the measuring error), `ok`, or `unknown`."""
    if not cut_mm or not routed_mm:
        return "unknown"
    spare = cut_mm - routed_mm
    if abs(spare) <= routed_mm * SURE_WITHIN:
        return "close"
    return "ok" if spare > 0 else "short"


def load(root: Path, measures: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Every harness, its routes and lengths. `measures` is `cad_model.measures` for the drawn assembly."""
    root = Path(root).resolve()
    cfg = _config(root)
    wires = [b for b in measures if is_wire(b)]
    lengths = {b: tube_length(m["volume_mm3"], m["area_mm2"], min(m["size_mm"])) for b, m in measures.items() if m.get("closed")}
    tables = find_tables(root, cfg)
    rows: Dict[str, Dict[str, Any]] = {}
    for t in tables:
        rel = t.relative_to(root).as_posix()
        for r in read_table(t):
            first = rows.setdefault(r["id"], {**r, "source": rel, "conflicts": []})
            if first["source"] != rel and first["cut_mm"] != r["cut_mm"]:
                first["conflicts"].append({"source": rel, "cut_mm": r["cut_mm"]})
    used = set()
    rank = {"short": 0, "unknown": 1, "close": 2, "ok": 3}
    for h in rows.values():
        h["routes"] = _routes(cfg, h["id"], wires, list(measures))
        for r in h["routes"]:
            used.update(r["bodies"])
            each = [lengths.get(b) for b in r["bodies"]]
            r["routed_mm"] = round(sum(each)) if r["given"] and each and None not in each and not r["missing"] else None
            r["state"] = judge(h["cut_mm"], r["routed_mm"])
        h["state"] = min((r["state"] for r in h["routes"]), key=rank.__getitem__, default="unknown")
    return {
        "harnesses": list(rows.values()),
        "tables": [t.relative_to(root).as_posix() for t in tables],
        "missing_table": str(cfg["table"]) if cfg.get("table") and not tables else "",
        "wires": [{"body": b, "length_mm": round(lengths[b]) if lengths.get(b) else None, "used": b in used} for b in wires],
    }
