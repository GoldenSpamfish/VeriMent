"""Share a project between computers: check parts out, check them in, and get other people's updates.

Everything goes through the project's own Git remote, so there is no server to run and no extra account. Who has what
checked out is one small file on its own ref (`refs/veriment/locks`), which never touches the user's files, branches or
index. The remote accepts only one of two simultaneous check-outs, so the same part can't be taken twice.

Changing a part also refreshes the assemblies that link it. Two people working on different parts therefore both change
the assembly. That is only merged when the records prove that nothing but links changed: the newest assembly is taken and
its links are refreshed. Every other overlap stops with an explanation, because `.sc` files can't be merged.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
import uuid

from env_core import cad_context, cad_model, fast_yaml
from env_core.live_viewer import _atomic_write_json, _safe_read_json, _sanitize_id, write_steer_note


def _find_models_fast(project_root: Path) -> List[Dict[str, Any]]:
    """Fast `cad_model.find_models` backed by C-accelerated `fast_yaml` cache."""
    root = Path(project_root).resolve()
    sys_yaml = root / "system.yaml"
    if not sys_yaml.is_file():
        return []
    try:
        doc = fast_yaml.load_yaml_file(sys_yaml, copy_result=False) or {}
    except Exception:
        return []
    mech = doc.get("mechanical") if isinstance(doc, dict) else None
    out: List[Dict[str, Any]] = []
    for key in cad_model.MODEL_KEYS:
        rel = (mech or {}).get(key) if isinstance(mech, dict) else None
        if not isinstance(rel, str) or not rel.lower().endswith((".sc", ".step", ".stp")):
            continue
        path = (root / rel).resolve()
        if not path.is_relative_to(root) or not path.is_file() or any(m["path"] == path for m in out):
            continue
        out.append({"id": _sanitize_id(f"cad_{path.stem}", "cad_model"), "path": path, "rel_path": path.relative_to(root).as_posix()})
    return out

REF = "refs/veriment/locks"
FILE = "locks.json"
CHECK_EVERY_S = 60
Locks = Dict[str, Dict[str, Any]]


class SyncError(ValueError):
    """Shown to the user as is."""


# --- Git ---------------------------------------------------------------------


def _git(root: Path, *args: str, stdin: Optional[str] = None, ok: bool = True, timeout: float = 120, env: Optional[Dict[str, str]] = None) -> str:
    """Run Git and return its output. Never asks for a password: a background check must not open windows."""
    e = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "LC_ALL": "C", **(env or {})}
    e.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "-c", "core.quotepath=off", "-c", "gc.auto=0", *args],
            # Bytes, not text: Windows would turn line ends into \r\n, and Git would take the \r as part of a file name
            **({"input": stdin.encode("utf-8")} if stdin is not None else {"stdin": subprocess.DEVNULL}),
            capture_output=True, timeout=timeout, check=False, env=e,
        )
    except FileNotFoundError:
        raise SyncError("Git is not installed on this computer") from None
    except subprocess.TimeoutExpired:
        raise SyncError("The shared copy did not answer in time") from None
    out, err = (x.decode("utf-8", "replace").replace("\r\n", "\n") for x in (r.stdout, r.stderr))
    if r.returncode and ok:
        raise SyncError(_plain(err or out))
    return out if not r.returncode else ""


def _plain(err: str) -> str:
    """Git's reason, shortened. Addresses are removed because they can hold a password."""
    err = re.sub(r"\w+://\S+", "the shared copy", err)
    low = err.lower()
    if any(s in low for s in ("could not resolve", "unable to access", "could not read from remote", "connection", "does not appear to be a git")):
        return "The shared copy can't be reached. Check the network and that this computer is signed in to it."
    if any(s in low for s in ("authentication", "permission denied", "could not read username")) or re.search(r"\b403\b", low):  # a commit id can hold 403 too
        return "The shared copy refused this computer. Sign in to it with Git, then try again."
    lines = [x.strip() for x in err.splitlines() if x.strip() and not x.startswith(("hint:", "To "))]
    return ("Git reported: " + " ".join(lines))[:400] if lines else "Git failed without giving a reason"


