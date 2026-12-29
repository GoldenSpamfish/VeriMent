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
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml

from env_core import fast_yaml, waits

HISTORY = "build_history.json"
_LOCK = threading.Lock()
_BUSY: Dict[str, threading.Thread] = {}
_FAILED_MEASURES: Dict[str, float] = {}
_FAILED_MEASURE_TTL_S = 60.0
_CACHE_LOCK = threading.Lock()
_BASE_CACHE: Dict[str, Tuple[Tuple[Any, ...], float, Optional[Dict[str, str]]]] = {}
_COMPARE_CACHE: Dict[Tuple[str, str], Tuple[Tuple[Any, ...], float, Dict[str, Any]]] = {}
_CACHE_TTL_S = 1.0
_MAX_CACHE = 64
_SKIP_SCAN_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", "reports", ".sc_backups", ".pytest_cache"})


def _stat_pair(p: Path) -> Tuple[int, int]:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (-1, -1)


def _find_git_dir(root: Path) -> Optional[Path]:
    """Locate the enclosing `.git` directory without spawning a `git` subprocess."""
    cur = Path(root).resolve()
    for cand_parent in (cur, *cur.parents):
        gd = cand_parent / ".git"
        if gd.is_dir():
            return gd
        if gd.is_file():
            try:
                txt = gd.read_text(encoding="utf-8", errors="ignore").strip()
                if txt.startswith("gitdir:"):
                    raw = txt.split(":", 1)[1].strip()
                    p = Path(raw)
                    return p.resolve() if p.is_absolute() else (cand_parent / p).resolve()
            except OSError:
                return None
    return None


def _branch_from_git_dir(git_dir: Optional[Path]) -> Optional[str]:
    if git_dir is None:
        return None
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None
    if head.startswith("ref: refs/heads/"):
        return head[len("ref: refs/heads/"):]
    return ""


