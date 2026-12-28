"""Draws CAD the way a CAD program does: smooth faces with crisp edges between them.

SolidCraft's GLB export carries the true direction of the surface at every point, and keeps each CAD face apart from
its neighbors. So round faces shade smoothly at any mesh size, and the drawn edges are the model's real edges instead
of a guess from the angle between triangles.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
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
    if not len(F):
        empty = np.zeros((0, 2), dtype=np.int64)
        return empty, empty
    e0 = np.concatenate((F[:, 0], F[:, 1], F[:, 2])).astype(np.int64, copy=False)
    e1 = np.concatenate((F[:, 1], F[:, 2], F[:, 0])).astype(np.int64, copy=False)
    lo = np.minimum(e0, e1)
    hi = np.maximum(e0, e1)
    stride = max(int(hi.max()) + 1, len(P) + 1)
    if stride < (1 << 31):
        packed = lo * stride + hi
        u_packed, n = np.unique(packed, return_counts=True)
        rim_mask = n == 1
        if not rim_mask.any():
            empty = np.zeros((0, 2), dtype=np.int64)
            return empty, empty
        u0, u1 = np.divmod(u_packed, stride)
        e = np.empty((len(u_packed), 2), dtype=np.int64)
        e[:, 0] = u0
        e[:, 1] = u1
        rim = e[rim_mask]
    else:
        e_raw = np.column_stack((lo, hi))
        e, n = np.unique(e_raw, axis=0, return_counts=True)
        rim = e[n == 1]
        if not len(rim):
            return rim, rim
    # Deduplicate only vertices that actually appear on rim edges via contiguous void view (normalizing -0.0 -> +0.0)
    rim_verts, rim_inv = np.unique(rim, return_inverse=True)
    Pr = np.ascontiguousarray(np.round(P[rim_verts], 4) + 0.0, dtype=np.float64)
    _, at_rim = np.unique(Pr.view(np.dtype((np.void, Pr.dtype.itemsize * 3))).ravel(), return_inverse=True)
    face = trimesh.graph.connected_component_labels(e, node_count=len(P))
    key = at_rim[rim_inv.reshape(-1, 2)]
    turn = key[:, 0] > key[:, 1]
    rim = np.where(turn[:, None], rim[:, ::-1], rim)
    k0 = np.minimum(key[:, 0], key[:, 1]).astype(np.int64, copy=False)
    k1 = np.maximum(key[:, 0], key[:, 1]).astype(np.int64, copy=False)
    k_stride = int(at_rim.max()) + 1 if len(at_rim) else 1
    if k_stride < (1 << 31):
        k_packed = k0 * k_stride + k1
        order = np.argsort(k_packed, kind="stable")
        rim = rim[order]
        k_sorted = k_packed[order]
        k0_s = k0[order]
        k1_s = k1[order]
        first = np.r_[True, k_sorted[1:] != k_sorted[:-1]]
    else:
        order = np.lexsort((k1, k0))
        rim = rim[order]
        k0_s = k0[order]
        k1_s = k1[order]
        first = np.r_[True, (k0_s[1:] != k0_s[:-1]) | (k1_s[1:] != k1_s[:-1])]
    start = np.flatnonzero(first)
    size = np.diff(np.r_[start, len(rim)])
    a, b = rim[start], rim[np.minimum(start + 1, len(rim) - 1)]
    pair = size == 2
    cos_thr = np.cos(np.radians(SMOOTH_DEG))
    flat = (np.einsum("ij,ij->i", N[a[:, 0]], N[b[:, 0]]) > cos_thr) & (np.einsum("ij,ij->i", N[a[:, 1]], N[b[:, 1]]) > cos_thr)
    seam = pair & flat & (face[a[:, 0]] == face[b[:, 0]])  # where a round face closes on itself. CAD programs don't draw it
    real = k0_s[start] != k1_s[start]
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


def surface_fingerprint(s: Surface, color: Optional[Sequence[float]] = None) -> str:
    """Fast content hash for a smooth CAD surface `(P, N, F)` (and optional RGB color)."""
    P, N, F = s
    h = hashlib.blake2b(digest_size=10)
    rgb = [float(c) for c in color[:3]] if color is not None else []
    h.update(f"surf:{len(P)}:{len(F)}:{rgb}".encode("ascii"))
    if len(P):
        h.update(np.ascontiguousarray(P, dtype=np.float32))
        h.update(np.ascontiguousarray(N, dtype=np.float32))
    if len(F):
        h.update(np.ascontiguousarray(F, dtype=np.uint32))
    return h.hexdigest()


def scene(
    surfaces: Dict[str, Surface],
    colors: Optional[Dict[str, Sequence[float]]] = None,
    *,
    body_pack_cache: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
    fingerprints: Optional[Dict[str, str]] = None,
    **head: Any,
) -> Dict[str, Any]:
    """A drawing of these bodies, in the shape live_viewer.build_cad_scene gives."""
    from env_core.live_viewer import _PALETTE_RGB, build_cad_scene

    out = build_cad_scene({}, **head)
    ordered: Dict[int, Dict[str, Any]] = {}
    pending: List[Tuple[int, str, Surface, Sequence[float], Optional[str]]] = []

    for i, (n, s) in enumerate(surfaces.items()):
        if not len(s[2]):
            continue
        rgb = (colors or {}).get(n) or _PALETTE_RGB[i % len(_PALETTE_RGB)]
        ckey = None
        if body_pack_cache is not None:
            if fingerprints is not None and n in fingerprints:
                ckey = f"{fingerprints[n]}:{[float(c) for c in rgb[:3]]}"
            else:
                ckey = surface_fingerprint(s, rgb)
            cached = body_pack_cache.get(str(n))
            if cached and cached[0] == ckey:
                ordered[i] = dict(cached[1])
                continue
        pending.append((i, str(n), s, rgb, ckey))

    if len(pending) >= 3:
        max_workers = min(8, os.cpu_count() or 4, len(pending))
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            packed_list = list(ex.map(lambda it: (it[0], it[1], it[4], pack(it[1], it[2], it[3])), pending))
    else:
        packed_list = [(it[0], it[1], it[4], pack(it[1], it[2], it[3])) for it in pending]

    for slot, bname, ckey, b_dict in packed_list:
        ordered[slot] = b_dict
        if body_pack_cache is not None and ckey is not None:
            body_pack_cache[bname] = (ckey, dict(b_dict))

    pick: List[Dict[str, Any]] = [ordered[k] for k in sorted(ordered)]
    return {**out, "bodies": pick}


__all__ = ["Surface", "edges", "export", "pack", "read_glb", "scene", "solid", "surface_fingerprint"]
