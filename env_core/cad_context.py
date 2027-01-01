"""What was clicked: turn a point on a 3D part into its CAD file, the feature that made that face, and its dimensions.

SolidCraft exports each part as triangles grouped by named face, with the feature that made every face. That export
takes seconds to a minute, so it is kept in `<live_dir>/face_index/` until the part file changes.

An answer is given only when the point really lies on the named face (within `MAX_OFF_MM`). A wrong feature name would
send an agent to edit the wrong thing, so "not found" is the answer in every other case. The `.sc` files are only read.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import zipfile

import numpy as np

from env_core.live_viewer import _atomic_write_json, _safe_read_json

EXPORT_TOLERANCE_MM = 0.05
MAX_OFF_MM = 0.6  # both the picture and the export are approximations of the true surface
EXPORT_TIMEOUT_S = 300
INDEX_VERSION = 4

_export_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _document(sc: Path) -> Dict[str, Any]:
    try:
        with zipfile.ZipFile(sc) as z:
            doc = json.loads(z.read("document.json"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return {}


def _matrix(m: Any) -> np.ndarray:
    """SolidCraft stores transforms column first (the offset is the last row), so turn them over."""
    try:
        a = np.asarray(m, dtype=float)
        return a.T if a.shape == (4, 4) else np.eye(4)
    except (TypeError, ValueError):
        return np.eye(4)


def _occurrence_matrices(doc: Dict[str, Any], component: Any) -> List[np.ndarray]:
    """Every place this component sits in the assembly, with its parents applied."""
    occs = [o for o in doc.get("occurrences") or [] if isinstance(o, dict)]

    def world(o: Dict[str, Any], depth: int = 0) -> np.ndarray:
        m = _matrix(o.get("transform"))
        # `parent` is the component the occurrence was placed in; 0 is the top assembly
        up = next((p for p in occs if p.get("component") == o.get("parent")), None) if o.get("parent") else None
        return world(up, depth + 1) @ m if up is not None and depth < 20 else m

    return [world(o) for o in occs if o.get("component") == component] or [np.eye(4)]


@lru_cache(maxsize=4)
def _kept(path: str, _stamp: Tuple[int, int]) -> Dict[str, Any]:
    return _document(Path(path))


def _document_once(sc: Path) -> Dict[str, Any]:
    """The same, read once while the file stays as it is. Don't change what comes back."""
    try:
        st = sc.stat()
    except OSError:
        return {}
    return _kept(str(sc), (st.st_mtime_ns, st.st_size))


def find_part(project_root: Path, sc: Path, body: str) -> Optional[Dict[str, Any]]:
    """The file that defines `body`: the linked part file in an assembly, or `sc` itself."""
    root = Path(project_root).resolve()
    doc = _document_once(Path(sc))
    base, _, copy = body.rpartition(" (")  # SolidCraft names repeats "Name (2)"
    names = [body, base] if base and copy.rstrip(")").isdigit() else [body]
    links = {}
    for link in (doc.get("links") or {}).values() if isinstance(doc.get("links"), dict) else []:
        if isinstance(link, dict):
            links[link.get("feature")] = link
    for name in names:
        for f in doc.get("features") or []:
            if f.get("type") != "import" or name not in (f.get("body_names") or []):
                continue
            i = f["body_names"].index(name)
            link = links.get(f.get("id")) or {}
            path = (sc.parent / str(link.get("path") or "")).resolve()
            if not link.get("path") or not path.is_relative_to(root) or not path.is_file():
                return {"file": None, "body": name, "missing_file": str(link.get("path") or f.get("file") or "")}
            src = link.get("source_names") or []
            inner = next((_matrix(c.get("transform")) for c in f.get("components") or [] if i in (c.get("bodies") or [])), np.eye(4))
            return {
                "file": path,
                "body": src[i] if i < len(src) else name,
                "to_assembly": [m @ inner for m in _occurrence_matrices(doc, f.get("component"))],
            }
    if any(f.get("type") not in ("import", None) for f in doc.get("features") or []):
        return {"file": sc, "body": body, "to_assembly": [np.eye(4)]}
    return None


