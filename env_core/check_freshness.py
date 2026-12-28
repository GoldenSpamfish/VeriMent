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
import threading
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml

from env_core import cad_context, cad_model, fast_yaml

FILE = "check_inputs.json"
# Everything else counts as using the CAD, project-specific checks included: rerunning one too many is the safe mistake
NO_CAD_PREFIXES = ("sw.", "elec.")
NO_CAD = {"sys.requirements_integrity", "sys.adversarial_stress_suite"}
CAD_ANYWAY = {"elec.thermal_enclosure", "elec.harness_power_flow", "elec.pcb_mechanical_envelope"}

_CACHE_LOCK = threading.Lock()
_CAD_FILES_CACHE: Dict[str, Tuple[Tuple[int, int], Tuple[Tuple[str, int, int], ...], Tuple[str, ...], Dict[str, Path]]] = {}
_LOAD_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
_OUTDATED_CACHE: Dict[Tuple[str, str], Tuple[Any, List[Dict[str, Any]]]] = {}
_MAX_CACHE = 64


def _stat_sig(p: Path) -> Tuple[int, int]:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (-1, -1)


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
    root_key = str(root)
    sys_yaml = root / "system.yaml"
    sys_sig = _stat_sig(sys_yaml)

    with _CACHE_LOCK:
        hit = _CAD_FILES_CACHE.get(root_key)
    if hit is not None and hit[0] == sys_sig:
        cached_file_sigs, missing_cands, cached_out = hit[1], hit[2], hit[3]
        valid = True
        for p_str, mtime_ns, size in cached_file_sigs:
            try:
                st = Path(p_str).stat()
                if st.st_mtime_ns != mtime_ns or st.st_size != size:
                    valid = False
                    break
            except OSError:
                valid = False
                break
        if valid and missing_cands:
            for mp_str in missing_cands:
                if Path(mp_str).is_file():
                    valid = False
                    break
        if valid:
            return dict(cached_out)

    seed: Set[Path] = set()
    missing_set: Set[str] = set()
    try:
        raw_sys = fast_yaml.load_yaml_file(sys_yaml, copy_result=False) if sys_sig[0] != -1 else {}
        if isinstance(raw_sys, dict):
            mech = raw_sys.get("mechanical")
            if isinstance(mech, dict):
                for key in cad_model.MODEL_KEYS:
                    rel = mech.get(key)
                    if isinstance(rel, str) and rel.lower().endswith((".sc", ".step", ".stp")):
                        path = (root / rel).resolve()
                        if path.is_relative_to(root):
                            if path.is_file():
                                seed.add(path)
                            else:
                                missing_set.add(str(path))
                for p in mech.get("part_files") or []:
                    if p:
                        path = (root / str(p)).resolve()
                        if path.is_file():
                            seed.add(path)
                        else:
                            missing_set.add(str(path))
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
            if child not in visited:
                if child.is_file():
                    queue.append(child)
                else:
                    missing_set.add(str(child))

    out: Dict[str, Path] = {}
    file_sigs: List[Tuple[str, int, int]] = []
    for p in sorted(visited):
        if p.is_relative_to(root):
            key = p.relative_to(root).as_posix()
        else:
            key = f"ext:{p.as_posix()}"
        out[key] = p
        try:
            st = p.stat()
            file_sigs.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            pass

    with _CACHE_LOCK:
        if len(_CAD_FILES_CACHE) >= _MAX_CACHE:
            _CAD_FILES_CACHE.pop(next(iter(_CAD_FILES_CACHE)))
        _CAD_FILES_CACHE[root_key] = (sys_sig, tuple(file_sigs), tuple(sorted(missing_set)), dict(out))
    return out


def fingerprint(root: Path) -> Dict[str, str]:
    return {rel: _sha(p) for rel, p in cad_files(root).items()}


def _load(out_dir: Path) -> Dict[str, Any]:
    p = Path(out_dir) / FILE
    sig = _stat_sig(p)
    if sig[0] == -1:
        return {"runs": {}, "checks": {}}
    key = str(p.resolve())
    with _CACHE_LOCK:
        hit = _LOAD_CACHE.get(key)
        if hit is not None and hit[0] == sig[0] and hit[1] == sig[1]:
            return hit[2]
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        res = d if isinstance(d.get("runs"), dict) and isinstance(d.get("checks"), dict) else {"runs": {}, "checks": {}}
    except (OSError, ValueError, AttributeError):
        res = {"runs": {}, "checks": {}}
    with _CACHE_LOCK:
        if len(_LOAD_CACHE) >= _MAX_CACHE:
            _LOAD_CACHE.pop(next(iter(_LOAD_CACHE)))
        _LOAD_CACHE[key] = (sig[0], sig[1], res)
    return res


def record(out_dir: Path, seen: Dict[str, str], fresh_check_ids: Iterable[str]) -> None:
    """Call with the fingerprint taken before the run, and only the checks that really ran (not cached ones)."""
    prev = _load(out_dir)
    d = {"runs": dict(prev["runs"]), "checks": dict(prev["checks"])}
    run = hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:16]
    d["runs"][run] = seen
    d["checks"].update({c: run for c in fresh_check_ids if uses_cad(c)})
    d["runs"] = {k: v for k, v in d["runs"].items() if k in set(d["checks"].values())}
    out_p = Path(out_dir) / FILE
    out_p.write_text(json.dumps(d, indent=1), encoding="utf-8")
    with _CACHE_LOCK:
        _LOAD_CACHE.pop(str(out_p.resolve()), None)
        _OUTDATED_CACHE.clear()


def outdated(root: Path, cards: Iterable[Dict[str, Any]], *, out_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Results to run again: `check_id`, `title`, the `changed` files, and `sure` (False when judged by date)."""
    cards = [c for c in cards if uses_cad(str(c.get("check_id"))) and c.get("status") not in ("UNVERIFIED", "SKIPPED", "NOT_CHECKED")]
    if not cards:
        return []
    root = Path(root).resolve()
    eff_out = Path(out_dir).resolve() if out_dir is not None else (root / "reports" / "env_dossier")
    files = cad_files(root)
    ci_sig = _stat_sig(eff_out / FILE)
    files_sig = tuple((rel, _stat_sig(p)) for rel, p in files.items())
    cards_sig = tuple((c.get("check_id"), c.get("title"), c.get("status"), c.get("timestamp_utc")) for c in cards)
    cache_key = (str(root), str(eff_out))
    full_sig = (ci_sig, files_sig, cards_sig)

    with _CACHE_LOCK:
        hit = _OUTDATED_CACHE.get(cache_key)
        if hit is not None and hit[0] == full_sig:
            return [{**row, "changed": list(row["changed"])} for row in hit[1]]

    d = _load(eff_out)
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

    with _CACHE_LOCK:
        if len(_OUTDATED_CACHE) >= _MAX_CACHE:
            _OUTDATED_CACHE.pop(next(iter(_OUTDATED_CACHE)))
        _OUTDATED_CACHE[cache_key] = (full_sig, [{**row, "changed": list(row["changed"])} for row in out])
    return out