class Repo:
    """Where a project sits in Git and which shared branch it belongs to."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.why = ""
        self.remote = self.branch = ""
        out = _git(self.root, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--show-prefix", ok=False).split("\n")
        if len(out) < 3:
            self.top = None
            self.why = "This project has no Git history yet."
            return
        self.top, self.dir, self.prefix = Path(out[0]), Path(out[1]), out[2]
        try:
            head = (self.dir / "HEAD").read_text(encoding="utf-8").strip()
        except OSError:
            head = ""
        self.branch = head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else ""
        conf = dict(x.partition("\n")[::2] for x in _git(self.root, "config", "--list", "-z", ok=False).split("\0") if x)
        self.user = conf.get("user.name", "").strip()
        remotes = sorted({k[len("remote."):-len(".url")] for k in conf if k.startswith("remote.") and k.endswith(".url")})
        named = conf.get(f"branch.{self.branch}.remote", "")
        self.remote = named if named in remotes else "origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else ""
        if not self.remote:
            self.why = "This project isn't connected to a shared copy yet (a Git remote, such as GitHub or a folder on a network drive)."
        elif not self.branch:
            self.why = "This project is showing an old version, not a branch, so nothing can be shared from it."

    @property
    def theirs(self) -> str:
        """The shared branch of the same name, even if this one tracks another: work must never land on a branch the user didn't name."""
        return f"refs/remotes/{self.remote}/{self.branch}"

    def need(self) -> "Repo":
        if self.why:
            raise SyncError(self.why)
        for f in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
            if (self.dir / f).exists():
                raise SyncError("Git is in the middle of another merge in this project. Finish or cancel that first.")
        return self

    def shas(self, *refs: str) -> List[str]:
        """The commit each ref points at, or "". One call, because starting Git is slow on Windows."""
        out = _git(self.root, "cat-file", "--batch-check", stdin="".join(f"{r}\n" for r in refs)).splitlines()
        return [x.split()[0] if x.split()[1:2] == ["commit"] else "" for x in out]

    def sha(self, ref: str) -> str:
        return self.shas(ref)[0]

    def key(self, rel: str) -> str:
        """Project path to repository path."""
        p = (self.root / str(rel or "")).resolve()
        if not str(rel or "").strip() or not p.is_relative_to(self.root) or p == self.root or p.is_dir():
            raise SyncError("That file is not in this project")
        return self.prefix + p.relative_to(self.root).as_posix()

    def local(self, key: str) -> str:
        return key[len(self.prefix):] if key.startswith(self.prefix) else key

    def path(self, key: str) -> Path:
        return self.top / key

    def dirty(self) -> Set[str]:
        out, items = set(), iter(_git(self.top, "status", "--porcelain=v1", "-z", "-uall", "--no-renames", ok=False).split("\0"))
        for it in items:
            if len(it) > 3:
                out.add(it[3:])
        if self.slim and out:
            cad = {k for k in out if k.lower().endswith(".sc") and self.path(k).is_file()}
            if cad:  # Git can call a CAD file changed when only its drawn shape is, or when it may not run the filter
                there = {ln.split("\t", 1)[1]: ln.split()[2] for ln in _git(self.top, "ls-tree", "-r", "HEAD", "--", *sorted(cad), ok=False).splitlines() if "\t" in ln}
                out -= {k for k in cad if there.get(k) == self.file_blob(k, self.path(k))}
        return out

    def diff(self, a: str, b: str) -> Dict[str, str]:
        x = _git(self.top, "diff", "--name-status", "--no-renames", "-z", a, b).split("\0")
        return dict(zip(x[1::2], x[0::2]))

    def blob(self, commit: str, key: str) -> str:
        return _git(self.top, "rev-parse", "--verify", "--quiet", f"{commit}:{key}", ok=False).strip()

    @property
    def slim(self) -> bool:
        from env_core import cad_repo

        return cad_repo.filtered(self.top)

    def file_blob(self, key: str, file: Path) -> str:
        if key.lower().endswith(".sc") and self.slim:
            from env_core import cad_repo

            return cad_repo.blob_id(file)
        return _git(self.top, "hash-object", f"--path={key}", str(file), ok=False).strip()


def _me(repo: Repo) -> Dict[str, str]:
    """This copy of the project. The id tells apart two folders on one computer."""
    f = repo.dir / "veriment_id"
    try:
        cid = f.read_text(encoding="ascii").strip()
    except OSError:
        cid = uuid.uuid4().hex[:12]
        f.write_text(cid, encoding="ascii")
    return {"who": repo.user or "Someone", "computer": platform.node() or "a computer", "copy": cid}


def _is_mine(lock: Dict[str, Any], me: Dict[str, str]) -> bool:
    return lock.get("copy") == me["copy"] and lock.get("computer") == me["computer"]


# --- Asking the remote -------------------------------------------------------

_seen_lock = threading.Lock()
_seen: Dict[str, Dict[str, Any]] = {}  # per repository: when it was last checked, and any error
_checking_meta = threading.Lock()
_checking_locks: Dict[str, threading.Lock] = {}
_state_cache_lock = threading.Lock()
_state_cache: Dict[Tuple[str, str], Tuple[Any, Dict[str, Any]]] = {}


def _repo_check_lock(repo_dir: Path) -> threading.Lock:
    key = os.path.normcase(str(repo_dir))
    with _checking_meta:
        lk = _checking_locks.get(key)
        if lk is None:
            lk = threading.Lock()
            _checking_locks[key] = lk
        return lk


def _invalidate_state_cache(root: Path) -> None:
    key_prefix = os.path.normcase(str(Path(root).resolve()))
    with _state_cache_lock:
        for k in [k for k in _state_cache if k[0] == key_prefix]:
            _state_cache.pop(k, None)


def refresh(repo: Repo) -> None:
    """Learn what the remote has now. Fetches only this branch and the check-outs, and changes no file."""
    repo.need()
    key = str(repo.dir)
    try:
        want = {f"refs/heads/{repo.branch}": repo.theirs, REF: REF}
        there = {}
        for line in _git(repo.root, "ls-remote", repo.remote, *want, timeout=30).splitlines():
            sha, _, name = line.partition("\t")
            if name in want:
                there[name] = sha
        have = dict(zip(want, repo.shas(*want.values())))
        old = [n for n in there if have[n] != there[n]]
        if old:
            _git(repo.root, "fetch", "--no-tags", "--quiet", repo.remote, *[f"+{n}:{want[n]}" for n in old], timeout=600)
        for n, mine in want.items():
            if n not in there and have[n]:
                _git(repo.root, "update-ref", "-d", mine)
        with _seen_lock:
            _seen.setdefault(key, {}).update(at=time.time(), error="")
        _invalidate_state_cache(repo.root)
        from env_core import cad_repo

        cad_repo.protect(repo.root)
    except SyncError as exc:
        with _seen_lock:
            _seen.setdefault(key, {}).update(tried=time.time(), error=str(exc))
        _invalidate_state_cache(repo.root)
        raise


