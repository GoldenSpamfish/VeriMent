"""Change dimensions of a `.sc` part from the workbench: preview, apply, undo.

Preview rebuilds a copy in SolidCraft and writes nothing in the project. Apply backs up the part and every assembly that
links it (in SolidCraft's usual `.sc_backups` folder), changes them, and records the edit in `<live_dir>/edits/`. If any
step fails, the files are put back. Undo is refused once a file has changed again, so it can't erase later work.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from env_core import cad_context, cad_model, cad_surface, motion, sync, waits
from env_core.live_viewer import _atomic_write_json, _safe_read_json, build_cad_scene, write_steer_note

TIMEOUT_S = 300
_NAME = re.compile(r"[A-Za-z_]\w{0,60}")
_VALUE = re.compile(r"[\w\s.+\-*/()]{1,80}")
_write_lock = threading.Lock()  # one apply or undo at a time
_EXPORT_SNAPSHOT_SUPPORTED: Dict[str, bool] = {}


class EditError(ValueError):
    """Shown to the user as is."""


def _guard(root: Path, part: Path) -> None:
    """Not a file somebody else has, and not a released one."""
    from env_core import cad_repo

    sync.refuse_if_held(root, part)

    try:
        cad_repo.guard(root, part)
    except cad_repo.CadError as exc:
        raise EditError(str(exc)) from None


def _released(root: Path, p: Path) -> bool:
    from env_core import cad_repo

    return p.is_relative_to(root) and cad_repo.state_of(root, p.relative_to(root).as_posix())["state"] == "released"


def _held_by_other(root: Path, p: Path) -> bool:
    try:
        sync.refuse_if_held(root, p)
        return False
    except sync.SyncError:
        return True


def _replace_file(src: Path, dst: Path) -> None:
    """Windows-safe `os.replace` with brief retries on transient `PermissionError`."""
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= 5:
                raise
            time.sleep(0.005 * (attempt + 1))


def _ensure_writable(p: Path) -> None:
    try:
        if p.exists():
            mode = p.stat().st_mode
            if not (mode & stat.S_IWUSR):
                p.chmod(mode | stat.S_IWUSR)
    except OSError:
        pass


def _sha(p: Path) -> str:
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(f.read()).hexdigest()


def resolve_part(root: Path, rel: str) -> Path:
    root = Path(root).resolve()
    p = (root / str(rel or "")).resolve()
    if not p.is_relative_to(root) or p.suffix.lower() != ".sc" or not p.is_file():
        raise EditError("That part file is not in this project")
    return p


def clean_changes(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, dict) or not raw or len(raw) > 40:
        raise EditError("Change at least one dimension")
    out = {}
    for k, v in raw.items():
        v = str(v).strip()
        if not _NAME.fullmatch(str(k)) or not _VALUE.fullmatch(v):
            raise EditError(f"Can't use the value {v[:40]!r} for {str(k)[:40]}")
        out[str(k)] = v
    return out


def _reason(r: subprocess.CompletedProcess, fallback: str) -> str:
    text = " ".join((r.stderr or r.stdout or fallback).split())
    return re.sub(r"^error: (\S.*?\.sc: )?", "", text)[:400]


def _snapshot_via_run(exe: str, part: Path, out: Path, flags: List[str]) -> Dict[str, Any]:
    """Fallback snapshot builder for SolidCraft CLI builds without `export-snapshot` (e.g. 0.52.x)."""
    glb = out.with_suffix(".glb")
    jout = out.with_suffix(".eval.json")
    try:
        r = subprocess.run(
            [exe, "run", str(part), "--out", str(glb), "--chord", str(cad_model.CHORD_MM), "--json-out", str(jout), "--quiet", *flags],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
        )
        if r.returncode != 0 or not glb.is_file():
            raise EditError("SolidCraft can't rebuild the part: " + _reason(r, "no reason given"))
        surfaces = cad_surface.read_glb(glb)
        ev: Dict[str, Any] = {}
        if jout.is_file():
            try:
                ev = json.loads(jout.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                ev = {}
        ev_by_name = {
            str(b["name"]): b
            for b in (ev.get("bodies") or [])
            if isinstance(b, dict) and b.get("name")
        }
        bodies: List[Dict[str, Any]] = []
        for bname, surf in surfaces.items():
            mesh = cad_surface.solid(surf)
            meta = ev_by_name.get(bname) or {}
            bodies.append({
                "name": bname,
                "positions": mesh.vertices.tolist(),
                "closed": bool(meta.get("closed", mesh.is_watertight)),
                "face_count": int(meta.get("faces") or 1),
                "faces": [{"triangles": mesh.faces.tolist()}],
            })
        snap = {"bodies": bodies, "failures": list(ev.get("failures") or [])}
        out.write_text(json.dumps(snap), encoding="utf-8")
        return snap
    finally:
        glb.unlink(missing_ok=True)
        jout.unlink(missing_ok=True)


def _snapshot(part: Path, out: Path, changes: Dict[str, str]) -> Dict[str, Any]:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    exe = resolve_solidcraft_exe()
    flags = [x for k, v in changes.items() for x in ("--param", f"{k}={v}")]
    if _EXPORT_SNAPSHOT_SUPPORTED.get(exe) is False:
        return _snapshot_via_run(exe, part, out, flags)
    r = subprocess.run(
        [exe, "export-snapshot", str(part), "--out", str(out), "--tolerance", str(cad_model.CHORD_MM), *flags],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
    )
    if r.returncode == 0 and out.is_file():
        _EXPORT_SNAPSHOT_SUPPORTED[exe] = True
        return json.loads(out.read_text(encoding="utf-8"))
    err_low = ((r.stderr or "") + " " + (r.stdout or "")).lower()
    if "usage:" in err_low or "unrecognized" in err_low or "unknown command" in err_low:
        _EXPORT_SNAPSHOT_SUPPORTED[exe] = False
        return _snapshot_via_run(exe, part, out, flags)
    raise EditError("SolidCraft can't rebuild the part: " + _reason(r, "no reason given"))


def _run(sc_in: Path, sc_out: Path, command: str, params: Dict[str, Any]) -> Dict[str, Any]:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    r = subprocess.run(
        [resolve_solidcraft_exe(), "run", "-", "--in", str(sc_in), "--save", str(sc_out), "--results", "--quiet"],
        input=json.dumps({"commands": [{"command": command, "params": params}]}),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
    )
    if r.returncode != 0 or not sc_out.is_file():
        raise EditError("SolidCraft can't make the change: " + _reason(r, "no reason given"))
    got = json.loads(r.stdout)
    return got[-1] if isinstance(got, list) and got else {}


def _measure(snap: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Size and volume per body, and the meshes they came from."""
    import trimesh

    info, meshes = {}, {}
    for b in snap.get("bodies") or []:
        tris = [t for f in b.get("faces") or [] for t in f.get("triangles") or []]
        m = trimesh.Trimesh(np.asarray(b["positions"], dtype=float), np.asarray(tris, dtype=np.int64), process=False)
        meshes[b["name"]] = m
        ext = [round(float(x), 3) for x in m.extents] if m.extents is not None else [0.0, 0.0, 0.0]
        vol = round(abs(float(m.volume)), 1) if m.extents is not None else 0.0
        info[b["name"]] = {
            "size_mm": ext,
            "volume_mm3": vol,
            "faces": int(b.get("face_count") or len(b.get("faces") or [])),
            "closed": bool(b.get("closed")),
        }
    return info, meshes


