"""Draw a project's CAD assembly for the workbench, straight from the `.sc` file.

The picture is a cache: `<live_dir>/models/<id>.scene.json` plus a small status file. It is rebuilt when the
assembly changes and can be deleted at any time. The `.sc` file is only read, never written.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import zipfile

import yaml

from env_core import cad_surface, sc_git_filter, waits
from env_core.fast_yaml import load_yaml_file
from env_core.live_viewer import _atomic_write_json, _read_small_json_cached, _safe_read_json, _sanitize_id, build_cad_scene

MODEL_KEYS = ("full_assembly_sc", "assembly_sc", "shared_assembly_sc")
CHORD_MM = 0.1
DRAWN = 2  # raise this when drawings must be made again
SURFACE_CHORD_MM = 0.04  # with true surface directions this looks round when zoomed in on a small hole
RETRY_CHORD_MM = 0.04
MAX_FACES_PER_BODY = 12000
BATCHES = 4
STALLED_AFTER_S = 900

_running: Dict[str, threading.Thread] = {}
_lock = threading.Lock()
_BODY_PACK_CACHES: Dict[str, Dict[str, Tuple[str, Dict[str, Any]]]] = {}
_SURFACE_PACK_CACHES: Dict[str, Dict[str, Tuple[str, Dict[str, Any]]]] = {}
_SURFACE_MEASURE_CACHES: Dict[str, Dict[str, Tuple[str, Dict[str, Any]]]] = {}
_PACK_CACHE_MAX_MODELS = 32
_ARCHIVE_META_CACHE: Dict[Tuple[str, int, int], Tuple[Dict[str, List[float]], Optional[List[str]], Optional[List[str]], bool, int]] = {}
_ARCHIVE_META_MAX = 64


def _get_model_pack_caches(model_id: str) -> Tuple[Dict[str, Tuple[str, Dict[str, Any]]], Dict[str, Tuple[str, Dict[str, Any]]], Dict[str, Tuple[str, Dict[str, Any]]]]:
    with _lock:
        if model_id not in _BODY_PACK_CACHES:
            if len(_BODY_PACK_CACHES) >= _PACK_CACHE_MAX_MODELS:
                oldest = next(iter(_BODY_PACK_CACHES))
                _BODY_PACK_CACHES.pop(oldest, None)
                _SURFACE_PACK_CACHES.pop(oldest, None)
                _SURFACE_MEASURE_CACHES.pop(oldest, None)
            _BODY_PACK_CACHES[model_id] = {}
            _SURFACE_PACK_CACHES[model_id] = {}
            _SURFACE_MEASURE_CACHES[model_id] = {}
        return _BODY_PACK_CACHES[model_id], _SURFACE_PACK_CACHES[model_id], _SURFACE_MEASURE_CACHES[model_id]


def find_models(project_root: Path) -> List[Dict[str, Any]]:
    """Assemblies named in `system.yaml`. Never guesses from file names: a wrong model is worse than none."""
    root = Path(project_root).resolve()
    try:
        doc = load_yaml_file(root / "system.yaml", copy_result=False) or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return []
    mech = doc.get("mechanical") if isinstance(doc, dict) else None
    out: List[Dict[str, Any]] = []
    for key in MODEL_KEYS:
        rel = (mech or {}).get(key) if isinstance(mech, dict) else None
        if not isinstance(rel, str) or not rel.lower().endswith((".sc", ".step", ".stp")):
            continue
        path = (root / rel).resolve()
        if not path.is_relative_to(root) or not path.is_file() or any(m["path"] == path for m in out):
            continue
        out.append({"id": _sanitize_id(f"cad_{path.stem}", "cad_model"), "path": path, "rel_path": path.relative_to(root).as_posix()})
    return out


def _files(live_dir: Path, model_id: str) -> tuple[Path, Path]:
    d = Path(live_dir) / "models"
    return d / f"{model_id}.scene.json", d / f"{model_id}.json"


def model_status(live_dir: Path, model: Dict[str, Any]) -> Dict[str, Any]:
    """`state` is one of: none, building, ready, stale, error."""
    scene_p, status_p = _files(live_dir, model["id"])
    st = _read_small_json_cached(status_p) or {}
    state = st.get("state", "none")
    mtime = model["path"].stat().st_mtime
    if state == "building" and time.time() - float(st.get("started_ts") or 0) > STALLED_AFTER_S:
        state = "none"
    elif state == "ready" and not scene_p.is_file():
        state = "none"
    elif state == "ready" and st.get("drawn") != DRAWN:
        state = "stale"  # drawn by an older version
    elif state in ("ready", "error") and float(st.get("source_mtime") or 0) != mtime:
        state = "stale" if scene_p.is_file() else "none"
    return {
        "id": model["id"],
        "label": f"CAD: {model['path'].stem}",
        "rel_path": model["rel_path"],
        "state": state,
        "bodies": st.get("bodies", 0),
        "missing_parts": st.get("missing_parts", []),
        "error": st.get("error", ""),
        "built_utc": st.get("built_utc", ""),
    }


def _sc_archive_info(
    sc: Path,
    *,
    st: Optional[os.stat_result] = None,
) -> Tuple[Dict[str, List[float]], Optional[List[str]], Optional[List[str]], bool, int]:
    """Read `(colors, exact_cached_bodies, doc_feature_bodies, is_cold, content_size)` once per `(path, mtime_ns, size)`.

    Avoids opening the `.sc` zip archive multiple times and avoids spawning a redundant `solidcraft-cli eval` subprocess.
    """
    try:
        stat_res = st if st is not None else sc.stat()
    except OSError:
        return {}, None, None, False, 0
    cache_key = (str(sc), stat_res.st_mtime_ns, stat_res.st_size)
    with _lock:
        hit = _ARCHIVE_META_CACHE.get(cache_key)
    if hit is not None:
        return (
            {k: list(v) for k, v in hit[0].items()},
            list(hit[1]) if hit[1] is not None else None,
            list(hit[2]) if hit[2] is not None else None,
            hit[3],
            hit[4],
        )

    colors: Dict[str, List[float]] = {}
    exact_bodies: Optional[List[str]] = None
    doc_bodies: Optional[List[str]] = None
    cold = False
    size = stat_res.st_size
    try:
        with zipfile.ZipFile(sc) as z:
            infolist = z.infolist()
            names_in_zip = {i.filename for i in infolist}
            cold = not any(n.startswith(sc_git_filter.DROP) for n in names_in_zip)
            size = sum(i.file_size for i in infolist if not i.filename.startswith(sc_git_filter.DROP))
            if "document.json" in names_in_zip:
                doc_bytes = z.read("document.json")
                doc = json.loads(doc_bytes)
                if isinstance(doc, dict):
                    app_bodies = ((doc.get("appearances") or {}).get("bodies") or {})
                    if isinstance(app_bodies, dict):
                        colors = {
                            n: [c / 255 for c in a["color"][:3]]
                            for n, a in app_bodies.items()
                            if isinstance(a, dict) and isinstance(a.get("color"), list) and len(a["color"]) >= 3
                        }
                    # Check SolidCraft's own evaluated body list in `cache/model.json` when hash matches `document.json`
                    if "cache/model.json" in names_in_zip:
                        try:
                            mc = json.loads(z.read("cache/model.json"))
                            doc_sha = hashlib.sha256(doc_bytes).hexdigest()
                            if isinstance(mc, dict) and mc.get("document") == doc_sha:
                                mb = (mc.get("model") or {}).get("model_bodies")
                                if isinstance(mb, list):
                                    exact_bodies = [str(b["name"]) for b in mb if isinstance(b, dict) and b.get("name")]
                        except (OSError, KeyError, TypeError, ValueError):
                            exact_bodies = None
                    # Also extract body names declared in non-suppressed features of `document.json`
                    feats = doc.get("features") or []
                    if isinstance(feats, list):
                        collected: List[str] = []
                        seen: set[str] = set()
                        has_multi_occ = False
                        occ_counts: Dict[Any, int] = {}
                        for o in doc.get("occurrences") or []:
                            if isinstance(o, dict) and o.get("component") is not None:
                                cid = o["component"]
                                occ_counts[cid] = occ_counts.get(cid, 0) + 1
                                if occ_counts[cid] > 1:
                                    has_multi_occ = True
                        for f in feats:
                            if not isinstance(f, dict) or f.get("suppressed"):
                                continue
                            for bn in f.get("body_names") or []:
                                s = str(bn)
                                if s and s not in seen:
                                    seen.add(s)
                                    collected.append(s)
                        if collected and not has_multi_occ:
                            doc_bodies = collected
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile):
        return colors, None, None, cold, size

    with _lock:
        if len(_ARCHIVE_META_CACHE) >= _ARCHIVE_META_MAX:
            _ARCHIVE_META_CACHE.pop(next(iter(_ARCHIVE_META_CACHE)))
        _ARCHIVE_META_CACHE[cache_key] = (
            {k: list(v) for k, v in colors.items()},
            list(exact_bodies) if exact_bodies is not None else None,
            list(doc_bodies) if doc_bodies is not None else None,
            cold,
            size,
        )
    return colors, exact_bodies, doc_bodies, cold, size


def _sc_archive_meta(sc: Path) -> Tuple[Dict[str, List[float]], Optional[List[str]], Optional[List[str]]]:
    """Read `(colors, exact_cached_bodies, doc_feature_bodies)` directly from a `.sc` zip archive (<0.5 ms)."""
    colors, exact_bodies, doc_bodies, _, _ = _sc_archive_info(sc)
    return colors, exact_bodies, doc_bodies


def _colors(sc: Path) -> Dict[str, List[float]]:
    """Part colors as set in SolidCraft."""
    return _sc_archive_meta(sc)[0]


def _missing_from_smooth(sc: Path, smooth: Dict[str, Any], exact_bodies: Optional[List[str]], doc_bodies: Optional[List[str]]) -> List[str]:
    """Identify any solid body omitted by `cad_surface.export`, avoiding a second CLI spawn when archive metadata suffices."""
    if exact_bodies is not None:
        return [n for n in exact_bodies if n not in smooth]
    if doc_bodies is not None and all(n in smooth for n in doc_bodies):
        return []
    from env_core.stl_cache import discover_sc_bodies

    return [n for n in discover_sc_bodies(sc) if n not in smooth]


def _export(sc: Path, cache: Path, wanted: Optional[List[str]] = None) -> tuple[Dict[str, Any], List[str]]:
    """Mesh every body. One part SolidCraft can't mesh must not lose the rest, so failures retry finer, alone."""
    from env_core.stl_cache import discover_sc_bodies, load_cached_sc_meshes

    names = wanted or discover_sc_bodies(sc)
    if not names:
        raise RuntimeError("SolidCraft could not open this file, or it has no solid bodies")
    meshes: Dict[str, Any] = {}

    def batch(group: List[str]) -> Dict[str, Any]:
        try:
            return load_cached_sc_meshes(sc, group, cache, chord=CHORD_MM)
        except RuntimeError:
            return {}

    def alone(name: str) -> Dict[str, Any]:
        for opts in ({"chord": CHORD_MM}, {"chord": RETRY_CHORD_MM}, {"quality": "standard"}):
            try:
                return load_cached_sc_meshes(sc, [name], cache, **opts)
            except RuntimeError:
                continue
        return {}

    with ThreadPoolExecutor(BATCHES) as ex:
        for got in ex.map(batch, [g for g in (names[i::BATCHES] for i in range(BATCHES)) if g]):
            meshes.update(got)
        for got in ex.map(alone, [n for n in names if n not in meshes]):
            meshes.update(got)
    return {n: meshes[n] for n in names if n in meshes}, [n for n in names if n not in meshes]