# ---------------------------------------------------------------------------
# Face index
# ---------------------------------------------------------------------------


def _imports(root: Path, asm: Path, part: Path):
    doc = _document(asm)
    by_id = {f.get("id"): f for f in doc.get("features") or []}
    for link in (doc.get("links") or {}).values() if isinstance(doc.get("links"), dict) else []:
        f = by_id.get(link.get("feature")) or {}
        if f.get("type") == "import" and link.get("path") and (asm.parent / str(link["path"])).resolve() == part:
            yield doc, f, link


def linked_files(asm: Path) -> Dict[int, Path]:
    """The part file behind each linked component."""
    doc = _document(asm)
    by_id = {f.get("id"): f for f in doc.get("features") or []}
    links = doc.get("links")
    return {
        by_id[x["feature"]]["component"]: (asm.parent / str(x["path"])).resolve()
        for x in (links.values() if isinstance(links, dict) else []) if x.get("path") and "component" in (by_id.get(x.get("feature")) or {})
    }


def linked_components(root: Path, asm: Path, part: Path) -> List[int]:
    return [f["component"] for _, f, _ in _imports(root, asm, part)]


def instances(root: Path, asm: Path, part: Path) -> List[Tuple[str, str, np.ndarray]]:
    """Every body of `part` in the assembly: its name there, its name in the part file, and where it sits."""
    if asm == part:
        return [(n, n, np.eye(4)) for n in dict.fromkeys(b for f in _document(part).get("features") or [] for b in f.get("body_names") or [])]
    out = []
    for doc, f, link in _imports(root, asm, part):
        places = _occurrence_matrices(doc, f.get("component"))
        if len(places) != 1:
            continue  # one name drawn in several places can't be previewed as one body
        src = link.get("source_names") or []
        for i, name in enumerate(f.get("body_names") or []):
            inner = next((_matrix(c.get("transform")) for c in f.get("components") or [] if i in (c.get("bodies") or [])), np.eye(4))
            out.append((name, src[i] if i < len(src) else name, places[0] @ inner))
    return out


def parameter_values(part: Path) -> Dict[str, str]:
    """Current value of every dimension, by name. Feature dimensions are not in the file's parameter table."""
    doc = _document(part)
    out = {p["name"]: str(p.get("expr") or "") for p in doc.get("params") or [] if p.get("name")}
    for f in doc.get("features") or []:
        for n in f.get("param_names") or []:
            out.setdefault(n, str((f.get("extent") or {}).get("distance") or f.get("distance") or f.get("radius") or "its old value"))
    return out


