"""What Git doesn't know about CAD: which files belong together, which are released, and what is only a drawing of the design.

    env-cad setup                  # once per computer and project: keep drawn shapes out of Git, and guard commits
    env-cad status                 # broken links, revisions, space
    env-cad move OLD NEW           # rename or move a part, and point every assembly at the new place
    env-cad fix-links              # point assemblies at parts that were moved some other way
    env-cad find "M3 insert"       # parts, bodies and materials, in this project or --in several
    env-cad used PART              # every assembly a part is in, and how many times
    env-cad release PART           # give the part as it is now a revision letter, and lock it
    env-cad revise PART            # unlock it and start the next revision
    env-cad combine PART           # two people changed one part: put both changes together (see cad_merge)

Revisions are small text files in `revisions/`, one per part, so Git can merge them and anybody can read them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import zipfile
import zlib

import yaml

from env_core import cad_context, cad_model, sc_git_filter
from env_core.fast_yaml import load_yaml_file, safe_dump as _fast_yaml_dump, safe_load as _fast_yaml_load

FILTER = "veriment-cad"
RULE = f"*.sc   binary diff=solidcraft filter={FILTER}"
HOOK_MARK = "# Veriment: checks CAD files before a commit"
LETTERS = "ABCDEFGHJKLMNPRTUVWY"  # ASME Y14.35 leaves out I, O, Q, S, X and Z, which look like numbers or marks
SKIP = {".git", ".sc_backups", ".sc_history", "node_modules", ".venv", "_live", "__pycache__"}


class CadError(ValueError):
    """Shown to the user as is."""


def _replace_with_retry(src: Path, dst: Path) -> None:
    """Windows-safe `os.replace` retrying transient `PermissionError` (e.g. SolidCraft/AV handle)."""
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= 5:
                raise
            time.sleep(0.005 * (attempt + 1))


def _links_from_doc(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    by_id = {f.get("id"): f for f in doc.get("features") or []}
    links = doc.get("links")
    out = []
    for x in links.values() if isinstance(links, dict) else []:
        f = by_id.get(x.get("feature")) or {}
        if x.get("path") and "component" in f:
            out.append({"component": f["component"], "path": str(x["path"]).replace("\\", "/"), "bodies": f.get("body_names") or []})
    return out


def _links_from_bytes(data: bytes) -> List[Dict[str, Any]]:
    z = sc_git_filter._read(data)
    if z is None:
        return []
    try:
        doc = json.loads(z.read("document.json"))
    except (KeyError, ValueError):
        return []
    return _links_from_doc(doc) if isinstance(doc, dict) else []


def _git(root: Path, *args: str, stdin: Optional[bytes] = None, timeout: float = 120) -> Optional[bytes]:
    try:
        r = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=off", *args], capture_output=True, timeout=timeout,
                           **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _text(root: Path, *args: str) -> str:
    return (_git(root, *args) or b"").decode("utf-8", "replace").strip("\n")


def _find_git_dir(root: Path) -> Optional[Path]:
    """Walk parents from `root` to find `.git` without spawning a `git` subprocess."""
    cur = Path(root).resolve()
    while True:
        g = cur / ".git"
        if g.exists():
            if g.is_dir():
                return g
            try:
                txt = g.read_text(encoding="utf-8", errors="replace").strip()
                if txt.startswith("gitdir:"):
                    gd = Path(txt[len("gitdir:"):].strip())
                    if not gd.is_absolute():
                        gd = (cur / gd).resolve()
                    return gd if gd.is_dir() else g
            except OSError:
                return g
            return g
        if cur.parent == cur:
            return None
        cur = cur.parent


def _may_have_sync_locks(root: Path) -> bool:
    """Fast filesystem check: True only if `root` is inside a Git repo that has `refs/veriment/locks`."""
    gd = _find_git_dir(root)
    if gd is None:
        return False
    if not gd.is_dir():
        return True  # unreadable gitfile -> conservatively check via git
    # Resolve commondir for worktrees where refs live in the shared common git dir
    common = gd
    commondir_file = gd / "commondir"
    if commondir_file.is_file():
        try:
            rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
            if rel:
                cand = Path(rel)
                common = cand if cand.is_absolute() else (gd / cand).resolve()
        except OSError:
            return True
    if (common / "refs" / "veriment" / "locks").is_file():
        return True
    packed = common / "packed-refs"
    if packed.is_file():
        try:
            if b"refs/veriment/locks" in packed.read_bytes():
                return True
        except OSError:
            return True
    return False


def top(root: Path) -> Optional[Path]:
    if _find_git_dir(root) is None:
        return None
    t = _text(root, "rev-parse", "--show-toplevel")
    return Path(t) if t else None


def files(root: Path) -> List[Path]:
    """Every CAD file of a project, without backups."""
    root, out = Path(root).resolve(), []
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP and not x.startswith("."))
        out += [Path(d, n) for n in sorted(names) if n.lower().endswith(".sc") and not n.startswith(".")]
    return out


def _rel(root: Path, p: Path) -> str:
    return Path(p).relative_to(root).as_posix()


def _part(root: Path, rel: str) -> Path:
    root = Path(root).resolve()
    p = (root / str(rel or "")).resolve()
    if not p.is_file():
        near = [q for q in files(root) if q.name == Path(str(rel)).name or q.stem == str(rel)]
        if len(near) != 1:
            raise CadError(f"{rel} is not in this project")
        p = near[0]
    if not p.is_relative_to(root) or p.suffix.lower() != ".sc":
        raise CadError(f"{rel} is not a CAD file of this project")
    return p


# --- The design in a file, whatever SolidCraft drew beside it ---------------------------------

_seen: Dict[str, Tuple[Tuple[int, int], str]] = {}


def design(p: Path) -> str:
    """A fingerprint of the design. Saving again without a change, or drawing it again, gives the same one."""
    st = p.stat()
    now = (st.st_size, st.st_mtime_ns)
    got = _seen.get(str(p))
    if not got or got[0] != now:
        got = _seen[str(p)] = (now, hashlib.sha256(sc_git_filter.slim(p.read_bytes())).hexdigest())
    return got[1]


def blob_id(p: Path) -> str:
    """The id Git gives this file once drawn shapes are left out."""
    data = sc_git_filter.slim(Path(p).read_bytes())
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def filtered(repo_top: Optional[Path]) -> bool:
    """Has this project chosen to keep drawn shapes out of Git?"""
    try:
        return bool(repo_top) and any(re.match(r"\s*\*\.sc\s.*\bfilter=" + FILTER, ln) for ln in (Path(repo_top) / ".gitattributes").read_text(encoding="utf-8").splitlines())
    except OSError:
        return False


# --- Setup ------------------------------------------------------------------------------------


def _command() -> str:
    q = lambda p: "'" + Path(p).as_posix().replace("'", "'\\''") + "'"  # noqa: E731 - Git runs this through a shell, on Windows too
    return f"{q(sys.executable)} -I {q(Path(sc_git_filter.__file__).resolve())}"


def install_filter() -> bool:
    """Tell this computer's Git about the filter, as `git lfs install` does. Once for all projects, so fresh clones work too."""
    want = {"process": f"{_command()} process", "clean": f"{_command()} clean", "smudge": f"{_command()} smudge"}
    changed = False
    for k, v in want.items():
        have = subprocess.run(["git", "config", "--global", f"filter.{FILTER}.{k}"], capture_output=True, text=True, check=False).stdout.strip()
        if have != v:
            subprocess.run(["git", "config", "--global", f"filter.{FILTER}.{k}", v], check=True, capture_output=True)
            changed = True
    return changed


