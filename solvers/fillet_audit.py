"""Broken fillets, shapes that miss each other, and sharp inside corners (`mech.fillets`).

The finding itself is made by env_core/fillet_audit.py, from the CAD's own faces. This runs it on every part file and
keeps each part's answer until the file changes.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Dict, List, Tuple

import numpy as np

from env_core import cad_surface, fillet_audit
from env_core.registry import REGISTRY
from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier

VERSION = 3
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


def _safe_audit_surface(s: Any) -> List[Dict[str, Any]]:
    """Guard empty surfaces and degenerate zero-length triangles before calling `env_core.fillet_audit.audit`."""
    try:
        P, N, F = s
        if len(P) == 0 or len(F) == 0:
            return []
        P_arr = np.asarray(P, dtype=np.float64)
        F_arr = np.asarray(F, dtype=np.int64)
        # Drop degenerate zero-area triangles (which can cause L.max() == 0 division in seams)
        e1 = P_arr[F_arr[:, 1]] - P_arr[F_arr[:, 0]]
        e2 = P_arr[F_arr[:, 2]] - P_arr[F_arr[:, 0]]
        area2 = np.linalg.norm(np.cross(e1, e2), axis=1)
        keep = area2 > 1e-12
        if not np.any(keep):
            return []
        if not np.all(keep):
            s = (P, N, F_arr[keep])
        return fillet_audit.audit(s)
    except (ValueError, ZeroDivisionError, IndexError):
        return []


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """Write cache JSON atomically via temp file + os.replace to prevent ThreadPool races."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _part(f: Path, cache: Path) -> Dict[str, Any]:
    key = hashlib.sha256(f.read_bytes() + f"{VERSION}".encode()).hexdigest()[:24]
    kept = cache / f"{key}.json"
    if kept.is_file():
        try:
            return json.loads(kept.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    with tempfile.TemporaryDirectory(prefix="veriment_fillets_") as td:
        surfaces = cad_surface.export(f, Path(td), chord=0.05)
    out = {"file": f.name, "read": bool(surfaces), "bodies": {n: _safe_audit_surface(s) for n, s in surfaces.items()}}
    if surfaces:
        _atomic_write_json(kept, out)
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
    found: List[Tuple[str, str, Dict[str, Any]]] = [
        (p["file"], b, q)
        for p in parts
        for b, l in p["bodies"].items()
        if b not in skip
        for q in l
    ]
    # Disambiguate colliding body names across multiple `.sc` files while preserving bare body name when unique
    body_files: Dict[str, set[str]] = {}
    for p in parts:
        for b in p["bodies"]:
            body_files.setdefault(b, set()).add(p["file"])
    n = Counter(q["kind"] for _, _, q in found)
    ranked: List[Any] = []
    for fname, b in dict.fromkeys((fname, b) for fname, b, _ in found):
        entity_label = f"{fname}:{b}" if len(body_files.get(b, ())) > 1 else b
        mine = sorted(
            (q for cf, cb, q in found if cf == fname and cb == b and matters(q)),
            key=lambda q: (ORDER.index(q["kind"]), -q["length"]),
        )
        for q in mine[:SHOWN]:
            ranked.append((ORDER.index(q["kind"]), Culprit(entity_label, q["text"], Status.FAIL if q["kind"] == "stops" else Status.WARN, q["at"], FIX[q["kind"]])))
        if len(mine) > SHOWN:
            ranked.append((len(ORDER), Culprit(entity_label, f"{len(mine) - SHOWN} more corners like these", Status.WARN)))
    culprits = [c for _, c in sorted(ranked, key=lambda r: r[0])]
    status = Status.FAIL if n["stops"] else Status.WARN if culprits or unread else Status.PASS
    words = [
        f"{n['stops']} rounds that stop short",
        f"{n['near']} corners that miss a rim",
        f"{n['clash']} radius jumps",
        f"{n['inside']} sharp inside corners",
        f"{n['scrap']} leftover strips",
    ]
    return [GradeCard(
        **card, status=status, elapsed_s=time.perf_counter() - t0, culprits=culprits,
        summary=f"{len(parts) - len(unread)} part files checked: " + ", ".join(words) + "." + (f" Not read: {', '.join(unread[:4])}." if unread else ""),
        confidence_note="Reads shape only. How much an inside corner matters depends on the load, so check the worst with FEA.",
        metrics=[
            Metric("Rounds that stop short", n["stops"], "", "0", None, Status.FAIL if n["stops"] else Status.PASS),
            Metric("Corners that miss a rim", n["near"], "", "0", None, Status.WARN if n["near"] else Status.PASS),
            Metric("Radius jumps", n["clash"], "", "0", None, Status.WARN if n["clash"] else Status.PASS),
            Metric("Sharp inside corners", n["inside"], ""),
            Metric("Leftover strips", n["scrap"], "", "0", None, Status.WARN if n["scrap"] else Status.PASS),
        ],
        raw=dict(n),
    )]
