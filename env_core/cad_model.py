"""Draw a project's CAD assembly for the workbench, straight from the `.sc` file.

The picture is a cache: `<live_dir>/models/<id>.scene.json` plus a small status file. It is rebuilt when the
assembly changes and can be deleted at any time. The `.sc` file is only read, never written.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import zipfile

import yaml

from env_core import cad_surface, sc_git_filter, waits
from env_core.live_viewer import _atomic_write_json, _safe_read_json, _sanitize_id, build_cad_scene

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


def find_models(project_root: Path) -> List[Dict[str, Any]]:
    """Assemblies named in `system.yaml`. Never guesses from file names: a wrong model is worse than none."""
    root = Path(project_root).resolve()
    try:
        doc = yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}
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
    st = _safe_read_json(status_p) or {}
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


def _colors(sc: Path) -> Dict[str, List[float]]:
    """Part colors as set in SolidCraft."""
    try:
        with zipfile.ZipFile(sc) as z:
            bodies = json.loads(z.read("document.json"))["appearances"]["bodies"]
        return {n: [c / 255 for c in a["color"][:3]] for n, a in bodies.items()}
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile):
        return {}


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


def add_measures(scene: Dict[str, Any], meshes: Dict[str, Any]) -> None:
    """Store each body's size, volume and surface with its drawing, taken before the drawing is simplified."""
    for b in scene["bodies"]:
        m = meshes[b["name"]]
        lo, hi = m.bounds
        b["measure"] = {
            "size_mm": [round(float(x), 2) for x in m.extents], "center_mm": [round(float(x), 2) for x in (lo + hi) / 2],
            "volume_mm3": round(abs(float(m.volume)), 1), "area_mm2": round(float(m.area), 1), "closed": bool(m.is_watertight),
        }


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


def _timed(live_dir: Path, sc: Path) -> Any:
    """Shown as a loading bar. A file without its drawn shape takes longer, so those times are kept apart."""
    cold, size = False, sc.stat().st_size
    if zipfile.is_zipfile(sc):
        with zipfile.ZipFile(sc) as z:
            cold = not any(n.startswith(sc_git_filter.DROP) for n in z.namelist())
            size = sum(i.file_size for i in z.infolist() if not i.filename.startswith(sc_git_filter.DROP))
    return waits.on(live_dir, "model", kind="draw_cold" if cold else "draw", size=size, what=str(sc))


def build_model(live_dir: Path, model: Dict[str, Any]) -> Dict[str, Any]:
    """Build and store the scene. Always leaves a status that says what happened."""
    sc: Path = model["path"]
    scene_p, status_p = _files(live_dir, model["id"])
    scene_p.parent.mkdir(parents=True, exist_ok=True)
    mtime = sc.stat().st_mtime
    base = {"source_mtime": mtime, "rel_path": model["rel_path"]}
    _atomic_write_json(status_p, {**base, "state": "building", "started_ts": time.time()})
    try:
        with _timed(live_dir, sc), tempfile.TemporaryDirectory(prefix="veriment_model_", ignore_cleanup_errors=True) as td:
            from env_core.stl_cache import discover_sc_bodies

            smooth = cad_surface.export(sc, Path(td), chord=SURFACE_CHORD_MM)
            meshes, missing = ({n: cad_surface.solid(q) for n, q in smooth.items()}, []) if smooth else _export(sc, Path(td))
            if smooth:  # one body SolidCraft left out must still be drawn, the older way
                lost = [n for n in cad_surface.names(Path(td)) or discover_sc_bodies(sc) if n not in smooth]
                more, missing = _export(sc, Path(td), lost) if lost else ({}, [])
                meshes.update(more)
            if not meshes:
                raise RuntimeError("SolidCraft could not mesh any part in this file")
            caption = f"{len(meshes)} parts from {model['rel_path']}"
            if missing:
                caption += f" · {len(missing)} could not be drawn: {', '.join(missing[:4])}"
            colors = _colors(sc)
            scene = build_cad_scene(
                {n: m for n, m in meshes.items() if n not in smooth}, scene_id=model["id"], title=sc.stem, caption=caption, colors=colors,
                fast_indexed=True, viewer_max_faces=MAX_FACES_PER_BODY,
            )
            scene["bodies"] = cad_surface.scene(smooth, colors)["bodies"] + scene["bodies"]
            add_measures(scene, meshes)
        scene["source_file"] = model["rel_path"]
        scene["missing_parts"] = missing
        _atomic_write_json(scene_p, scene)
        status = {**base, "state": "ready", "drawn": DRAWN, "bodies": len(meshes), "missing_parts": missing,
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
