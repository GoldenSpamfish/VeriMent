"""Which check results were made from CAD that has changed since.

Each grading run stores a fingerprint of the CAD files it saw in `check_inputs.json`, beside its results. Fingerprints
survive cloning and copying. Older results have none, so they are compared by date, which can only say "maybe".
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple

import yaml

from env_core import cad_context, cad_model

FILE = "check_inputs.json"
# Everything else counts as using the CAD, project-specific checks included: rerunning one too many is the safe mistake
NO_CAD_PREFIXES = ("sw.", "elec.")
NO_CAD = {"sys.requirements_integrity", "sys.adversarial_stress_suite"}
CAD_ANYWAY = {"elec.thermal_enclosure", "elec.harness_power_flow", "elec.pcb_mechanical_envelope"}

_sha_cache: Dict[Tuple[str, int, int], str] = {}
_link_cache: Dict[Tuple[str, int, int], List[str]] = {}


def uses_cad(check_id: str) -> bool:
    return check_id in CAD_ANYWAY or not (check_id in NO_CAD or check_id.startswith(NO_CAD_PREFIXES))


def _key(p: Path) -> Tuple[str, int, int]:
    st = p.stat()
    return str(p), st.st_size, st.st_mtime_ns


def _sha(p: Path) -> str:
    k = _key(p)
    if k not in _sha_cache:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        _sha_cache[k] = h.hexdigest()
    return _sha_cache[k]


def cad_files(root: Path) -> Dict[str, Path]:
    """The assemblies and part files named in `system.yaml`, and every part those assemblies link."""
    root = Path(root).resolve()
    files: Set[Path] = {m["path"] for m in cad_model.find_models(root)}
    try:
        mech = (yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}).get("mechanical") or {}
        files |= {(root / str(p)).resolve() for p in mech.get("part_files") or []}
    except (OSError, AttributeError, TypeError, yaml.YAMLError, UnicodeDecodeError):
        pass
    for asm in [p for p in files if p.is_file()]:
        k = _key(asm)
        if k not in _link_cache:
            links = cad_context._document(asm).get("links")
            _link_cache[k] = [str(v["path"]) for v in links.values() if isinstance(v, dict) and v.get("path")] if isinstance(links, dict) else []
        files |= {(asm.parent / rel).resolve() for rel in _link_cache[k]}
    return {p.relative_to(root).as_posix(): p for p in sorted(files) if p.is_relative_to(root) and p.is_file()}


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


def outdated(root: Path, cards: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Results to run again: `check_id`, `title`, the `changed` files, and `sure` (False when judged by date)."""
    cards = [c for c in cards if uses_cad(str(c.get("check_id"))) and c.get("status") not in ("UNVERIFIED", "SKIPPED", "NOT_CHECKED")]
    if not cards:
        return []
    root = Path(root).resolve()
    files = cad_files(root)
    d = _load(root / "reports" / "env_dossier")
    now = fingerprint(root) if d["checks"] else {}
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