def refresh_soon(repo: Repo) -> None:
    """The same in the background, at most once a minute, scoped per repository."""
    if repo.why:
        return
    key = str(repo.dir)
    with _seen_lock:
        note = dict(_seen.get(key) or {})
    if time.time() - max(note.get("at", 0), note.get("tried", 0)) < CHECK_EVERY_S:
        return
    lk = _repo_check_lock(repo.dir)
    if not lk.acquire(blocking=False):
        return

    def work() -> None:
        try:
            refresh(repo)
        except Exception as exc:  # noqa: BLE001 - shown with the state
            with _seen_lock:
                _seen.setdefault(key, {}).update(tried=time.time(), error=str(exc)[:300])
            _invalidate_state_cache(repo.root)
        finally:
            lk.release()

    threading.Thread(target=work, daemon=True).start()


# --- Check-outs --------------------------------------------------------------


def _locks(repo: Repo) -> Locks:
    raw = _git(repo.root, "show", f"{REF}:{FILE}", ok=False)
    if not raw and not repo.sha(REF):
        return {}
    try:
        d = json.loads(raw)
        return {str(k): v for k, v in d["files"].items() if isinstance(v, dict)}
    except (ValueError, KeyError, AttributeError, TypeError):
        raise SyncError("The list of check-outs can't be read. It may come from a newer version of Veriment.") from None


def _holder(locks: Locks, key: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    for k, v in locks.items():
        if k.casefold() == key.casefold():
            return k, v
    return key, None


def _who(lock: Dict[str, Any]) -> str:
    return f"{lock.get('who') or 'Someone'} on {lock.get('computer') or 'another computer'}"


def _change_locks(repo: Repo, change: Callable[[Locks], str]) -> None:
    """Apply `change` to the newest list and send it. `change` returns a line for the record, or "" when nothing is needed."""
    who = _me(repo)["who"]
    ident = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in (("NAME", who), ("EMAIL", "veriment@localhost"))}
    for attempt in range(6):
        refresh(repo)
        old, locks = repo.sha(REF), _locks(repo)
        line = change(locks)
        if not line:
            return
        blob = _git(repo.root, "hash-object", "-w", "--stdin", stdin=json.dumps({"version": 1, "files": locks}, indent=1, sort_keys=True, ensure_ascii=False)).strip()
        tree = _git(repo.root, "mktree", stdin=f"100644 blob {blob}\t{FILE}\n").strip()
        new = _git(repo.root, "commit-tree", tree, *(["-p", old] if old else []), "-m", line, env=ident).strip()
        try:
            # The lease makes the remote refuse if anyone else changed the list meanwhile. The user's push hooks are for
            # their work, not for this record, so they don't run here.
            _git(repo.root, "push", "--quiet", "--no-verify", f"--force-with-lease={REF}:{old}", repo.remote, f"{new}:{REF}")
        except SyncError:
            refresh(repo)
            if repo.sha(REF) == old:
                raise  # refused for another reason
            time.sleep(0.1 * (attempt + 1))
            continue
        _git(repo.root, "update-ref", REF, new)
        from env_core import cad_repo

        cad_repo.protect(repo.root)
        return
    raise SyncError("Other computers keep changing the check-outs. Try again in a moment.")


def check_out(root: Path, rel: str, note: str = "", take_over: bool = False) -> Dict[str, Any]:
    repo = Repo(root).need()
    key = repo.key(rel)
    if not repo.path(key).is_file():
        raise SyncError("That file is not in this project")
    me = _me(repo)

    def change(locks: Locks) -> str:
        if key in _incoming(repo):
            raise SyncError(f"There is a newer version of {Path(key).name}. Get the update first.")
        k, held = _holder(locks, key)
        if held and _is_mine(held, me):
            return ""
        if held and not take_over:
            raise SyncError(f"{_who(held)} has {Path(key).name} checked out")
        locks.pop(k, None)
        locks[key] = {**me, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "note": " ".join(str(note or "").split())[:200]}
        return f"Take over {key} from {_who(held)}" if held else f"Check out {key}"

    _change_locks(repo, change)
    return {"path": repo.local(key)}


def _drop(repo: Repo, keys: Sequence[str], word: str) -> None:
    me = _me(repo)

    def change(locks: Locks) -> str:
        gone = []
        for key in keys:
            k, held = _holder(locks, key)
            if held and _is_mine(held, me):
                del locks[k]
                gone.append(k)
        return f"{word} {', '.join(gone)}"[:500] if gone else ""

    _change_locks(repo, change)


def release(root: Path, rel: str) -> Dict[str, Any]:
    """Give up a check-out. The file stays as it is on this computer."""
    repo = Repo(root).need()
    key = repo.key(rel)
    refresh(repo)
    _, held = _holder(_locks(repo), key)
    if not held:
        raise SyncError(f"{Path(key).name} is not checked out")
    if not _is_mine(held, _me(repo)):
        raise SyncError(f"{_who(held)} has it checked out, not this copy of the project")
    _drop(repo, [key], "Undo check-out of")
    return {"path": repo.local(key), "changed": key in repo.dirty()}