def compare(before: Dict[str, Any], after: Dict[str, Any], failures: Sequence[Any]) -> Tuple[List[str], List[str]]:
    """(`blockers`, `warnings`) in words. A blocker means the part is broken and must not be applied."""
    blockers = [f"A feature fails with this value: {str((f.get('feature_name') or f.get('name') or f.get('feature') or f) if isinstance(f, dict) else f)[:120]}" for f in list(failures)[:4]]
    warnings = []
    for n, b in before.items():
        a = after.get(n)
        if a is None:
            blockers.append(f"{n} disappears")
        elif b["closed"] and not a["closed"]:
            blockers.append(f"{n} is no longer a closed solid")
        elif a["faces"] != b["faces"]:
            warnings.append(f"{n} goes from {b['faces']} to {a['faces']} faces, so its shape changed, not only its size. Look at it closely.")
    blockers += [f"A new separate body appears: {n}" for n in after if n not in before]
    if not blockers and before == after:
        warnings.append("Size and volume stay the same. The change may have moved something, or had no effect.")
    return blockers, warnings


def _assemblies(root: Path, part: Path) -> List[Path]:
    return [m["path"] for m in cad_model.find_models(root) if m["path"] != part and cad_context.instances(root, m["path"], part)]


def build_script(root: Path, part: Path) -> str:
    """Newest script that names this part file. Running it again would rebuild the part without the user's change."""
    found = []
    for p in list(part.parent.glob("*.py")) + list(part.parent.parent.glob("*.py")):
        try:
            if p.is_relative_to(root) and part.stem in p.read_text(encoding="utf-8", errors="ignore"):
                found.append(p)
        except OSError:
            continue
    return max(found, key=lambda p: p.stat().st_mtime).relative_to(root).as_posix() if found else ""