def _hook() -> str:
    q = lambda p: "'" + Path(p).as_posix().replace("'", "'\\''") + "'"  # noqa: E731
    exe, me = q(sys.executable), Path(__file__).resolve()
    return (f"#!/bin/sh\n{HOOK_MARK}. Skip it once with: git commit --no-verify\n[ -x {exe} ] && [ -f {q(me)} ] || exit 0  # Veriment has moved or gone\n"
            f"PYTHONPATH={q(me.parent.parent)} exec {exe} -m env_core.cad_repo --project \"$(git rev-parse --show-toplevel)\" check-commit\n")


def install_hook(root: Path) -> str:
    """Guard commits. A hook somebody else wrote is left alone, and said so."""
    where = _text(root, "rev-parse", "--git-path", "hooks")
    if not where:
        return ""
    p = Path(root, where).resolve() / "pre-commit"
    if p.is_file() and HOOK_MARK not in p.read_text(encoding="utf-8", errors="replace"):
        return f"This project already has a pre-commit hook. Add this line to it to guard CAD files: {Path(sys.executable).as_posix()} -m env_core.cad_repo check-commit"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_hook(), encoding="utf-8", newline="\n")
    p.chmod(p.stat().st_mode | 0o111)
    return ""


def setup(root: Path) -> Dict[str, Any]:
    """Keep drawn shapes out of Git from now on, and guard commits. Stages the smaller files, and commits nothing."""
    t = top(root)
    if t is None:
        raise CadError("This project has no Git history yet")
    install_filter()
    notes = [n for n in [install_hook(t)] if n]
    before = after = 0
    if not filtered(t):
        a = t / ".gitattributes"
        lines = a.read_text(encoding="utf-8").splitlines() if a.is_file() else []
        lines = [ln for ln in lines if not re.match(r"\s*\*\.sc\s", ln)] + [RULE]
        a.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        for p in files(t):
            data = p.read_bytes()
            before, after = before + len(data), after + len(zlib.compress(sc_git_filter.slim(data), 1))
        _git(t, "add", "--", ".gitattributes")
        known = [x for x in _text(t, "ls-files", "--", "*.sc").splitlines() if x]
        if known:
            # Feed paths on stdin via --pathspec-from-file=- to avoid Windows 32,767-char CLI limit
            pathspec = ("\n".join(known) + "\n").encode("utf-8")
            if _git(t, "add", "--renormalize", "--pathspec-from-file=-", stdin=pathspec, timeout=1800) is None:
                raise CadError("Git couldn't store the CAD files without their drawn shapes")
        notes.append("Commit this to finish: git commit -m \"Keep drawn CAD shapes out of Git\"")
    return {"before": before, "after": after, "notes": notes}


def saving(root: Path) -> Dict[str, Any]:
    """How much of the CAD in this project is drawn shape, so whether `setup` is worth it."""
    t = top(root)
    if t is None:
        return {"on": False, "why": "no Git"}
    total = cut = 0
    for p in files(t):
        try:
            with zipfile.ZipFile(p) as z:
                total += p.stat().st_size
                cut += sum(i.compress_size for i in z.infolist() if i.filename.startswith(sc_git_filter.DROP))
        except (OSError, zipfile.BadZipFile):
            continue
    return {"on": filtered(t), "here": bool(_text(t, "config", f"filter.{FILTER}.process")), "total": total, "drawn": cut}


