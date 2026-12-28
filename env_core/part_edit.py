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
_EXPORT_PROBE_LOCK = threading.Lock()

# In-memory cache of parsed edit history files keyed by `(path_str, mtime_ns, size)`
_HISTORY_CACHE_LOCK = threading.Lock()
_HISTORY_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
_HISTORY_CACHE_MAX = 256

# In-memory cache of unchanged `old` snapshots keyed by `(resolved_path, mtime_ns, size)`
_OLD_SNAP_LOCK = threading.Lock()
_OLD_SNAP_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
_OLD_SNAP_MAX = 16

# In-memory staged rebuilt `.sc` bytes from `preview()` for zero-rebuild `apply()`
# Key: `(resolved_path, mtime_ns, size, part_sha, sorted_changes_tuple)` -> raw `.sc` bytes
_STAGED_LOCK = threading.Lock()
_STAGED_PREVIEW_CACHE: Dict[Tuple[str, int, int, str, Tuple[Tuple[str, str], ...]], bytes] = {}
_STAGED_MAX_ENTRIES = 8
_STAGED_MAX_TOTAL_BYTES = 32 * 1024 * 1024


def _sc_env() -> Dict[str, str]:
    """Environment for headless SolidCraft CLI save/edit calls (avoids ~2s Vulkan thumbnail init)."""
    env = dict(os.environ)
    env.setdefault("SOLIDCRAFT_GPU", "cpu")
    return env


def _store_staged_preview(key: Tuple[str, int, int, str, Tuple[Tuple[str, str], ...]], data: bytes) -> None:
    if not data or len(data) > _STAGED_MAX_TOTAL_BYTES:
        return
    with _STAGED_LOCK:
        _STAGED_PREVIEW_CACHE.pop(key, None)
        while len(_STAGED_PREVIEW_CACHE) >= _STAGED_MAX_ENTRIES or (
            sum(len(v) for v in _STAGED_PREVIEW_CACHE.values()) + len(data) > _STAGED_MAX_TOTAL_BYTES
            and _STAGED_PREVIEW_CACHE
        ):
            _STAGED_PREVIEW_CACHE.pop(next(iter(_STAGED_PREVIEW_CACHE)))
        _STAGED_PREVIEW_CACHE[key] = data


def _pop_staged_preview(key: Tuple[str, int, int, str, Tuple[Tuple[str, str], ...]]) -> Optional[bytes]:
    with _STAGED_LOCK:
        return _STAGED_PREVIEW_CACHE.pop(key, None)


class EditError(ValueError):
    """Shown to the user as is."""


def _guard(root: Path, part: Path) -> None:
    """Not a file somebody else has, and not a released one."""
    from env_core import cad_repo

    if cad_repo._may_have_sync_locks(root):
        sync.refuse_if_held(root, part)

    try:
        cad_repo._guard_release_only(root, part)
    except cad_repo.CadError as exc:
        raise EditError(str(exc)) from None


def _released(root: Path, p: Path) -> bool:
    from env_core import cad_repo

    if not (Path(root) / "revisions").is_dir():
        return False
    return p.is_relative_to(root) and cad_repo.state_of(root, p.relative_to(root).as_posix())["state"] == "released"


def _held_by_other(root: Path, p: Path) -> bool:
    from env_core import cad_repo

    if not cad_repo._may_have_sync_locks(root):
        return False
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