def preview(root: Path, part: Path, changes: Dict[str, str]) -> Dict[str, Any]:
    root = Path(root).resolve()
    known = cad_context.parameter_values(part)
    missing = [k for k in changes if k not in known]
    if missing:
        raise EditError(f"This part has no dimension called {', '.join(missing[:4])}")
    sha = _sha(part)
    with tempfile.TemporaryDirectory(prefix="veriment_edit_", ignore_cleanup_errors=True) as td, ThreadPoolExecutor(2) as ex:
        old = ex.submit(_snapshot, part, Path(td) / "a.json", {})
        new = ex.submit(_snapshot, part, Path(td) / "b.json", changes)
        old, new = old.result(), new.result()
    before, _ = _measure(old)
    after, meshes = _measure(new)
    blockers, warnings = compare(before, after, new.get("failures") or [])
    bodies: List[Dict[str, Any]] = []
    for m in cad_model.find_models(root):
        placed, colors = {}, cad_model._colors(m["path"])
        for name, src, at in cad_context.instances(root, m["path"], part):
            if src in meshes and src in before and before[src] != after[src] or src in meshes and src not in before:
                placed[name] = meshes[src].copy().apply_transform(at)
        if placed:
            scene = build_cad_scene(placed, scene_id="preview", colors=colors, fast_indexed=True, viewer_max_faces=cad_model.MAX_FACES_PER_BODY)
            cad_model.add_measures(scene, placed)
            bodies.append({"model": m["id"], "bodies": scene["bodies"]})
    script = build_script(root, part)
    if script:
        warnings.append(f"{script} also builds this part. The connected AI will be told to put the new value there too.")
    return {
        "part_file": part.relative_to(root).as_posix(), "part_sha": sha,
        "changes": [{"param": k, "old": known[k], "new": v} for k, v in changes.items()],
        "before": before, "after": after, "blockers": blockers, "warnings": warnings,
        "assemblies": [a.relative_to(root).as_posix() for a in _assemblies(root, part)],
        "script": script, "scenes": bodies,
    }


def changed_links(asm: Path) -> List[int]:
    """Components of an assembly that hold an older version of their part file."""
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    r = subprocess.run(
        [resolve_solidcraft_exe(), "run", "-", "--in", str(asm), "--results", "--quiet"], input='{"commands":[{"command":"component.links","params":{}}]}',
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
    )
    if r.returncode != 0:
        raise EditError("SolidCraft can't read the assembly's links: " + _reason(r, "no reason given"))
    return [x["component"] for x in json.loads(r.stdout)[-1]["links"] if x.get("changed")]