def refuse_if_held(root: Path, file: Path) -> None:
    """Stop an edit to a file that someone else has checked out, going by the last check of the remote."""
    try:
        repo = Repo(root)
        if repo.why:
            return
        _, held = _holder(_locks(repo), repo.key(str(file)))
        mine = held is None or _is_mine(held, _me(repo))
    except SyncError:
        return  # no Git, or an unreadable list: sharing must not block work on this computer
    if not mine:
        raise SyncError(f"{_who(held)} has {Path(file).name} checked out, so it can't be changed here")


# --- Assemblies whose links were refreshed -----------------------------------


def _relinks(live_dir: Path) -> List[Dict[str, Any]]:
    return (_safe_read_json(Path(live_dir) / "relinks.json") or {}).get("done") or []


def _relink(repo: Repo, live_dir: Path, asm: Path, parts: Sequence[Path]) -> None:
    """Give an assembly the current version of `parts`, and record it so that it's known to be only that."""
    from cad_adapters.solidcraft.engine.collab import snapshot_design
    from env_core import part_edit

    ids = {i for p in parts for i in cad_context.linked_components(repo.root, asm, p)}
    ids = sorted(ids & set(part_edit.changed_links(asm))) if ids else []
    if not ids:
        return
    backup = snapshot_design(asm, tag="pre_link_refresh")
    part_edit.refresh_links(asm, ids)
    done = _relinks(live_dir)[-200:]
    done.append({"path": asm.relative_to(repo.root).as_posix(), "after": part_edit._sha(asm), "backup": str(backup),
                 "parts": [p.relative_to(repo.root).as_posix() for p in parts if p.is_relative_to(repo.root)]})
    _atomic_write_json(Path(live_dir) / "relinks.json", {"done": done})


def _only_links(repo: Repo, live_dir: Path, key: str, base: str) -> Optional[Set[str]]:
    """The parts (as keys) whose links changed in this assembly since `base`, or None if anything else may have changed.

    Walks back from the file as it is now, one recorded step at a time, until it reaches the shared version.
    """
    from env_core import part_edit

    rel, file = repo.local(key), repo.path(key)
    if not file.is_file():
        return None
    steps = {}
    for e in reversed(part_edit.history(live_dir)):
        for f in e.get("files") or []:
            if f["path"] == rel:
                steps[f["sha_after"]] = (Path(f["backup"]), None if e["part_file"] == rel else [e["part_file"]])
    for r in _relinks(live_dir):
        if r["path"] == rel:
            steps[r["after"]] = (Path(r["backup"]), r["parts"])
    want, parts = repo.blob(base, key), set()
    if not want:
        return None
    for _ in range(500):
        if repo.file_blob(key, file) == want:
            return parts
        file, changed = steps.pop(part_edit._sha(file), (None, None))
        if file is None or changed is None or not file.is_file():
            return None
        parts.update(repo.prefix + p for p in changed)
    return None


# --- Updates -----------------------------------------------------------------


def _incoming(repo: Repo) -> Dict[str, str]:
    """Files others changed since this copy last matched the shared one: {key: A, M or D}."""
    theirs, head = repo.shas(repo.theirs, "HEAD")
    if not theirs or not head or theirs == head:
        return {}
    base = _git(repo.top, "merge-base", head, theirs, ok=False).strip()
    return repo.diff(base, theirs) if base else {}


def _plan(repo: Repo, live_dir: Path) -> Dict[str, Any]:
    """What an update would bring, and what stands in its way."""
    theirs, head = repo.shas(repo.theirs, "HEAD")
    out: Dict[str, Any] = {"files": {}, "commits": [], "links": {}, "blocked": {}, "why": "", "ahead": 0, "head": head, "theirs": theirs}
    if not theirs or not head or theirs == head:
        return out
    base = _git(repo.top, "merge-base", head, theirs, ok=False).strip()
    if not base:
        out["why"] = "This copy and the shared one have nothing in common, so they can't be combined here."
        return out
    out["ahead"] = int(_git(repo.top, "rev-list", "--count", f"{theirs}..{head}").strip() or 0)
    if base == theirs:
        return out
    out["files"] = repo.diff(base, theirs)
    for line in _git(repo.top, "log", "-30", "--format=%an%x1f%aI%x1f%s", f"{head}..{theirs}").splitlines():
        who, when, title = (line.split("\x1f") + ["", ""])[:3]
        out["commits"].append({"who": who, "when": when, "title": title})
    mine = repo.dirty() | set(repo.diff(base, head))
    for key, kind in out["files"].items():
        there = repo.path(key).exists()
        if key not in mine and not (kind == "A" and there):  # a file Git ignores would be overwritten without a word
            continue
        if not there if kind == "D" else there and repo.blob(theirs, key) == repo.file_blob(key, repo.path(key)):
            if key in repo.dirty():
                out["links"][key] = set()  # already identical
            continue
        parts = _only_links(repo, live_dir, key, base) if kind == "M" and key.lower().endswith(".sc") else None
        if parts is None:
            out["blocked"][key] = "changed on this computer too"
        else:
            out["links"][key] = parts
    return out


