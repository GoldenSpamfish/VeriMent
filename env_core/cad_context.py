"""What was clicked: turn a point on a 3D part into its CAD file, the feature that made that face, and its dimensions.

SolidCraft exports each part as triangles grouped by named face, with the feature that made every face. That export
takes seconds to a minute, so it is kept in `<live_dir>/face_index/` until the part file changes.

An answer is given only when the point really lies on the named face (within `MAX_OFF_MM`). A wrong feature name would
send an agent to edit the wrong thing, so "not found" is the answer in every other case. The `.sc` files are only read.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import zipfile

import numpy as np

from env_core import cad_surface
from env_core.live_viewer import _atomic_write_json, _safe_read_json

EXPORT_TOLERANCE_MM = 0.05
MAX_OFF_MM = 0.6  # both the picture and the export are approximations of the true surface
EXPORT_TIMEOUT_S = 300
INDEX_VERSION = 5
_MESH_CACHE_MAX = 16

_export_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_mesh_cache: "OrderedDict[Tuple[str, int, int], Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]" = OrderedDict()
_mesh_cache_lock = threading.Lock()
_EXPORT_SNAPSHOT_SUPPORTED: Dict[str, bool] = {}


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


def find_part(project_root: Path, sc: Path, body: str) -> Optional[Dict[str, Any]]:
    """The file that defines `body`: the linked part file in an assembly, or `sc` itself."""
    root = Path(project_root).resolve()
    doc = _document(sc)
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


def _part_prefix(part: Path) -> str:
    """Collision-free cache filename prefix incorporating a short hash of the resolved path."""
    path_tag = hashlib.sha256(str(part.resolve()).encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{part.stem[:32]}_{path_tag}"


def _index_paths(cache: Path, part: Path) -> Tuple[Path, Path]:
    st = part.stat()
    prefix = _part_prefix(part)
    key = hashlib.sha256(f"{INDEX_VERSION}|{part.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:20]
    return cache / f"{prefix}_{key}.npz", cache / f"{prefix}_{key}.json"


def _replace_with_retry(src: Path, dst: Path) -> None:
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= 5:
                raise
            time.sleep(0.005 * (attempt + 1))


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


def _read_glb_primitives(path: Path) -> Dict[str, Tuple[np.ndarray, List[np.ndarray]]]:
    """Read a SolidCraft GLB keeping each glTF primitive (B-Rep face) separate."""
    raw = Path(path).read_bytes()
    if raw[:4] != b"glTF":
        raise ValueError(f"{path} is not a GLB file")
    n = struct.unpack("<I", raw[12:16])[0]
    doc, blob = json.loads(raw[20 : 20 + n]), raw[28 + n :]

    def values(i: int) -> np.ndarray:
        a = doc["accessors"][i]
        view, k = doc["bufferViews"][a["bufferView"]], {"VEC3": 3, "SCALAR": 1}[a["type"]]
        x = np.frombuffer(blob, cad_surface._TYPES[a["componentType"]], a["count"] * k, view.get("byteOffset", 0) + a.get("byteOffset", 0))
        return x.reshape(-1, 3) if k == 3 else x

    out: Dict[str, Tuple[np.ndarray, List[np.ndarray]]] = {}
    nodes = doc["nodes"]

    def walk(i: int, m: np.ndarray, top: bool) -> None:
        q = nodes[i]
        if not top:
            m = m @ (np.array(q["matrix"], float).reshape(4, 4).T if "matrix" in q else cad_surface._placed(q))
        if "mesh" in q:
            mesh = doc["meshes"][q["mesh"]]
            pos_parts: List[np.ndarray] = []
            prim_tris: List[np.ndarray] = []
            flip = np.linalg.det(m[:3, :3]) < 0
            at = 0
            for pr in mesh["primitives"]:
                p = values(pr["attributes"]["POSITION"]).astype(np.float64)
                p_w = p @ m[:3, :3].T + m[:3, 3]
                f = values(pr["indices"]).reshape(-1, 3).astype(np.int64) + at
                if flip:
                    f = f[:, ::-1]
                pos_parts.append(p_w)
                prim_tris.append(f)
                at += len(p)
            if pos_parts:
                out[mesh.get("name") or q.get("name")] = (np.concatenate(pos_parts), prim_tris)
        for c in q.get("children", []):
            walk(c, m, False)

    for i in doc["scenes"][doc.get("scene", 0)]["nodes"]:
        walk(i, np.eye(4), True)
    return out


def _parse_length_num(val: Any) -> Optional[float]:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, str):
        m = re.match(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(mm|cm|m|in)?\s*$", val, flags=re.IGNORECASE)
        if m:
            num = float(m.group(1))
            u = (m.group(2) or "mm").lower()
            scale = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}.get(u, 1.0)
            return num * scale
    return None


def _doc_feature_inputs(feat: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Infer snapshot-compatible `inputs` list from `document.json` feature attributes."""
    out: List[Dict[str, Any]] = []
    ext = feat.get("extent") if isinstance(feat.get("extent"), dict) else {}
    for label, raw in (
        ("Distance", ext.get("distance") if "distance" in ext else feat.get("distance")),
        ("Diameter", feat.get("diameter")),
        ("Radius", feat.get("radius")),
        ("Depth", feat.get("depth")),
    ):
        num = _parse_length_num(raw)
        if num is not None:
            out.append({"label": label, "value": {"length": num}})
    return out