def _measure_mesh(m: Any) -> Dict[str, Any]:
    lo, hi = m.bounds
    return {
        "size_mm": [round(float(x), 2) for x in m.extents], "center_mm": [round(float(x), 2) for x in (lo + hi) / 2],
        "volume_mm3": round(abs(float(m.volume)), 1), "area_mm2": round(float(m.area), 1), "closed": bool(m.is_watertight),
    }


def add_measures(scene: Dict[str, Any], meshes: Dict[str, Any]) -> None:
    """Store each body's size, volume and surface with its drawing, taken before the drawing is simplified."""
    for b in scene["bodies"]:
        if "measure" in b:
            continue
        b["measure"] = _measure_mesh(meshes[b["name"]])


_measures: Dict[str, Tuple[int, Dict[str, Any]]] = {}


def measures(live_dir: Path, model_id: str) -> Dict[str, Dict[str, Any]]:
    """Sizes of every drawn body, or {} before the model has been drawn."""
    p = _files(live_dir, model_id)[0]
    try:
        when = p.stat().st_mtime_ns
    except OSError:
        return {}
    if _measures.get(str(p), (0,))[0] != when:
        _measures[str(p)] = (when, {b["name"]: b["measure"] for b in (_safe_read_json(p) or {}).get("bodies") or [] if b.get("measure")})
    return _measures[str(p)][1]