def _in_use(repo: Repo, keys: Sequence[str]) -> List[str]:
    """Files another program keeps open, so they can't be replaced."""
    busy = []
    for k in keys:
        p = repo.path(k)
        if p.is_file() and os.access(p, os.W_OK):
            try:
                os.replace(p, p)
            except OSError:
                busy.append(repo.local(k))
    return busy


def _get(repo: Repo, live_dir: Path, combined: Optional[Dict[str, bytes]] = None) -> Dict[str, Any]:
    """Take the update. `combined` holds parts that changed on both sides, already put together (see cad_merge)."""
    from cad_adapters.solidcraft.engine.collab import snapshot_design

    plan = _plan(repo, live_dir)
    for k in combined or {}:
        if plan["blocked"].pop(k, None):
            plan["links"][k] = set()
    if plan["why"]:
        raise SyncError(plan["why"])
    if not plan["files"]:
        return {"files": [], "warnings": []}
    if plan["blocked"]:
        names = ", ".join(repo.local(k) for k in list(plan["blocked"])[:5])
        raise SyncError(f"Changed both here and by someone else: {names}. Combine them, or choose which version to keep. The connected AI can help.")
    busy = _in_use(repo, list(plan["files"]))
    if busy:
        raise SyncError(f"Close {', '.join(busy[:5])} in other programs first")
    drawn = [m for m in _find_models_fast(repo.root) if cad_model.model_status(live_dir, m)["state"] in ("ready", "stale")]
    dirty = repo.dirty()
    saved = {k: snapshot_design(repo.path(k), tag="pre_update") if k.lower().endswith(".sc") else None for k in plan["links"]}
    kept = {k: repo.path(k).read_bytes() for k in plan["links"]}
    merging = False
    try:
        for k in plan["links"]:
            if k in dirty:
                if repo.blob("HEAD", k):
                    _git(repo.top, "checkout", "--quiet", "HEAD", "--", k)
                else:
                    repo.path(k).unlink()  # identical to the incoming file, checked above
        if not plan["ahead"]:
            _git(repo.top, "merge", "--ff-only", "--quiet", plan["theirs"], timeout=600)
        else:
            merging = True
            _git(repo.top, "merge", "--no-edit", "--no-commit", "--no-ff", "--quiet", plan["theirs"], ok=False, timeout=600)
            if not (repo.dir / "MERGE_HEAD").exists():
                raise SyncError("Git could not combine the two versions")
            for k in set(_git(repo.top, "diff", "--name-only", "--diff-filter=U", "-z").split("\0")) - {""}:
                if k not in plan["links"]:
                    raise SyncError(f"{repo.local(k)} can't be combined")
                _git(repo.top, "checkout", "--quiet", "--theirs", "--", k)
                _git(repo.top, "add", "--", k)
            _git(repo.top, "commit", "--no-edit", "--quiet")
            merging = False
    except BaseException:
        if merging and (repo.dir / "MERGE_HEAD").exists():
            _git(repo.top, "merge", "--abort", ok=False)
        if repo.sha("HEAD") == plan["head"]:
            for k, data in kept.items():
                repo.path(k).write_bytes(data)
        raise
    for k, data in (combined or {}).items():
        repo.path(k).write_bytes(data)
    # Links: assemblies that lost this computer's refresh, and assemblies that came without a part's new version
    warnings, locks, me = [], _locks(repo), _me(repo)
    came = {k for k, kind in plan["files"].items() if kind != "D" and k.lower().endswith(".sc")}
    asms = {repo.prefix + m["path"].relative_to(repo.root).as_posix() for m in _find_models_fast(repo.root)}
    for key in sorted(asms | {k for k, parts in plan["links"].items() if parts}):
        need = set(plan["links"].get(key) or ()) | (came - asms if key not in plan["files"] else set())
        held = _holder(locks, key)[1]
        if not need or (held and not _is_mine(held, me)):
            continue
        parts = [repo.path(k) for k in sorted(need) if repo.path(k).is_file() and repo.path(k).is_relative_to(repo.root)]
        try:
            _relink(repo, live_dir, repo.path(key), parts)
        except Exception as exc:  # noqa: BLE001 - the update itself is in place
            old = f" Your earlier version is in {saved[key]}." if saved.get(key) else ""
            warnings.append(f"{repo.local(key)} still shows an older version of some parts: {str(exc)[:200]}{old}")
    for m in drawn:
        if m["path"].is_file() and cad_model.model_status(live_dir, m)["state"] == "stale":
            cad_model.start_build(live_dir, m)
    files = [repo.local(k) for k in plan["files"]]
    more = f" and {len(files) - 12} more" if len(files) > 12 else ""
    write_steer_note(live_dir, message=f"Files from another computer arrived: {', '.join(files[:12])}{more}. Read them again before changing them.", action="project_update")
    return {"files": files, "warnings": warnings}


def get_update(root: Path, live_dir: Path) -> Dict[str, Any]:
    repo = Repo(root).need()
    refresh(repo)
    return _get(repo, live_dir)


# --- Check in ----------------------------------------------------------------


