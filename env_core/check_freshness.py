"""Which check results were made from CAD that has changed since.

Each grading run stores a fingerprint of the CAD files it saw in `check_inputs.json`, beside its results. Fingerprints
survive cloning and copying. Older results have none, so they are compared by date, which can only say "maybe".
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml

from env_core import cad_context, cad_model

FILE = "check_inputs.json"
# Everything else counts as using the CAD, project-specific checks included: rerunning one too many is the safe mistake
NO_CAD_PREFIXES = ("sw.", "elec.")
NO_CAD = {"sys.requirements_integrity", "sys.adversarial_stress_suite"}
CAD_ANYWAY = {"elec.thermal_enclosure", "elec.harness_power_flow", "elec.pcb_mechanical_envelope"}


def uses_cad(check_id: str) -> bool:
    return check_id in CAD_ANYWAY or not (check_id in NO_CAD or check_id.startswith(NO_CAD_PREFIXES))


def _key(p: Path) -> Tuple[str, int, int]:
    st = p.stat()
    return str(p), st.st_size, st.st_mtime_ns


@lru_cache(maxsize=2048)
def _sha_cached(path_str: str, size: int, mtime_ns: int) -> str:
    h = hashlib.sha256()
    with open(path_str, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=2048)
def _links_cached(path_str: str, size: int, mtime_ns: int) -> Tuple[str, ...]:
    links = cad_context._document(Path(path_str)).get("links")
    if not isinstance(links, dict):
        return ()
    return tuple(str(v["path"]) for v in links.values() if isinstance(v, dict) and v.get("path"))


def _sha(p: Path) -> str:
    return _sha_cached(*_key(p))


def cad_files(root: Path) -> Dict[str, Path]:
    """The assemblies and part files named in `system.yaml`, plus every recursively linked `.sc` part."""
    root = Path(root).resolve()
    seed: Set[Path] = {Path(m["path"]).resolve() for m in cad_model.find_models(root)}
    try:
        raw_sys = yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}
        if isinstance(raw_sys, dict):
            mech = raw_sys.get("mechanical")
            if isinstance(mech, dict):
                seed |= {(root / str(p)).resolve() for p in mech.get("part_files") or [] if p}
    except (OSError, AttributeError, TypeError, yaml.YAMLError, UnicodeDecodeError):
        pass

    visited: Set[Path] = set()
    queue: deque[Path] = deque(sorted(seed))
    while queue:
        cur = queue.popleft()
        if cur in visited or not cur.is_file():
            continue
        visited.add(cur)
        if cur.suffix.lower() != ".sc":
            continue
        try:
            rels = _links_cached(*_key(cur))
        except (OSError, ValueError, TypeError):
            rels = ()
        for rel in rels:
            child = (cur.parent / rel).resolve()
            if child not in visited and child.is_file():
                queue.append(child)

    out: Dict[str, Path] = {}
    for p in sorted(visited):
        if p.is_relative_to(root):
            key = p.relative_to(root).as_posix()
        else:
            key = f"ext:{p.as_posix()}"
        out[key] = p
    return out


def fingerprint(root: Path) -> Dict[str, str]:
    return {rel: _sha(p) for rel, p in cad_files(root).items()}


def _load(out_dir: Path) -> Dict[str, Any]:
    try:
        d = json.loads((Path(out_dir) / FILE).read_text(encoding="utf-8"))
        return d if isinstance(d.get("runs"), dict) and isinstance(d.get("checks"), dict) else {"runs": {}, "checks": {}}
    except (OSError, ValueError, AttributeError):
        return {"runs": {}, "checks": {}}


def record(out_dir: Path, seen: Dict[str, str], fresh_check_ids: Iterable[str]) -> None:
    """Call with the fingerprint taken before the run, and only the checks that really ran (not cached ones)."""
    d = _load(out_dir)
    run = hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:16]
    d["runs"][run] = seen
    d["checks"].update({c: run for c in fresh_check_ids if uses_cad(c)})
    d["runs"] = {k: v for k, v in d["runs"].items() if k in set(d["checks"].values())}
    (Path(out_dir) / FILE).write_text(json.dumps(d, indent=1), encoding="utf-8")


def outdated(root: Path, cards: Iterable[Dict[str, Any]], *, out_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Results to run again: `check_id`, `title`, the `changed` files, and `sure` (False when judged by date)."""
    cards = [c for c in cards if uses_cad(str(c.get("check_id"))) and c.get("status") not in ("UNVERIFIED", "SKIPPED", "NOT_CHECKED")]
    if not cards:
        return []
    root = Path(root).resolve()
    files = cad_files(root)
    d = _load(Path(out_dir).resolve() if out_dir is not None else (root / "reports" / "env_dossier"))
    now = {rel: _sha(p) for rel, p in files.items()} if d["checks"] else {}
    out = []
    for c in cards:
        seen = d["runs"].get(d["checks"].get(c.get("check_id")))
        if seen is not None:
            changed, sure = sorted(k for k in seen.keys() | now.keys() if seen.get(k) != now.get(k)), True
        else:
            try:
                when = datetime.fromisoformat(str(c.get("timestamp_utc")).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            changed, sure = [k for k, p in files.items() if p.stat().st_mtime > when + 2], False
        if changed:
            out.append({"check_id": c["check_id"], "title": c.get("title") or c["check_id"], "changed": changed[:12], "changed_count": len(changed), "sure": sure})
    return out