def _index_paths(cache: Path, part: Path) -> Tuple[Path, Path]:
    st = part.stat()
    key = hashlib.sha256(f"{INDEX_VERSION}|{part}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:20]
    return cache / f"{part.stem[:40]}_{key}.npz", cache / f"{part.stem[:40]}_{key}.json"


def index_ready(cache: Path, part: Path) -> bool:
    return all(p.is_file() for p in _index_paths(cache, part))


def _amount(value: Any) -> str:
    """`{"length": 6.0}` as "6 mm"."""
    if not isinstance(value, dict):
        return str(value)
    for kind, unit in (("length", " mm"), ("angle", " deg"), ("scalar", ""), ("count", "")):
        if isinstance(value.get(kind), (int, float)):
            return f"{value[kind]:.4f}".rstrip("0").rstrip(".") + unit
    return ", ".join(f"{k} {v}" for k, v in value.items())[:60]


def _dimensions(doc: Dict[str, Any], feature: Dict[str, Any], inputs: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    """The feature's own dimensions, then those drawn in its sketch. `param` is the name to edit it by."""
    own = feature.get("param_names") or []
    out = []
    for i, d in enumerate(inputs):
        name = own[i] if len(own) == len(inputs) else ""
        out.append({"label": str(d.get("label") or ""), "value": _amount(d.get("value")), "param": name})
    sketch = next((f for f in doc.get("features") or [] if f.get("id") == feature.get("sketch") and f.get("type") == "sketch"), {})
    for c in (sketch.get("sketch") or {}).get("constraints") or []:
        if isinstance(c.get("value"), (int, float)):
            unit = " deg" if "angle" in str(c.get("type")) else " mm"
            name = str(c.get("param") or "")
            label = f"{sketch.get('name')} {str(c.get('type')).replace('_', ' ')}"
            out.append({"label": label, "value": f"{c['value']:.4f}".rstrip("0").rstrip(".") + unit, "param": name})
    return out[:16]


def _export_snapshot(part: Path, out: Path) -> None:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    r = subprocess.run(
        [resolve_solidcraft_exe(), "export-snapshot", str(part), "--out", str(out), "--tolerance", str(EXPORT_TOLERANCE_MM)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=EXPORT_TIMEOUT_S, check=False,
    )
    if r.returncode != 0 or not out.is_file():
        raise RuntimeError((r.stderr or r.stdout or "SolidCraft could not export this part").strip()[:300])


def build_index(cache: Path, part: Path) -> None:
    """Export the part once and keep what a lookup needs."""
    npz, meta_p = _index_paths(cache, part)
    with _locks_guard:
        lock = _export_locks.setdefault(str(npz), threading.Lock())
    with lock:
        if npz.is_file() and meta_p.is_file():
            return
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="veriment_faces_", ignore_cleanup_errors=True) as td:
            out = Path(td) / "snapshot.json"
            _export_snapshot(part, out)
            snap = json.loads(out.read_text(encoding="utf-8"))
        doc = _document(part)
        used: set[int] = set()
        arrays: Dict[str, np.ndarray] = {}
        bodies = []
        for i, b in enumerate(snap.get("bodies") or []):
            faces, tris, owner = [], [], []
            for k, f in enumerate(b.get("faces") or []):
                ids = [x for x in f.get("features") or [] if isinstance(x, int)]
                used.update(ids)
                faces.append({"name": str(f.get("name") or "")[:200], "features": ids, "surface": f.get("surface") or {}})
                tris.extend(f.get("triangles") or [])
                owner.extend([k] * len(f.get("triangles") or []))
            arrays[f"v{i}"] = np.asarray(b.get("positions") or [], dtype=np.float32).reshape(-1, 3)
            arrays[f"t{i}"] = np.asarray(tris, dtype=np.int32).reshape(-1, 3)
            arrays[f"f{i}"] = np.asarray(owner, dtype=np.int32)
            bodies.append({"name": b.get("name"), "faces": faces})
        inputs = {f.get("id"): f.get("inputs") or [] for f in snap.get("features") or []}
        shapes = {f.get("id"): s for f in snap.get("features") or [] if (s := _extrude_shape(f))}
        used.update(shapes)
        features = {
            str(f["id"]): {"name": f.get("name"), "type": f.get("type"), "operation": f.get("operation"), "dimensions": _dimensions(doc, f, inputs.get(f["id"], []))}
            for f in doc.get("features") or [] if f.get("id") in used
        }
        for old in cache.glob(f"{part.stem[:40]}_{'?' * 20}.*"):
            old.unlink(missing_ok=True)
        tmp = npz.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, **arrays)
        tmp.replace(npz)
        _atomic_write_json(meta_p, {"bodies": bodies, "features": features, "shapes": {str(k): s for k, s in shapes.items()}})


def _extrude_shape(feature: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    k = feature.get("kind") or {}
    sk = k.get("sketch") or {}
    if k.get("type") != "extrude" or k.get("two_sided") or not isinstance(k.get("distance"), (int, float)) or not sk.get("frame"):
        return None
    loops = [loop for p in sk.get("profiles") or [] for loop in (p.get("outer") or [], *(p.get("holes") or []))]
    curves = [c for loop in loops for c in loop]
    if not curves or any(c.get("type") not in ("line", "arc", "circle") for c in curves):
        return None
    return {"frame": sk["frame"], "direction": k["direction"], "distance": k["distance"], "loops": loops}


def _loop_distance(curves: List[Dict[str, Any]], u: float, v: float) -> float:
    best = math.inf
    for c in curves:
        if c["type"] == "line":
            (ax, ay), (bx, by) = c["a"], c["b"]
            dx, dy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((u - ax) * dx + (v - ay) * dy) / ((dx * dx + dy * dy) or 1.0)))
            best = min(best, math.hypot(u - ax - t * dx, v - ay - t * dy))
            continue
        (cx, cy), r = c["center"], c["radius"]
        if c["type"] == "arc":
            start, sweep = c["start"], c["sweep"]
            turn = (math.atan2(v - cy, u - cx) - start) * (1 if sweep >= 0 else -1) % (2 * math.pi)
            if turn > abs(sweep):
                ends = [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in (start, start + sweep)]
                best = min(best, *(math.hypot(u - x, v - y) for x, y in ends))
                continue
        best = min(best, abs(math.hypot(u - cx, v - cy) - r))
    return best