def _snapshot_via_run(
    exe: str,
    part: Path,
    out: Path,
    flags: List[str],
    *,
    save_sc: Optional[Path] = None,
    write_out: bool = True,
) -> Dict[str, Any]:
    """Fallback snapshot builder for SolidCraft CLI builds without `export-snapshot` (e.g. 0.52.x)."""
    glb = out.with_suffix(".glb")
    jout = out.with_suffix(".eval.json")
    cmd = [exe, "run", str(part), "--out", str(glb), "--chord", str(cad_model.CHORD_MM), "--json-out", str(jout), "--quiet", *flags]
    if save_sc is not None:
        cmd.extend(["--save", str(save_sc)])
    try:
        r = subprocess.run(
            cmd,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
            env=_sc_env(),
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
            closed = bool(meta["closed"]) if "closed" in meta else bool(mesh.is_watertight)
            if write_out:
                pos_val: Any = mesh.vertices.tolist()
                tri_val: Any = mesh.faces.tolist()
            else:
                pos_val = np.asarray(mesh.vertices, dtype=np.float64)
                tri_val = np.asarray(mesh.faces, dtype=np.int64)
            bodies.append({
                "name": bname,
                "positions": pos_val,
                "closed": closed,
                "face_count": int(meta.get("faces") or 1),
                "faces": [{"triangles": tri_val}],
            })
        snap = {"bodies": bodies, "failures": list(ev.get("failures") or [])}
        if write_out:
            out.write_text(json.dumps(snap), encoding="utf-8")
        return snap
    finally:
        glb.unlink(missing_ok=True)
        jout.unlink(missing_ok=True)


def _snapshot(part: Path, out: Path, changes: Dict[str, str]) -> Dict[str, Any]:
    return _snapshot_impl(part, out, changes, save_sc=None, write_out=True)


def _snapshot_impl(
    part: Path,
    out: Path,
    changes: Dict[str, str],
    *,
    save_sc: Optional[Path] = None,
    write_out: bool = True,
) -> Dict[str, Any]:
    from cad_adapters.solidcraft.engine.sc_client import get_solidcraft_version, resolve_solidcraft_exe

    exe = resolve_solidcraft_exe()
    flags = [x for k, v in changes.items() for x in ("--param", f"{k}={v}")]
    supported = _EXPORT_SNAPSHOT_SUPPORTED.get(exe)
    if supported is None and save_sc is None:
        with _EXPORT_PROBE_LOCK:
            supported = _EXPORT_SNAPSHOT_SUPPORTED.get(exe)
            if supported is None:
                ver = get_solidcraft_version(exe)
                if ver != (0, 0, 0) and ver < (0, 60, 0):
                    _EXPORT_SNAPSHOT_SUPPORTED[exe] = False
                    supported = False
    if supported is False or save_sc is not None:
        return _snapshot_via_run(exe, part, out, flags, save_sc=save_sc, write_out=write_out)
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
        return _snapshot_via_run(exe, part, out, flags, save_sc=save_sc, write_out=write_out)
    raise EditError("SolidCraft can't rebuild the part: " + _reason(r, "no reason given"))


_ORIG_SNAPSHOT = _snapshot


def _run(sc_in: Path, sc_out: Path, command: str, params: Dict[str, Any]) -> Dict[str, Any]:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    r = subprocess.run(
        [resolve_solidcraft_exe(), "run", "-", "--in", str(sc_in), "--save", str(sc_out), "--results", "--quiet"],
        input=json.dumps({"commands": [{"command": command, "params": params}]}),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
        env=_sc_env(),
    )
    if r.returncode != 0 or not sc_out.is_file():
        raise EditError("SolidCraft can't make the change: " + _reason(r, "no reason given"))
    got = json.loads(r.stdout)
    return got[-1] if isinstance(got, list) and got else {}


_ORIG_RUN = _run


def _measure(snap: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Size and volume per body, and the meshes they came from."""
    import trimesh

    info, meshes = {}, {}
    for b in snap.get("bodies") or []:
        faces_list = b.get("faces") or []
        if len(faces_list) == 1 and isinstance(faces_list[0].get("triangles"), np.ndarray):
            tris_arr = np.asarray(faces_list[0]["triangles"], dtype=np.int64)
        elif faces_list and all(isinstance(f.get("triangles"), np.ndarray) for f in faces_list):
            non_empty = [np.asarray(f["triangles"], dtype=np.int64) for f in faces_list if len(f["triangles"])]
            tris_arr = np.concatenate(non_empty, axis=0) if non_empty else np.zeros((0, 3), dtype=np.int64)
        else:
            tris = [t for f in faces_list for t in f.get("triangles") or []]
            tris_arr = np.asarray(tris, dtype=np.int64)
        pos = b["positions"]
        pos_arr = pos if (isinstance(pos, np.ndarray) and pos.dtype == np.float64) else np.asarray(pos, dtype=float)
        m = trimesh.Trimesh(pos_arr, tris_arr, process=False)
        meshes[b["name"]] = m
        ext = [round(float(x), 3) for x in m.extents] if m.extents is not None else [0.0, 0.0, 0.0]
        vol = round(abs(float(m.volume)), 1) if m.extents is not None else 0.0
        info[b["name"]] = {
            "size_mm": ext,
            "volume_mm3": vol,
            "faces": int(b.get("face_count") or len(faces_list)),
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
    part = Path(part).resolve()
    known = cad_context.parameter_values(part)
    missing = [k for k in changes if k not in known]
    if missing:
        raise EditError(f"This part has no dimension called {', '.join(missing[:4])}")
    st = part.stat()
    sha = _sha(part)
    use_default_snap = _snapshot is _ORIG_SNAPSHOT
    old_cache_key = (str(part), st.st_mtime_ns, st.st_size)
    cached_before: Optional[Dict[str, Any]] = None
    if use_default_snap:
        with _OLD_SNAP_LOCK:
            hit = _OLD_SNAP_CACHE.get(old_cache_key)
            if hit is not None:
                cached_before = dict(hit)

    # Stage the rebuilt `.sc` file during preview when running real SolidCraft on a self-contained part
    # so `apply()` can atomically install it with zero redundant SolidCraft CLI spawn!
    can_stage = use_default_snap and bool(changes) and not cad_context._document(part).get("links")
    staged_bytes: Optional[bytes] = None
    with tempfile.TemporaryDirectory(prefix="veriment_edit_", ignore_cleanup_errors=True) as td:
        save_sc = (Path(td) / part.name) if can_stage else None
        if cached_before is not None:
            new = (
                _snapshot_impl(part, Path(td) / "b.json", changes, save_sc=save_sc, write_out=False)
                if use_default_snap
                else _snapshot(part, Path(td) / "b.json", changes)
            )
            before = cached_before
        else:
            with ThreadPoolExecutor(2) as ex:
                fut_old = (
                    ex.submit(_snapshot_impl, part, Path(td) / "a.json", {}, write_out=False)
                    if use_default_snap
                    else ex.submit(_snapshot, part, Path(td) / "a.json", {})
                )
                fut_new = (
                    ex.submit(_snapshot_impl, part, Path(td) / "b.json", changes, save_sc=save_sc, write_out=False)
                    if use_default_snap
                    else ex.submit(_snapshot, part, Path(td) / "b.json", changes)
                )
                old, new = fut_old.result(), fut_new.result()
            before, _ = _measure(old)
            if use_default_snap:
                with _OLD_SNAP_LOCK:
                    if len(_OLD_SNAP_CACHE) >= _OLD_SNAP_MAX:
                        _OLD_SNAP_CACHE.pop(next(iter(_OLD_SNAP_CACHE)))
                    _OLD_SNAP_CACHE[old_cache_key] = dict(before)
        if save_sc is not None and save_sc.is_file():
            try:
                raw_sc = save_sc.read_bytes()
                if raw_sc:
                    staged_bytes = raw_sc
            except OSError:
                staged_bytes = None

    after, meshes = _measure(new)
    blockers, warnings = compare(before, after, new.get("failures") or [])
    if staged_bytes is not None and not blockers:
        stage_key = (str(part), st.st_mtime_ns, st.st_size, sha, tuple(sorted(changes.items())))
        _store_staged_preview(stage_key, staged_bytes)

    bodies: List[Dict[str, Any]] = []
    models = cad_model.find_models(root)
    asm_paths: List[Path] = []
    for m in models:
        insts = cad_context.instances(root, m["path"], part)
        if m["path"] != part and insts:
            asm_paths.append(m["path"])
        placed, colors = {}, cad_model._colors(m["path"])
        for name, src, at in insts:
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
        "assemblies": [a.relative_to(root).as_posix() for a in asm_paths],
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
            changes_map = {c["param"]: c["new"] for c in done["changes"]}
            staged_bytes: Optional[bytes] = None
            if _run is _ORIG_RUN:
                st_cur = part.stat()
                stage_key = (str(part), st_cur.st_mtime_ns, st_cur.st_size, done["part_sha"], tuple(sorted(changes_map.items())))
                staged_bytes = _pop_staged_preview(stage_key)
            with tempfile.TemporaryDirectory(prefix=".veriment_edit_", dir=part.parent, ignore_cleanup_errors=True) as td:
                tmp = Path(td) / part.name
                if staged_bytes is not None:
                    tmp.write_bytes(staged_bytes)
                else:
                    got = _run(part, tmp, "parameters.change", {"changes": changes_map})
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


def _copy_edit(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(doc)
    changes = out.get("changes")
    if isinstance(changes, list):
        out["changes"] = [dict(c) if isinstance(c, dict) else c for c in changes]
    warnings = out.get("warnings")
    if isinstance(warnings, list):
        out["warnings"] = list(warnings)
    files = out.get("files")
    if isinstance(files, list):
        out["files"] = [dict(f) if isinstance(f, dict) else f for f in files]
    return out


def history(live_dir: Path, *, limit: int = 50) -> List[Dict[str, Any]]:
    d = Path(live_dir) / "edits"
    entries: List[Tuple[str, str, int, int]] = []
    try:
        with os.scandir(d) as it:
            for ent in it:
                name = ent.name
                if name.endswith(".json") and ent.is_file():
                    try:
                        st = ent.stat()
                    except OSError:
                        continue
                    entries.append((name, ent.path, st.st_mtime_ns, st.st_size))
    except OSError:
        return []
    entries.sort(key=lambda x: x[0], reverse=True)
    out: List[Dict[str, Any]] = []
    for _, path_str, mtime_ns, size in entries[:limit]:
        key = (path_str, mtime_ns, size)
        with _HISTORY_CACHE_LOCK:
            hit = _HISTORY_CACHE.get(key)
        if hit is not None:
            out.append(_copy_edit(hit))
            continue
        doc = _safe_read_json(Path(path_str))
        if doc:
            with _HISTORY_CACHE_LOCK:
                if len(_HISTORY_CACHE) >= _HISTORY_CACHE_MAX:
                    _HISTORY_CACHE.pop(next(iter(_HISTORY_CACHE)))
                _HISTORY_CACHE[key] = doc
            out.append(_copy_edit(doc))
    return out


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