def undrawn(root: Path) -> List[Path]:
    """Files that came from Git without their drawn shape. SolidCraft opens them, but slowly the first time."""
    out = []
    for p in files(root):
        try:
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
        except (OSError, zipfile.BadZipFile):
            continue
        if "document.json" in names and not any(n.startswith(sc_git_filter.DROP) for n in names):
            out.append(p)
    return out


def _core(z: zipfile.ZipFile) -> Dict[str, Any]:
    """The design without what depends on where the file is saved: its name, and how its links are written."""
    d = json.loads(z.read("document.json"))
    d.pop("name", None)
    for x in (d.get("links") or {}).values() if isinstance(d.get("links"), dict) else []:
        x.pop("path", None)
    return d


def draw(p: Path) -> bool:
    """Put the drawn shape back into one file. Only the shape: if SolidCraft would save another design, the file stays as it is."""
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    was = p.read_bytes()
    small = sc_git_filter.slim(was)
    tmp = p.with_name(f".{p.stem}.veriment_draw") / p.name  # the same file name, because the design's name is taken from it
    # links are paths from the assembly's own folder, so the copy is opened where the original is and only saved elsewhere
    try:
        tmp.parent.mkdir(exist_ok=True)
        r = subprocess.run([resolve_solidcraft_exe(), "run", "--in", str(p), "--save", str(tmp), "--quiet"], capture_output=True, timeout=1800, check=False)
        if r.returncode or not tmp.is_file():
            return False
        full = tmp.read_bytes()
        if p.read_bytes() != was:
            return False  # changed meanwhile
        shape, at = sc_git_filter._read(full), sc_git_filter._read(was)
        if shape is None or at is None or _core(shape) != _core(at):
            return False
        rows = [(n, at.read(n)) for n in at.namelist()] + [(n, shape.read(n)) for n in shape.namelist() if n.startswith(sc_git_filter.DROP)]
        data = sc_git_filter._write(rows, packed=True)
        if sc_git_filter.slim(data) != small:
            return False
        mode = p.stat().st_mode
        part = p.with_name(f".{p.name}.{os.getpid()}.{time.time_ns()}.part")
        try:
            part.write_bytes(data)
            _replace_with_retry(part, p)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        p.chmod(mode)
        try:
            sc_git_filter.store(str(p.parent)).put(data, small)
        except (OSError, subprocess.SubprocessError):
            pass
        return True
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


# --- Links between files ----------------------------------------------------------------------


def _links(p: Path) -> List[Dict[str, Any]]:
    return _links_from_doc(cad_context._document(p))


def _exact(p: Path) -> bool:
    """Is it there under exactly this name? Windows and Mac forgive a wrong capital, Linux doesn't."""
    try:
        while p != p.parent:
            if p.name not in os.listdir(p.parent):
                return False
            p = p.parent
        return True
    except OSError:
        return False


def _renames(root: Path) -> Dict[str, str]:
    """Where Git saw files go, newest move last."""
    t = top(root)
    if t is None:
        return {}
    raw = _text(t, "log", "-M60%", "--diff-filter=R", "--name-status", "--format=", "-200", "--", "*.sc")
    raw += "\n" + _text(t, "diff", "-M60%", "--cached", "--diff-filter=R", "--name-status", "--", "*.sc")
    out: Dict[str, str] = {}
    for ln in raw.splitlines():
        q = ln.split("\t")
        if len(q) == 3:
            out.setdefault(str(t / q[1]), str(t / q[2]))
    return out


def _was(root: Path, gone: Path) -> str:
    """The design a missing file held when Git last had it."""
    t = top(root)
    if t is None or not gone.is_relative_to(t):
        return ""
    rel = gone.relative_to(t).as_posix()
    rev = _text(t, "log", "-1", "--diff-filter=AMR", "--format=%H", "--", rel)
    data = _git(t, "cat-file", "blob", f"{rev}:{rel}") if rev else None
    return hashlib.sha256(sc_git_filter.slim(data)).hexdigest() if data else ""


def broken(root: Path) -> List[Dict[str, Any]]:
    """Links that lead nowhere, each with where the part most likely is now, and why."""
    root = Path(root).resolve()
    all_files, moved, by_design, out = files(root), None, None, []
    for asm in all_files:
        for ln in _links(asm):
            outside = bool(re.match(r"[A-Za-z]:/|/", ln["path"]))
            p = Path(ln["path"]) if outside else (asm.parent / ln["path"])
            p = Path(os.path.normpath(p))
            if not outside and p.is_file() and _exact(p):
                continue
            row = {"assembly": _rel(root, asm), "component": ln["component"], "path": ln["path"], "bodies": ln["bodies"][:3], "to": "", "why": ""}
            named = [q for q in all_files if q.name.lower() == p.name.lower()]
            if moved is None:
                moved = _renames(root)
            spot, seen = str(p), set()
            while spot in moved and spot not in seen:
                seen.add(spot)
                spot = moved[spot]
            if spot != str(p) and Path(spot).is_file():
                row.update(to=_rel(root, Path(spot)), why="Git saw it move there")
            else:
                old = _was(root, p)
                if old:
                    if by_design is None:
                        by_design = {}
                        for q in all_files:
                            by_design.setdefault(design(q), q)
                    if old in by_design:
                        row.update(to=_rel(root, by_design[old]), why="It holds the same design")
                if not row["to"] and len(named) == 1:
                    row.update(to=_rel(root, named[0]), why="The path is written for one computer only" if outside else "Only the capitals differ" if p.is_file() else "The only file with that name")
            if outside and p.is_file() and not row["to"]:
                row["why"] = "This file is outside the project, so nobody else has it"
            out.append(row)
    return out


