"""Draws CAD the way a CAD program does: smooth faces with crisp edges between them.

SolidCraft's GLB export carries the true direction of the surface at every point, and keeps each CAD face apart from
its neighbors. So round faces shade smoothly at any mesh size, and the drawn edges are the model's real edges instead
of a guess from the angle between triangles.
"""
from __future__ import annotations

import json
import logging
import os
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

from env_core.live_viewer import _pack_q16_soa_gz_b64, _pack_u16_shuf_gz_b64, _u32_gz_b64

_LOG = logging.getLogger(__name__)

SMOOTH_DEG = 12.0  # neighbors closer than this meet smoothly, like a fillet and its flat
Surface = Tuple[np.ndarray, np.ndarray, np.ndarray]  # points, surface directions, triangles

_TYPES = {5126: "<f4", 5125: "<u4", 5123: "<u2", 5121: "u1"}
_COUNTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def read_glb(path: Path) -> Dict[str, Surface]:
    """Every body in a GLB, by name, placed as in the assembly, in mm."""
    raw = Path(path).read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError(f"{path} is not a GLB file")
    n = struct.unpack("<I", raw[12:16])[0]
    if 20 + n > len(raw):
        raise ValueError(f"{path} has truncated JSON chunk")
    doc = json.loads(raw[20 : 20 + n])
    bin_off = 20 + n
    if bin_off + 8 <= len(raw):
        bin_len, bin_type = struct.unpack("<II", raw[bin_off : bin_off + 8])
        if bin_type != 0x004E4942:  # 'BIN\0'
            raise ValueError(f"{path} has unexpected secondary chunk type 0x{bin_type:08x}")
        blob = raw[bin_off + 8 : bin_off + 8 + bin_len]
    else:
        blob = b""

    def values(i: int) -> np.ndarray:
        a = doc["accessors"][i]
        view = doc["bufferViews"][a["bufferView"]]
        k = _COUNTS[a["type"]]
        dtype = np.dtype(_TYPES[a["componentType"]])
        count = int(a["count"])
        offset = int(view.get("byteOffset", 0)) + int(a.get("byteOffset", 0))
        stride = int(view.get("byteStride") or 0)
        elem_bytes = k * dtype.itemsize
        if stride and stride > elem_bytes:
            if count == 0:
                return np.zeros((0, k) if k > 1 else (0,), dtype=dtype)
            raw_slice = np.frombuffer(blob, dtype=np.uint8, count=(count - 1) * stride + elem_bytes, offset=offset)
            strided = np.lib.stride_tricks.as_strided(raw_slice, shape=(count, elem_bytes), strides=(stride, 1))
            x = np.ascontiguousarray(strided).view(dtype).reshape(count, k)
            return x if k > 1 else x.reshape(-1)
        x = np.frombuffer(blob, dtype, count * k, offset)
        return x.reshape(-1, k) if k > 1 else x

    out: Dict[str, Surface] = {}
    nodes = doc.get("nodes") or []

    def _unique_name(raw_name: Optional[str], node_idx: int) -> str:
        base = str(raw_name or f"body_{node_idx}").strip() or f"body_{node_idx}"
        if base not in out:
            return base
        suffix = 2
        while f"{base}_{suffix}" in out:
            suffix += 1
        return f"{base}_{suffix}"

    def walk(i: int, m: np.ndarray, top: bool) -> None:
        q = nodes[i]
        if not top:  # the top node only turns the model to Y-up meters
            m = m @ (np.array(q["matrix"], float).reshape(4, 4).T if "matrix" in q else _placed(q))
        if "mesh" in q:
            mesh = doc["meshes"][q["mesh"]]
            P, N, F, at = [], [], [], 0
            inv_rot = np.linalg.inv(m[:3, :3])
            for pr in mesh.get("primitives") or []:
                attrs = pr.get("attributes") or {}
                if "POSITION" not in attrs:
                    continue
                p = values(attrs["POSITION"]).astype(np.float64)
                if len(p) == 0:
                    continue
                P.append(p @ m[:3, :3].T + m[:3, 3])
                if "NORMAL" in attrs:
                    N.append(values(attrs["NORMAL"]).astype(np.float64) @ inv_rot)
                else:
                    N.append(np.zeros_like(p))
                if "indices" in pr:
                    F.append(values(pr["indices"]).reshape(-1, 3).astype(np.int64) + at)
                else:
                    tri_n = (len(p) // 3) * 3
                    F.append(np.arange(tri_n, dtype=np.int64).reshape(-1, 3) + at)
                at += len(p)
            if P and F:
                f = np.concatenate(F)
                if len(f):
                    if np.linalg.det(m[:3, :3]) < 0:  # a mirrored copy turns its triangles inside out
                        f = f[:, ::-1]
                    v = np.concatenate(N)
                    name = _unique_name(q.get("name") or mesh.get("name"), i)
                    out[name] = (
                        np.concatenate(P),
                        v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12),
                        f,
                    )
        for c in q.get("children", []):
            walk(c, m, False)

    scenes = doc.get("scenes") or []
    if scenes:
        for i in scenes[doc.get("scene", 0)].get("nodes", []):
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


def export(sc: Path, out: Path, *, chord: float, timeout: float = 900) -> Dict[str, Surface]:
    """All bodies of a SolidCraft file, or {} when this SolidCraft can't write them."""
    from env_core.stl_cache import find_solidcraft_cli

    cli = find_solidcraft_cli()
    if not cli:
        return {}
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".surface_", suffix=".glb", dir=str(out_dir))
    os.close(fd)
    glb = Path(tmp_name)
    try:
        done = subprocess.run(
            [cli, "run", "--in", str(sc), "--out", str(glb), "--chord", f"{chord:g}", "--quiet"],
            capture_output=True,
            timeout=timeout,
        )
        if done.returncode != 0:
            err = (done.stderr or b"").decode("utf-8", errors="replace").strip()
            _LOG.debug("solidcraft GLB export failed for %s (rc=%s): %s", sc, done.returncode, err[:300])
            return {}
        return read_glb(glb) if glb.is_file() else {}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, struct.error) as exc:
        _LOG.debug("cad_surface.export failed for %s: %s", sc, exc)
        return {}
    finally:
        try:
            glb.unlink(missing_ok=True)
        except OSError:
            pass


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