def _bundle(repo: Repo, live_dir: Path, keys: Set[str], locks: Locks, me: Dict[str, str], dirty: Set[str]) -> Tuple[Set[str], Set[str], List[str]]:
    """(`checked-out files that must go together`, `assemblies that go along`, `notes`).

    An assembly holds the shape of every part in it, so it can't be sent with one changed part and without another.
    """
    keys, asms, notes = set(keys), set(), []
    todo = {}
    for m in _find_models_fast(repo.root):
        k = repo.prefix + m["path"].relative_to(repo.root).as_posix()
        if k not in dirty or k in keys:
            continue
        parts, held = _only_links(repo, live_dir, k, "HEAD"), _holder(locks, k)[1]
        if parts is None or held:
            if parts is None and any(cad_context.linked_components(repo.root, m["path"], repo.path(x)) for x in keys if repo.path(x).is_file()):
                notes.append(f"{repo.local(k)} also has other changes, so it stays on this computer until you check it in")
            continue
        todo[k] = {p for p in parts if p in dirty}
    grew = True
    while grew:
        grew = False
        for k, parts in list(todo.items()):
            if parts and not parts & keys:
                continue
            del todo[k]
            grew = True
            loose = [p for p in parts - keys if not (_holder(locks, p)[1] and _is_mine(_holder(locks, p)[1], me))]
            if loose:
                notes.append(f"{repo.local(k)} stays on this computer, because it also holds changes to {', '.join(repo.local(p) for p in loose)}, which you haven't checked out")
                continue
            keys |= parts
            asms.add(k)
    return keys, asms, notes


def _message(repo: Repo, live_dir: Path, keys: Set[str], locks: Locks) -> str:
    from env_core import part_edit

    words: List[str] = []
    for e in reversed(part_edit.history(live_dir)):
        k = repo.prefix + e["part_file"]
        if k in keys and not e["undone"] and e["at_utc"] >= str((_holder(locks, k)[1] or {}).get("since") or ""):
            words += [f"{c['param']} {c['old']} to {c['new']}" for c in e["changes"]]
    names = ", ".join(sorted(Path(k).stem for k in keys))
    return f"{names}: {', '.join(words)}"[:200] if words else f"Update {names}"[:200]


def check_in(root: Path, live_dir: Path, rels: Sequence[str], message: str = "") -> Dict[str, Any]:
    """Send checked-out files to the shared copy, then give them up. If sending fails, everything stays as it was."""
    repo = Repo(root).need()
    me = _me(repo)
    asked = {repo.key(r) for r in rels}
    if not asked:
        raise SyncError("Choose what to check in")
    warnings: List[str] = []
    for _ in range(4):
        refresh(repo)
        locks = _locks(repo)
        for k in asked:
            held = _holder(locks, k)[1]
            if not held or not _is_mine(held, me):
                raise SyncError(f"{_who(held)} has {Path(k).name} checked out now, so yours can't be sent" if held else f"Check {Path(k).name} out first")
        warnings += _get(repo, live_dir)["warnings"]
        dirty = repo.dirty()
        keys, asms, notes = _bundle(repo, live_dir, asked, locks, me, dirty)
        send = sorted((keys | asms) & dirty)
        before = repo.sha("HEAD")
        if send:
            _git(repo.top, "add", "--", *send)
            try:
                _git(repo.top, "commit", "--quiet", "-m", " ".join(message.split())[:500] or _message(repo, live_dir, keys, locks), "--", *send, timeout=600)
            except BaseException:
                _git(repo.top, "reset", "--quiet", "--", *send, ok=False)
                raise
        mine = repo.sha("HEAD")
        theirs = repo.sha(repo.theirs)
        if mine != theirs:
            try:
                _git(repo.top, "push", "--quiet", repo.remote, f"{mine}:refs/heads/{repo.branch}", timeout=1800)
            except BaseException:
                if mine != before and repo.sha("HEAD") == mine:  # take back only the commit made above; the files stay
                    _git(repo.top, "reset", "--soft", before)
                    _git(repo.top, "reset", "--quiet", "--", *send, ok=False)
                refresh(repo)  # says so if the network is the reason
                if repo.sha(repo.theirs) != theirs:
                    continue  # someone else was first: get their work, then try again
                raise
            _git(repo.top, "update-ref", repo.theirs, mine)
        try:
            _drop(repo, sorted(keys), "Check in")
        except SyncError as exc:
            warnings.append(f"The files were sent, but they still show as checked out: {exc}")
        return {"files": [repo.local(k) for k in send], "warnings": warnings + notes}
    raise SyncError("Others keep sending changes. Try again in a moment.")


# --- Assemblies that hold older parts ----------------------------------------

_old_lock = threading.Lock()
_old: Dict[str, Dict[str, Any]] = {}  # per assembly: what SolidCraft said, and about which files