def relink(root: Path, asm: Path, moves: Dict[int, Path]) -> None:
    """Point components at files. Their bodies keep their names and places."""
    from cad_adapters.solidcraft.engine.collab import snapshot_design
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    guard(root, asm)
    # The path is written relative to where the result is saved, so it is saved beside the original and moved over it
    beside = asm.with_name(f".{asm.stem}.{os.getpid()}.{time.time_ns()}.veriment_edit.sc")
    try:
        cmds = [{"command": "component.relink", "params": {"component": c, "path": str(p)}} for c, p in moves.items()]
        r = subprocess.run([resolve_solidcraft_exe(), "run", "-", "--in", str(asm), "--save", str(beside), "--results", "--quiet"],
                           input=json.dumps({"commands": cmds}), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, check=False)
        if r.returncode or not beside.is_file():
            raise CadError(f"SolidCraft couldn't point {asm.name} at the new files: {' '.join((r.stderr or r.stdout).split())[:300]}")
        snapshot_design(asm, tag="pre_relink")
        _replace_with_retry(beside, asm)
    finally:
        beside.unlink(missing_ok=True)


def fix_links(root: Path, only: Sequence[str] = ()) -> Dict[str, Any]:
    root = Path(root).resolve()
    todo: Dict[str, Dict[int, Path]] = {}
    left = []
    for b in broken(root):
        if only and b["assembly"] not in only:
            continue
        if b["to"]:
            todo.setdefault(b["assembly"], {})[b["component"]] = root / b["to"]
        else:
            left.append(b)
    for asm, moves in todo.items():
        relink(root, root / asm, moves)
    return {"files": sorted(todo), "left": left, "warnings": [f"{b['path']} in {b['assembly']} wasn't found anywhere" for b in left]}


def move(root: Path, old: str, new: str) -> Dict[str, Any]:
    """Rename or move a part. Every assembly that uses it follows, and so does its revision record."""
    root = Path(root).resolve()
    a = _part(root, old)
    b = (root / new).resolve()
    if b.suffix.lower() != ".sc":
        b = b / a.name if b.is_dir() or new.endswith("/") else b.with_name(b.name + ".sc")
    if not b.is_relative_to(root) or b.exists():
        raise CadError(f"{new} is already there" if b.exists() else "The new place must be in this project")
    guard(root, a)
    if _links(a) and a.parent != b.parent:
        raise CadError(f"{a.name} links other parts by where it is itself, so it can be renamed but not moved to another folder")
    users = [(q, {ln["component"]: b for ln in _links(q) if Path(os.path.normpath(q.parent / ln["path"])) == a}) for q in files(root) if q != a]
    users = [(q, m) for q, m in users if m]
    for q, _ in users:
        guard(root, q)
    b.parent.mkdir(parents=True, exist_ok=True)
    known = bool(_text(root, "ls-files", "--", str(a)))
    kept = {q: q.read_bytes() for q, _ in users}
    if not known or _git(root, "mv", "--", str(a), str(b)) is None:
        os.replace(a, b)
        known = False
    try:
        for q, m in users:
            relink(root, q, m)
    except BaseException:
        for q, data in kept.items():
            q.write_bytes(data)
        if not known or _git(root, "mv", "--", str(b), str(a)) is None:
            os.replace(b, a)
        raise
    r = _record(root, _rel(root, a))
    if r.is_file():
        doc = _load(r)
        doc["part"] = _rel(root, b)
        _save(_record(root, _rel(root, b)), doc)
        r.unlink()
    ref_candidates: List[Path] = [*root.glob("*.yaml"), *root.glob("*.yml")]
    for sub, pat in (("views", "*.yaml"), ("views", "*.yml"), ("blockouts", "*.yaml"), ("cad", "*.py"), ("scripts", "*.py")):
        sub_dir = root / sub
        if sub_dir.is_dir():
            ref_candidates.extend(sub_dir.glob(pat))
    ps_md = root / "PROJECT_STATE.md"
    if ps_md.is_file():
        ref_candidates.append(ps_md)
    text = sorted({
        _rel(root, q)
        for q in ref_candidates
        if q.is_file() and a.name in q.read_text(encoding="utf-8", errors="ignore")
    })
    return {"files": [_rel(root, b), *[_rel(root, q) for q, _ in users]],
            "warnings": [f"{', '.join(text)} still says {a.name}. Change it there too."] if text else []}


# --- Finding parts ----------------------------------------------------------------------------

_index: Dict[str, Tuple[int, Dict[str, Any]]] = {}