def _git_watch_sig(root: Path) -> Optional[Tuple[Any, ...]]:
    """Fast stat signature of Git refs/index and project worktree (zero staleness for normal projects)."""
    root_p = Path(root).resolve()
    git_dir = _find_git_dir(root_p)
    if git_dir is None:
        return None
    head_p = git_dir / "HEAD"
    probes = [
        head_p,
        git_dir / "index",
        git_dir / "packed-refs",
        git_dir / "refs" / "heads",
        git_dir / "refs" / "remotes",
    ]
    head_txt = ""
    try:
        head_txt = head_p.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        pass
    if head_txt.startswith("ref: "):
        probes.append(git_dir / head_txt[5:].strip())
    git_sig = tuple(_stat_pair(p) for p in probes)

    # Bounded worktree stat walk: exact for <= 256 files/dirs (every test & typical project), TTL-bounded for huge repos
    entries: List[Tuple[str, int, int]] = []
    truncated = False
    stack = [root_p]
    while stack:
        cur_dir = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                for ent in it:
                    name = ent.name
                    if name in _SKIP_SCAN_DIRS:
                        continue
                    try:
                        if ent.is_dir(follow_symlinks=False):
                            st = ent.stat(follow_symlinks=False)
                            entries.append((ent.path, st.st_mtime_ns, -1))
                            stack.append(Path(ent.path))
                        elif ent.is_file(follow_symlinks=False):
                            st = ent.stat(follow_symlinks=False)
                            entries.append((ent.path, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
                    if len(entries) > 256:
                        truncated = True
                        break
        except OSError:
            continue
        if truncated:
            break

    if truncated:
        wt_sig: Any = ("ttl", _stat_pair(root_p), int(time.monotonic() / _CACHE_TTL_S))
    else:
        entries.sort()
        wt_sig = ("exact", _stat_pair(root_p), tuple(entries))
    return (str(git_dir), head_txt, git_sig, wt_sig)


def _git(root: Path, *args: str, raw: bool = False) -> Any:
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", str(root), *args], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    return r.stdout if raw else r.stdout.decode("utf-8", "replace").strip()


def base(root: Path) -> Optional[Dict[str, str]]:
    """The commit to compare with, and what to call it."""
    root_p = Path(root).resolve()
    sig = _git_watch_sig(root_p)
    if sig is None and "GIT_DIR" not in os.environ:
        return None
    cache_key = str(root_p)
    now_mono = time.monotonic()
    if sig is not None:
        with _CACHE_LOCK:
            hit = _BASE_CACHE.get(cache_key)
            if hit is not None and hit[0] == sig and (now_mono - hit[1]) < _CACHE_TTL_S:
                return dict(hit[2]) if hit[2] is not None else None

    res = _compute_base(root_p, _find_git_dir(root_p))
    if sig is not None:
        with _CACHE_LOCK:
            if len(_BASE_CACHE) >= _MAX_CACHE:
                _BASE_CACHE.pop(next(iter(_BASE_CACHE)))
            _BASE_CACHE[cache_key] = (sig, time.monotonic(), dict(res) if res is not None else None)
    return res


def _compute_base(root: Path, git_dir: Optional[Path]) -> Optional[Dict[str, str]]:
    here = _git(root, "rev-parse", "HEAD")
    if not here:
        return None
    own = _branch_from_git_dir(git_dir)
    if own is None:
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
    refs_lines = refs_out.splitlines()
    known_refs: Dict[str, str] = {}
    for line in refs_lines:
        parts_ln = line.split(" ", 1)
        if len(parts_ln) != 2:
            continue
        sha, m = parts_ln
        known_refs[m] = sha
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
    if len(refs_lines) < 30:
        # We already saw all local and remote refs in for-each-ref; skip redundant rev-parse probes
        main_sha: Optional[str] = None
        main_name: Optional[str] = None
        for full_ref, short_name in (
            ("refs/remotes/origin/main", "main"),
            ("refs/remotes/origin/master", "master"),
            ("refs/heads/main", "main"),
            ("refs/heads/master", "master"),
        ):
            if full_ref in known_refs:
                main_sha = known_refs[full_ref]
                main_name = short_name
                break
        if main_sha and main_name and main_sha != here:
            b = _git(root, "merge-base", "HEAD", main_sha)
            if b and b != here:
                return {"rev": b, "name": main_name}
    else:
        main = next((m for m in (_git(root, "rev-parse", "--abbrev-ref", "origin/HEAD"), "origin/main", "origin/master", "main", "master") if m and _git(root, "rev-parse", "--verify", "-q", f"{m}^{{commit}}")), None)
        if main:
            b = _git(root, "merge-base", "HEAD", main)
            if b and b != here:
                return {"rev": b, "name": main.replace("origin/", "")}
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        return {"rev": here, "name": "the last commit"}
    b = _git(root, "rev-parse", "-q", "--verify", "HEAD~1")
    return {"rev": b, "name": "the commit before"} if b else None


def _old(root: Path, rev: str, rel: str, *, prefix: Optional[str] = None) -> Optional[bytes]:
    top = _git(root, "rev-parse", "--show-prefix") if prefix is None else prefix
    return _git(root, "show", f"{rev}:{top or ''}{rel}", raw=True)


def _yaml(b: Optional[bytes]) -> Dict[str, Any]:
    try:
        d = fast_yaml.safe_load((b or b"").decode("utf-8")) or {}
        return d if isinstance(d, dict) else {}
    except (yaml.YAMLError, UnicodeDecodeError):
        return {}


def _harnesses(folder: Path, name: str) -> Dict[str, Dict[str, Any]]:
    from env_core import views

    return {h["id"]: h for h in views.read(folder, folder / views.DIR / name).get("links") or []}


def _wires(n: int) -> str:
    return f"{n} wire{'' if n == 1 else 's'}"


def wiring(root: Path, rev: str, *, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
    """Harnesses that are new, gone or different, and how many problems each had and has."""
    from env_core import views

    vdir = Path(root) / views.DIR
    if not vdir.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    now_files = {p.name for p in vdir.glob("*.yaml")}
    if not now_files:
        return []
    eff_prefix = _git(root, "rev-parse", "--show-prefix") if prefix is None else prefix
    for name in sorted(now_files):
        b = _old(root, rev, f"{views.DIR}/{name}", prefix=eff_prefix)
        if b is None or b == (vdir / name).read_bytes():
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


def build(root: Path, live_dir: Path, rev: str, *, prefix: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Steps that are new, gone, moved or changed, with the results of both plans if they were kept."""
    from env_core import assembly

    p = Path(root) / assembly.FILE
    if not p.is_file():
        return None
    b = _old(root, rev, assembly.FILE, prefix=prefix)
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


def parts(root: Path, live_dir: Path, rev: str, *, prefix: Optional[str] = None) -> Dict[str, Any]:
    """CAD files that changed. Volumes are measured in the background, once per version of a file."""
    eff_prefix = (_git(root, "rev-parse", "--show-prefix") or "") if prefix is None else prefix
    rows = [r.split("\t") for r in (_git(root, "diff", "--name-status", "--no-renames", rev, "--", ".") or "").splitlines()]
    files = [(r[0][0], r[1][len(eff_prefix):] if r[1].startswith(eff_prefix) else r[1]) for r in rows if len(r) > 1]
    keep = Path(live_dir) / "part_volumes.json"
    with _LOCK:
        try:
            raw_known = json.loads(keep.read_text(encoding="utf-8"))
            known: Dict[str, Any] = raw_known if isinstance(raw_known, dict) else {}
        except (OSError, ValueError):
            known = {}
    from env_core.stl_cache import find_solidcraft_cli

    has_cli = bool(find_solidcraft_cli())
    now_mono = time.monotonic()
    out, todo = [], []
    for how, rel in files:
        if not rel.lower().endswith(".sc"):
            continue
        row: Dict[str, Any] = {"path": rel, "state": {"A": "new", "D": "gone"}.get(how, "changed"), "volume": None}
        f = Path(root) / rel
        if how == "M" and f.is_file() and not _is_assembly_sc(f):
            a, z = _git(root, "rev-parse", f"{rev}:{eff_prefix}{rel}"), _id(root, f)
            if a in known and z in known:
                if known[a] and known[z]:
                    row["volume"] = [known[a]["volume"], known[z]["volume"]]
            elif has_cli and a and z:
                with _LOCK:
                    a_failed = (now_mono - _FAILED_MEASURES.get(a, -1e9)) < _FAILED_MEASURE_TTL_S
                    z_failed = (now_mono - _FAILED_MEASURES.get(z, -1e9)) < _FAILED_MEASURE_TTL_S
                if not (a_failed or z_failed):
                    todo.append((rel, a, z))
        out.append(row)

    def _mark_failed(k: str) -> None:
        with _LOCK:
            if len(_FAILED_MEASURES) >= 256:
                _FAILED_MEASURES.pop(next(iter(_FAILED_MEASURES)))
            _FAILED_MEASURES[k] = time.monotonic()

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
        if not rel or not has_cli:
            return
        for k, data in ((a, _old(root, rev, rel, prefix=eff_prefix)), (z, (Path(root) / rel).read_bytes())):
            if not k or k in known or k in updates:
                continue
            try:
                with tempfile.TemporaryDirectory(prefix="veriment_old_") as td:
                    q = Path(td) / Path(rel).name
                    q.write_bytes(data or b"")
                    measured = _measure(q)
                    if measured is not None:
                        updates[k] = measured
                    else:
                        _mark_failed(k)
            except Exception:  # noqa: BLE001 - transient SolidCraft error; do not poison cache with None
                _mark_failed(k)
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
    import copy

    root = Path(root).resolve()
    live_p = Path(live_dir).resolve()
    sig = _git_watch_sig(root)
    if sig is None and "GIT_DIR" not in os.environ:
        return {"found": False}
    cache_key = (str(root), str(live_p))
    full_sig = (sig, _stat_pair(live_p / HISTORY), _stat_pair(live_p / "part_volumes.json")) if sig is not None else None
    now_mono = time.monotonic()
    if full_sig is not None:
        with _CACHE_LOCK:
            hit = _COMPARE_CACHE.get(cache_key)
            if hit is not None and hit[0] == full_sig and (now_mono - hit[1]) < _CACHE_TTL_S:
                return copy.deepcopy(hit[2])

    b = base(root)
    if not b:
        out: Dict[str, Any] = {"found": False}
    else:
        prefix = _git(root, "rev-parse", "--show-prefix") or ""
        branch = _branch_from_git_dir(_find_git_dir(root))
        if branch is None:
            branch = _git(root, "branch", "--show-current") or ""
        said = (_git(root, "log", "--format=%s", f"{b['rev']}..HEAD") or "").splitlines()
        p = parts(root, live_p, b["rev"], prefix=prefix)
        out = {
            "found": True,
            "from": b["name"],
            "branch": branch,
            "said": said[:6],
            **p,
            "wiring": wiring(root, b["rev"], prefix=prefix),
            "build": build(root, live_p, b["rev"], prefix=prefix),
        }
        out["empty"] = not (out["parts"] or out["wiring"] or out["build"] or out["others"])

    if full_sig is not None and not out.get("measuring"):
        with _CACHE_LOCK:
            if len(_COMPARE_CACHE) >= _MAX_CACHE:
                _COMPARE_CACHE.pop(next(iter(_COMPARE_CACHE)))
            _COMPARE_CACHE[cache_key] = (full_sig, time.monotonic(), copy.deepcopy(out))
    return out


__all__ = ["base", "build", "compare", "parts", "remember", "wiring"]