def refresh_links(asm: Path, components: Sequence[int]) -> None:
    """Give an assembly the current version of the parts it links."""
    tmp = asm.with_name(f".{asm.stem}.{os.getpid()}.{time.time_ns()}.veriment_edit.sc")  # beside the assembly: its links are paths relative to its own folder
    try:
        got = _run(asm, tmp, "component.update_links", {"components": list(components)})
        if got.get("failed"):
            raise EditError(f"{asm.name} could not take the changed part: {str(got['failed'])[:300]}")
        _replace_file(tmp, asm)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root: Path, live_dir: Path, done: Dict[str, Any]) -> Dict[str, Any]:
    """Write a previewed change. `done` is what `preview` returned."""
    from cad_adapters.solidcraft.engine.collab import snapshot_design

    root = Path(root).resolve()
    if done["blockers"]:
        raise EditError("This change breaks the part, so it can't be applied")
    part = resolve_part(root, done["part_file"])
    _guard(root, part)
    with _write_lock:
        if _sha(part) != done["part_sha"]:
            raise EditError("The part file changed after this preview. Preview it again")
        # A released assembly or one held by another user keeps its own copy; leave it to them
        assemblies = [a for a in _assemblies(root, part) if not _released(root, a) and not _held_by_other(root, a)]
        files = [part, *assemblies]
        drawn = [m for m in cad_model.find_models(root) if cad_model.model_status(live_dir, m)["state"] == "ready"]
        backups = {p: snapshot_design(p, tag="pre_dimension_edit") for p in files}
        try:
            with tempfile.TemporaryDirectory(prefix=".veriment_edit_", dir=part.parent, ignore_cleanup_errors=True) as td:
                tmp = Path(td) / part.name
                got = _run(part, tmp, "parameters.change", {"changes": {c["param"]: c["new"] for c in done["changes"]}})
                if got.get("errors"):
                    raise EditError(f"SolidCraft reported: {str(got['errors'])[:300]}")
                _replace_file(tmp, part)
            for asm in assemblies:
                refresh_links(asm, cad_context.linked_components(root, asm, part))
        except BaseException:
            for p, b in backups.items():
                try:
                    _ensure_writable(p)
                    shutil.copy2(b, p)
                except OSError:
                    pass
            raise
        edit = {
            "id": f"{int(time.time() * 1000)}", "part_file": done["part_file"], "changes": done["changes"], "script": done["script"],
            "warnings": done["warnings"], "at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "undone": False,
            "files": [{"path": p.relative_to(root).as_posix(), "backup": str(b), "sha_after": _sha(p)} for p, b in backups.items()],
        }
        _atomic_write_json(Path(live_dir) / "edits" / f"{edit['id']}.json", edit)
        old = {s["model"]: cad_model.replace_bodies(live_dir, m, s["bodies"]) for s in done["scenes"] for m in drawn if m["id"] == s["model"]}
        _atomic_write_json(Path(live_dir) / "edits" / "bodies" / f"{edit['id']}.json", old)
    words = "; ".join(f"{c['param']} from {c['old']} to {c['new']}" for c in edit["changes"])
    tell = f"The user changed {edit['part_file']} in the workbench: {words}. This is the user's decision; don't revert it."
    if edit["script"]:
        tell += f" {edit['script']} also builds this part, so put the same values there."
    write_steer_note(live_dir, message=tell + " Check results that depend on this part are out of date.", action="dimension_edit")
    return edit


def undo(root: Path, live_dir: Path, edit_id: str) -> Dict[str, Any]:
    root = Path(root).resolve()
    if not str(edit_id).isdigit():
        raise EditError("There is no such change")
    path = Path(live_dir) / "edits" / f"{edit_id}.json"
    with _write_lock:
        edit = _safe_read_json(path)
        if not edit or edit["undone"]:
            raise EditError("There is no such change to undo")
        _guard(root, root / edit["part_file"])
        pairs = [(root / f["path"], Path(f["backup"]), f["sha_after"]) for f in edit["files"]]
        for p, _, _ in pairs:
            _guard(root, p)
        for p, b, sha in pairs:
            if not p.is_file() or _sha(p) != sha:
                raise EditError(f"{p.name} has changed since then, so undoing would lose that work")
            if not b.is_file():
                raise EditError(f"The backup of {p.name} is gone")
        drawn = [m for m in cad_model.find_models(root) if cad_model.model_status(live_dir, m)["state"] == "ready"]
        now = {p: p.read_bytes() for p, _, _ in pairs}
        try:
            for p, b, _ in pairs:
                tmp = p.with_name(f".{p.stem}.{os.getpid()}.{time.time_ns()}.veriment_undo.sc")
                try:
                    shutil.copyfile(b, tmp)  # a fresh file date, so everything that watches the file notices
                    _replace_file(tmp, p)
                finally:
                    tmp.unlink(missing_ok=True)
        except BaseException:
            for p, data in now.items():
                try:
                    if p.read_bytes() != data:
                        _ensure_writable(p)
                        p.write_bytes(data)
                except OSError:
                    pass
            raise
        old = _safe_read_json(Path(live_dir) / "edits" / "bodies" / f"{edit_id}.json") or {}
        for m in drawn:
            if old.get(m["id"]):
                cad_model.replace_bodies(live_dir, m, old[m["id"]])
        edit["undone"] = True
        _atomic_write_json(path, edit)
    words = "; ".join(f"{c['param']} back to {c['old']}" for c in edit["changes"])
    write_steer_note(live_dir, message=f"The user undid a change to {edit['part_file']}: {words}.", action="dimension_edit")
    return edit


