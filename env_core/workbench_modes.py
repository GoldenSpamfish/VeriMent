"""What the workbench shows beside the 3D view: the product tree, checks, changes and build progress."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Dict, Iterable, List

from env_core import cad_context, check_freshness, part_edit, requirement_checks, sync, whatchanged
from env_core.live_viewer import _atomic_write_json, _safe_read_json

_POINT = re.compile(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)")
_progress_lock = threading.Lock()


def product_tree(root: Path, sc: Path) -> List[Dict[str, Any]]:
    """The assembly's parts in SolidCraft's order: each with its name, file and bodies."""
    root = Path(root).resolve()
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
    return out


# --- Checks ------------------------------------------------------------------


def _raw_cards(root: Path) -> List[Dict[str, Any]]:
    """Full result cards, newest per check. Same files and rule as the workbench's summary."""
    d = root / "reports" / "env_dossier"
    full = d / "grade_cards.json"
    cards: List[Dict[str, Any]] = []
    for src in [full] if full.is_file() else sorted(d.glob("subsystem_*_cards.json")):
        try:
            got = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cards += [c for c in got if isinstance(c, dict)] if isinstance(got, list) else []
    if not full.is_file():
        cards.sort(key=lambda c: str(c.get("timestamp_utc") or ""))
        cards = list({str(c.get("check_id")): c for c in cards}.values())
    return cards


def find_bodies(entity: str, message: str, names: Dict[str, List[str]]) -> List[str]:
    """Bodies a finding is about: its entity, or names it quotes in backticks. `names` maps body and part names to bodies."""
    if entity in names:
        return names[entity]
    out: List[str] = []
    for q in re.findall(r"`([^`]+)`", message):
        out += [b for b in names.get(q, []) if b not in out]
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
            xyz = f.get("location_xyz_mm")
            m = _POINT.search(msg)
            bodies = find_bodies(entity, msg, names)
            if not (isinstance(xyz, list) and len(xyz) == 3):
                xyz = [float(v) for v in m.groups()] if m and bodies else None
            findings.append({"entity": entity, "message": msg, "severity": str(f.get("severity") or ""), "fix": str(f.get("suggested_fix") or ""), "bodies": bodies, "xyz_mm": xyz})
        out.append({
            "check_id": c.get("check_id", ""), "title": c.get("title") or c.get("check_id", ""), "status": str(c.get("status") or "UNVERIFIED").upper(),
            "summary": c.get("summary", ""), "when": c.get("timestamp_utc", ""), "note": c.get("confidence_note") or "",
            "ran_on": str(c.get("backend") or "").partition(" on ")[2],
            "metrics": [{k: m.get(k) for k in ("name", "value", "unit", "limit", "status")} for m in c.get("metrics") or [] if isinstance(m, dict)],
            "findings": findings, "outdated": old.get(c.get("check_id")),
        })
    done = {c["check_id"] for c in out if c["status"] not in ("UNVERIFIED", "SKIPPED", "NOT_CHECKED")}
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
    top = _git(root, "rev-parse", "--show-toplevel").strip()
    if not top:
        return {"found": False}
    prefix = _git(root, "rev-parse", "--show-prefix").strip()

    def local(p: str) -> str:
        return p[len(prefix):] if prefix and p.startswith(prefix) else p

    kinds = {"?": "new", "A": "new", "M": "changed", "D": "deleted", "R": "renamed", "U": "conflict", "T": "changed"}
    files, items = [], iter(_git(root, "status", "--porcelain=v1", "-z", "--", ".").split("\0"))
    for it in items:
        if len(it) < 4:
            continue
        code = it[:2].strip()[:1]
        files.append({"path": local(it[3:]), "kind": "conflict" if "U" in it[:2] else kinds.get(code, "changed")})
        if code == "R":
            next(items, None)  # the old name
    commits = []
    for block in _git(root, "log", "-15", "--name-only", "--format=%x1e%h%x1f%an%x1f%aI%x1f%s%x1f", "--", ".").split("\x1e")[1:]:
        h, who, when, subject, names = (block.split("\x1f") + [""] * 5)[:5]
        paths = [local(p) for p in names.strip().splitlines() if p]
        commits.append({"id": h, "author": who, "when": when, "title": subject, "files": paths[:200], "file_count": len(paths)})
    ahead = _git(root, "rev-list", "--left-right", "--count", "@{upstream}...HEAD").split()
    return {
        "found": True, "branch": _git(root, "branch", "--show-current").strip(), "files": files[:300], "file_count": len(files), "commits": commits,
        "to_get": int(ahead[0]) if len(ahead) == 2 else None, "to_send": int(ahead[1]) if len(ahead) == 2 else None,
    }


def changes(root: Path, live_dir: Path) -> Dict[str, Any]:
    root = Path(root).resolve()
    return {"edits": part_edit.history(live_dir)[:20], "git": git_state(root), "outdated": check_freshness.outdated(root, _raw_cards(root)), "links": sync.old_links(root), "story": whatchanged.compare(root, live_dir)}


# --- Build progress ----------------------------------------------------------


def progress(live_dir: Path) -> Dict[str, Any]:
    return _safe_read_json(Path(live_dir) / "build_progress.json") or {}


def tick(live_dir: Path, guide: str, step: str, done: bool) -> Dict[str, Any]:
    """Mark one build step done. Kept on this computer, so a phone and a PC open on the same workbench agree."""
    if not (isinstance(guide, str) and isinstance(step, str) and 0 < len(guide) <= 300 and re.fullmatch(r"[\w-]{1,64}", step)):
        raise ValueError("Unknown build step")
    with _progress_lock:
        p = Path(live_dir) / "build_progress.json"
        d = _safe_read_json(p) or {}
        steps = d.setdefault(guide, {})
        if done:
            steps[step] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        else:
            steps.pop(step, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(p, d)
    return d
