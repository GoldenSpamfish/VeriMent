"""Ready-made ways to show a solved result, as 3D scenes for `env-results` and the workbench.

Rule: a 3D simulation is shown in 3D. `docs/DATAVIS.md` says which of these to use for which question.
`env-results --demo demo.html` writes a page with one of each, from made-up data.

    from env_core import results3d as r3, results_view

    hull = r3.body("Shell", verts, tris, fields=[r3.field("Pressure", pa, "Pa", "coolwarm", -80, 80)])
    sc = r3.scene("hover", "Hover", [hull], flow=r3.flow_lines(mesh, seeds, "U", "m/s", 0, 12),
                  note="What to look at, in one or two sentences.", readout=[{"label": "Lift", "value": 9.1, "unit": "N"}])
    results_view.write_view(project, "air", "Air round the drone", [sc], folder="analysis")

Lengths are in mm, Z is up. Solvers that work in metres pass `scale=1000`.
"""

from __future__ import annotations

import base64
import gzip
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from env_core.live_viewer import SCENE_SCHEMA, _f32_b64, _sanitize_id, _u32_b64, interpolate_to_vertices

GREY = (0.72, 0.75, 0.80)
STATES = {"Sticks": "#22a35a", "Slips": "#f08a24", "Lifts off": "#8b93a1", "Blocked": "#dc3c3d"}