def _export_snapshot_via_model_faces(exe: str, part: Path, out: Path) -> None:
    """Fallback face-index snapshot builder for SolidCraft CLI builds without `export-snapshot`."""
    glb = out.with_suffix(".glb")
    try:
        r = subprocess.run(
            [exe, "run", str(part), "--out", str(glb), "--chord", str(EXPORT_TOLERANCE_MM), "--quiet"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=EXPORT_TIMEOUT_S, check=False,
        )
        if r.returncode != 0 or not glb.is_file():
            raise RuntimeError((r.stderr or r.stdout or "SolidCraft could not export this part").strip()[:300])
        body_prims = _read_glb_primitives(glb)
        body_names = list(body_prims.keys())
        face_map: Dict[str, List[Dict[str, Any]]] = {}
        if body_names:
            cmds = [{"command": "model.faces", "params": {"body": bn}} for bn in body_names]
            rf = subprocess.run(
                [exe, "run", "-", "--in", str(part), "--results", "--quiet"],
                input=json.dumps({"commands": cmds}),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=EXPORT_TIMEOUT_S, check=False,
            )
            if rf.returncode == 0 and rf.stdout.strip():
                res_list = json.loads(rf.stdout)
                if isinstance(res_list, list):
                    for item in res_list:
                        if isinstance(item, dict) and item.get("body"):
                            face_map[str(item["body"])] = list(item.get("faces") or [])
        import trimesh

        bodies_out: List[Dict[str, Any]] = []
        for bn, (positions, prim_tris) in body_prims.items():
            mfaces = face_map.get(bn) or []
            # SolidCraft packs all faces of a body into 1 glTF primitive with separate vertices per B-Rep face;
            # split by connected vertex components so each B-Rep face matches its exact `model.faces` entry!
            face_groups: List[np.ndarray] = []
            for tris in prim_tris:
                if not len(tris):
                    continue
                if len(prim_tris) == 1 and len(mfaces) > 1:
                    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]], axis=0)
                    labels = trimesh.graph.connected_component_labels(e, node_count=len(positions))
                    tri_labels = labels[tris[:, 0]]
                    for cid in np.unique(tri_labels):
                        face_groups.append(tris[tri_labels == cid])
                else:
                    face_groups.append(tris)

            faces_out: List[Dict[str, Any]] = []
            paired: List[Tuple[Dict[str, Any], np.ndarray]] = []
            for tris in face_groups:
                if not mfaces or not len(tris):
                    paired.append(({}, tris))
                    continue
                tri_pts = positions[tris]
                best_f = mfaces[0]
                best_d = math.inf
                for mf in mfaces:
                    pt = mf.get("point") or mf.get("centroid")
                    if not isinstance(pt, (list, tuple)) or len(pt) != 3:
                        continue
                    p_arr = np.asarray(pt, dtype=float)
                    d = float(np.linalg.norm(trimesh.triangles.closest_point(tri_pts, np.broadcast_to(p_arr, (len(tri_pts), 3))) - p_arr, axis=1).min())
                    if d < best_d:
                        best_d = d
                        best_f = mf
                paired.append((best_f, tris))

            for mf, tris in paired:
                fname = str(mf.get("name") or "")
                fids = [int(m) for m in re.findall(r"F(\d+)", fname)]
                surf: Dict[str, Any] = {}
                if isinstance(mf.get("cylinder"), dict):
                    surf = {"type": "cylinder", "radius": mf["cylinder"].get("radius")}
                elif mf.get("plane_normal") is not None:
                    surf = {"type": "plane"}
                faces_out.append({
                    "name": fname,
                    "features": fids,
                    "surface": surf,
                    "triangles": tris.tolist(),
                })
            bodies_out.append({"name": bn, "positions": positions.tolist(), "faces": faces_out})

        doc = _document(part)
        feats_out = [
            {"id": f["id"], "name": f.get("name"), "inputs": _doc_feature_inputs(f)}
            for f in (doc.get("features") or [])
            if isinstance(f, dict) and isinstance(f.get("id"), int)
        ]
        out.write_text(json.dumps({"bodies": bodies_out, "features": feats_out}), encoding="utf-8")
    finally:
        glb.unlink(missing_ok=True)


