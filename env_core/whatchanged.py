"""What a branch, or the last commit, did to the machine: parts, harnesses and the build, not a list of files.

    from env_core import whatchanged
    whatchanged.compare(root, live_dir)

The comparison starts where this branch left the one it came from. On the main branch it starts at the last commit that was
sent, or the one before the newest. Work that isn't committed yet counts too.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from typing import Any, Dict, List, Mapping, Optional

import yaml

from env_core import waits

HISTORY = "build_history.json"
_LOCK = threading.Lock()
_BUSY: Dict[str, threading.Thread] = {}


def _git(root: Path, *args: str, raw: bool = False) -> Any:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    return r.stdout if raw else r.stdout.decode("utf-8", "replace").strip()


def base(root: Path) -> Optional[Dict[str, str]]:
    """The commit to compare with, and what to call it."""
    here = _git(root, "rev-parse", "HEAD")
    if not here:
        return None
    own = _git(root, "branch", "--show-current") or ""
    # Fast path: check upstream tracking branch first if HEAD is ahead of it
    upstream = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if upstream and upstream != own:
        up_sha = _git(root, "rev-parse", upstream)
        if up_sha and up_sha != here:
            b = _git(root, "merge-base", "HEAD", upstream)
            if b and b != here:
                short_up = upstream.split("/", 1)[1] if "/" in upstream else upstream
                return {"rev": b, "name": short_up}

    near = []  # a branch can start from another branch that isn't merged yet. The closest one is what it changes
    seen_shas: set[str] = {here}
    refs_out = _git(
        root,
        "for-each-ref",
        "--sort=-committerdate",
        "--count=30",
        "--format=%(objectname) %(refname)",
        "refs/remotes",
        "refs/heads",
    ) or ""
    for line in refs_out.splitlines():
        parts_ln = line.split(" ", 1)
        if len(parts_ln) != 2:
            continue
        sha, m = parts_ln
        name = m.split("/", 3)[3] if m.startswith("refs/remotes/") and m.count("/") > 2 else m.replace("refs/heads/", "")
        if name in (own, "HEAD") or sha in seen_shas:
            continue
        seen_shas.add(sha)
        b = _git(root, "merge-base", "HEAD", sha)
        n = int(_git(root, "rev-list", "--count", f"{b}..HEAD") or 0) if b else 0
        if n:
            near.append((n, name not in ("main", "master"), name, b))
            if n == 1 and name in ("main", "master"):
                break
    if near:
        _, _, name, b = min(near)
        return {"rev": b, "name": name}
    main = next((m for m in (_git(root, "rev-parse", "--abbrev-ref", "origin/HEAD"), "origin/main", "origin/master", "main", "master") if m and _git(root, "rev-parse", "--verify", "-q", f"{m}^{{commit}}")), None)
    if main:
        b = _git(root, "merge-base", "HEAD", main)
        if b and b != here:
            return {"rev": b, "name": main.replace("origin/", "")}
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        return {"rev": here, "name": "the last commit"}
    b = _git(root, "rev-parse", "-q", "--verify", "HEAD~1")
    return {"rev": b, "name": "the commit before"} if b else None


def _old(root: Path, rev: str, rel: str) -> Optional[bytes]:
    top = _git(root, "rev-parse", "--show-prefix")
    return _git(root, "show", f"{rev}:{top or ''}{rel}", raw=True)


def _yaml(b: Optional[bytes]) -> Dict[str, Any]:
    try:
        d = yaml.safe_load((b or b"").decode("utf-8")) or {}
        return d if isinstance(d, dict) else {}
    except (yaml.YAMLError, UnicodeDecodeError):
        return {}


def _harnesses(folder: Path, name: str) -> Dict[str, Dict[str, Any]]:
    from env_core import views

    return {h["id"]: h for h in views.read(folder, folder / views.DIR / name).get("links") or []}


def _wires(n: int) -> str:
    return f"{n} wire{'' if n == 1 else 's'}"


def wiring(root: Path, rev: str) -> List[Dict[str, Any]]:
    """Harnesses that are new, gone or different, and how many problems each had and has."""
    from env_core import views

    out: List[Dict[str, Any]] = []
    now_files = {p.name for p in (Path(root) / views.DIR).glob("*.yaml")}
    for name in sorted(now_files):
        b = _old(root, rev, f"{views.DIR}/{name}")
        if b is None or b == (Path(root) / views.DIR / name).read_bytes():
            continue
        with tempfile.TemporaryDirectory(prefix="veriment_old_") as td:
            (Path(td) / views.DIR).mkdir()
            (Path(td) / views.DIR / name).write_bytes(b)
            was = _harnesses(Path(td), name)
        now = _harnesses(root, name)
        bad = lambda h: sum(1 for c in h.get("checks") or [] if c["level"] == "fail")  # noqa: E731
        for i in [*now, *(k for k in was if k not in now)]:
            a, z = was.get(i), now.get(i)
            if a is None or z is None:
                out.append({"id": i, "state": "new" if a is None else "gone", "what": []})
                continue
            what = [[t, str(a.get(k) or "not given"), str(z.get(k) or "not given")] for k, t in (("gauge", "Wire"), ("wire", "Wire type"), ("length", "Length"), ("protection", "Protection")) if (a.get(k) or "") != (z.get(k) or "")]
            pins = lambda h: {(p.get("color"), p.get("a"), p.get("b")) for p in h.get("pins") or []}  # noqa: E731
            n = len(pins(a) ^ pins(z))
            if n:
                what.append(["Pins", _wires(len(a.get("pins") or [])), f"{_wires(len(z.get('pins') or []))}, {max(len(pins(z) - pins(a)), len(pins(a) - pins(z)))} different"])
            if what or bad(a) != bad(z):
                out.append({"id": i, "state": "changed", "what": what, "bad": [bad(a), bad(z)]})
    return out


def build(root: Path, live_dir: Path, rev: str) -> Optional[Dict[str, Any]]:
    """Steps that are new, gone, moved or changed, with the results of both plans if they were kept."""
    from env_core import assembly

    p = Path(root) / assembly.FILE
    b = _old(root, rev, assembly.FILE)
    if not p.is_file():
        return None
    now_b = p.read_bytes()
    now = assembly.clean(_yaml(now_b))[0].get("steps") or []
    if b is None:
        return {"new": True, "steps": [], "results": [None, _result(live_dir, now_b)]}
    if b == now_b:
        a, z = _result(live_dir, b, first=True), _result(live_dir, now_b)
        return {"new": False, "steps": [], "results": [a, z]} if a and z and a != z else None
    was = assembly.clean(_yaml(b))[0].get("steps") or []
    A, Z = {s["id"]: s for s in was}, {s["id"]: s for s in now}
    both = [s["id"] for s in now if s["id"] in A]
    before = [s["id"] for s in was if s["id"] in Z]
    moved = set(both) - set(_same_order(before, both))
    steps = []
    for s in now:
        i = s["id"]
        if i not in A:
            steps.append({"id": i, "title": s["title"], "state": "new"})
        elif i in moved or {k: v for k, v in A[i].items() if k != "title"} != {k: v for k, v in s.items() if k != "title"}:
            steps.append({"id": i, "title": s["title"], "state": "moved" if i in moved else "changed"})
    steps += [{"id": i, "title": s["title"], "state": "gone"} for i, s in A.items() if i not in Z]
    return {"new": False, "steps": steps, "results": [_result(live_dir, b), _result(live_dir, now_b)]}


def _same_order(a: List[str], b: List[str]) -> List[str]:
    """The longest run of names that kept their order, so only the ones that really moved are named."""
    n, m = len(a), len(b)
    t = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            t[i][j] = t[i + 1][j + 1] + 1 if a[i] == b[j] else max(t[i + 1][j], t[i][j + 1])
    out, i, j = [], 0, 0
    while i < n and j < m:
        if a[i] == b[j]:
            out.append(a[i])
            i, j = i + 1, j + 1
        elif t[i + 1][j] >= t[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def _history(live_dir: Path) -> List[Dict[str, Any]]:
    try:
        d = json.loads((Path(live_dir) / HISTORY).read_text(encoding="utf-8"))
        return [x for x in d if isinstance(x, dict)] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def remember(live_dir: Path, plan_text: bytes, count: Mapping[str, Any]) -> None:
    """Keep the result of a plan, so a later plan can be compared with it."""
    k = hashlib.sha256(plan_text).hexdigest()[:16]
    with _LOCK:
        h = _history(live_dir)
        if h and h[-1].get("plan") == k and h[-1].get("count") == dict(count):
            return
        h.append({"plan": k, "count": dict(count)})
        p = Path(live_dir) / HISTORY
        t = p.with_suffix(".tmp")
        t.write_text(json.dumps(h[-200:]), encoding="utf-8")
        t.replace(p)


def _result(live_dir: Path, plan_text: bytes, first: bool = False) -> Optional[Dict[str, Any]]:
    k = hashlib.sha256(plan_text).hexdigest()[:16]
    hit = [x["count"] for x in _history(live_dir) if x.get("plan") == k and isinstance(x.get("count"), dict)]
    return (hit[0] if first else hit[-1]) if hit else None


def _measure(path: Path) -> Optional[Dict[str, float]]:
    from cad_adapters.solidcraft.engine import sc_client

    b = sc_client.eval_design(path)["bodies"]
    return {"volume": round(sum(float(x["volume_mm3"]) for x in b), 1), "bodies": len(b)} if b else None


def _id(root: Path, f: Path) -> str:
    from env_core import cad_repo

    return cad_repo.blob_id(f) if cad_repo.filtered(cad_repo.top(root)) else _git(root, "hash-object", str(f))


def _is_assembly_sc(f: Path) -> bool:
    if f.name.startswith("asm_"):
        return True
    try:
        from env_core import cad_context

        links = cad_context._document(f).get("links")
        return isinstance(links, dict) and bool(links)
    except Exception:
        return False


def parts(root: Path, live_dir: Path, rev: str) -> Dict[str, Any]:
    """CAD files that changed. Volumes are measured in the background, once per version of a file."""
    prefix = _git(root, "rev-parse", "--show-prefix") or ""
    rows = [r.split("\t") for r in (_git(root, "diff", "--name-status", "--no-renames", rev, "--", ".") or "").splitlines()]
    files = [(r[0][0], r[1][len(prefix):] if r[1].startswith(prefix) else r[1]) for r in rows if len(r) > 1]
    keep = Path(live_dir) / "part_volumes.json"
    with _LOCK:
        try:
            raw_known = json.loads(keep.read_text(encoding="utf-8"))
            known: Dict[str, Any] = raw_known if isinstance(raw_known, dict) else {}
        except (OSError, ValueError):
            known = {}
    out, todo = [], []
    for how, rel in files:
        if not rel.lower().endswith(".sc"):
            continue
        row: Dict[str, Any] = {"path": rel, "state": {"A": "new", "D": "gone"}.get(how, "changed"), "volume": None}
        f = Path(root) / rel
        if how == "M" and f.is_file() and not _is_assembly_sc(f):
            a, z = _git(root, "rev-parse", f"{rev}:{prefix}{rel}"), _id(root, f)
            if a in known and z in known:
                if known[a] and known[z]:
                    row["volume"] = [known[a]["volume"], known[z]["volume"]]
            else:
                todo.append((rel, a, z))
        out.append(row)

    def work() -> None:
        updates: Dict[str, Any] = {}
        with waits.on(live_dir, "volumes", kind="volumes", size=len(todo), what=str(live_dir)) as w:
            for i, row in enumerate(todo):
                measure(*row, updates)
                w.at(i + 1, len(todo))
        if updates:
            with _LOCK:
                try:
                    cur = json.loads(keep.read_text(encoding="utf-8"))
                    if not isinstance(cur, dict):
                        cur = {}
                except (OSError, ValueError):
                    cur = {}
                cur.update(updates)
                keep.parent.mkdir(parents=True, exist_ok=True)
                tmp = keep.with_name(f".part_volumes_{os.getpid()}_{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(cur), encoding="utf-8")
                os.replace(tmp, keep)

    def measure(rel: str, a: str, z: str, updates: Dict[str, Any]) -> None:
        from env_core.stl_cache import find_solidcraft_cli

        if not rel or not find_solidcraft_cli():
            return
        for k, data in ((a, _old(root, rev, rel)), (z, (Path(root) / rel).read_bytes())):
            if not k or k in known or k in updates:
                continue
            try:
                with tempfile.TemporaryDirectory(prefix="veriment_old_") as td:
                    q = Path(td) / Path(rel).name
                    q.write_bytes(data or b"")
                    measured = _measure(q)
                    if measured is not None:
                        updates[k] = measured
            except Exception:  # noqa: BLE001 - transient SolidCraft error; do not poison cache with None
                continue

    busy = False
    if todo:
        key = str(live_dir)
        with _LOCK:
            t = _BUSY.get(key)
            if t is None or not t.is_alive():
                t = _BUSY[key] = threading.Thread(target=work, daemon=True)
                t.start()
        busy = True
    return {"parts": out, "others": len(files) - len(out), "measuring": busy}


def compare(root: Path, live_dir: Path) -> Dict[str, Any]:
    root = Path(root).resolve()
    b = base(root)
    if not b:
        return {"found": False}
    said = (_git(root, "log", "--format=%s", f"{b['rev']}..HEAD") or "").splitlines()
    p = parts(root, live_dir, b["rev"])
    out = {"found": True, "from": b["name"], "branch": _git(root, "branch", "--show-current") or "", "said": said[:6], **p, "wiring": wiring(root, b["rev"]), "build": build(root, live_dir, b["rev"])}
    out["empty"] = not (out["parts"] or out["wiring"] or out["build"] or out["others"])
    return out


__all__ = ["base", "build", "compare", "parts", "remember", "wiring"]
