"""Broken fillets, shapes that miss each other, and sharp inside corners (`mech.fillets`).

The finding itself is made by env_core/fillet_audit.py, from the CAD's own faces. This runs it on every part file and
keeps each part's answer until the file changes.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile
import time
from typing import Any, Dict, List

from env_core import cad_surface, fillet_audit
from env_core.registry import REGISTRY
from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier

VERSION = 1
FIX = {
    "stops": "Give the block below the same corner radius, or draw both from one outline, so the round runs the full height.",
    "near": "Make the two outlines line up, or slope one into the other with a flare.",
    "clash": "Use one radius along the whole corner.",
    "inside": "Add a fillet here if nothing has to seat in the corner. Compare the stress before and after.",
    "scrap": "Move one of the two shapes so their faces meet exactly.",
}
INSIDE_LONG_MM = 20.0
INSIDE_WALL_MM = 8.0
SHOWN = 6  # per part. The rest are counted
ORDER = ["stops", "clash", "near", "inside", "scrap"]  # worst first


def _part(f: Path, cache: Path) -> Dict[str, Any]:
    key = hashlib.sha256(f.read_bytes() + f"{VERSION}".encode()).hexdigest()[:24]
    kept = cache / f"{key}.json"
    if kept.is_file():
        try:
            return json.loads(kept.read_text(encoding="utf-8"))
        except ValueError:
            pass
    with tempfile.TemporaryDirectory(prefix="veriment_fillets_") as td:
        surfaces = cad_surface.export(f, Path(td), chord=0.05)
    out = {"file": f.name, "read": bool(surfaces), "bodies": {n: fillet_audit.audit(s) for n, s in surfaces.items()}}
    if surfaces:
        cache.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps(out), encoding="utf-8")
    return out


def matters(q: Dict[str, Any]) -> bool:
    """Short or thin inside corners are counted but not listed."""
    return q["kind"] != "inside" or (q["length"] >= INSIDE_LONG_MM and q.get("wall", 0) >= INSIDE_WALL_MM)


@REGISTRY.register(
    solver_id="fillet_audit", check_ids=["mech.fillets"], tier=Tier.T1_LIVE_GEOM,
    description="Fillets that stop short, corners that miss each other, and sharp inside corners, read from the CAD's own faces.",
)
def run_fillet_audit(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    t0 = time.perf_counter()
    mech = design.mechanical or {}
    policy = mech.get("fillets") or {}
    skip = set(policy.get("ignore_bodies") or [])
    files = [p for p in (design.resolve_path(q) for q in mech.get("part_files") or []) if p.is_file() and p.suffix.lower() == ".sc"]
    if not files:
        return []
    card = dict(check_id="mech.fillets", title="Fillets and corners", discipline="dfm", tier=Tier.T1_LIVE_GEOM, solver="solvers.fillet_audit")
    with ThreadPoolExecutor(3) as ex:
        parts = list(ex.map(lambda f: _part(f, Path(out_dir) / ".cache" / "fillet_audit"), files))
    unread = [p["file"] for p in parts if not p["read"]]
    if len(unread) == len(parts):
        return [GradeCard(**card, status=Status.SKIPPED, summary="SolidCraft could not export any part, so nothing was checked.", elapsed_s=time.perf_counter() - t0)]
    found = [(b, q) for p in parts for b, l in p["bodies"].items() if b not in skip for q in l]
    n = Counter(q["kind"] for _, q in found)
    ranked: List[Any] = []
    for b in dict.fromkeys(b for b, _ in found):
        mine = sorted((q for c, q in found if c == b and matters(q)), key=lambda q: (ORDER.index(q["kind"]), -q["length"]))
        for q in mine[:SHOWN]:
            ranked.append((ORDER.index(q["kind"]), Culprit(b, q["text"], Status.FAIL if q["kind"] == "stops" else Status.WARN, q["at"], FIX[q["kind"]])))
        if len(mine) > SHOWN:
            ranked.append((len(ORDER), Culprit(b, f"{len(mine) - SHOWN} more corners like these", Status.WARN)))
    culprits = [c for _, c in sorted(ranked, key=lambda r: r[0])]
    status = Status.FAIL if n["stops"] else Status.WARN if culprits or unread else Status.PASS
    words = [f"{n['stops']} rounds that stop short", f"{n['near']} corners that miss a rim", f"{n['clash']} radius jumps", f"{n['inside']} sharp inside corners"]
    return [GradeCard(
        **card, status=status, elapsed_s=time.perf_counter() - t0, culprits=culprits,
        summary=f"{len(parts) - len(unread)} part files checked: " + ", ".join(words) + "." + (f" Not read: {', '.join(unread[:4])}." if unread else ""),
        confidence_note="Reads shape only. How much an inside corner matters depends on the load, so check the worst with FEA.",
        metrics=[Metric("Rounds that stop short", n["stops"], "", "0", None, Status.FAIL if n["stops"] else Status.PASS), Metric("Corners that miss a rim", n["near"], "", "0", None, Status.WARN if n["near"] else Status.PASS),
                 Metric("Radius jumps", n["clash"], "", "0", None, Status.WARN if n["clash"] else Status.PASS), Metric("Sharp inside corners", n["inside"], "")],
        raw=dict(n),
    )]