def _export_snapshot(part: Path, out: Path) -> None:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    exe = resolve_solidcraft_exe()
    if _EXPORT_SNAPSHOT_SUPPORTED.get(exe) is False:
        _export_snapshot_via_model_faces(exe, part, out)
        return
    r = subprocess.run(
        [exe, "export-snapshot", str(part), "--out", str(out), "--tolerance", str(EXPORT_TOLERANCE_MM)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=EXPORT_TIMEOUT_S, check=False,
    )
    if r.returncode == 0 and out.is_file():
        _EXPORT_SNAPSHOT_SUPPORTED[exe] = True
        return
    err_low = ((r.stderr or "") + " " + (r.stdout or "")).lower()
    if "usage:" in err_low or "unrecognized" in err_low or "unknown command" in err_low:
        _EXPORT_SNAPSHOT_SUPPORTED[exe] = False
        _export_snapshot_via_model_faces(exe, part, out)
        return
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
        prefix = _part_prefix(part)
        for old in cache.glob(f"{prefix}_{'?' * 20}.*"):
            old.unlink(missing_ok=True)
        tmp = npz.with_name(f".{npz.stem}.{os.getpid()}.{time.time_ns()}.tmp.npz")
        try:
            np.savez_compressed(tmp, **arrays)
            _replace_with_retry(tmp, npz)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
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


def _load_body_tris(npz: Path, body_idx: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Load `(tris, owner, tri_min, tri_max)` with an LRU cache to avoid repeated `.npz` decompression."""
    mtime_ns = npz.stat().st_mtime_ns
    ckey = (str(npz), mtime_ns, body_idx)
    with _mesh_cache_lock:
        hit = _mesh_cache.get(ckey)
        if hit is not None:
            _mesh_cache.move_to_end(ckey)
            return hit
    with np.load(npz) as z:
        tris = z[f"v{body_idx}"][z[f"t{body_idx}"]].astype(float)
        owner = np.array(z[f"f{body_idx}"], copy=True)
    if len(tris):
        tri_min = tris.min(axis=1)
        tri_max = tris.max(axis=1)
    else:
        tri_min = np.zeros((0, 3), dtype=float)
        tri_max = np.zeros((0, 3), dtype=float)
    val = (tris, owner, tri_min, tri_max)
    with _mesh_cache_lock:
        _mesh_cache[ckey] = val
        _mesh_cache.move_to_end(ckey)
        while len(_mesh_cache) > _MESH_CACHE_MAX:
            _mesh_cache.popitem(last=False)
    return val


def _nearest_face(cache: Path, part: Path, body: str, points: Sequence[np.ndarray]) -> Optional[Dict[str, Any]]:
    import trimesh

    npz, meta_p = _index_paths(cache, part)
    meta = _safe_read_json(meta_p) or {}
    i = next((k for k, b in enumerate(meta.get("bodies") or []) if b.get("name") == body), None)
    if i is None:
        return None
    tris, owner, tri_min, tri_max = _load_body_tris(npz, i)
    if not len(tris):
        return None
    # Expanded AABB pre-filter: only evaluate exact closest_point on triangles within MAX_OFF_MM + 0.15 mm
    pad = MAX_OFF_MM + 0.15
    best_dist_val = math.inf
    best_cand_idx: Optional[np.ndarray] = None
    best_cand_d: Optional[np.ndarray] = None
    best_point: Optional[np.ndarray] = None
    for p in points:  # one per place the part sits in the assembly; the click is on the nearest
        mask = np.all((p >= (tri_min - pad)) & (p <= (tri_max + pad)), axis=1)
        cand_idx = np.flatnonzero(mask)
        if not len(cand_idx):
            continue
        sub_tris = tris[cand_idx]
        d = np.linalg.norm(trimesh.triangles.closest_point(sub_tris, np.broadcast_to(p, (len(sub_tris), 3))) - p, axis=1)
        dmin = float(d.min())
        if dmin < best_dist_val:
            best_dist_val = dmin
            best_cand_idx = cand_idx
            best_cand_d = d
            best_point = p
    if best_cand_idx is None or best_cand_d is None or best_point is None or best_dist_val > MAX_OFF_MM:
        return None
    local_min = int(best_cand_d.argmin())
    k = int(best_cand_idx[local_min])
    dk = float(best_cand_d[local_min])
    faces = meta["bodies"][i]["faces"]
    face = faces[owner[k]]
    # SolidCraft merges flush faces. The merged face keeps the first feature's name, or lists every feature that trimmed
    # it. Keep the ones whose own shape reaches the click, and look through the rest if none does.
    ids, shapes, sure = list(dict.fromkeys(face["features"])), meta.get("shapes") or {}, True
    local = best_point
    tol = max(0.12, dk + 0.02)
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
    near_tris = best_cand_idx[best_cand_d <= dk + 0.1]
    others = {n for f in np.unique(owner[near_tris]) for n in faces[f]["features"][:1]} - mine
    return {
        "face": face["name"],
        "surface": _size_text(face["surface"]),
        "features": features,
        "sure": sure,
        "also_near": [{"id": n, "name": meta["features"].get(str(n), {}).get("name")} for n in sorted(others)][:4],
        "off_by_mm": round(dk, 3),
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
        local: List[np.ndarray] = []
        for m in part["to_assembly"]:
            try:
                local.append((np.linalg.inv(m) @ world)[:3])
            except np.linalg.LinAlgError:
                continue
        if not local:
            return {**out, "state": "not_found", "reason": "Part has a singular assembly transform."}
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
