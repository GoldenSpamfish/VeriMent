"""Do the parts a screw clamps really touch? Measured on the assembly's own surfaces, one screw at a time.

Lines run beside each screw, inside the ring its head presses on. Along them, any empty space between the head and the
last part held is a gap. If every line shows it, the head or a part is not seated."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np

SCREW = re.compile(r"^(Bolt|Screw)_", re.I)


def shape(points: np.ndarray) -> Dict[str, Any]:
    """A screw's axis from head to tip, its shank and head radius, and where the head's underside sits."""
    mid = points.mean(axis=0)
    lo, hi = points.min(axis=0), points.max(axis=0)
    size = hi - lo
    k = int(np.argmax(size))
    a = np.zeros(3)
    a[k] = 1.0
    if size[k] < 1.15 * np.sort(size)[-2]:  # lies at an angle, so use its own longest direction
        a = np.linalg.svd(points - mid, full_matrices=False)[2][0]
    u = np.cross(a, [1.0, 0, 0] if abs(a[0]) < 0.9 else [0, 1.0, 0])
    u /= np.linalg.norm(u)
    v = np.cross(a, u)
    t = points @ a
    q = np.column_stack([points @ u, points @ v])
    c = (q.min(axis=0) + q.max(axis=0)) / 2
    r = np.linalg.norm(q - c, axis=1)
    head = float(r.max())
    wide = t[r > 0.8 * head]
    if wide.mean() > (t.min() + t.max()) / 2:  # head at the far end: turn the axis round
        a, t, wide = -a, -t, -wide
        u = -u
        c = np.array([-c[0], c[1]])
    seat = float(wide.max())
    past = r[t > seat + 0.6]
    return dict(axis=a, u=u, v=v, center=c, head=head, shank=float(past.max()) if len(past) else head, seat=seat, tip=float(t.max()))


def crossings(tri: np.ndarray, o: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Where the line o + s*d meets these triangles."""
    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    p = np.cross(d, e2)
    det = (e1 * p).sum(1)
    ok = np.abs(det) > 1e-12
    e1, e2, p, det, a = e1[ok], e2[ok], p[ok], det[ok], tri[ok, 0]
    s = o - a
    x = (s * p).sum(1) / det
    q = np.cross(s, e1)
    y = (q @ d) / det
    hit = (x >= 0) & (y >= 0) & (x + y <= 1)
    return np.unique(np.round((e2 * q).sum(1)[hit] / det[hit], 4))


def screw(name: str, points: np.ndarray, parts: Mapping[str, np.ndarray], boxes: Mapping[str, Tuple[np.ndarray, np.ndarray]], lines: int = 12) -> Dict[str, Any]:
    s = shape(points)
    lo, hi = points.min(axis=0) - 0.5, points.max(axis=0) + 0.5
    near = [n for n, (a, b) in boxes.items() if n != name and not SCREW.match(n) and (a <= hi).all() and (b >= lo).all()]
    r = s["shank"] + 0.75 * max(s["head"] - s["shank"], 0.4)
    best: List[Tuple[float, str, str, float]] = []
    seen: List[List[Tuple[float, str, str, float]]] = []
    for w in np.linspace(0, 2 * np.pi, lines, endpoint=False) + 0.13:
        o = s["u"] * (s["center"][0] + r * np.cos(w)) + s["v"] * (s["center"][1] + r * np.sin(w))
        solid: List[Tuple[float, float, str]] = []
        for n in near:
            x = crossings(parts[n], o, s["axis"])
            if len(x) % 2 == 0:
                solid += [(float(x[i]), float(x[i + 1]), n) for i in range(0, len(x), 2)]
        solid = sorted(q for q in solid if q[1] > s["seat"] - 0.3 and q[0] < s["tip"])
        if not solid:
            continue
        at, who, gaps = s["seat"], "the head", []
        for a, b, n in solid:
            if a > at + 1e-3 and n != who:
                gaps.append((a - at, who, n, at))
            if b > at:
                at, who = b, n
        seen.append(gaps)
    if not seen:
        return {"screw": name, "state": "nothing", "gaps": []}
    for pair in {(g[1], g[2]) for gs in seen for g in gs}:
        mine = [next((g for g in gs if (g[1], g[2]) == pair), None) for gs in seen]
        if all(mine):
            best.append(min(mine))  # type: ignore[type-var]
    return {"screw": name, "state": "ok", "gaps": [{"mm": round(g, 3), "after": a, "before": b} for g, a, b, _ in best]}


def check(surfaces: Mapping[str, Sequence[Any]], limit: float = 0.25, reach: float = 5.0) -> Dict[str, Any]:
    """`surfaces` is what `cad_surface.export` gives. Gaps over `limit` and up to `reach` millimetres are reported."""
    pts = {n: np.asarray(s[0], float) for n, s in surfaces.items()}
    tri = {n: pts[n][np.asarray(s[2], int)] for n, s in surfaces.items() if len(s[2])}
    boxes = {n: (p.min(axis=0), p.max(axis=0)) for n, p in pts.items() if n in tri}
    rows = [screw(n, pts[n], tri, boxes) for n in sorted(tri) if SCREW.match(n)]
    loose = [{"screw": r["screw"], **g} for r in rows for g in r["gaps"] if limit < g["mm"] <= reach]
    return {"screws": len(rows), "measured": sum(r["state"] == "ok" for r in rows), "loose": sorted(loose, key=lambda g: -g["mm"]), "nothing": [r["screw"] for r in rows if r["state"] == "nothing"]}