def old_links(root: Path) -> List[Dict[str, Any]]:
    """Assemblies whose copy of a part is older than the part file. SolidCraft needs seconds to tell, so it runs in the background."""
    from env_core import part_edit

    root, out = Path(root).resolve(), []
    for m in _find_models_fast(root):
        files = cad_context.linked_files(m["path"])
        try:
            key = [(str(p), p.stat().st_mtime_ns) for p in (m["path"], *sorted(set(files.values()))) if p.is_file()]
        except OSError:
            continue
        asm_key = str(m["path"])
        spawn = False
        with _old_lock:
            known = _old.get(asm_key)
            if not known or (known["key"] != key and known["state"] != "checking"):
                known = _old[asm_key] = {"key": key, "state": "checking", "parts": []}
                spawn = True
            snap = {k: (list(v) if isinstance(v, list) else v) for k, v in known.items() if k != "key"}
        if spawn:
            def work(asm_key: str = asm_key, expected_key: Any = key, asm: Path = m["path"], files: Dict[int, Path] = files) -> None:
                try:
                    old = {files[i] for i in part_edit.changed_links(asm) if i in files}
                    parts = sorted(p.relative_to(root).as_posix() for p in old if p.is_relative_to(root))
                    with _old_lock:
                        cur = _old.get(asm_key)
                        if cur is not None and cur.get("key") == expected_key:
                            cur.update(state="done", parts=parts)
                except Exception as exc:  # noqa: BLE001 - shown to the user
                    with _old_lock:
                        cur = _old.get(asm_key)
                        if cur is not None and cur.get("key") == expected_key:
                            cur.update(state="error", error=str(exc)[:300])

            threading.Thread(target=work, daemon=True).start()
        out.append({"path": m["path"].relative_to(root).as_posix(), **snap})
    return out


def refresh_assembly(root: Path, live_dir: Path, rel: str) -> Dict[str, Any]:
    """Put the current parts into an assembly."""
    repo = Repo(root)
    model = next((m for m in _find_models_fast(repo.root) if m["path"].relative_to(repo.root).as_posix() == rel), None)
    if model is None:
        raise SyncError("That assembly is not in this project")
    refuse_if_held(repo.root, model["path"])
    drawn = cad_model.model_status(live_dir, model)["state"] in ("ready", "stale")
    _relink(repo, live_dir, model["path"], sorted(set(cad_context.linked_files(model["path"]).values())))
    if drawn:
        cad_model.start_build(live_dir, model)
    return {"files": [rel], "warnings": []}


# --- For the workbench and the command line ----------------------------------


