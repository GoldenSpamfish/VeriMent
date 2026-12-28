"""What the workbench shows beside the 3D view: the product tree, checks, changes and build progress."""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from env_core import cad_context, check_freshness, part_edit, requirement_checks, sync, whatchanged
from env_core.live_viewer import _atomic_write_json, _safe_read_json

_POINT = re.compile(r"\(\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*,\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*,\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*\)")
_BACKTICK = re.compile(r"`([^`]+)`")
_SPATIAL_HINT = re.compile(r"\bat\s*\(|\bmm\b", re.IGNORECASE)
_MAX_PROGRESS_GUIDES = 200
_progress_lock = threading.Lock()
_CACHE_LOCK = threading.Lock()
_RAW_CARDS_CACHE: Dict[str, Tuple[Tuple[Tuple[str, int, int], ...], List[Dict[str, Any]]]] = {}
_JSON_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
_JSON_CACHE_MAX = 256
_JSON_CACHE_MAX_BYTES = 2 * 1024 * 1024
_COVERAGE_CACHE: Dict[str, Tuple[Tuple[Tuple[str, int, int], ...], List[Tuple[str, str, str]]]] = {}
_PARSED_CHECKS_CACHE: Dict[Tuple[str, Tuple[Tuple[str, int, int], ...], Tuple[Tuple[str, Tuple[str, ...]], ...]], Tuple[List[Dict[str, Any]], frozenset[str]]] = {}
_GIT_STATE_CACHE: Dict[str, Tuple[Tuple[Any, ...], float, Dict[str, Any]]] = {}
_GIT_STATE_TTL_S = 1.0
_MAX_CACHE = 64