def _inside(loops: List[List[Dict[str, Any]]], u: float, v: float) -> bool:
    """Even-odd test, so holes count as outside."""
    from matplotlib.path import Path as Poly

    inside = False
    for loop in loops:
        pts: List[Tuple[float, float]] = []
        for c in loop:
            if c["type"] == "line":
                pts.append(tuple(c["a"]))
            else:
                a0, sweep = c.get("start", 0.0), c.get("sweep", 2 * math.pi)
                pts += [(c["center"][0] + c["radius"] * math.cos(a0 + sweep * i / 48), c["center"][1] + c["radius"] * math.sin(a0 + sweep * i / 48)) for i in range(48)]
        inside ^= len(pts) > 2 and bool(Poly(pts).contains_point((u, v)))
    return inside


def _on_extrude(shape: Dict[str, Any], p: np.ndarray, tol: float) -> bool:
    """Is `p` on the skin of this extrude: on its outline within its height, or on one of its two ends?"""
    f = shape["frame"]
    d = p - np.asarray(f["origin"], dtype=float)
    h = float(d @ np.asarray(shape["direction"], dtype=float))
    if not -tol <= h <= shape["distance"] + tol:
        return False
    u, v = float(d @ np.asarray(f["x"], dtype=float)), float(d @ np.asarray(f["y"], dtype=float))
    if min(_loop_distance(loop, u, v) for loop in shape["loops"]) <= tol:
        return True
    return (abs(h) <= tol or abs(h - shape["distance"]) <= tol) and _inside(shape["loops"], u, v)


def _size_text(surface: Dict[str, Any]) -> str:
    r = surface.get("radius")
    if surface.get("type") == "cylinder" and isinstance(r, (int, float)):
        return f"cylinder, {2 * r:.2f} mm diameter"
    return str(surface.get("type") or "")


def _distance(tri: np.ndarray, p: np.ndarray) -> float:
    import trimesh

    return float(np.linalg.norm(trimesh.triangles.closest_point(tri[None], p[None])[0] - p))


def _nearest_face(cache: Path, part: Path, body: str, points: Sequence[np.ndarray]) -> Optional[Dict[str, Any]]:
    import trimesh

    npz, meta_p = _index_paths(cache, part)
    meta = _safe_read_json(meta_p) or {}
    i = next((k for k, b in enumerate(meta.get("bodies") or []) if b.get("name") == body), None)
    if i is None:
        return None
    with np.load(npz) as z:
        tris, owner = z[f"v{i}"][z[f"t{i}"]].astype(float), z[f"f{i}"]
    if not len(tris):
        return None
    dist = None
    for p in points:  # one per place the part sits in the assembly; the click is on the nearest
        d = np.linalg.norm(trimesh.triangles.closest_point(tris, np.broadcast_to(p, (len(tris), 3))) - p, axis=1)
        if dist is None or d.min() < dist.min():
            dist = d
    k = int(dist.argmin())
    if dist[k] > MAX_OFF_MM:
        return None
    faces = meta["bodies"][i]["faces"]
    face = faces[owner[k]]
    # SolidCraft merges flush faces. The merged face keeps the first feature's name, or lists every feature that trimmed
    # it. Keep the ones whose own shape reaches the click, and look through the rest if none does.
    ids, shapes, sure = list(dict.fromkeys(face["features"])), meta.get("shapes") or {}, True
    local = min(points, key=lambda p: abs(_distance(tris[k], p) - dist[k]))
    tol = max(0.12, float(dist[k]) + 0.02)
    reach = [n for n in ids if str(n) in shapes and _on_extrude(shapes[str(n)], local, tol)]
    other = [n for n in ids if str(n) not in shapes]  # fillets, lofts and so on have no simple shape to test
    if reach:
        ids = reach
    elif len(other) == 1:
        ids = other
    else:
        found = [int(n) for n, s in shapes.items() if _on_extrude(s, local, tol)]
        ids, sure = (found, True) if found else (ids[:3], False)
    features = [{"id": n, **meta["features"].get(str(n), {})} for n in ids]
    # A click right beside an edge could mean either face, so say which other features meet there
    mine = set(ids) | set(face["features"])
    others = {n for f in np.unique(owner[dist <= dist[k] + 0.1]) for n in faces[f]["features"][:1]} - mine
    return {
        "face": face["name"],
        "surface": _size_text(face["surface"]),
        "features": features,
        "sure": sure,
        "also_near": [{"id": n, "name": meta["features"].get(str(n), {}).get("name")} for n in sorted(others)][:4],
        "off_by_mm": round(float(dist[k]), 3),
    }


