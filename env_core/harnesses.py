"""Harnesses for the workbench: the order sheet's cut length against the wire as routed in CAD.

The order sheet is any CSV with a harness ID column and a length column in mm. Name it in `system.yaml`, or it is found
by its column names. Routes say which wire bodies one harness runs through, because harnesses share bundles:

    harness:
      table: docs/harness_bom.csv
      termination_allowance_mm: 0   # optional per-harness strip/crimp/service-loop allowance added to CAD route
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
from typing import Any, Dict, List, Optional, Tuple

import yaml

SEARCH_DIRS = ("", "docs", "eda", "wiring", "harness")
SURE_WITHIN = 0.03  # measured lengths come out about 1 to 2 % off
_ID = re.compile(r"harness[ _]?(id|name)?$|^wire[ _]?id$", re.I)
_LENGTH = re.compile(r"(length|cut).*mm", re.I)
_QTY = re.compile(r"^(qty|quantity|count)", re.I)
_WIRE = re.compile(r"(^|[_\- ])(wire|harness|cable|loom)([_\- ]|$)", re.I)
_PER_WIRE_COLS = re.compile(r"^(color|colour|pin|from|to|signal|net|wire[ _]?no|conductor)$", re.I)


def tube_length_detail(
    volume: float,
    area: float,
    thinnest: float = math.inf,
) -> Tuple[Optional[float], Optional[float], str]:
    """Solve round-wire length and radius from volume & surface area, plus a failure reason when unmeasurable.

    V = pi*r^2*L and S = 2*pi*r*L + 2*pi*r^2.
    Returns `(length_mm, radius_mm, reason)`.
    """
    volume, area = abs(volume), abs(area)
    if volume <= 0 or area <= 0:
        return None, None, "zero_volume_or_area"
    lo, hi = 1e-6, (volume / (2 * math.pi)) ** (1 / 3)

    def over(r: float) -> float:
        return 2 * volume / r + 2 * math.pi * r * r - area

    if over(hi) > 0:
        return None, None, "not_cylindrical"
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if over(mid) > 0 else (lo, mid)
    length = volume / (math.pi * hi * hi)
    # A 10 mm cube yields L/r ~ 4.35; requiring L > 5.0 * r rejects cubes/blocks while
    # accepting short thick jumpers (e.g. 6 mm OD 8 AWG battery jumper >= 16 mm long).
    if length <= 5.0 * hi:
        return None, round(hi, 3), "aspect_ratio_too_short"
    if thinnest <= 1.9 * hi:
        return None, round(hi, 3), "flat_or_non_round_section"
    return length, round(hi, 3), ""


def tube_length(volume: float, area: float, thinnest: float = math.inf) -> Optional[float]:
    """Length of a round wire from its volume and surface: V = πr²L and S = 2πrL + 2πr². None if it can't be a round wire.

    `thinnest` is the body's smallest outside size: a round wire is never thinner than its own diameter.
    """
    length, _, _ = tube_length_detail(volume, area, thinnest)
    return length


def _config(root: Path) -> Dict[str, Any]:
    try:
        h = (yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}).get("harness")
        return h if isinstance(h, dict) else {}
    except (OSError, AttributeError, UnicodeDecodeError, yaml.YAMLError):
        return {}


def _parse_length_mm(raw: str) -> Optional[float]:
    """Parse a length in mm, avoiding multiplier prefixes like '2x 450 mm' -> 2."""
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return None
    # Strip leading quantity multiplier like '2x ' or '4 x '
    text = re.sub(r"^\d+\s*[xX×]\s*", "", text)
    m = re.search(r"\d+(?:\.\d+)?", text)
    return float(m.group()) if m else None


def read_table(path: Path) -> List[Dict[str, Any]]:
    """Harness rows, or [] when the file isn't a harness table.

    Aggregates per-wire cut lists (e.g. `wire_cut_list.csv` with repeated Harness IDs) cleanly
    instead of silently discarding wires 2..N.
    """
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
    per_wire_sheet = any(_PER_WIRE_COLS.search(h) for h in head)

    out: List[Dict[str, Any]] = []
    by_id: Dict[str, Dict[str, Any]] = {}
    for r in rows[1:]:
        if len(r) <= max(key, length) or not r[key].strip():
            continue
        hid = r[key].strip()
        cut_mm = _parse_length_mm(r[length])
        details = [
            {"label": h.replace("_", " "), "value": v.strip()}
            for i, (h, v) in enumerate(zip(head, r))
            if i not in (key, length, qty) and v.strip()
        ]
        if hid in by_id:
            prev = by_id[hid]
            prev["wire_rows"] = int(prev.get("wire_rows", 1)) + 1
            if cut_mm is not None:
                if prev["cut_mm"] is None:
                    prev["cut_mm"] = cut_mm
                elif abs(prev["cut_mm"] - cut_mm) > 1e-6:
                    prev.setdefault("same_file_lengths", [prev["cut_mm"]]).append(cut_mm)
                    # Governing length for a harness with multiple wire rows is the longest wire
                    if per_wire_sheet:
                        prev["cut_mm"] = max(prev["cut_mm"], cut_mm)
            continue

        entry: Dict[str, Any] = {
            "id": hid,
            "cut_mm": cut_mm,
            "qty": r[qty].strip() if qty is not None and qty < len(r) else "",
            "details": details,
            "wire_rows": 1,
        }
        by_id[hid] = entry
        out.append(entry)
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


def judge(
    cut_mm: Optional[float],
    routed_mm: Optional[float],
    *,
    allowance_mm: float = 0.0,
    max_excess_ratio: Optional[float] = None,
) -> str:
    """`short`, `close` (inside the measuring error), `long` (if `max_excess_ratio` set), `ok`, or `unknown`."""
    if not cut_mm or not routed_mm:
        return "unknown"
    target = float(routed_mm) + max(0.0, float(allowance_mm))
    spare = float(cut_mm) - target
    if abs(spare) <= target * SURE_WITHIN:
        return "close"
    if spare < 0:
        return "short"
    if max_excess_ratio is not None and float(cut_mm) > target * float(max_excess_ratio):
        return "long"
    return "ok"


def load(root: Path, measures: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Every harness, its routes and lengths. `measures` is `cad_model.measures` for the drawn assembly."""
    root = Path(root).resolve()
    cfg = _config(root)
    allowance_mm = float(cfg.get("termination_allowance_mm") or 0.0)
    max_excess_ratio = float(cfg["max_excess_ratio"]) if cfg.get("max_excess_ratio") is not None else None

    wires = [b for b in measures if is_wire(b)]
    lengths: Dict[str, Optional[float]] = {}
    reasons: Dict[str, str] = {}
    for b, m in measures.items():
        if not m.get("closed"):
            lengths[b] = None
            reasons[b] = "open_non_closed_mesh"
            continue
        size = m.get("size_mm") or []
        thinnest = min(size) if size else math.inf
        L, _, reason = tube_length_detail(m["volume_mm3"], m["area_mm2"], thinnest)
        lengths[b] = L
        reasons[b] = reason

    tables = find_tables(root, cfg)
    rows: Dict[str, Dict[str, Any]] = {}
    for t in tables:
        rel = t.relative_to(root).as_posix()
        for r in read_table(t):
            first = rows.setdefault(r["id"], {**r, "source": rel, "conflicts": []})
            if first["source"] != rel and first["cut_mm"] != r["cut_mm"]:
                first["conflicts"].append({"source": rel, "cut_mm": r["cut_mm"]})
            if r.get("same_file_lengths") and first["source"] == rel:
                for dup_len in r["same_file_lengths"][1:]:
                    first["conflicts"].append({"source": rel, "cut_mm": dup_len, "same_file": True})

    used = set()
    rank = {"short": 0, "unknown": 1, "close": 2, "long": 3, "ok": 4}
    for h in rows.values():
        h["routes"] = _routes(cfg, h["id"], wires, list(measures))
        for r in h["routes"]:
            used.update(r["bodies"])
            each = [lengths.get(b) for b in r["bodies"]]
            body_issues = [
                {"body": b, "reason": reasons.get(b, "missing_measure")}
                for b in r["bodies"]
                if lengths.get(b) is None
            ]
            r["body_issues"] = body_issues
            r["routed_mm"] = round(sum(each)) if r["given"] and each and None not in each and not r["missing"] else None
            r["state"] = judge(h["cut_mm"], r["routed_mm"], allowance_mm=allowance_mm, max_excess_ratio=max_excess_ratio)
            if h["cut_mm"] is not None and r["routed_mm"] is not None:
                r["spare_mm"] = round(float(h["cut_mm"]) - float(r["routed_mm"]) - allowance_mm)
                r["excessive_length"] = bool(float(h["cut_mm"]) > max(float(r["routed_mm"]) * 2.0, float(r["routed_mm"]) + 300.0))
        h["state"] = min((r["state"] for r in h["routes"]), key=rank.__getitem__, default="unknown")

    return {
        "harnesses": list(rows.values()),
        "tables": [t.relative_to(root).as_posix() for t in tables],
        "missing_table": str(cfg["table"]) if cfg.get("table") and not tables else "",
        "wires": [
            {
                "body": b,
                "length_mm": round(lengths[b]) if lengths.get(b) else None,
                "reason": reasons.get(b, "") if lengths.get(b) is None else "",
                "used": b in used,
            }
            for b in wires
        ],
    }


def export_route_lengths_map(loaded: Dict[str, Any]) -> Dict[str, float]:
    """Export governing (longest) CAD-measured route length in mm per harness ID for downstream power solvers."""
    out: Dict[str, float] = {}
    for h in loaded.get("harnesses") or []:
        routed = [float(r["routed_mm"]) for r in (h.get("routes") or []) if r.get("routed_mm") is not None]
        if routed:
            out[str(h["id"])] = max(routed)
    return out