def history(live_dir: Path) -> List[Dict[str, Any]]:
    d = Path(live_dir) / "edits"
    return [e for e in (_safe_read_json(p) for p in sorted(d.glob("*.json"), reverse=True)[:50]) if e] if d.is_dir() else []


# ---------------------------------------------------------------------------
# Background jobs for the workbench
# ---------------------------------------------------------------------------

_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_busy = threading.Semaphore(1)


def start(kind: str, root: Path, live_dir: Path, **kw: Any) -> str:
    """Run preview, apply, undo, a sync action or a motion check in the background and return a job id for `job`."""
    jid = os.urandom(8).hex()
    with _jobs_lock:
        for old in list(_jobs)[:-20]:
            if _jobs[old]["state"] != "working":
                del _jobs[old]
        _jobs[jid] = {"state": "working", "kind": kind, "root": str(root)}
        src_entry = _jobs.get(str(kw.get("preview") or ""))
        source: Optional[Dict[str, Any]] = dict(src_entry) if src_entry is not None else None

    def size() -> int:
        """Bytes SolidCraft has to read, which is what the time depends on."""
        rels = [kw.get("part_file"), *(kw.get("paths") or []), ((source or {}).get("result") or {}).get("part_file")]
        try:
            return sum((Path(root) / r).stat().st_size for r in rels if isinstance(r, str) and (Path(root) / r).is_file())
        except OSError:
            return 0

    what = {"sync": {"combine": "combine", "fix_links": "relink", "refresh_links": "relink", "slim": "slim"}.get(str(kw.get("what")), "sync")}.get(kind, kind)

    def work() -> None:
        try:
            with _busy, waits.on(live_dir, f"job:{jid}", kind=what, size=size(), what=f"{root}|{kw.get('what') or ''}|{kw.get('paths') or kw.get('part_file') or ''}"):
                if kind == "preview":
                    result = preview(root, resolve_part(root, kw["part_file"]), clean_changes(kw["changes"]))
                elif kind == "apply":
                    if not source or source.get("kind") != "preview" or source["state"] != "done" or source["root"] != str(root):
                        raise EditError("Preview the change first")
                    result = apply(root, live_dir, source["result"])
                elif kind == "sync":
                    result = sync.act(root, live_dir, kw["what"], kw["paths"], kw["note"])
                elif kind == "motion":
                    result = {"ways": motion.check(root, live_dir, kw["model"], kw["axis"])["ways"]}
                else:
                    result = undo(root, live_dir, kw["edit_id"])
            with _jobs_lock:
                _jobs[jid].update(state="done", result=result)
        except subprocess.TimeoutExpired:
            with _jobs_lock:
                _jobs[jid].update(state="error", error="SolidCraft took too long, so nothing was changed")
        except Exception as exc:  # noqa: BLE001 - the reason is shown to the user
            with _jobs_lock:
                _jobs[jid].update(state="error", error=str(exc)[:500] or type(exc).__name__)

    threading.Thread(target=work, daemon=True).start()
    return jid


def job(root: Path, jid: str) -> Optional[Dict[str, Any]]:
    with _jobs_lock:
        j = _jobs.get(jid)
        return {k: v for k, v in j.items() if k != "root"} if j and j["root"] == str(root) else None
