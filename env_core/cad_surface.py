"""Draws CAD the way a CAD program does: smooth faces with crisp edges between them.

SolidCraft's GLB export carries the true direction of the surface at every point, and keeps each CAD face apart from
its neighbors. So round faces shade smoothly at any mesh size, and the drawn edges are the model's real edges instead
of a guess from the angle between triangles.
"""
from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from env_core.live_viewer import _pack_q16_soa_gz_b64, _pack_u16_shuf_gz_b64, _u32_gz_b64

SMOOTH_DEG = 12.0  # neighbors closer than this meet smoothly, like a fillet and its flat
Surface = Tuple[np.ndarray, np.ndarray, np.ndarray]  # points, surface directions, triangles

_TYPES = {5126: "<f4", 5125: "<u4", 5123: "<u2", 5121: "u1"}


def read_glb(path: Path) -> Dict[str, Surface]:
    """Every body in a GLB, by name, placed as in the assembly, in mm."""
    raw = Path(path).read_bytes()
    if raw[:4] != b"glTF":
        raise ValueError(f"{path} is not a GLB file")
    n = struct.unpack("<I", raw[12:16])[0]
    doc, blob = json.loads(raw[20 : 20 + n]), raw[28 + n :]

    def values(i: int) -> np.ndarray:
        a = doc["accessors"][i]
        view, k = doc["bufferViews"][a["bufferView"]], {"VEC3": 3, "SCALAR": 1}[a["type"]]
        x = np.frombuffer(blob, _TYPES[a["componentType"]], a["count"] * k, view.get("byteOffset", 0) + a.get("byteOffset", 0))
        return x.reshape(-1, 3) if k == 3 else x

    out: Dict[str, Surface] = {}
    nodes = doc["nodes"]

    def walk(i: int, m: np.ndarray, top: bool) -> None:
        q = nodes[i]
        if not top:  # the top node only turns the model to Y-up meters
            m = m @ (np.array(q["matrix"], float).reshape(4, 4).T if "matrix" in q else _placed(q))
        if "mesh" in q:
            mesh = doc["meshes"][q["mesh"]]
            P, N, F, at = [], [], [], 0
            for pr in mesh["primitives"]:
                p = values(pr["attributes"]["POSITION"]).astype(np.float64)
                P.append(p @ m[:3, :3].T + m[:3, 3])
                N.append(values(pr["attributes"]["NORMAL"]).astype(np.float64) @ np.linalg.inv(m[:3, :3]))
                F.append(values(pr["indices"]).reshape(-1, 3).astype(np.int64) + at)
                at += len(p)
            f = np.concatenate(F)
            if np.linalg.det(m[:3, :3]) < 0:  # a mirrored copy turns its triangles inside out
                f = f[:, ::-1]
            v = np.concatenate(N)
            out[mesh.get("name") or q.get("name")] = (np.concatenate(P), v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12), f)
        for c in q.get("children", []):
            walk(c, m, False)

    for i in doc["scenes"][doc.get("scene", 0)]["nodes"]:
        walk(i, np.eye(4), True)
    return out


def _placed(q: Dict[str, Any]) -> np.ndarray:
    m = np.eye(4)
    if "rotation" in q:
        x, y, z, w = q["rotation"]
        m = trimesh.transformations.quaternion_matrix([w, x, y, z])
    m[:3, :3] = m[:3, :3] * np.array(q.get("scale", [1, 1, 1]), float)
    m[:3, 3] = q.get("translation", [0, 0, 0])
    return m


BODIES = "bodies.json"  # what SolidCraft says is in the file, written by the same run


def names(out: Path) -> List[str]:
    """Every body the last `export` into this folder found, drawn or not. Empty when it doesn't say."""
    try:
        return [str(b["name"]) for b in json.loads((Path(out) / BODIES).read_text(encoding="utf-8"))["bodies"] if b.get("name")]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def export(sc: Path, out: Path, *, chord: float, timeout: float = 900) -> Dict[str, Surface]:
    """All bodies of a SolidCraft file, or {} when this SolidCraft can't write them."""
    from env_core.stl_cache import find_solidcraft_cli

    cli = find_solidcraft_cli()
    if not cli:
        return {}
    glb = Path(out) / "surface.glb"
    try:
        done = subprocess.run([cli, "run", "--in", str(sc), "--out", str(glb), "--chord", f"{chord:g}", "--quiet", "--json-out", str(Path(out) / BODIES)], capture_output=True, timeout=timeout)
        return read_glb(glb) if done.returncode == 0 and glb.is_file() else {}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, struct.error):
        return {}