def _about(p: Path) -> Dict[str, Any]:
    when = p.stat().st_mtime_ns
    got = _index.get(str(p))
    if got and got[0] == when:
        return got[1]
    doc = cad_context._document(p)
    placed: Dict[Any, int] = {}
    for o in doc.get("occurrences") or []:
        placed[o.get("component")] = placed.get(o.get("component"), 0) + 1
    links = [{"path": Path(os.path.normpath(p.parent / x["path"])), "times": max(1, placed.get(x["component"], 1))} for x in _links(p)]
    made = {str(m) for m in (doc.get("materials") or {}).values() if isinstance(m, str)} if isinstance(doc.get("materials"), dict) else set()
    for m in (doc.get("materials") or {}).values() if isinstance(doc.get("materials"), dict) else []:
        if isinstance(m, dict):
            made |= {str(v) for v in m.values() if isinstance(v, str)}
    words = [str(c.get(k)) for c in doc.get("components") or [] for k in ("name", "part_number", "description", "material") if isinstance(c, dict) and c.get(k)]
    words += [str(v) for v in (doc.get("metadata") or {}).values()] if isinstance(doc.get("metadata"), dict) else []
    out = {"bodies": list(dict.fromkeys(b for f in doc.get("features") or [] for b in f.get("body_names") or [])), "materials": sorted(made), "words": words, "links": links}
    _index[str(p)] = (when, out)
    return out


def find(roots: Iterable[Path], q: str, limit: int = 60) -> List[Dict[str, Any]]:
    """Files with these words in their name, a body, a component, a material or the part's own notes."""
    words = [w for w in re.split(r"[\s_]+", q.lower()) if w]
    out, loose = [], []
    for root in roots:
        root = Path(root).resolve()
        notes = _catalog(root)
        for p in files(root):
            a = _about(p)
            rel = _rel(root, p)
            places = [("file", rel), *[("body", b) for b in a["bodies"]], *[("material", m) for m in a["materials"]], *[("note", w) for w in a["words"] + notes.get(rel, [])]]
            low = [(k, v, v.lower().replace("_", " ")) for k, v in places]
            if not words or not all(any(w in v for _, _, v in low) for w in words):
                continue
            whole = next((x for x in low if all(w in x[2] for w in words)), None)
            hit = whole or next(x for x in low if words[0] in x[2])
            (out if whole else loose).append({"project": root.name, "root": str(root), "path": rel, "match": hit[1], "kind": hit[0], "revision": state_of(root, rel)["label"], "score": (hit[0] != "file", len(a["links"]) > 0, len(rel))})
    out = out or loose  # words spread over a file only count when nothing has them together
    out.sort(key=lambda r: r["score"])
    return [{k: v for k, v in r.items() if k != "score"} for r in out[:limit]]


def _catalog(root: Path) -> Dict[str, List[str]]:
    """What `parts.yaml` says about files, such as supplier numbers."""
    try:
        doc = load_yaml_file(root / "parts.yaml", copy_result=False) or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return {}
    out: Dict[str, List[str]] = {}

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            f = next((v for v in x.values() if isinstance(v, str) and v.lower().endswith(".sc")), None)
            if f:
                out.setdefault(f, []).extend(str(v) for v in x.values() if isinstance(v, (str, int, float)) and v != f)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(doc)
    return out


def used(root: Path, rel: str, roots: Iterable[Path] = ()) -> List[Dict[str, Any]]:
    """Assemblies that hold this part, directly or through another assembly, and how many times. In other projects: copies of the same design."""
    root = Path(root).resolve()
    target = _part(root, rel)
    all_files = files(root)
    links = {p: _about(p)["links"] for p in all_files}
    memo: Dict[Path, int] = {}

    def count(p: Path, trail: Tuple[Path, ...] = ()) -> int:
        if p in trail or p not in links:
            return 0
        if p not in memo:
            memo[p] = sum(x["times"] * ((x["path"] == target) + count(x["path"], (*trail, p))) for x in links[p])
        return memo[p]

    out = [
        {"project": root.name, "path": _rel(root, p), "times": n, "direct": any(x["path"] == target for x in links[p])}
        for p in all_files
        if p != target and (n := count(p))
    ]
    if roots:
        mine = design(target)
        target_doc_size = 0
        try:
            with zipfile.ZipFile(target) as zt:
                target_doc_size = zt.getinfo("document.json").file_size
        except (OSError, KeyError, zipfile.BadZipFile):
            target_doc_size = 0
        for other in roots:
            other = Path(other).resolve()
            if other == root:
                continue
            for p in files(other):
                if p.name == target.name:
                    out.append({"project": other.name, "path": _rel(other, p), "times": 0, "direct": False, "copy": True})
                    continue
                # Quick pre-filter on uncompressed document.json size before slim+SHA-256
                if target_doc_size > 0:
                    try:
                        with zipfile.ZipFile(p) as zp:
                            if abs(zp.getinfo("document.json").file_size - target_doc_size) > max(256, int(target_doc_size * 0.2)):
                                continue
                    except (OSError, KeyError, zipfile.BadZipFile):
                        continue
                if design(p) == mine:
                    out.append({"project": other.name, "path": _rel(other, p), "times": 0, "direct": False, "copy": True})
    return sorted(out, key=lambda r: (r["project"] != root.name, not r["direct"], r["path"]))


# --- Revisions --------------------------------------------------------------------------------


def _record(root: Path, rel: str) -> Path:
    return Path(root) / "revisions" / (re.sub(r"[^\w.-]+", "__", rel.removesuffix(".sc")) + ".yaml")


def _load(p: Path) -> Dict[str, Any]:
    try:
        d = load_yaml_file(p, copy_result=True)
        return d if isinstance(d, dict) else {}
    except OSError:
        return {}
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise CadError(f"{p.name} in revisions/ can't be read. Two people may have changed it at once.") from exc