def rgb(c: Any) -> List[float]:
    if isinstance(c, str):
        return [int(c.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    return [float(v) for v in c]


def field(name: str, values: Any, unit: str = "", cmap: str = "warm", vmin: Optional[float] = None, vmax: Optional[float] = None, limit: Optional[float] = None) -> Dict[str, Any]:
    """One number per vertex. Colormaps: warm for stress and heat on solid parts, viridis for other sizes, inferno for flat maps, coolwarm around zero, flow for moving air."""
    v = np.nan_to_num(np.asarray(values, float).ravel())
    out = {"name": name, "unit": unit, "cmap": cmap, "values_b64": _f32_b64(v),
           "vmin": float(np.min(v) if vmin is None else vmin), "vmax": float(np.max(v) if vmax is None else vmax)}
    return {**out, "limit": float(limit)} if limit is not None else out


def body(name: str, verts: Any, tris: Any, *, color: Any = GREY, alpha: float = 1.0, fields: Sequence[Dict[str, Any]] = (), disp: Any = None, bend: Optional[float] = None,
         edges: Optional[bool] = None, smooth: bool = True, result_alpha: float = 1.0) -> Dict[str, Any]:
    """A solid or a sheet. `disp` is the movement of each vertex in mm, drawn `bend` times larger (chosen for you if left out)."""
    v, t = np.asarray(verts, float).reshape(-1, 3), np.asarray(tris, int).reshape(-1, 3)
    if not len(v) or not len(t):
        raise ValueError(f"{name} has no surface to draw")
    b: Dict[str, Any] = {"name": name, "color_rgb": rgb(color), "alpha": float(alpha), "positions_b64": _f32_b64(v), "indices_b64": _u32_b64(t.ravel()),
                         "show_edges": bool(alpha >= 0.5 and not len(fields)) if edges is None else edges, "edge_angle_deg": 32}
    if smooth:
        n = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
        vn = np.zeros_like(v)
        for k in range(3):
            np.add.at(vn, t[:, k], n)
        b["normals_b64"] = _f32_b64(vn / np.maximum(np.linalg.norm(vn, axis=1), 1e-12)[:, None])
    if len(fields):
        for f in fields:
            if len(f["values_b64"]) * 3 // 4 // 4 not in (len(v), len(v) + 1):
                raise ValueError(f"{name}: {f['name']} needs one value for each of the {len(v)} vertices")
        b["result_fields"] = list(fields)
        b["result_alpha"] = float(result_alpha)
    if disp is not None:
        d = np.asarray(disp, float).reshape(-1, 3)
        span, top = float(np.ptp(v, axis=0).max()), float(np.linalg.norm(d, axis=1).max())
        b["disp_b64"] = _f32_b64(d)
        b["default_disp_scale"] = float(bend if bend is not None else 0.08 * span / max(top, 1e-12))
    return b


def slim(verts: Any, tris: Any, most: int = 60000, **values: Any) -> Tuple[Any, ...]:
    """Fewer triangles with the same shape (quadric, never a grid), and the values carried over. -> verts, tris, {name: values}"""
    import pyvista as pv

    v, t = np.asarray(verts, float).reshape(-1, 3), np.asarray(tris, int).reshape(-1, 3)
    m = pv.PolyData(v, np.c_[np.full(len(t), 3), t].ravel()).clean().triangulate()
    if m.n_cells > most:
        m = m.decimate(1 - most / m.n_cells)
    p = np.asarray(m.points)
    return p, m.faces.reshape(-1, 4)[:, 1:], {k: _carry(v, np.asarray(a, float), p) for k, a in values.items()}


def _carry(src: np.ndarray, a: np.ndarray, dst: np.ndarray) -> np.ndarray:
    return np.stack([interpolate_to_vertices(src, a[:, i], dst) for i in range(a.shape[1])], 1) if a.ndim == 2 else interpolate_to_vertices(src, a, dst)


def from_vtk(mesh: Any, scale: float = 1.0, arrays: Sequence[str] = (), mirror: str = "") -> Tuple[np.ndarray, np.ndarray, Dict[str, np.ndarray]]:
    """Surface of a pyvista mesh -> verts, tris, {array: one value per vertex}. `mirror="y"` completes a half model."""
    import pyvista as pv

    s = (mesh if isinstance(mesh, pv.PolyData) else mesh.extract_surface(algorithm="dataset_surface")).triangulate()
    if any(a in s.cell_data and a not in s.point_data for a in arrays):
        s = s.cell_data_to_point_data()
    v, t, a = np.asarray(s.points) * scale, s.faces.reshape(-1, 4)[:, 1:], {k: np.asarray(s.point_data[k]) for k in arrays}
    if mirror:
        ax = "xyz".index(mirror)
        w = v.copy()
        w[:, ax] *= -1
        flip = {k: (q * np.where(np.arange(3) == ax, -1, 1) if q.ndim == 2 else q) for k, q in a.items()}
        v, t, a = np.r_[v, w], np.r_[t, t[:, ::-1] + len(v)], {k: np.r_[q, flip[k]] for k, q in a.items()}
    return v, t, a


def flow_lines(mesh: Any, seeds: Any, vector: str = "U", unit: str = "m/s", vmin: float = 0.0, vmax: float = 1.0, *, name: str = "Air speed", scale: float = 1000.0, mirror: str = "",
               both_ways: bool = True, longest: float = 2.0, points: int = 90, cmap: str = "flow", slowest: float = 0.0, within: Any = None, shortest: float = 0.0, width: Optional[float] = None) -> Dict[str, Any]:
    """Paths of the air through a solved volume, with streaks that run along them at the solved speed.

    A few well placed paths read better than many: 10 to 20 for each stream. `width` is the streaks' radius in mm, `shortest` drops stubs.
    `seeds` are start points in the mesh's own unit, `longest` the longest path in it. `within` ((lo), (hi)) cuts the paths to a box.
    """
    import pyvista as pv

    m = mesh if vector in mesh.point_data else mesh.cell_data_to_point_data()
    m = m.copy(deep=False)
    m.set_active_vectors(vector)
    s = m.streamlines_from_source(pv.PolyData(np.asarray(seeds, float)), vectors=vector, integration_direction="both" if both_ways else "forward", max_length=longest, max_steps=4000,
                                  terminal_speed=max(slowest, 1e-9), initial_step_length=0.3, compute_vorticity=False)
    out, at, cells = [], 0, np.asarray(s.lines)
    P, W = np.asarray(s.points), np.asarray(s.point_data[vector])
    U = np.linalg.norm(W, axis=1)
    pieces: List[np.ndarray] = []
    while at < len(cells):
        ids = cells[at + 1 : at + 1 + cells[at]]
        at += cells[at] + 1
        if len(ids) < 2:
            continue
        # What was followed upstream from a start point comes out backwards: turned round here, or its streaks would run against the air.
        if np.einsum("ij,ij->", np.diff(P[ids], axis=0), W[ids][1:] + W[ids][:-1]) < 0:
            ids = ids[::-1]
        pieces.append(ids)
    ends = {tuple(np.round(P[i[-1]], 9)): k for k, i in enumerate(pieces)}
    for k, ids in enumerate(pieces):  # the way to a start point and the way on from it are one path
        if not len(ids):
            continue
        j = ends.get(tuple(np.round(P[ids[0]], 9)))
        if j is not None and j != k and len(pieces[j]):
            pieces[k], pieces[j] = np.r_[pieces[j], ids[1:]], ids[:0]
    for ids in pieces:
        p, q = P[ids], U[ids]
        if within is not None and len(p):  # the longest stretch inside the box: a path that leaves and comes back is not joined up
            ok = np.all((p >= np.asarray(within[0])) & (p <= np.asarray(within[1])), 1)
            runs = np.split(np.arange(len(p)), np.flatnonzero(np.diff(ok.astype(int))) + 1)
            keep = max((r for r in runs if ok[r[0]]), key=len, default=np.arange(0))
            p, q = p[keep], q[keep]
        if len(p) < 4:
            continue
        along = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
        if along[-1] <= shortest:
            continue
        g = np.linspace(0, along[-1], min(points, max(8, len(p))))
        p, q = np.stack([np.interp(g, along, p[:, k]) for k in range(3)], 1), np.interp(g, along, q)
        for sg in (1, -1) if mirror else (1,):
            w = p * scale
            if sg < 0:
                w[:, "xyz".index(mirror)] *= -1
            out.append({"points_b64": _f32_b64(w), "scalars_b64": _f32_b64(q), "vmin": vmin, "vmax": vmax, "cmap": cmap})
    return {"lines": out, "legend": {"name": name, "unit": unit, "vmin": vmin, "vmax": vmax, "cmap": cmap, **({"width": width} if width else {})}}


def cut(mesh: Any, name: str, axis: str, at: float, array: str, label: str, unit: str, vmin: float, vmax: float, *, cmap: str = "flow", scale: float = 1000.0, mirror: str = "",
        box: Any = None, across: int = 130, factor: float = 1.0) -> Dict[str, Any]:
    """A flat cut through a solved volume, standing in the 3D scene at its true place.

    `axis` ("x", "y" or "z") and `at`, in the mesh's unit, say where. `box` ((lo), (hi)) limits it. `across` is the number of points along its longer side.
    """
    import pyvista as pv

    k = "xyz".index(axis)
    i, j = [q for q in range(3) if q != k]
    lo, hi = (np.asarray(mesh.bounds)[0::2], np.asarray(mesh.bounds)[1::2]) if box is None else (np.asarray(box[0], float), np.asarray(box[1], float))
    h = max(hi[i] - lo[i], hi[j] - lo[j]) / across
    P, Q = np.meshgrid(np.arange(lo[i], hi[i] + h / 2, h), np.arange(lo[j], hi[j] + h / 2, h))
    p = np.full((P.size, 3), float(at))
    p[:, i], p[:, j] = P.ravel(), Q.ravel()
    s = pv.PolyData(p).sample(mesh)
    q = np.asarray(s.point_data[array], float)
    q = (np.linalg.norm(q, axis=1) if q.ndim == 2 else q) * factor
    ok = np.asarray(s.point_data["vtkValidPointMask"]).astype(bool)
    m = P.shape[1]
    c = (np.arange(P.shape[0] - 1)[:, None] * m + np.arange(m - 1)).ravel()
    t = np.r_[np.c_[c, c + 1, c + m], np.c_[c + 1, c + m + 1, c + m]]
    t = t[ok[t].all(1)]
    use, inv = np.unique(t, return_inverse=True)
    v, t, q = p[use] * scale, inv.reshape(-1, 3), q[use]
    if mirror:
        w = v.copy()
        w[:, "xyz".index(mirror)] *= -1
        v, t, q = np.r_[v, w], np.r_[t, t + len(v)], np.r_[q, q]
    return body(name, v, t, fields=[field(label, q, unit, cmap, vmin, vmax)], smooth=False, edges=False)


def pattern(name: str, theta_deg: Any, phi_deg: Any, db: Any, *, floor: float = -20.0, top: Optional[float] = None, size: float = 120.0, center: Any = (0, 0, 0), label: str = "Gain", unit: str = "dBi",
            cmap: str = "viridis", limit_low: Optional[float] = None, alpha: float = 1.0) -> Dict[str, Any]:
    """How strong an antenna, speaker or light is in every direction: the further out, the stronger. `db[theta][phi]`."""
    g = np.asarray(db, float)
    ph = np.r_[np.asarray(phi_deg, float), phi_deg[0] + 360.0]
    g = np.c_[g, g[:, :1]]
    hi = float(np.nanmax(g) if top is None else top)
    r = size * np.clip((g - floor) / (hi - floor), 0.02, None)
    T, F = np.meshgrid(np.radians(theta_deg), np.radians(ph), indexing="ij")
    v = np.stack([r * np.sin(T) * np.cos(F), r * np.sin(T) * np.sin(F), r * np.cos(T)], -1).reshape(-1, 3) + np.asarray(center, float)
    n, m = g.shape
    i = (np.arange(n - 1)[:, None] * m + np.arange(m - 1)).ravel()
    t = np.r_[np.c_[i, i + m, i + 1], np.c_[i + 1, i + m, i + m + 1]]
    return body(name, v, t, fields=[field(label, g.ravel(), unit, cmap, floor if limit_low is None else limit_low, hi)], edges=False, result_alpha=alpha)


def tiles(name: str, xs: Any, ys: Any, values: Any, z: float, label: str, unit: str, vmin: float, vmax: float, *, cmap: str = "inferno", limit: Optional[float] = None) -> Dict[str, Any]:
    """A map over a flat part, such as the temperature of a board, laid on the part at height z. NaN is left out."""
    a = np.asarray(values, float)
    ok = np.isfinite(a)
    X, Y = np.meshgrid(xs, ys) if np.ndim(xs) == 1 else (np.asarray(xs, float), np.asarray(ys, float))
    n, m = a.shape
    i = (np.arange(n - 1)[:, None] * m + np.arange(m - 1)).ravel()
    q = ok.ravel()
    t = np.r_[np.c_[i, i + 1, i + m], np.c_[i + 1, i + m + 1, i + m]]
    t = t[q[t].all(1)]
    use, inv = np.unique(t, return_inverse=True)
    v = np.c_[X.ravel(), Y.ravel(), np.full(a.size, float(z))][use]
    return body(name, v, inv.reshape(-1, 3), fields=[field(label, a.ravel()[use], unit, cmap, vmin, vmax, limit)], edges=False, smooth=False)


def modes(name: str, verts: Any, tris: Any, shapes: Any, *, reach: float = 0.06, label: str = "Movement") -> Dict[str, Any]:
    """One body with several movement shapes, such as the vibrations of a frame. Give `scene(cases=...)` one card for each.

    `shapes` is [shape][vertex][xyz]. Each is scaled to its own largest movement, drawn `reach` times the part's length.
    Parts that swing together go into one call, or the scaling differs between them.
    """
    s = np.asarray(shapes, float)
    v = np.asarray(verts, float).reshape(-1, 3)
    if s.ndim != 3 or s.shape[1:] != v.shape:
        raise ValueError(f"{name}: shapes must be [shape][vertex][xyz] for {len(v)} vertices")
    s = s / np.maximum(np.linalg.norm(s, axis=2).max(1), 1e-30)[:, None, None]
    b = body(name, v, tris, fields=[field(label, np.linalg.norm(s[0], axis=1), "", "motion", 0, 1)], edges=False)
    b["cases_gz_b64"] = [base64.b64encode(gzip.compress(np.round(q * 127).astype(np.int8).tobytes(), 9, mtime=0)).decode() for q in s]
    b["default_disp_scale"] = float(reach * np.ptp(v, axis=0).max())
    return b


def crease(verts: Any, tris: Any) -> Tuple[np.ndarray, np.ndarray]:
    """Points shared only between triangles that face the same way, so that edges of small parts stay sharp."""
    v, t = np.asarray(verts, float).reshape(-1, 3), np.asarray(tris, int).reshape(-1, 3)
    n = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    k = np.round(n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None] * 3).astype(int)
    key = np.c_[t.ravel(), np.repeat(k, 3, axis=0)]
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return v[t.ravel()[first]], inv.reshape(-1, 3)


def _sheet(v: np.ndarray, t: np.ndarray, thick: float, step: float = 1.6) -> Tuple[np.ndarray, np.ndarray]:
    """A board's body with evenly spread points on both faces, so that a field on it looks smooth."""
    from scipy.spatial import Delaunay
    from shapely import contains_xy
    from shapely.geometry import Polygon
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union

    up = t[(v[t][:, :, 2] > -1e-6).all(1)]
    face = unary_union([Polygon(q).buffer(1e-4) for q in v[up][:, :, :2]])
    rings = [r for g in map(orient, getattr(face, "geoms", [face])) for r in (g.exterior, *g.interiors)]  # walls must face out
    edge = [np.array([r.interpolate(d).coords[0] for d in np.linspace(0, r.length, max(9, int(r.length / step * 1.6)), endpoint=False)]) for r in rings]
    x0, y0, x1, y1 = face.bounds
    G = np.stack(np.meshgrid(np.arange(x0, x1, step), np.arange(y0, y1, step)), -1).reshape(-1, 2)
    p = np.concatenate([*edge, G[contains_xy(face.buffer(-0.45 * step), G[:, 0], G[:, 1])]])
    f = Delaunay(p).simplices
    c = p[f].mean(1)
    f = f[contains_xy(face, c[:, 0], c[:, 1])]
    a = p[f]
    turn = np.cross(np.c_[a[:, 1] - a[:, 0], np.zeros(len(a))], np.c_[a[:, 2] - a[:, 0], np.zeros(len(a))])[:, 2] < 0
    f[turn] = f[turn][:, ::-1]
    n = len(p)
    V, T, at = [np.c_[p, np.zeros(n)], np.c_[p, np.full(n, -thick)]], [f, f[:, ::-1] + n], 2 * n
    for e in edge:
        m = len(e)
        i = np.arange(m)
        k = (i + 1) % m
        V += [np.c_[e, np.zeros(m)], np.c_[e, np.full(m, -thick)]]
        T += [np.c_[i, i + m, k] + at, np.c_[k, i + m, k + m] + at]
        at += 2 * m
    return np.concatenate(V), np.concatenate(T)


def board(project: Any, pcb: str, maps: Dict[str, Any], label_unit: str, vmin: float, vmax: float, *, move: Any = (0, 0, 0), cmap: str = "warm", limit: Optional[float] = None, own: Optional[Dict[str, Dict[str, float]]] = None,
          most: int = 120, print_text: bool = True) -> List[Dict[str, Any]]:
    """A circuit board as it will look, each part in its real shape, colored by what was solved for it: heat, voltage drop, power.

    `pcb` is the path of the .kicad_pcb from the project folder. `maps` is {state: f(xy, side)}: values at points [n, 2] on the "top" or "bottom".
    A part gets the highest value under it, or its own from `own` {state: {"Q11": 82.0}}. `move` shifts KiCad's place to the project's, top face at z = move[2].
    `most` is the number of triangles kept for a small part. Big parts are bodies of their own, so a click names them.
    """
    import json

    from cad_adapters.kicad import board_model

    d = json.loads(board_model.load(project, {"id": "board", "board": pcb}))
    sc, thick, shift = d["scene"], float(d["thick"]), np.asarray(move, float)
    un = lambda x, t: np.frombuffer(gzip.decompress(base64.b64decode(x)), t)
    side_of = lambda z: np.where(z > -thick / 2, "top", "bottom")

    def at(f: Any, v: np.ndarray, side: np.ndarray) -> np.ndarray:
        out = np.zeros(len(v))
        for s in ("top", "bottom"):
            if (side == s).any():
                out[side == s] = np.asarray(f(v[side == s][:, :2] + shift[:2], s), float)
        return out

    out: List[Dict[str, Any]] = []
    fields = lambda q: [field(n, v, label_unit, cmap, vmin, vmax, limit) for n, v in q.items()]
    for b in sc["bodies"]:
        v, t = un(b["positions_gz_b64"], "<f4").reshape(-1, 3).astype(float), un(b["indices_gz_b64"], "<u4").reshape(-1, 3)
        if b["name"] == "Board":
            v, t = _sheet(v, t, thick)
            out.append({**body("Board", v + shift, t, fields=fields({n: at(f, v, side_of(v[:, 2])) for n, f in maps.items()}), edges=False), "result_shade": 0.62})  # darker, so the parts stand out
        elif b["name"].startswith("Pads") or (print_text and b["name"].startswith("Print")):
            out.append({**body(b["name"], v + shift, t, color=b["color_rgb"], edges=False, smooth=False), "flat": True})
    shapes = {}
    for k, q in sc["shapes"].items():
        v, t = un(q["pos"], "<f4").reshape(-1, 3).astype(float), un(q["tri"], "<u4").reshape(-1, 3)
        small = float(np.prod(np.sort(np.ptp(v, axis=0))[1:])) < 5
        room = most if small else 2500
        if len(t) > room:
            v, t, _ = slim(v, t, room)
        shapes[k] = (*crease(v, t), small)
    bundle: Dict[str, List[Any]] = {}
    for ref, k, m in sc["parts"]:
        v, t, small = shapes[k]
        M = np.asarray(m, float).reshape(3, 4)
        w = v @ M[:, :3].T + M[:, 3]
        if np.linalg.det(M[:, :3]) < 0:
            t = t[:, ::-1]
        side = "top" if w[:, 2].mean() > -thick / 2 else "bottom"
        lo, hi = w.min(0), w.max(0)
        g = np.stack(np.meshgrid(np.linspace(lo[0], hi[0], 4), np.linspace(lo[1], hi[1], 4)), -1).reshape(-1, 2) + shift[:2]
        vals = {n: float((own or {}).get(n, {}).get(ref, np.nanmax(np.asarray(f(g, side), float)))) for n, f in maps.items()}
        bundle.setdefault(f"Small parts, {side}" if small else ref, []).append((w + shift, t, vals))
    for name, q in bundle.items():
        n = np.r_[0, np.cumsum([len(a) for a, _, _ in q])]
        v, t = np.concatenate([a for a, _, _ in q]), np.concatenate([b + n[i] for i, (_, b, _) in enumerate(q)])
        out.append(body(name, v, t, fields=fields({k: np.concatenate([np.full(len(a), c[k]) for a, _, c in q]) for k in maps}), edges=not name.startswith("Small")))
    return out


def states(name: str, verts: Any, tris: Any, state: Sequence[str], colors: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Faces colored by what they do, such as sticking, slipping or lifting off. `state` has one word per triangle. -> bodies, key"""
    c = {**STATES, **(colors or {})}
    t, s = np.asarray(tris, int).reshape(-1, 3), np.asarray(state)
    seen = [k for k in c if (s == k).any()]
    return [body(f"{name}: {k}", verts, t[s == k], color=c[k], edges=False, smooth=False) for k in seen], [{"color": c[k] if isinstance(c[k], str) else "#888", "label": k} for k in seen]


def peaks(points: Any, values: Any, unit: str, *, most: int = 4, apart: float = 8.0, limit: Optional[float] = None) -> List[Dict[str, Any]]:
    """Numbered pins on the highest spots, each at least `apart` from the next."""
    p, v = np.asarray(points, float).reshape(-1, 3), np.asarray(values, float).ravel()
    out: List[Dict[str, Any]] = []
    for i in np.argsort(-v):
        if len(out) == most:
            break
        if all(np.linalg.norm(p[i] - q["xyz"]) >= apart for q in out):
            out.append({"id": f"peak_{len(out) + 1}", "xyz": p[i].tolist(), "label": f"{len(out) + 1}: {v[i]:.3g} {unit}".strip(), "severity": "critical" if limit is not None and v[i] > limit else "info"})
    return out


def scene(sid: str, title: str, bodies: Sequence[Dict[str, Any]], *, short: str = "", note: str = "", readout: Sequence[Dict[str, Any]] = (), flow: Optional[Dict[str, Any]] = None, pins: Sequence[Dict[str, Any]] = (),
          group: str = "", swing: bool = False, toggles: Sequence[Dict[str, Any]] = (), key: Sequence[Dict[str, str]] = (), more: Sequence[Dict[str, Any]] = (), cases: Sequence[Dict[str, Any]] = (), marks: Optional[Dict[str, Sequence[Tuple[float, str]]]] = None,
          view: Any = None, zoom: float = 1.0, kind: str = "result") -> Dict[str, Any]:
    """One 3D result with its words.

    `toggles` are tick boxes: {"label": "Shell", "bodies": ["Shell"], "on": True}, or {"label": "Air", "flow": True}.
    `group`: scenes of one group keep the same view when you switch, for before and after. Give them the same color range.
    `more`: text beside the model, each {title, text, list, table: {head, rows}, image, alt, chart, fold}.
    `cases`: a card for each shape of `modes()`: {"big": "43 Hz", "title": "Shakes the camera", "text": "...", "x": 43, "size": 0.2}. A chart marks the chosen `x`.
    `size` is the real largest movement in mm, for a cause you name in `note`. With it the scale reads in mm and the slider says how many times larger than real it is drawn. Always give it.
    `marks`: values that mean something on a scale, {"Stress": [(31, "breaks between layers"), (37, "breaks along them")]}. Every stress gets the strength of its material, from a data sheet.
    `view`: the direction to look from, such as (1, -1, 0.6). `zoom` above 1 starts closer, for long thin parts.
    """
    out: Dict[str, Any] = {"schema": SCENE_SCHEMA, "scene_id": _sanitize_id(sid, "result"), "title": title, "kind": kind, "units": "mm", "up_axis": "Z", "default_layer": "both", "caption": note,
                           "bodies": list(bodies), "setup": {}, "result_overlays": {"streamlines": flow["lines"] if flow else [], "hotspots": list(pins)}, "readout": list(readout)}
    for k, v in (("short", short), ("note", note), ("group", group), ("swing", swing), ("toggles", list(toggles)), ("key", list(key)), ("more", list(more)), ("cases", list(cases)), ("marks", {k: [[float(a), b] for a, b in v] for k, v in (marks or {}).items()}), ("flow", flow and flow["legend"]), ("view_zoom", zoom if zoom != 1 else None), ("default_view_dir", view and [float(q) for q in view])):
        if v:
            out[k] = v
    return out


def chart(x: str, y: str, series: Iterable[Tuple[str, Any, Any]], *, title: str = "", log_x: bool = False, log_y: bool = False, band: Optional[Tuple[float, float, str]] = None,
          limits: Sequence[Tuple[float, str]] = (), marks: Sequence[Tuple[float, float, str]] = ()) -> Dict[str, Any]:
    """A line chart for what really has one input: a fan's working point, a frequency response, a trade-off with its good range (`band`).

    `series` is [(name, xs, ys)], at most four. `limits` are lines across, `marks` named points such as where two curves meet.
    """
    s = [{"name": n, "x": np.round(np.asarray(a, float), 6).tolist(), "y": np.round(np.asarray(b, float), 6).tolist()} for n, a, b in series]
    if not 1 <= len(s) <= 4 or any(len(q["x"]) != len(q["y"]) or len(q["x"]) < 2 for q in s):
        raise ValueError("A chart takes one to four series, each with as many y as x values")
    return {"title": title, "chart": {"x": x, "y": y, "series": s, "log_x": log_x, "log_y": log_y, "band": list(band) if band else None, "limits": [list(q) for q in limits], "marks": [list(q) for q in marks]}}


def meet(x: Any, a: Any, b: Any) -> Tuple[float, float]:
    """Where two curves over the same x cross, such as a fan's curve and what the duct resists."""
    x, a, b = (np.asarray(q, float) for q in (x, a, b))
    d = a - b
    i = np.flatnonzero(np.sign(d[:-1]) != np.sign(d[1:]))
    if not len(i):
        raise ValueError("The curves don't cross in this range")
    i = int(i[0])
    u = d[i] / (d[i] - d[i + 1])
    return float(x[i] + u * (x[i + 1] - x[i])), float(a[i] + u * (a[i + 1] - a[i]))


def demo() -> List[Dict[str, Any]]:
    """One of each, from made-up shapes and numbers."""
    import pyvista as pv
    import trimesh

    beam = trimesh.creation.box([120, 14, 6]).subdivide_to_size(3)
    v, t = np.asarray(beam.vertices), np.asarray(beam.faces)
    u = (v[:, 0] + 60) / 120
    stress = 42 * (1 - u) * np.abs(v[:, 2]) / 3
    sag = np.c_[np.zeros(len(v)), np.zeros(len(v)), -0.4 * u**2 * (3 - u) / 2]
    first = np.c_[np.zeros(len(v)), np.zeros(len(v)), np.sin(np.pi * u) * u]
    f = np.linspace(5, 120, 200)
    ends = dict(group="beam", view=(0.5, -1, 0.5))
    out = [
        scene("stress", "Stress and bending", [body("Beam", v, t, fields=[field("Stress", stress, "MPa", vmin=0, vmax=42, limit=38), field("Bending", -sag[:, 2], "mm", "viridis")], disp=sag)], pins=peaks(v, stress, "MPa", limit=38, apart=20), note="Stress with its highest spots numbered, and bending drawn much larger than it is.", readout=[{"label": "Highest stress", "value": 42.0, "unit": "MPa", "limit": 38.0}], **ends),
        scene("after", "The same after a change", [body("Beam", v, t, fields=[field("Stress", stress * 0.7, "MPa", vmin=0, vmax=42, limit=38)], disp=sag * 0.7)], note="Same view and same colors as before, so the two can be compared by switching.", readout=[{"label": "Highest stress", "value": 29.4, "unit": "MPa", "limit": 38.0}], **ends),
        scene("shape", "Vibrations", [modes("Beam", v, t, [first, np.roll(first, 1, axis=1), np.c_[np.zeros(len(v)), np.zeros(len(v)), np.sin(2 * np.pi * u)]])], swing=True, note="Pick a vibration. Gray stays still, red moves most.",
              cases=[{"big": "53 Hz", "title": "Free end up and down", "text": "Shakes a tool at the end strongly", "x": 53}, {"big": "78 Hz", "title": "Free end sideways", "text": "Mild", "x": 78}, {"big": "104 Hz", "title": "Both halves against each other", "text": "The end stands still", "x": 104}],
              more=[chart("Frequency, Hz", "Movement, µm/N", [("Before", f, 3 / np.hypot(1 - (f / 53) ** 2, 0.06 * f / 53)), ("After", f, 2 / np.hypot(1 - (f / 78) ** 2, 0.06 * f / 78))], title="How strongly it answers", log_y=True, limits=[(20, "visible")])]),
    ]
    g = pv.ImageData(dimensions=(61, 41, 31), spacing=(4, 4, 4), origin=(-120, -80, -60))
    p = np.asarray(g.points)
    d = np.linalg.norm(p, axis=1)
    R = 25.0
    k = np.where(d > R, (R / np.maximum(d, R)) ** 3, 0)
    U = 10 * np.stack([1 + k / 2 - 1.5 * k * (p[:, 0] / np.maximum(d, 1)) ** 2, -1.5 * k * p[:, 0] * p[:, 1] / np.maximum(d, 1) ** 2, -1.5 * k * p[:, 0] * p[:, 2] / np.maximum(d, 1) ** 2], 1)
    U[d < R] = 0
    g["U"] = U
    ball = trimesh.creation.icosphere(4, R)
    c = np.asarray(ball.vertices)[:, 0] / R
    sy, sz = np.meshgrid(np.linspace(-45, 45, 7), np.linspace(-45, 45, 7))
    fan = np.linspace(0, 10, 60)
    q0 = meet(fan, 90 * (1 - (fan / 10) ** 2), 2.2 * fan**2)
    out.append(scene("flow", "Flow round a ball", [body("Ball", ball.vertices, ball.faces, fields=[field("Pressure", 60 * (1 - 2.25 * (1 - c**2)), "Pa", "coolwarm", -75, 75)]), cut(g, "Cut", "z", 0.0, "U", "Speed in the cut", "m/s", 0, 15, scale=1)],
                     flow=flow_lines(g, np.c_[np.full(49, -118.0), sy.ravel(), sz.ravel()], "U", "m/s", 0, 15, scale=1, longest=400, both_ways=False), toggles=[{"label": "Cut", "bodies": ["Cut"], "on": False}], view=(0.3, -1, 0.5),
                     note="Streaks run at the solved speed. A cut can be added, in the same colors.", more=[chart("Air, l/s", "Pressure, Pa", [("Fan", fan, 90 * (1 - (fan / 10) ** 2)), ("Duct", fan, 2.2 * fan**2)], title="Where the fan works", marks=[(*q0, "Works here")])]))
    th, ph = np.arange(0, 181, 6.0), np.arange(0, 360, 6.0)
    G = 20 * np.log10(np.abs(np.sin(np.radians(th)))[:, None] * np.ones(len(ph)) + 0.02) + 2
    out.append(scene("pattern", "Strength in every direction", [pattern("Antenna", th, ph, G, size=80), body("Rod", *(lambda m: (m.vertices, m.faces))(trimesh.creation.cylinder(1.5, 60)))], note="Further out means stronger."))
    xs, ys = np.linspace(-40, 40, 81), np.linspace(-20, 20, 41)
    X, Y = np.meshgrid(xs, ys)
    board = trimesh.creation.box([80, 40, 1.6])
    out.append(scene("heat", "Heat of a board", [body("Board", board.vertices, board.faces, color="#2f6b46", smooth=False), tiles("Top side", xs, ys, 40 + 50 * np.exp(-((X - 12) ** 2 + Y**2) / 120), 0.85, "Temperature", "°C", 40, 95, limit=85)], note="The map lies on the part itself."))
    pad = trimesh.creation.box([40, 40, 4]).subdivide_to_size(3)
    m = np.asarray(pad.triangles_center)
    hit = np.hypot(m[:, 0], m[:, 1])
    bs, key = states("Foot", pad.vertices, pad.faces, np.where(hit < 9, "Sticks", np.where(hit < 16, "Slips", "Lifts off")))
    return out + [scene("contact", "What a contact does", bs, key=key, note="Each spot colored by what it does under load.")]