def _sync_stat_sig(root: Path, live_dir: Path) -> Optional[Tuple[Any, ...]]:
    """Fast stat-only fingerprint of Git refs/index, CAD files, and live relinks to cache idle sync polls."""
    root_p = Path(root).resolve()
    git_dir = root_p / ".git"
    if git_dir.is_file():
        try:
            txt = git_dir.read_text(encoding="utf-8", errors="ignore").strip()
            if txt.startswith("gitdir:"):
                raw = txt.split(":", 1)[1].strip()
                git_dir = (root_p / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
        except OSError:
            return None
    if not git_dir.is_dir():
        return None
    head_p = git_dir / "HEAD"
    probes = [
        head_p,
        git_dir / "index",
        git_dir / "packed-refs",
        git_dir / "config",
        git_dir / "refs" / "veriment" / "locks",
        git_dir / "refs" / "heads",
        git_dir / "refs" / "remotes",
        Path(live_dir) / "relinks.json",
        Path(live_dir) / "edits",
    ]
    try:
        head_txt = head_p.read_text(encoding="utf-8", errors="ignore").strip()
        if head_txt.startswith("ref: "):
            probes.append(git_dir / head_txt[5:].strip())
    except OSError:
        pass
    sig: List[Any] = []
    for p in probes:
        try:
            st = p.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((-1, -1))
    # Include mtimes of .sc files in project (fast shallow scan) so editing a .sc invalidates immediately
    sc_sig: List[Tuple[str, int, int]] = []
    for sub in (root_p, root_p / "cad", root_p / "cad" / "parts"):
        if not sub.is_dir():
            continue
        try:
            with os.scandir(sub) as it:
                for ent in it:
                    if ent.is_file(follow_symlinks=False) and ent.name.lower().endswith(".sc"):
                        st = ent.stat()
                        sc_sig.append((ent.path, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    sc_sig.sort()
    with _seen_lock:
        note = dict(_seen.get(str(git_dir)) or {})
    return (tuple(sig), tuple(sc_sig), note.get("at", 0), note.get("error", ""))


def state(root: Path, live_dir: Path, ask: bool = True) -> Dict[str, Any]:
    """Everything the workbench shows about sharing. Doesn't wait for the network."""
    root_p = Path(root).resolve()
    cache_key = (os.path.normcase(str(root_p)), os.path.normcase(str(Path(live_dir).resolve())))
    stat_sig = _sync_stat_sig(root_p, Path(live_dir))
    if stat_sig is not None:
        with _state_cache_lock:
            hit = _state_cache.get(cache_key)
            if hit is not None and hit[0] == stat_sig:
                if ask and hit[1].get("shared"):
                    # Only spawn Repo/refresh_soon when CHECK_EVERY_S has actually elapsed
                    git_dir_cand = root_p / ".git"
                    with _seen_lock:
                        note = dict(_seen.get(str(git_dir_cand)) or {})
                    due = CHECK_EVERY_S <= 0 or (time.time() - max(note.get("at", 0), note.get("tried", 0)) >= CHECK_EVERY_S)
                    if due:
                        try:
                            repo_chk = Repo(root_p)
                            if not repo_chk.why:
                                refresh_soon(repo_chk)
                        except Exception:
                            pass
                return copy.deepcopy(hit[1])

    repo = Repo(root_p)
    from env_core import cad_repo

    cad = cad_repo.state(repo.root) if repo.top else {}
    if repo.why:
        res = {"shared": False, "why": repo.why, "cad": cad}
        if stat_sig is not None:
            with _state_cache_lock:
                _state_cache[cache_key] = (stat_sig, copy.deepcopy(res))
        return res
    if ask:
        refresh_soon(repo)
    with _seen_lock:
        note = dict(_seen.get(str(repo.dir)) or {})
    me, locks, dirty = _me(repo), _locks(repo), repo.dirty()
    plan = _plan(repo, live_dir)
    out = []
    for k, v in sorted(locks.items()):
        mine = _is_mine(v, me)
        together = sorted(repo.local(x) for x in _bundle(repo, live_dir, {k}, locks, me, dirty)[0] - {k}) if mine and k in dirty else []
        out.append({"path": repo.local(k), "who": v.get("who"), "computer": v.get("computer"), "since": v.get("since"), "note": v.get("note") or "",
                    "mine": mine, "changed": k in dirty if mine else None, "together": together})
    held = {k.casefold() for k in locks}
    res = {
        "shared": True, "branch": repo.branch, "me": {"who": me["who"], "computer": me["computer"]}, "locks": out,
        "loose": sorted(repo.local(k) for k in dirty if k.lower().endswith(".sc") and k.startswith(repo.prefix) and k.casefold() not in held
                        and "/." not in f"/{k}" and _only_links(repo, live_dir, k, "HEAD") is None),
        "update": {"files": [repo.local(k) for k in plan["files"]], "commits": plan["commits"], "blocked": [repo.local(k) for k in plan["blocked"]], "why": plan["why"]},
        "cad": cad, "to_send": plan["ahead"], "checked": note.get("at") or 0, "error": note.get("error") or "",
    }
    if stat_sig is not None:
        with _state_cache_lock:
            if len(_state_cache) >= 32:
                _state_cache.clear()
            _state_cache[cache_key] = (stat_sig, copy.deepcopy(res))
    return res


def act(root: Path, live_dir: Path, what: str, paths: Sequence[str] = (), note: str = "") -> Dict[str, Any]:
    _invalidate_state_cache(root)
    paths = [str(p) for p in paths] if isinstance(paths, (list, tuple)) else []
    try:
        if what == "update":
            return get_update(root, live_dir)
        if what == "check_in":
            return check_in(root, live_dir, paths, str(note or ""))
        if what == "refresh_links" and len(paths) == 1:
            return refresh_assembly(root, live_dir, paths[0])
        if what in ("check_out", "take_over", "release") and len(paths) == 1:
            return release(root, paths[0]) if what == "release" else check_out(root, paths[0], str(note or ""), take_over=what == "take_over")
        from env_core import cad_repo

        if what in cad_repo.ACTIONS:
            try:
                return cad_repo.act(root, live_dir, what, paths, str(note or ""))
            except cad_repo.CadError as exc:
                raise SyncError(str(exc)) from None
        raise SyncError("Unknown action")
    finally:
        _invalidate_state_cache(root)


def main(argv: Optional[Sequence[str]] = None) -> int:
    from env_core.agent_hooks import detect_hardware_workspace, resolve_project_live_dir

    ap = argparse.ArgumentParser(prog="env-sync", description="Check parts out and in, and get updates from other computers, through the project's Git remote.")
    ap.add_argument("--project", default=".", help="Project folder (default: here)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Who has what checked out, and whether there is an update")
    p = sub.add_parser("checkout", help="Take a file, so nobody else changes it")
    p.add_argument("file")
    p.add_argument("--note", default="", help="What it's for")
    p.add_argument("--take-over", action="store_true", help="Take it from whoever has it. Only when the user says so")
    p = sub.add_parser("checkin", help="Commit and push checked-out files, then give them up")
    p.add_argument("files", nargs="+")
    p.add_argument("-m", "--message", default="", help="Commit message")
    p = sub.add_parser("release", help="Give up a check-out without sending anything")
    p.add_argument("file")
    sub.add_parser("update", help="Get what others checked in")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = Path(a.project).resolve()
    ws = detect_hardware_workspace(here)
    root = Path(ws["project_root"]).resolve() if ws else here
    live = Path(resolve_project_live_dir(root))
    from_here = [os.path.relpath((Path.cwd() / f).resolve(), root) for f in ([a.file] if hasattr(a, "file") else getattr(a, "files", []))]
    try:
        if a.cmd == "status":
            repo = Repo(root).need()
            refresh(repo)
            s = state(root, live, ask=False)
            print("\n".join(f"{x['path']}: {'you' if x['mine'] else _who(x)}, since {x['since']}{', ' + x['note'] if x['note'] else ''}" for x in s["locks"]) or "Nothing is checked out.")
            u = s["update"]
            print(f"Update available, {len(u['files'])} file(s): {', '.join(u['files'][:20])}" if u["files"] else "No update.")
            if u["blocked"]:
                print(f"Changed here too: {', '.join(u['blocked'])}")
            return 0
        what = {"checkout": "take_over" if getattr(a, "take_over", False) else "check_out", "checkin": "check_in", "release": "release", "update": "update"}[a.cmd]
        r = act(root, live, what, from_here, getattr(a, "message", "") or getattr(a, "note", ""))
        done = {"check_out": "Checked out", "take_over": "Took over", "release": "Released", "check_in": "Checked in", "update": "Updated"}[what]
        print(f"{done}: {', '.join(r.get('files') or []) or r.get('path') or 'nothing new'}")
        print("\n".join(r.get("warnings") or []), end="\n" if r.get("warnings") else "")
        return 0
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