def _save(p: Path, d: Dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_fast_yaml_dump(d, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8", newline="\n")


def next_letter(last: str) -> str:
    """A to Y without the letters that look like something else, then AA, AB and so on."""
    if not last:
        return LETTERS[0]
    n = 0
    for c in last:
        n = n * len(LETTERS) + LETTERS.index(c) + 1
    n, out = n + 1, ""
    while n:
        n, r = divmod(n - 1, len(LETTERS))
        out = LETTERS[r] + out
    return out


def state_of(root: Path, rel: str) -> Dict[str, Any]:
    """`state`: work (never released), released, changed (released, then changed without a new revision) or revising."""
    root = Path(root).resolve()
    d = _load(_record(root, rel))
    done = d.get("released") or []
    last = done[-1] if done else {}
    p = root / rel
    same = bool(last) and p.is_file() and design(p) == last.get("design")
    if d.get("working"):
        state, label = "revising", f"Rev {d['working']}, in work"
    elif last:
        state, label = ("released", f"Rev {last['rev']}") if same else ("changed", f"Rev {last['rev']}, but changed since")
    else:
        state, label = "work", "In work"
    return {"path": rel, "state": state, "label": label, "rev": last.get("rev", ""), "next": d.get("working") or next_letter(last.get("rev", "")), "released": done[::-1]}


def _who(root: Path) -> str:
    return _text(root, "config", "user.name") or "Someone"


def release(root: Path, rel: str, note: str = "") -> Dict[str, Any]:
    """Give the part, as it is now, its next letter. From then on it can't be changed without starting another revision."""
    root = Path(root).resolve()
    p = _part(root, rel)
    rel = _rel(root, p)
    now = state_of(root, rel)
    if now["state"] == "released":
        raise CadError(f"{p.name} is already released as Rev {now['rev']}")
    if now["state"] == "changed":
        raise CadError(f"{p.name} changed after Rev {now['rev']} without a new revision. Start Rev {now['next']} first, or put the released file back.")
    if any(b["assembly"] == rel for b in broken(root)):
        raise CadError(f"{p.name} links parts that aren't there. Fix the links first.")
    _held(root, p)
    loose = sorted({_rel(root, x["path"]) for x in _about(p)["links"] if x["path"].is_file() and x["path"].is_relative_to(root) and state_of(root, _rel(root, x["path"]))["state"] != "released"})
    d = _load(_record(root, rel))
    row = {"rev": now["next"], "design": design(p), "date": time.strftime("%Y-%m-%d"), "by": _who(root)}
    if note.strip():
        row["note"] = " ".join(note.split())[:300]
    if loose:
        row["with_unreleased"] = loose
    _save(_record(root, rel), {"part": rel, "released": [*(d.get("released") or []), row]})
    protect(root)
    return {"files": [rel, _rel(root, _record(root, rel))], "rev": row["rev"],
            "warnings": [f"{len(loose)} of the parts in it {'is' if len(loose) == 1 else 'are'} not released yet"] if loose else []}


def revise(root: Path, rel: str, note: str = "") -> Dict[str, Any]:
    root = Path(root).resolve()
    p = _part(root, rel)
    rel = _rel(root, p)
    now = state_of(root, rel)
    if now["state"] not in ("released", "changed"):
        raise CadError(f"{p.name} isn't released, so it can be changed already")
    d = _load(_record(root, rel))
    _save(_record(root, rel), {"part": rel, "working": now["next"], **({"why": " ".join(note.split())[:300]} if note.strip() else {}), "released": d.get("released") or []})
    protect(root)
    return {"files": [rel, _rel(root, _record(root, rel))], "rev": now["next"], "warnings": []}


def released(root: Path) -> Dict[str, Dict[str, Any]]:
    """Every part with a revision record: {path: state}."""
    root, out = Path(root).resolve(), {}
    for r in sorted((root / "revisions").glob("*.yaml")):
        rel = str(_load(r).get("part") or "")
        if rel:
            out[rel] = state_of(root, rel)
    return out


# --- Keeping files from being changed by mistake ----------------------------------------------


def _held(root: Path, p: Path) -> None:
    if not _may_have_sync_locks(root):
        return
    from env_core import sync

    try:
        sync.refuse_if_held(root, p)
    except sync.SyncError as exc:
        raise CadError(str(exc)) from None


def _guard_release_only(root: Path, p: Path) -> None:
    """Refuse to change a released part (without re-checking sync locks)."""
    root, p = Path(root).resolve(), Path(p).resolve()
    if p.is_relative_to(root):
        if not (root / "revisions").is_dir():
            return
        s = state_of(root, _rel(root, p))
        if s["state"] in ("released", "changed"):
            raise CadError(f"{p.name} is released as Rev {s['rev']}. Start Rev {s['next']} before changing it.")


def guard(root: Path, p: Path) -> None:
    """Refuse to change a file somebody else has, or a released part."""
    root, p = Path(root).resolve(), Path(p).resolve()
    _held(root, p)
    _guard_release_only(root, p)


def protect(root: Path) -> None:
    """Mark files read-only that others have checked out or that are released, so SolidCraft can't save over them either.

    Only marks made here are taken away again."""
    if _find_git_dir(root) is None:
        return
    from env_core import sync

    root = Path(root).resolve()
    repo = sync.Repo(root)
    if repo.top is None:
        return
    note = repo.dir / "veriment" / "readonly.json"
    try:
        ours = set(json.loads(note.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        ours = set()
    want: Set[str] = set()
    try:
        me = sync._me(repo)
        want |= {str(repo.path(k)) for k, v in sync._locks(repo).items() if k.lower().endswith(".sc") and not sync._is_mine(v, me)}
    except sync.SyncError:
        want |= ours  # the list can't be read now: change nothing
    try:
        want |= {str(root / rel) for rel, s in released(root).items() if s["state"] == "released"}
    except CadError:
        pass
    now = set()
    for f in ours | want:
        p = Path(f)
        try:
            mode = p.stat().st_mode
            if f in want:
                if mode & stat.S_IWUSR:
                    p.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
                    now.add(f)
                elif f in ours:
                    now.add(f)
            elif not mode & stat.S_IWUSR:
                p.chmod(mode | stat.S_IWUSR)
        except OSError:
            continue
    if now != ours:
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps(sorted(now)), encoding="utf-8")


def check_commit(root: Path) -> List[str]:
    """Reasons not to make this commit, in words. Looks at what is staged, not at the files as they are."""
    from env_core import sync

    t = top(root)
    if t is None:
        return []
    raw = _text(t, "diff", "--cached", "--name-status", "--no-renames", "-z").split("\0")
    kinds = {k: v for v, k in zip(raw[0::2], raw[1::2]) if k.lower().endswith(".sc")}
    if not kinds:
        return []
    out = []
    repo = sync.Repo(t)
    try:
        locks, me = (sync._locks(repo), sync._me(repo)) if not repo.why else ({}, {})
    except sync.SyncError:
        locks, me = {}, {}
    staged = {ln.split("\t", 1)[1]: ln.split()[1] for ln in _text(t, "ls-files", "-s", "--", "*.sc").splitlines() if "\t" in ln}
    folders = [Path(x).parent.parent for x in _text(t, "ls-files", "--", "revisions/*.yaml", "*/revisions/*.yaml").splitlines()] or [Path(".")]
    records: Dict[str, Dict[str, Any]] = {}
    for f in dict.fromkeys(folders):
        for x in _text(t, "ls-files", "--", f"{(f / 'revisions').as_posix()}/*.yaml").splitlines():
            try:
                d = _fast_yaml_load(_git(t, "show", f":{x}") or b"") or {}
            except yaml.YAMLError:
                out.append(f"{x} can't be read. Two people may have changed it at once.")
                continue
            if d.get("part"):
                records[(f / d["part"]).as_posix()] = d
    for key, kind in sorted(kinds.items()):
        held = sync._holder(locks, key)[1]
        if held and not sync._is_mine(held, me):
            out.append(f"{key}: {sync._who(held)} has it checked out")
        d = records.get(key) or {}
        done = d.get("released") or []
        if done and not d.get("working") and kind != "D":
            now = hashlib.sha256(sc_git_filter.slim(_git(t, "cat-file", "blob", staged[key]) or b"")).hexdigest()
            if now != done[-1].get("design"):
                out.append(f"{key}: released as Rev {done[-1]['rev']}. Start the next revision first: env-cad revise {key}")
    gone = {k for k, v in kinds.items() if v == "D"}
    look = set(kinds) - gone | ({k for k in staged} if gone else set())
    for key in sorted(look):
        blob_oid = staged.get(key)
        if not blob_oid:
            continue
        blob_bytes = _git(t, "cat-file", "blob", blob_oid)
        if not blob_bytes:
            continue
        for ln in _links_from_bytes(blob_bytes):
            p = os.path.normpath(os.path.join(os.path.dirname(key), ln["path"])).replace(os.sep, "/")
            if p not in staged:
                there = (t / p).is_file()
                out.append(f"{key} uses {ln['path']}, which {'is not in Git yet. Add it to this commit' if there else 'is not there. Try: env-cad fix-links'}")
    return list(dict.fromkeys(out))


# --- For the workbench ------------------------------------------------------------------------

_state: Dict[str, Dict[str, Any]] = {}


def state(root: Path) -> Dict[str, Any]:
    """Links, revisions and space. The slow part runs in the background and is kept until a CAD file changes."""
    root = Path(root).resolve()
    try:
        key = [(str(p), p.stat().st_mtime_ns) for p in files(root)]
    except OSError:
        key = []
    known = _state.get(str(root))
    if not known or (known["key"] != key and not known["busy"]):
        known = _state[str(root)] = {"key": key, "busy": True, "out": (known or {}).get("out") or {"broken": [], "space": {}}}

        def work(known: Dict[str, Any] = known) -> None:
            try:
                known["out"] = {"broken": broken(root), "space": saving(root)}
            except Exception as exc:  # noqa: BLE001 - shown to the user
                known["out"] = {"broken": [], "space": {}, "error": str(exc)[:200]}
            finally:
                known["busy"] = False

        threading.Thread(target=work, daemon=True).start()
    try:
        revs = released(root)
        bad = ""
    except CadError as exc:
        revs, bad = {}, str(exc)
    return {**known["out"], "revisions": revs, **({"error": bad} if bad else {})}


def act(root: Path, live_dir: Path, what: str, paths: Sequence[str], note: str = "") -> Dict[str, Any]:
    if what == "fix_links":
        return fix_links(root)
    if what == "slim":
        got = setup(root)
        return {"files": [], "warnings": got["notes"]}
    if what in ("release_rev", "revise") and len(paths) == 1:
        return (release if what == "release_rev" else revise)(root, paths[0], note)
    if what == "combine" and len(paths) == 1:
        from env_core import cad_merge

        return cad_merge.combine_update(root, live_dir, paths[0])
    raise CadError("Unknown action")


ACTIONS = ("fix_links", "slim", "release_rev", "revise", "combine")


def _mb(n: float) -> str:
    return f"{n / 1e6:.0f} MB" if n >= 1e7 else f"{n / 1e6:.1f} MB"


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-cad", description="CAD files in Git: links, revisions, search, and small repositories.")
    ap.add_argument("--project", default=".", help="Project folder (default: here)")
    ap.add_argument("--json", action="store_true", help="Emit JSON output where supported")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="Keep drawn shapes out of Git and guard commits")
    sub.add_parser("status", help="Broken links, revisions and space")
    sub.add_parser("draw", help="Draw the files that came from Git without their shape, so SolidCraft opens them fast")
    sub.add_parser("fix-links", help="Point assemblies at parts that moved")
    sub.add_parser("check-commit", help="What the pre-commit hook runs")
    p = sub.add_parser("move", help="Rename or move a part, with every assembly that uses it")
    p.add_argument("old")
    p.add_argument("new")
    p = sub.add_parser("find", help="Search file names, bodies, materials and notes")
    p.add_argument("words", nargs="+")
    p.add_argument("--in", dest="roots", action="append", default=[], metavar="FOLDER", help="Another project to search too")
    p = sub.add_parser("used", help="Where a part is used")
    p.add_argument("part")
    p.add_argument("--in", dest="roots", action="append", default=[], metavar="FOLDER", help="Another project to look in too")
    for name, text in (("release", "Give a part its next revision letter and lock it"), ("revise", "Start the next revision")):
        p = sub.add_parser(name, help=text)
        p.add_argument("part")
        p.add_argument("-m", "--note", default="")
    p = sub.add_parser("combine", help="Put two people's changes to one part together, during a Git merge or an update")
    p.add_argument("part")
    a = ap.parse_args(argv)
    root = Path(a.project).resolve()
    try:
        if a.cmd == "setup":
            got = setup(root)
            if got["before"]:
                print(f"CAD in Git: {_mb(got['before'])} before, {_mb(got['after'])} now")
            print("\n".join(got["notes"]) or "Already set up")
        elif a.cmd == "status":
            s, b, revs = saving(root), broken(root), released(root)
            if a.json:
                print(json.dumps({"saving": s, "broken": b, "revisions": revs}, indent=2))
            else:
                print("Drawn shapes stay out of Git" if s.get("on") else f"{_mb(s.get('drawn', 0))} of {_mb(s.get('total', 0))} of CAD is drawn shape that Git doesn't need. Run: env-cad setup")
                for x in b:
                    print(f"BROKEN LINK {x['assembly']}: {x['path']}" + (f" -> {x['to']} ({x['why']})" if x["to"] else f" {x['why'] or 'not found'}"))
                for rel, x in revs.items():
                    print(f"{x['label']:<28} {rel}")
            return 1 if b else 0
        elif a.cmd == "draw":
            todo = undrawn(root)
            for i, q in enumerate(todo, 1):
                t0 = time.time()
                print(f"{i} of {len(todo)}  {_rel(root, q)}  {'done' if draw(q) else 'left as it is'}  {time.time() - t0:.0f} s", flush=True)
        elif a.cmd == "fix-links":
            got = fix_links(root)
            print("\n".join([f"Fixed {f}" for f in got["files"]] + got["warnings"]) or "No broken links")
            return 1 if got["left"] else 0
        elif a.cmd == "check-commit":
            why = check_commit(root)
            if why:
                print("Not committed:\n  " + "\n  ".join(why) + "\nTo commit anyway: git commit --no-verify", file=sys.stderr)
            return 1 if why else 0
        elif a.cmd == "move":
            got = move(root, a.old, a.new)
            print("\n".join([f"Moved to {got['files'][0]}", *[f"Updated {f}" for f in got["files"][1:]], *got["warnings"]]))
        elif a.cmd == "find":
            hits = find([root, *map(Path, a.roots)], " ".join(a.words))
            if a.json:
                print(json.dumps({"hits": hits}, indent=2))
            else:
                for r in hits:
                    print(f"{r['project']}/{r['path']}  [{r['revision']}]" + ("" if r["kind"] == "file" else f"  {r['kind']}: {r['match']}"))
        elif a.cmd == "used":
            rows = used(root, a.part, map(Path, a.roots))
            if a.json:
                print(json.dumps({"used": rows}, indent=2))
            else:
                print("\n".join(f"{r['project']}/{r['path']}  " + ("the same part" if r.get("copy") else f"{r['times']} time{'s' if r['times'] != 1 else ''}{'' if r['direct'] else ', inside another assembly'}") for r in rows) or "Not used anywhere")
        elif a.cmd == "combine":
            from env_core import cad_merge

            print(cad_merge.combine_staged(root, a.part)["said"])
        else:
            got = (release if a.cmd == "release" else revise)(root, a.part, a.note)
            print("\n".join([f"Rev {got['rev']} {'released' if a.cmd == 'release' else 'started'}", *got["warnings"]]))
    except CadError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