def locate(
    project_root: Path, cache: Path, sc_files: Sequence[Path], body: str, xyz_mm: Optional[Sequence[float]], *, build: bool = True
) -> Dict[str, Any]:
    """`state`: located, pending (index not built yet and `build` is False), or not_found with a `reason`."""
    root = Path(project_root).resolve()
    reason = "This part is not in the project's CAD assembly."
    for sc in sc_files:
        part = find_part(root, sc, body)
        if part is None:
            continue
        out: Dict[str, Any] = {"assembly": sc.relative_to(root).as_posix() if sc.is_relative_to(root) else sc.name}
        if not part["file"]:
            return {**out, "state": "not_found", "reason": f"The part file {part['missing_file'] or 'link'} is missing."}
        out.update(part_file=part["file"].relative_to(root).as_posix(), part_body=part["body"])
        if xyz_mm is None:
            return {**out, "state": "located"}
        if not index_ready(cache, part["file"]):
            if not build:
                return {**out, "state": "pending"}
            try:
                build_index(cache, part["file"])
            except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
                return {**out, "state": "not_found", "reason": f"Could not read the part's faces: {exc}"[:300]}
        world = np.array([*map(float, xyz_mm), 1.0])
        local = [(np.linalg.inv(m) @ world)[:3] for m in part["to_assembly"]]
        hit = _nearest_face(cache, part["file"], part["body"], local)
        if hit:
            return {**out, "state": "located", "xyz_in_part_mm": [round(float(c), 2) for c in local[0]] if len(local) == 1 else None, **hit}
        reason = "The point is not on the current surface of this part. The CAD may have changed since the picture was drawn."
        return {**out, "state": "not_found", "reason": reason}
    return {"state": "not_found", "reason": reason}


_exports = threading.Semaphore(2)  # each export runs SolidCraft on a whole part


def locate_soon(
    project_root: Path, live_dir: Path, body: str, xyz_mm: Optional[Sequence[float]], done: Optional[Callable[[Dict[str, Any]], None]] = None
) -> Dict[str, Any]:
    """Answer now if the part is already indexed. Otherwise return `pending`, index it, then call `done`."""
    from env_core.cad_model import find_models

    cache = Path(live_dir) / "face_index"
    files = [m["path"] for m in find_models(project_root)]
    now = locate(project_root, cache, files, body, xyz_mm, build=False)
    if now["state"] != "pending":
        return now

    def work() -> None:
        try:
            with _exports:
                result = locate(project_root, cache, files, body, xyz_mm)
        except Exception as exc:  # noqa: BLE001 - a lookup must never leave a comment saying "still looking"
            result = {**now, "state": "not_found", "reason": f"The lookup failed: {exc}"[:300]}
        if done:
            done(result)

    threading.Thread(target=work, daemon=True).start()
    return now