def _timed(live_dir: Path, sc: Path, *, cold_size: Optional[Tuple[bool, int]] = None) -> Any:
    """Shown as a loading bar. A file without its drawn shape takes longer, so those times are kept apart."""
    if cold_size is not None:
        cold, size = cold_size
    else:
        _, _, _, cold, size = _sc_archive_info(sc)
    return waits.on(live_dir, "model", kind="draw_cold" if cold else "draw", size=size, what=str(sc))


def build_model(live_dir: Path, model: Dict[str, Any]) -> Dict[str, Any]:
    """Build and store the scene. Always leaves a status that says what happened."""
    sc: Path = model["path"]
    scene_p, status_p = _files(live_dir, model["id"])
    scene_p.parent.mkdir(parents=True, exist_ok=True)
    sc_stat = sc.stat()
    mtime = sc_stat.st_mtime
    base = {"source_mtime": mtime, "rel_path": model["rel_path"]}
    _atomic_write_json(status_p, {**base, "state": "building", "started_ts": time.time()})
    try:
        body_cache, surf_cache, meas_cache = _get_model_pack_caches(model["id"])
        colors, exact_bodies, doc_bodies, cold, content_size = _sc_archive_info(sc, st=sc_stat)
        with _timed(live_dir, sc, cold_size=(cold, content_size)), tempfile.TemporaryDirectory(prefix="veriment_model_", ignore_cleanup_errors=True) as td:
            smooth = cad_surface.export(sc, Path(td), chord=SURFACE_CHORD_MM)
            meshes: Dict[str, Any] = {}
            smooth_measures: Dict[str, Dict[str, Any]] = {}
            smooth_fps: Dict[str, str] = {}
            missing: List[str] = []
            if smooth:
                lost = _missing_from_smooth(sc, smooth, exact_bodies, doc_bodies)
                more, missing = _export(sc, Path(td), lost) if lost else ({}, [])
                meshes.update(more)
                # Compute measures only for changed smooth surfaces; reuse cached measures for unchanged bodies!
                uncached_smooth: List[Tuple[str, Any, str]] = []
                for n, q in smooth.items():
                    fp = cad_surface.surface_fingerprint(q)
                    smooth_fps[n] = fp
                    hit = meas_cache.get(n)
                    if hit and hit[0] == fp:
                        smooth_measures[n] = dict(hit[1])
                    else:
                        uncached_smooth.append((n, q, fp))
                if len(uncached_smooth) >= 3:
                    max_workers = min(8, os.cpu_count() or 4, len(uncached_smooth))
                    with ThreadPoolExecutor(max_workers=max_workers) as ex:
                        computed = list(ex.map(lambda it: (it[0], it[2], _measure_mesh(cad_surface.solid(it[1]))), uncached_smooth))
                else:
                    computed = [(n, fp, _measure_mesh(cad_surface.solid(q))) for n, q, fp in uncached_smooth]
                for n, fp, m_info in computed:
                    smooth_measures[n] = m_info
                    meas_cache[n] = (fp, dict(m_info))
            else:
                meshes, missing = _export(sc, Path(td))
            total_bodies = len(smooth) + len(meshes)
            if not total_bodies:
                raise RuntimeError("SolidCraft could not mesh any part in this file")
            caption = f"{total_bodies} parts from {model['rel_path']}"
            if missing:
                caption += f" · {len(missing)} could not be drawn: {', '.join(missing[:4])}"
            scene = build_cad_scene(
                {n: m for n, m in meshes.items() if n not in smooth}, scene_id=model["id"], title=sc.stem, caption=caption, colors=colors,
                fast_indexed=True, viewer_max_faces=MAX_FACES_PER_BODY, body_pack_cache=body_cache,
            )
            smooth_bodies = cad_surface.scene(smooth, colors, body_pack_cache=surf_cache, fingerprints=smooth_fps)["bodies"] if smooth else []
            for b in smooth_bodies:
                if b["name"] in smooth_measures:
                    b["measure"] = smooth_measures[b["name"]]
            scene["bodies"] = smooth_bodies + scene["bodies"]
            add_measures(scene, meshes)
        scene["source_file"] = model["rel_path"]
        scene["missing_parts"] = missing
        _atomic_write_json(scene_p, scene)
        status = {**base, "state": "ready", "drawn": DRAWN, "bodies": total_bodies, "missing_parts": missing,
                  "built_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    except Exception as exc:  # noqa: BLE001 - the reason is shown to the user
        status = {**base, "state": "error", "error": f"{exc}"[:400]}
    _atomic_write_json(status_p, status)
    return status


def start_build(live_dir: Path, model: Dict[str, Any]) -> bool:
    """Build in the background. Returns False if this model is already being built."""
    key = str(_files(live_dir, model["id"])[1])
    with _lock:
        t = _running.get(key)
        if t is not None and t.is_alive():
            return False
        t = threading.Thread(target=build_model, args=(Path(live_dir), model), daemon=True)
        # Written here too, so a status read straight after this call already says "building"
        Path(key).parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(Path(key), {"state": "building", "started_ts": time.time(), "source_mtime": model["path"].stat().st_mtime})
        _running[key] = t
        t.start()
    return True


def replace_bodies(live_dir: Path, model: Dict[str, Any], bodies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Swap edited bodies into a drawn model instead of drawing all of it again. Returns the old ones."""
    scene_p, status_p = _files(live_dir, model["id"])
    scene, status = _safe_read_json(scene_p), _safe_read_json(status_p)
    new = {b["name"]: b for b in bodies}
    if not scene or not status or not set(new) <= {b.get("name") for b in scene.get("bodies") or []}:
        return []
    old = [b for b in scene["bodies"] if b["name"] in new]
    scene["bodies"] = [{**new[b["name"]], **({"explode_dir": b["explode_dir"]} if "explode_dir" in b else {})} if b["name"] in new else b for b in scene["bodies"]]
    _atomic_write_json(scene_p, scene)
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{time.time_ns() % 10**9:09d}Z"  # the page redraws when this changes
    _atomic_write_json(status_p, {**status, "source_mtime": model["path"].stat().st_mtime, "built_utc": now})
    return old


def scene_path(live_dir: Path, model_id: str) -> Optional[Path]:
    p = _files(live_dir, model_id)[0]
    return p if p.is_file() else None