def solid(s: Surface) -> trimesh.Trimesh:
    """The same body as one closed mesh, for measuring."""
    m = trimesh.Trimesh(s[0], s[2], process=False)
    m.merge_vertices(digits_vertex=5)
    if not m.is_watertight:
        m = trimesh.Trimesh(s[0], s[2], process=False)
        m.merge_vertices(digits_vertex=3)
    return m


def edges(s: Surface) -> Tuple[np.ndarray, np.ndarray]:
    """Point pairs of the real CAD edges: (sharp, smooth). Smooth ones are where a fillet runs into a flat."""
    P, N, F = s
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    e, n = np.unique(e, axis=0, return_counts=True)
    rim = e[n == 1]  # the outline of each CAD face, because faces don't share points
    if not len(rim):
        return rim, rim
    at = np.unique(np.round(P, 4), axis=0, return_inverse=True)[1].reshape(-1)
    face = trimesh.graph.connected_component_labels(e, node_count=len(P))
    key = at[rim]
    turn = key[:, 0] > key[:, 1]
    rim = np.where(turn[:, None], rim[:, ::-1], rim)
    key = np.sort(key, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    rim, key = rim[order], key[order]
    first = np.r_[True, (key[1:] != key[:-1]).any(axis=1)]
    start = np.flatnonzero(first)
    size = np.diff(np.r_[start, len(rim)])
    a, b = rim[start], rim[np.minimum(start + 1, len(rim) - 1)]
    pair = size == 2
    flat = (np.einsum("ij,ij->i", N[a[:, 0]], N[b[:, 0]]) > np.cos(np.radians(SMOOTH_DEG))) & (np.einsum("ij,ij->i", N[a[:, 1]], N[b[:, 1]]) > np.cos(np.radians(SMOOTH_DEG)))
    seam = pair & flat & (face[a[:, 0]] == face[b[:, 0]])  # where a round face closes on itself. CAD programs don't draw it
    real = key[start][:, 0] != key[start][:, 1]
    return a[real & ~(pair & flat)], a[real & pair & flat & ~seam]


def _oct(n: np.ndarray) -> np.ndarray:
    """Directions as two 16-bit numbers each."""
    p = n / np.maximum(np.abs(n).sum(axis=1, keepdims=True), 1e-12)
    xy = p[:, :2].copy()
    low = p[:, 2] < 0
    xy[low] = (1 - np.abs(p[low][:, [1, 0]])) * np.where(p[low][:, :2] >= 0, 1.0, -1.0)
    return (np.rint(np.clip(xy, -1, 1) * 2047).astype(np.int32) + 2048).astype(np.uint16)


def pack(name: str, s: Surface, color: Sequence[float]) -> Dict[str, Any]:
    """One body for the 3D view."""
    P, N, F = s
    where, lo, span = _pack_q16_soa_gz_b64(P)
    ints = (lambda key, x: {f"{key}_u16_shuf_gz_b64": _pack_u16_shuf_gz_b64(x)}) if len(P) <= 65535 else (lambda key, x: {f"{key}_gz_b64": _u32_gz_b64(np.ascontiguousarray(x, np.uint32))})
    sharp, soft = edges(s)
    return {
        "name": str(name), "color_rgb": [float(c) for c in color[:3]], "alpha": 1.0, "show_edges": True, "edge_angle_deg": 35,
        "positions_q16_gz_b64": where, "pos_min": lo, "pos_span": span, **ints("indices", F.ravel()),
        "normals_oct_gz_b64": _pack_u16_shuf_gz_b64(_oct(N).T.ravel()), **ints("edges", sharp.ravel()), **ints("soft_edges", soft.ravel()),
    }


def scene(surfaces: Dict[str, Surface], colors: Optional[Dict[str, Sequence[float]]] = None, **head: Any) -> Dict[str, Any]:
    """A drawing of these bodies, in the shape live_viewer.build_cad_scene gives."""
    from env_core.live_viewer import _PALETTE_RGB, build_cad_scene

    out = build_cad_scene({}, **head)
    pick: List[Dict[str, Any]] = [pack(n, s, (colors or {}).get(n) or _PALETTE_RGB[i % len(_PALETTE_RGB)]) for i, (n, s) in enumerate(surfaces.items()) if len(s[2])]
    return {**out, "bodies": pick}


__all__ = ["Surface", "edges", "export", "pack", "read_glb", "scene", "solid"]