def _read_json_cached(path: Path, *, mtime_ns: Optional[int] = None, size: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Stat-validated JSON dict cache keyed by `(path_str, mtime_ns, size)`."""
    if mtime_ns is None or size is None:
        try:
            st = path.stat()
            mtime_ns = st.st_mtime_ns
            size = st.st_size
        except OSError:
            return None
    key = str(path)
    if size <= _JSON_CACHE_MAX_BYTES:
        with _CACHE_LOCK:
            hit = _JSON_CACHE.get(key)
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                return hit[2]
    doc = _safe_read_json(path)
    if doc is not None and size <= _JSON_CACHE_MAX_BYTES:
        with _CACHE_LOCK:
            if len(_JSON_CACHE) >= _JSON_CACHE_MAX:
                _JSON_CACHE.pop(next(iter(_JSON_CACHE)))
            _JSON_CACHE[key] = (mtime_ns, size, doc)
    return doc


def _scan_dossier(root: Path) -> Tuple[str, List[Tuple[str, Path, int, int]], List[Tuple[str, Path, int, int]]]:
    """Single `os.scandir` pass over `reports/env_dossier` returning card and coverage file signatures."""
    d = Path(root) / "reports" / "env_dossier"
    d_key = str(d)
    full_cards: Optional[Tuple[str, Path, int, int]] = None
    sub_cards: List[Tuple[str, Path, int, int]] = []
    full_cov: Optional[Tuple[str, Path, int, int]] = None
    sub_cov: List[Tuple[str, Path, int, int]] = []
    try:
        with os.scandir(d) as it:
            for ent in it:
                name = ent.name
                if not name.endswith(".json"):
                    continue
                if name == "grade_cards.json" and ent.is_file():
                    st = ent.stat()
                    full_cards = (name, Path(ent.path), st.st_mtime_ns, st.st_size)
                elif name.startswith("subsystem_") and name.endswith("_cards.json") and ent.is_file():
                    st = ent.stat()
                    sub_cards.append((name, Path(ent.path), st.st_mtime_ns, st.st_size))
                elif name == "coverage_report.json" and ent.is_file():
                    st = ent.stat()
                    full_cov = (name, Path(ent.path), st.st_mtime_ns, st.st_size)
                elif name.startswith("subsystem_") and name.endswith("_coverage.json") and ent.is_file():
                    st = ent.stat()
                    sub_cov.append((name, Path(ent.path), st.st_mtime_ns, st.st_size))
    except OSError:
        return d_key, [], []
    sub_cards.sort(key=lambda x: x[0])
    sub_cov.sort(key=lambda x: x[0])
    card_sources = ([full_cards] if full_cards is not None else []) + sub_cards
    cov_sources = ([full_cov] if full_cov is not None else []) + sub_cov
    return d_key, card_sources, cov_sources


def _valid_xyz(xyz: Any) -> Optional[List[float]]:
    if not (isinstance(xyz, list) and len(xyz) == 3):
        return None
    out: List[float] = []
    for v in xyz:
        if isinstance(v, bool) or v is None:
            return None
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(fv):
            return None
        out.append(fv)
    return out


def product_tree(root: Path, sc: Path) -> List[Dict[str, Any]]:
    """The assembly's parts in SolidCraft's order: each with its name, file and bodies."""
    root = Path(root).resolve()
    sc_res = Path(sc).resolve()
    doc = cad_context._document(sc)
    links = {v.get("feature"): v for v in (doc.get("links") or {}).values() if isinstance(v, dict)} if isinstance(doc.get("links"), dict) else {}
    out = []
    for f in doc.get("features") or []:
        if f.get("type") != "import" or f.get("suppressed") or not f.get("body_names"):
            continue
        rel = str((links.get(f.get("id")) or {}).get("path") or "")
        p = (sc.parent / rel).resolve() if rel else None
        inside = bool(p and p.is_relative_to(root))
        out.append({
            "name": str(f.get("name") or f["body_names"][0]), "bodies": list(f["body_names"]),
            "part_file": p.relative_to(root).as_posix() if inside else "", "missing": bool(rel) and not (inside and p.is_file()),
        })
    if not out:
        seen_bodies: set[str] = set()
        self_rel = sc_res.relative_to(root).as_posix() if sc_res.is_relative_to(root) else ""
        for f in doc.get("features") or []:
            if f.get("suppressed") or not f.get("body_names"):
                continue
            new_bodies = [b for b in f["body_names"] if b and b not in seen_bodies]
            if not new_bodies:
                continue
            seen_bodies.update(new_bodies)
            out.append({
                "name": str(f.get("name") or new_bodies[0]),
                "bodies": new_bodies,
                "part_file": self_rel,
                "missing": False,
            })
    return out


# --- Checks ------------------------------------------------------------------


def _raw_cards_with_sig(
    root: Path,
    *,
    scanned: Optional[Tuple[str, List[Tuple[str, Path, int, int]]]] = None,
) -> Tuple[str, Tuple[Tuple[str, int, int], ...], List[Dict[str, Any]]]:
    """Full result cards, newest per check across full and scoped subsystem runs."""
    if scanned is not None:
        d_key, sources = scanned
    else:
        d_key, sources, _ = _scan_dossier(root)
    if not sources:
        return d_key, (), []

    sig = tuple((name, mt, sz) for name, _, mt, sz in sources)
    with _CACHE_LOCK:
        hit = _RAW_CARDS_CACHE.get(d_key)
        if hit is not None and hit[0] == sig:
            return d_key, sig, list(hit[1])

    by_id: Dict[str, tuple[str, int, Dict[str, Any]]] = {}
    seq = 0
    for _, src, _, _ in sources:
        try:
            got = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(got, list):
            continue
        for c in got:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("check_id") or "").strip()
            if not cid:
                continue
            ts = str(c.get("timestamp_utc") or "")
            prev = by_id.get(cid)
            if prev is None or (ts, seq) >= (prev[0], prev[1]):
                by_id[cid] = (ts, seq, c)
            seq += 1
    out = [v[2] for v in by_id.values()]
    with _CACHE_LOCK:
        if len(_RAW_CARDS_CACHE) >= _MAX_CACHE:
            _RAW_CARDS_CACHE.pop(next(iter(_RAW_CARDS_CACHE)))
        _RAW_CARDS_CACHE[d_key] = (sig, out)
    return d_key, sig, list(out)


def _raw_cards(root: Path) -> List[Dict[str, Any]]:
    """Full result cards, newest per check across full and scoped subsystem runs."""
    return _raw_cards_with_sig(root)[2]


def _coverage_required(d_key: str, cov_sources: List[Tuple[str, Path, int, int]]) -> List[Tuple[str, str, str]]:
    if not cov_sources:
        return []
    sig = tuple((name, mt, sz) for name, _, mt, sz in cov_sources)
    with _CACHE_LOCK:
        hit = _COVERAGE_CACHE.get(d_key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    seen: set[str] = set()
    items: List[Tuple[str, str, str]] = []
    for _, src, mt, sz in cov_sources:
        doc = _read_json_cached(src, mtime_ns=mt, size=sz)
        for i in (doc or {}).get("items") or []:
            if not isinstance(i, dict):
                continue
            cid = i.get("check_id")
            if i.get("required") and cid and cid not in seen:
                seen.add(cid)
                items.append((str(cid), str(i.get("title") or cid), str(i.get("rationale") or "")))
    with _CACHE_LOCK:
        if len(_COVERAGE_CACHE) >= _MAX_CACHE:
            _COVERAGE_CACHE.pop(next(iter(_COVERAGE_CACHE)))
        _COVERAGE_CACHE[d_key] = (sig, items)
    return items


def find_bodies(entity: str, message: str, names: Dict[str, List[str]]) -> List[str]:
    """Bodies a finding is about: its entity and any names it quotes in backticks. `names` maps body and part names to bodies."""
    out: List[str] = []
    for b in names.get(entity, ()):
        if b not in out:
            out.append(b)
    if "`" in message:
        for q in _BACKTICK.findall(message):
            for b in names.get(q, ()):
                if b not in out:
                    out.append(b)
    return out


def requirements(root: Path) -> Dict[str, Any]:
    """Every requirement and where it stands, Veriment's own results included."""
    root = Path(root).resolve()
    cards = _raw_cards(root)
    return requirement_checks.load(root, cards, [o["check_id"] for o in check_freshness.outdated(root, cards)])


def checks(root: Path, tree: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    root = Path(root).resolve()
    tree_list = list(tree)
    d_key, card_sources, cov_sources = _scan_dossier(root)
    _, cards_sig, cards = _raw_cards_with_sig(root, scanned=(d_key, card_sources))
    old = {o["check_id"]: o for o in check_freshness.outdated(root, cards)}

    tree_sig = tuple((str(part["name"]), tuple(str(b) for b in part["bodies"])) for part in tree_list)
    parsed_key = (d_key, cards_sig, tree_sig)
    with _CACHE_LOCK:
        parsed_hit = _PARSED_CHECKS_CACHE.get(parsed_key)

    if parsed_hit is not None:
        base_out, done = parsed_hit
    else:
        names: Dict[str, List[str]] = {}
        for part in tree_list:
            names.setdefault(part["name"], list(part["bodies"]))
        for part in tree_list:
            for b in part["bodies"]:
                names[b] = [b]
        base_out = []
        done_ids: set[str] = set()
        for c in cards:
            findings = []
            for f in c.get("culprits") or []:
                if not isinstance(f, dict):
                    continue
                entity, msg = str(f.get("entity") or ""), str(f.get("message") or "")
                xyz = _valid_xyz(f.get("location_xyz_mm"))
                bodies = find_bodies(entity, msg, names)
                if xyz is None and "(" in msg:
                    m = _POINT.search(msg)
                    if m and (bodies or _SPATIAL_HINT.search(msg)):
                        xyz = _valid_xyz([float(v) for v in m.groups()])
                findings.append({"entity": entity, "message": msg, "severity": str(f.get("severity") or ""), "fix": str(f.get("suggested_fix") or ""), "bodies": bodies, "xyz_mm": xyz})
            cid = c.get("check_id", "")
            status = str(c.get("status") or "UNVERIFIED").upper()
            if status not in ("UNVERIFIED", "NOT_CHECKED"):
                done_ids.add(cid)
            base_out.append({
                "check_id": cid, "title": c.get("title") or cid, "status": status,
                "summary": c.get("summary", ""), "when": c.get("timestamp_utc", ""), "note": c.get("confidence_note") or "",
                "ran_on": str(c.get("backend") or "").partition(" on ")[2],
                "metrics": [{k: m.get(k) for k in ("name", "value", "unit", "limit", "status")} for m in c.get("metrics") or [] if isinstance(m, dict)],
                "findings": findings,
            })
        done = frozenset(done_ids)
        with _CACHE_LOCK:
            if len(_PARSED_CHECKS_CACHE) >= _MAX_CACHE:
                _PARSED_CHECKS_CACHE.pop(next(iter(_PARSED_CHECKS_CACHE)))
            _PARSED_CHECKS_CACHE[parsed_key] = (base_out, done)

    checks_out = [
        {
            **c,
            "metrics": [dict(m) for m in c["metrics"]],
            "findings": [{**f, "bodies": list(f["bodies"]), "xyz_mm": list(f["xyz_mm"]) if f["xyz_mm"] is not None else None} for f in c["findings"]],
            "outdated": old.get(c["check_id"]),
        }
        for c in base_out
        if c["check_id"] in done
    ]
    never = [
        {"check_id": cid, "title": title, "why": why}
        for cid, title, why in _coverage_required(d_key, cov_sources)
        if cid not in done
    ]
    return {"checks": checks_out, "never": never, "requirements": requirement_checks.load(root, cards, list(old))}


# --- Changes -----------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def git_state(root: Path) -> Dict[str, Any]:
    """Unsaved work and recent history of this project's folder. Only reads."""
    root_p = Path(root).resolve()
    sig = whatchanged._git_watch_sig(root_p)
    if sig is None and "GIT_DIR" not in os.environ:
        return {"found": False}
    cache_key = str(root_p)
    now_mono = time.monotonic()
    if sig is not None:
        with _CACHE_LOCK:
            hit = _GIT_STATE_CACHE.get(cache_key)
            if hit is not None and hit[0] == sig and (now_mono - hit[1]) < _GIT_STATE_TTL_S:
                return copy.deepcopy(hit[2])

    rev = _git(root_p, "rev-parse", "--show-toplevel", "--show-prefix")
    if not rev.strip():
        return {"found": False}
    rev_lines = rev.splitlines()
    prefix = rev_lines[1].strip() if len(rev_lines) > 1 else ""

    def local(p: str) -> str:
        return p[len(prefix):] if prefix and p.startswith(prefix) else p

    kinds = {"?": "new", "A": "new", "M": "changed", "D": "deleted", "R": "renamed", "C": "new", "U": "conflict", "T": "changed"}
    branch = ""
    to_get: Optional[int] = None
    to_send: Optional[int] = None
    files: List[Dict[str, str]] = []
    items = iter(_git(root_p, "status", "--porcelain=v2", "--branch", "-z", "--", ".").split("\0"))
    for it in items:
        if not it:
            continue
        if it.startswith("# "):
            if it.startswith("# branch.head "):
                head = it[len("# branch.head "):].strip()
                branch = "" if head == "(detached)" else head
            elif it.startswith("# branch.ab "):
                ab = it[len("# branch.ab "):].split()
                if len(ab) == 2:
                    try:
                        to_send = abs(int(ab[0]))
                        to_get = abs(int(ab[1]))
                    except ValueError:
                        pass
            continue
        tag = it[0]
        if tag == "1":
            parts = it.split(" ", 8)
            if len(parts) < 9:
                continue
            xy = parts[1]
            code = next((ch for ch in xy if ch != "."), "M")
            files.append({"path": local(parts[8]), "kind": kinds.get(code, "changed")})
        elif tag == "2":
            parts = it.split(" ", 9)
            next(items, None)  # always consume the original path for both R (rename) and C (copy)
            if len(parts) < 10:
                continue
            xy = parts[1]
            code = next((ch for ch in xy if ch != "."), "R")
            files.append({"path": local(parts[9]), "kind": "renamed" if code == "R" else kinds.get(code, "new")})
        elif tag == "u":
            parts = it.split(" ", 10)
            if len(parts) < 11:
                continue
            files.append({"path": local(parts[10]), "kind": "conflict"})
        elif tag == "?":
            if len(it) > 2:
                files.append({"path": local(it[2:]), "kind": "new"})
    commits = []
    for block in _git(root_p, "log", "-15", "--name-only", "--format=%x1e%h%x1f%an%x1f%aI%x1f%s%x1f", "--", ".").split("\x1e")[1:]:
        h, who, when, subject, names = (block.split("\x1f") + [""] * 5)[:5]
        paths = [local(p) for p in names.strip().splitlines() if p]
        commits.append({"id": h, "author": who, "when": when, "title": subject, "files": paths[:200], "file_count": len(paths)})
    res = {
        "found": True, "branch": branch, "files": files[:300], "file_count": len(files), "commits": commits,
        "to_get": to_get, "to_send": to_send,
    }
    if sig is not None:
        with _CACHE_LOCK:
            if len(_GIT_STATE_CACHE) >= _MAX_CACHE:
                _GIT_STATE_CACHE.pop(next(iter(_GIT_STATE_CACHE)))
            _GIT_STATE_CACHE[cache_key] = (sig, time.monotonic(), copy.deepcopy(res))
    return res


def changes(root: Path, live_dir: Path) -> Dict[str, Any]:
    root = Path(root).resolve()
    return {"edits": part_edit.history(live_dir, limit=20), "git": git_state(root), "outdated": check_freshness.outdated(root, _raw_cards(root)), "links": sync.old_links(root), "story": whatchanged.compare(root, live_dir)}


# --- Build progress ----------------------------------------------------------


def progress(live_dir: Path) -> Dict[str, Any]:
    doc = _read_json_cached(Path(live_dir) / "build_progress.json")
    return copy.deepcopy(doc) if doc is not None else {}


def tick(live_dir: Path, guide: str, step: str, done: bool) -> Dict[str, Any]:
    """Mark one build step done. Kept on this computer, so a phone and a PC open on the same workbench agree."""
    if not (isinstance(guide, str) and isinstance(step, str)):
        raise ValueError("Unknown build step")
    guide = guide.strip()
    if not (0 < len(guide) <= 300 and re.fullmatch(r"[\w-]{1,64}", step)):
        raise ValueError("Unknown build step")
    with _progress_lock:
        p = Path(live_dir) / "build_progress.json"
        d = _safe_read_json(p) or {}
        if guide not in d and len(d) >= _MAX_PROGRESS_GUIDES:
            for k in [k for k, v in d.items() if not v]:
                del d[k]
                if len(d) < _MAX_PROGRESS_GUIDES:
                    break
            while len(d) >= _MAX_PROGRESS_GUIDES:
                d.pop(next(iter(d)))
        steps = d.setdefault(guide, {})
        if done:
            steps[step] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        else:
            steps.pop(step, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(p, d)
        with _CACHE_LOCK:
            _JSON_CACHE.pop(str(p), None)
    return d
