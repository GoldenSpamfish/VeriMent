"""What the workbench shows beside the 3D view: the product tree, checks, changes and build progress."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

from env_core import cad_context, check_freshness, part_edit, requirement_checks, sync, whatchanged
from env_core.live_viewer import _atomic_write_json, _safe_read_json

_POINT = re.compile(r"\(\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*,\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*,\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*\)")
_SPATIAL_HINT = re.compile(r"\bat\s*\(|\bmm\b", re.IGNORECASE)
_MAX_PROGRESS_GUIDES = 200
_progress_lock = threading.Lock()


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


def _raw_cards(root: Path) -> List[Dict[str, Any]]:
    """Full result cards, newest per check across full and scoped subsystem runs."""
    d = root / "reports" / "env_dossier"
    if not d.is_dir():
        return []
    sources: List[Path] = []
    full = d / "grade_cards.json"
    if full.is_file():
        sources.append(full)
    sources.extend(sorted(d.glob("subsystem_*_cards.json")))
    by_id: Dict[str, tuple[str, int, Dict[str, Any]]] = {}
    seq = 0
    for src in sources:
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
    return [v[2] for v in by_id.values()]


def find_bodies(entity: str, message: str, names: Dict[str, List[str]]) -> List[str]:
    """Bodies a finding is about: its entity and any names it quotes in backticks. `names` maps body and part names to bodies."""
    out: List[str] = []
    for b in names.get(entity, []):
        if b not in out:
            out.append(b)
    for q in re.findall(r"`([^`]+)`", message):
        for b in names.get(q, []):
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
    names: Dict[str, List[str]] = {}
    for part in tree:
        names.setdefault(part["name"], list(part["bodies"]))
    for part in tree:
        for b in part["bodies"]:
            names[b] = [b]
    cards = _raw_cards(root)
    old = {o["check_id"]: o for o in check_freshness.outdated(root, cards)}
    out = []
    for c in cards:
        findings = []
        for f in c.get("culprits") or []:
            if not isinstance(f, dict):
                continue
            entity, msg = str(f.get("entity") or ""), str(f.get("message") or "")
            xyz = _valid_xyz(f.get("location_xyz_mm"))
            bodies = find_bodies(entity, msg, names)
            if xyz is None:
                m = _POINT.search(msg)
                if m and (bodies or _SPATIAL_HINT.search(msg)):
                    xyz = _valid_xyz([float(v) for v in m.groups()])
            findings.append({"entity": entity, "message": msg, "severity": str(f.get("severity") or ""), "fix": str(f.get("suggested_fix") or ""), "bodies": bodies, "xyz_mm": xyz})
        out.append({
            "check_id": c.get("check_id", ""), "title": c.get("title") or c.get("check_id", ""), "status": str(c.get("status") or "UNVERIFIED").upper(),
            "summary": c.get("summary", ""), "when": c.get("timestamp_utc", ""), "note": c.get("confidence_note") or "",
            "ran_on": str(c.get("backend") or "").partition(" on ")[2],
            "metrics": [{k: m.get(k) for k in ("name", "value", "unit", "limit", "status")} for m in c.get("metrics") or [] if isinstance(m, dict)],
            "findings": findings, "outdated": old.get(c.get("check_id")),
        })
    done = {c["check_id"] for c in out if c["status"] not in ("UNVERIFIED", "NOT_CHECKED")}
    never: Dict[str, Dict[str, Any]] = {}
    d = root / "reports" / "env_dossier"
    for src in [d / "coverage_report.json", *sorted(d.glob("subsystem_*_coverage.json"))]:
        for i in (_safe_read_json(src) or {}).get("items") or []:
            if i.get("required") and i.get("check_id") not in done:
                never.setdefault(i["check_id"], {"check_id": i["check_id"], "title": i.get("title") or i["check_id"], "why": i.get("rationale") or ""})
    return {"checks": [c for c in out if c["check_id"] in done], "never": list(never.values()), "requirements": requirement_checks.load(root, cards, list(old))}


# --- Changes -----------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def git_state(root: Path) -> Dict[str, Any]:
    """Unsaved work and recent history of this project's folder. Only reads."""
    rev = _git(root, "rev-parse", "--show-toplevel", "--show-prefix")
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
    items = iter(_git(root, "status", "--porcelain=v2", "--branch", "-z", "--", ".").split("\0"))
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
    for block in _git(root, "log", "-15", "--name-only", "--format=%x1e%h%x1f%an%x1f%aI%x1f%s%x1f", "--", ".").split("\x1e")[1:]:
        h, who, when, subject, names = (block.split("\x1f") + [""] * 5)[:5]
        paths = [local(p) for p in names.strip().splitlines() if p]
        commits.append({"id": h, "author": who, "when": when, "title": subject, "files": paths[:200], "file_count": len(paths)})
    return {
        "found": True, "branch": branch, "files": files[:300], "file_count": len(files), "commits": commits,
        "to_get": to_get, "to_send": to_send,
    }


def changes(root: Path, live_dir: Path) -> Dict[str, Any]:
    root = Path(root).resolve()
    return {"edits": part_edit.history(live_dir)[:20], "git": git_state(root), "outdated": check_freshness.outdated(root, _raw_cards(root)), "links": sync.old_links(root), "story": whatchanged.compare(root, live_dir)}


# --- Build progress ----------------------------------------------------------


def progress(live_dir: Path) -> Dict[str, Any]:
    return _safe_read_json(Path(live_dir) / "build_progress.json") or {}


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
    return d
