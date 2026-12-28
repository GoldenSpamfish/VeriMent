"""What stands in the way: of a tool on a screw, of a part going in, and of a plug being pulled through.

Everything here answers with *which bodies* are in the way, never with yes or no. That is what makes it fast enough
to iterate on: the geometry is measured once, and after that trying another build order, another tool or another
worker is a set lookup. When a body changes, only that body is measured again.

A tool is a list of cylinders in its own frame: z runs out of the screw head, x points along the handle. The checker
and the 3D view use the same list, so what you see is what was checked.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

Vec = Sequence[float]
FINE, COARSE = 1.0, 4.0  # mm between surface points: near the screw's axis, and further out
NEAR = 16.0  # mm from the axis where the fine points are used
PIXEL = 0.6  # mm, for parts sliding in
AXES = {"+x": (1, 0, 0), "-x": (-1, 0, 0), "+y": (0, 1, 0), "-y": (0, -1, 0), "+z": (0, 0, 1), "-z": (0, 0, -1)}


def frame(z: Vec) -> np.ndarray:
    """Rows x, y, z of a right-handed frame with z along the given direction."""
    w = np.asarray(z, float)
    w = w / np.linalg.norm(w)
    u = np.cross([1.0, 0, 0] if abs(w[0]) < 0.8 else [0, 1.0, 0], w)
    u /= np.linalg.norm(u)
    return np.array([u, np.cross(w, u), w])


def fingerprint(tri: np.ndarray) -> str:
    return hashlib.sha256(np.round(tri, 2).astype("<f4").tobytes()).hexdigest()[:16]


def _spread(tri: np.ndarray, step: float, flat: Optional[np.ndarray] = None) -> np.ndarray:
    """Points over the triangles, at most `step` apart (measured in `flat` when given)."""
    if not len(tri):
        return np.zeros((0, 3))
    f = tri if flat is None else flat
    edge = np.linalg.norm(f - np.roll(f, 1, 1), axis=2)  # edge[i] ends at corner i and starts at the one before
    long = edge.argmax(axis=1)
    k = np.ceil(edge.max(axis=1) / step).astype(int).clip(1, 1200)
    # A long, thin triangle needs only as many rows as it is high. Cut the same way both ways, a slot's wall would take a million points
    high = np.linalg.norm(np.cross(f[:, 1] - f[:, 0], f[:, 2] - f[:, 0]), axis=1) / np.maximum(edge.max(axis=1), 1e-9) if f.shape[2] == 3 else np.abs(np.linalg.det(np.stack([f[:, 1] - f[:, 0], f[:, 2] - f[:, 0]], axis=1))) / np.maximum(edge.max(axis=1), 1e-9)
    rows = np.ceil(high / step).astype(int).clip(1, 1200)
    thin = 2 * rows < k
    grow = np.unique(np.ceil(1.15 ** np.arange(52)).astype(int).clip(1, 1200))  # few sizes, so many triangles share one grid
    k[thin], rows[thin] = grow[np.searchsorted(grow, k[thin])], grow[np.searchsorted(grow, rows[thin])]
    tri = np.take_along_axis(tri, ((long[:, None] + np.array([2, 0, 1])) % 3)[:, :, None], 1)  # the longest edge first
    out = []
    for m, r in np.unique(np.column_stack([k, np.where(thin, rows, 0)]), axis=0):
        if r:
            i, j = np.meshgrid(np.arange(m + 1) / m, np.arange(r + 1) / r, indexing="ij")
            a, b = (i * (1 - j)).ravel().astype(np.float32), j.ravel().astype(np.float32)
        else:
            i, j = np.meshgrid(np.arange(m + 1), np.arange(m + 1), indexing="ij")
            ok = i + j <= m
            a, b = (i[ok] / m).astype(np.float32), (j[ok] / m).astype(np.float32)
        t = tri[(k == m) & (np.where(thin, rows, 0) == r)]
        n = max(1, 3_000_000 // len(a))
        for s in range(0, len(t), n):
            q = t[s:s + n].astype(np.float32)
            out.append((q[:, 0, None] * (1 - a - b)[None, :, None] + q[:, 1, None] * a[None, :, None] + q[:, 2, None] * b[None, :, None]).reshape(-1, 3))
    return np.concatenate(out)


def cloud(tri: np.ndarray, step: float) -> np.ndarray:
    """The surface as points about `step` apart, thinned so dense meshes don't cost more."""
    p = _spread(tri, step * 0.8)
    if not len(p):
        return p.astype(np.float32)
    c = np.floor(p / (step * 0.6)).astype(np.int64)
    c -= c.min(axis=0)
    s = c.max(axis=0) + 1
    _, i = np.unique((c[:, 0] * s[1] + c[:, 1]) * s[2] + c[:, 2], return_index=True)
    return p[i].astype(np.float32)


# --- Tools on screws ------------------------------------------------------------------------------------------------

OUT = 8.0  # mm a tool backs off along its own shaft to let go of the screw


def _rods(tool: Mapping[str, Any], travel: float) -> List[Tuple[np.ndarray, np.ndarray, float]]:
    """Everywhere the tool goes: down with the screw, which starts proud by its own length, and off again along its own shaft.

    The 3D view moves the tool the same way, so nothing it draws is left unchecked. A rod along the screw just gets longer.
    A leaning shaft or a side handle sweeps sideways as it comes down, so it is tested at several heights."""
    rods = [(np.asarray(r["from"], float), np.asarray(r["to"], float), float(r["dia"]) / 2) for r in tool["shape"]]
    own = rods[0][1] - rods[0][0]
    own = own / np.linalg.norm(own) if own[2] > 0 else np.array([0.0, 0, 1])
    out = []
    for a, b, r in rods:
        d = b - a
        n = np.linalg.norm(d)
        lean = float(np.hypot(d[0], d[1]) / n) if n else 1.0
        if n and np.linalg.norm(np.cross(d / n, own)) < 1e-6:  # slides off along itself
            a, b = (a, b + own * OUT) if d @ own >= 0 else (a + own * OUT, b)
            backs: Tuple[float, ...] = (0.0,)
        else:
            backs = (0.0, OUT)
        if lean < 1e-6:
            low, high = (a, b) if b[2] >= a[2] else (b, a)
            out += [(low + own * q, high + own * q + [0, 0, travel], r) for q in backs]
            continue
        steps = math.ceil(travel * lean / r) if travel else 0
        for h in np.linspace(0.0, travel, steps + 1) if steps else (0.0,):
            out += [(a + own * q + [0, 0, h], b + own * q + [0, 0, h], r) for q in (backs if h in (0.0, travel) else (0.0,))]
    return out


class Blocks:
    """All bodies' surface points, sorted into cubes so the ones near a line are found without looking at the rest."""

    def __init__(self, clouds: Sequence[np.ndarray], side: float) -> None:
        self.p = np.concatenate([c for c in clouds]) if clouds else np.zeros((0, 3), np.float32)
        self.b = np.repeat(np.arange(len(clouds)), [len(c) for c in clouds])
        if not len(self.p):
            self.at = np.zeros((0, 3))
            self.start = np.zeros(1, int)
            return
        c = np.floor(self.p / side).astype(np.int64)
        c -= c.min(axis=0)
        n = c.max(axis=0) + 1
        key = (c[:, 0] * n[1] + c[:, 1]) * n[2] + c[:, 2]
        o = np.argsort(key, kind="stable")
        self.p, self.b, key = self.p[o], self.b[o], key[o]
        cut = np.flatnonzero(np.diff(key)) + 1
        self.start = np.concatenate([[0], cut, [len(key)]])
        self.at = (np.floor(self.p[self.start[:-1]] / side) + 0.5) * side
        self.r = side * math.sqrt(3) / 2

    def near(self, at: np.ndarray, z: np.ndarray, low: float, high: float, radius: float) -> Tuple[np.ndarray, np.ndarray]:
        if not len(self.at):
            return self.p, self.b
        d = self.at - at
        h = d @ z
        far = np.linalg.norm(d - h[:, None] * z, axis=1)
        w = np.flatnonzero((h > low - self.r) & (h < high + self.r) & (far < radius + self.r))
        if not len(w):
            return self.p[:0], self.b[:0]
        i = np.concatenate([np.arange(self.start[k], self.start[k + 1]) for k in w])
        return self.p[i], self.b[i]


def _touch(a: np.ndarray, b: np.ndarray, r: float, turns: int, height: np.ndarray, rho: np.ndarray, th: np.ndarray, body: np.ndarray, count: int) -> np.ndarray:
    """Which bodies one cylinder of a tool touches, for each handle direction."""
    grid = np.zeros((turns, count), bool)
    z0, z1 = sorted((a[2], b[2]))
    ra, rb = abs(a[0]), abs(b[0])
    on = ra + rb == 0
    pad = 0.0 if on else r
    i, j = np.searchsorted(height, np.asarray([z0 - pad, z1 + pad], np.float32))
    m = i + np.flatnonzero(rho[i:j] < max(ra, rb) + r)
    if not len(m):
        return grid
    if on:  # on the axis: the handle's direction makes no difference
        grid[:, body[m]] = True
        return grid
    d = b - a
    n = float(d @ d)

    def close(m: np.ndarray, turn: np.ndarray | float) -> np.ndarray:
        x = rho[m] * np.cos(turn) - a[0]
        y = rho[m] * np.sin(turn)
        z = height[m] - a[2]
        s = (x * d[0] + z * d[2]) / n
        return (s >= 0) & (s <= 1) & ((x - s * d[0]) ** 2 + y ** 2 + (z - s * d[2]) ** 2 < r * r)

    m = m[close(m, 0.0) | (rho[m] < r)]  # a point is closest when the handle points straight at it
    if not len(m):
        return grid
    part = 2 * math.pi / turns
    first = np.floor(th[m] / part)
    for side in (0, 1):
        left = np.arange(len(m))
        for k in range(turns // 2 + 1):
            at = first[left] + (1 + k if side else -k)
            ok = close(m[left], th[m[left]] - at * part)
            grid[at[ok].astype(int) % turns, body[m[left][ok]]] = True
            left = left[ok | (rho[m[left]] < r)]
            if not len(left):
                break
    return grid


def tool_room(at: Vec, axis: Vec, travel: float, tools: Mapping[str, Mapping[str, Any]], fine: Blocks, coarse: Blocks, skip: Iterable[int] = ()) -> Dict[str, List[Dict[int, int]]]:
    """For each tool on one screw: which bodies are in the way, as a bit for each handle direction.

    Two answers: at the start, with the screw still sticking out, and at the end, with it seated."""
    o, f = np.asarray(at, float), frame(axis)
    parts = []
    for blocks, low, high, wide in ((fine, 0.0, 130.0, NEAR), (coarse, -60.0, 520.0, 420.0)):
        p, b = blocks.near(o, f[2], low, high, wide)
        q = ((p - o) @ f.T).astype(np.float32)
        r = np.hypot(q[:, 0], q[:, 1])
        keep = (q[:, 2] > 0.4) & (q[:, 2] < high) & (r < wide) if blocks is fine else (q[:, 2] > low) & (q[:, 2] < high) & (r < wide) & ((r > NEAR - 1) | (q[:, 2] > 125))
        parts.append((q[keep], r[keep], b[keep]))
    q, rho, body = (np.concatenate([x[i] for x in parts]) for i in range(3))
    gone = list(skip)
    if gone:
        k = ~np.isin(body, gone)
        q, rho, body = q[k], rho[k], body[k]
    o2 = np.argsort(q[:, 2])
    q, rho, body = q[o2], rho[o2], body[o2]
    height = q[:, 2]
    th = np.arctan2(q[:, 1], q[:, 0])
    count = int(body.max()) + 1 if len(body) else 0
    out: Dict[str, List[Dict[int, int]]] = {}
    seen: Dict[Any, Any] = {}  # many tools share a bit or a grip
    for name, tool in tools.items():
        turns = int(tool["turns"])
        both = []
        for far in ((travel, 0.0) if travel else (0.0,)):
            grid = np.zeros((turns, count), bool)
            for a, b, r in _rods(tool, far):
                key = (turns, tuple(a), tuple(b), r)
                if key not in seen:
                    seen[key] = _touch(a, b, r, turns, height, rho, th, body, count)
                grid |= seen[key]
            hit = np.flatnonzero(grid.any(axis=0))
            both.append({int(j): int(sum(1 << k for k in np.flatnonzero(grid[:, j]))) for j in hit})
        out[name] = both if len(both) == 2 else both * 2
    return out


def lack(at: Vec, axis: Vec, travel: float, tool: Mapping[str, Any], points: np.ndarray) -> Tuple[float, bool]:
    """How many mm of extra room this tool needs here with its handle turned the best way, and whether it runs straight into something."""
    q = (points - np.asarray(at, float)) @ frame(axis).T
    q = q[(q[:, 2] > 0.4)]
    best = (math.inf, False)
    for k in range(int(tool["turns"])):
        t = 2 * math.pi * k / tool["turns"]
        x = np.stack([q[:, 0] * math.cos(t) + q[:, 1] * math.sin(t), -q[:, 0] * math.sin(t) + q[:, 1] * math.cos(t), q[:, 2]], 1)
        worst = (0.0, False)
        for a, b, r in _rods(tool, travel):
            d = b - a
            v = x - a
            h = (v @ d) / float(d @ d)
            on = (h >= 0) & (h <= 1)
            if on.any():
                near = float(np.linalg.norm(v[on] - h[on, None] * d, axis=1).min())
                worst = max(worst, (r - near, near < 0.35 * r))
        best = min(best, worst)
    return max(0.0, round(best[0], 1)), best[1]


def way(masks: Iterable[int], turns: int, arc: float = 0.0) -> Optional[int]:
    """The handle direction with the most room when these bodies are in place, or None. A handle that swings needs `arc` degrees clear."""
    m = 0
    for x in masks:
        m |= x
    free = [not (m >> k) & 1 for k in range(turns)]
    if all(free):
        return 0
    best = (0, 0)
    run = 0
    for k in range(2 * turns):
        run = run + 1 if free[k % turns] else 0
        if min(run, turns) > best[0]:
            best = (min(run, turns), k)
    need = max(1, math.ceil(arc * turns / 360.0))
    return None if best[0] < need else (best[1] - best[0] // 2) % turns


# --- Parts sliding in -----------------------------------------------------------------------------------------------

class Shade:
    """One body seen along a direction: the lowest and highest point in each pixel."""

    def __init__(self, tri: np.ndarray, f: np.ndarray) -> None:
        p = tri @ f.T
        n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        keep = np.abs(n[:, 2]) > 1e-3 * np.maximum(np.linalg.norm(n, axis=1), 1e-12)  # faces along the motion only slide
        p = p[keep]
        x = _spread(p, PIXEL * 0.7, p[:, :, :2])
        self.empty = not len(x)
        if self.empty:
            return
        c = np.floor(x[:, :2] / PIXEL).astype(np.int64)
        self.o = c.min(axis=0)
        c -= self.o
        self.s = tuple(c.max(axis=0) + 1)
        i = c[:, 0] * self.s[1] + c[:, 1]
        self.lo = np.full(self.s[0] * self.s[1], np.inf, np.float32)
        self.hi = np.full(self.s[0] * self.s[1], -np.inf, np.float32)
        np.minimum.at(self.lo, i, x[:, 2].astype(np.float32))
        np.maximum.at(self.hi, i, x[:, 2].astype(np.float32))
        self.lo, self.hi = self.lo.reshape(self.s), self.hi.reshape(self.s)
        self.top, self.low = float(self.hi.max()), float(self.lo.min())


def catches(a: Shade, b: Shade, up: bool, slack: float = 0.6) -> float:
    """Does b stop a from leaving along the direction (up) or against it? A snug fit or a touching face does not count.

    Returns how wide the catch is in mm, or 0. A narrow one is a lip that tilting the part may clear."""
    if a.empty or b.empty or (b.top <= a.low + slack if up else b.low >= a.top - slack):
        return 0.0
    x0, y0 = np.maximum(a.o, b.o)
    x1, y1 = np.minimum(a.o + a.s, b.o + b.s)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return 0.0
    s = (slice(x0 - a.o[0], x1 - a.o[0]), slice(y0 - a.o[1], y1 - a.o[1]))
    t = (slice(x0 - b.o[0], x1 - b.o[0]), slice(y0 - b.o[1], y1 - b.o[1]))
    m = (b.hi[t] > a.lo[s] + slack) if up else (b.lo[t] < a.hi[s] - slack)
    if not m.any():
        return 0.0
    # the overlap must be wider than about 1.2 mm both ways, or every pin would be stuck in its own hole
    if not (m[1:-1, 1:-1] & m[:-2, 1:-1] & m[2:, 1:-1] & m[1:-1, :-2] & m[1:-1, 2:]).any():
        return 0.0
    from scipy.ndimage import distance_transform_edt

    return float(round(2 * distance_transform_edt(np.pad(m, 1)).max() * PIXEL, 1))


def _within(p: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """The triangles that reach into a box, with big ones cut down first, so a table top costs no more than the part on it."""
    size = 1.5 * max(float((hi - lo)[:2].max()), 10.0)
    for _ in range(12):
        p = p[(p.max(axis=1) > lo).all(axis=1) & (p.min(axis=1) < hi).all(axis=1)]
        big = np.linalg.norm((p - np.roll(p, 1, 1))[:, :, :2], axis=2).max(axis=1) > size
        if not big.any():
            break
        a, b, c = p[big, 0], p[big, 1], p[big, 2]
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        p = np.concatenate([p[~big], *(np.stack(x, 1) for x in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)))])
    return p


def slide(a: np.ndarray, others: Mapping[str, np.ndarray], shift: Vec, d: Vec, far: float, first: bool = False) -> Tuple[Dict[str, float], float]:
    """Move a body from `shift` along a direction for `far` mm. What it hits, how wide each catch is, and how far it gets.
    With `first` it stops at the first thing it hits."""
    f = frame(d)
    s = Shade(a + np.asarray(shift, float), f)
    if s.empty:
        return {}, far
    out: Dict[str, float] = {}
    free = far
    from scipy.ndimage import distance_transform_edt

    lo = np.array([*(s.o * PIXEL), s.low])
    hi = np.array([*((s.o + s.s) * PIXEL), s.top + min(far, 2000)])
    for n, t in others.items():
        p = _within(t @ f.T, lo, hi)
        if not len(p):
            continue
        q = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        p = p[np.abs(q[:, 2]) > 1e-3 * np.maximum(np.linalg.norm(q, axis=1), 1e-12)]
        x = _spread(p, PIXEL * 0.7, p[:, :, :2])
        if not len(x):
            continue
        c = np.floor(x[:, :2] / PIXEL).astype(np.int64) - s.o
        ok = (c >= 0).all(axis=1) & (c < s.s).all(axis=1)
        c, z = c[ok], x[ok, 2]
        low, top = s.lo[c[:, 0], c[:, 1]], s.hi[c[:, 0], c[:, 1]]
        hit = (z > low + 0.6) & (z < top + far - 0.6) & np.isfinite(low)
        if not hit.any():
            continue
        m = np.zeros((s.s[0] + 2, s.s[1] + 2), bool)
        m[c[hit, 0] + 1, c[hit, 1] + 1] = True
        w = distance_transform_edt(m)
        if w.max() < 2:
            continue
        out[n] = float(round(2 * w.max() * PIXEL, 1))
        if first:
            return out, 0.0
        core = w[c[hit, 0] + 1, c[hit, 1] + 1] >= 2
        free = min(free, max(0.0, float((z[hit] - top[hit])[core].min())))
    return out, free


# --- Screws ---------------------------------------------------------------------------------------------------------

def screw(tri: np.ndarray) -> Optional[Dict[str, Any]]:
    """Axis, head and size of a screw-like body, read from its shape. None if it isn't round about an axis."""
    v = np.unique(np.round(tri.reshape(-1, 3), 3), axis=0)
    if len(v) < 12:
        return None
    c = (v.max(axis=0) + v.min(axis=0)) / 2
    best = None
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])  # a turned part's faces point along its axis or square to it
    turned = np.linalg.eigh((n / np.maximum(np.linalg.norm(n, axis=1), 1e-9)[:, None]).T @ n)[1].T
    for ax in list(np.eye(3)) + list(turned) + list(np.linalg.eigh(np.cov(v.T))[1].T):
        for d in (v @ frame(ax)[:2].T,):
            m = (d.max(axis=0) + d.min(axis=0)) / 2
            r = np.hypot(*(d - m).T)
            if best is None or r.max() < best[0] - 1e-3:
                best = (float(r.max()), np.asarray(ax, float), m, r)
    big, ax, m, r = best  # type: ignore[misc]
    f = frame(ax)
    h = v @ f[2]
    a, b = float(h.min()), float(h.max())
    long = b - a
    if long < 0.15 * big:
        return None
    end = 0.2 * long
    top, low = float(r[h > b - end].max()), float(r[h < a + end].max())
    s = 1.0 if top >= low else -1.0
    shank = min(top, low)
    neck = r[np.abs(h - (a if s > 0 else b)) < 0.45 * long]
    shank = float(max(shank, neck.max() if len(neck) and neck.max() < 0.85 * max(top, low) else shank))
    z = f[2] * s
    mid = f[0] * m[0] + f[1] * m[1]
    at = mid + f[2] * (b if s > 0 else a)
    headless = max(top, low) < 1.12 * shank
    heads = {1.6: 3.0, 2: 3.8, 2.5: 4.5, 3: 5.5, 4: 7.0, 5: 8.5, 6: 10.0, 8: 13.0, 10: 16.0, 12: 18.0}
    ok = [n for n in heads if 0.77 * n <= 2 * shank <= 1.03 * n] or [min(heads, key=lambda n: abs(2 * shank - n))]  # threads are often drawn at their core size
    size = max(ok) if headless else min(ok, key=lambda n: abs(heads[n] - 2 * big))
    d = (h - a if s < 0 else b - h)  # how far below the top of the head
    wide = r > 1.15 * shank
    tall = float(d[wide].max()) if wide.any() and not headless else 0.0
    rim, foot = (float(r[wide & (np.abs(d - q) < 0.12 * max(tall, 0.5))].max(initial=0.0)) for q in (0.0, tall))
    # a cone narrows to the shank, a dome narrows at the top, and a socket cap is about as tall as the thread is wide.
    # A short plain disc could be a drawn-simply button head or a low head, so it is called neither
    style = "" if headless or not tall else "flat" if foot < 0.72 * big and rim > 0.9 * big else "button" if rim < 0.86 * big else "short" if tall < 0.6 * size else "low" if tall < 0.78 * size else "cap"
    return {"tall": round(tall, 2), "style": style, "at": [round(float(x), 3) for x in at], "axis": [round(float(x), 5) for x in z], "length": round(long, 2), "head": round(2 * big, 2), "shank": round(2 * shank, 2), "size": f"M{size:g}", "headless": bool(headless)}


# --- Wires ----------------------------------------------------------------------------------------------------------

def centerline(tri: np.ndarray, step: float = 6.0) -> np.ndarray:
    """The middle of a wire's drawn shape, from one end to the other."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components, dijkstra

    v, i = np.unique(np.round(tri.reshape(-1, 3), 2), axis=0, return_inverse=True)
    t = i.reshape(-1, 3)
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    w = np.linalg.norm(v[e[:, 0]] - v[e[:, 1]], axis=1) + 1e-6
    g = coo_matrix((w, (e[:, 0], e[:, 1])), shape=(len(v), len(v))).tocsr()
    _, lab = connected_components(g, directed=False)
    keep = lab == np.bincount(lab).argmax()
    start = int(np.flatnonzero(keep)[0])
    d = dijkstra(g, directed=False, indices=start)
    d[~np.isfinite(d)] = -1
    d = dijkstra(g, directed=False, indices=int(d.argmax()))
    ok = np.isfinite(d)
    k = np.floor(d[ok] / step).astype(int)
    n = np.bincount(k)
    c = np.stack([np.bincount(k, v[ok][:, j]) for j in range(3)], 1)[n > 0] / n[n > 0][:, None]
    return c


def gate(p: Vec, along: Vec, near: np.ndarray, reach: float = 45.0, bins: int = 24) -> Optional[np.ndarray]:
    """The opening a wire runs through at one place: free distance in each direction, or None where it is open to a side."""
    f = frame(along)
    q = (near - np.asarray(p, float)) @ f.T
    q = q[np.abs(q[:, 2]) < 1.2]
    r = np.hypot(q[:, 0], q[:, 1])
    ok = (r < reach) & (r > 0.3)
    if not ok.any():
        return None
    k = (np.floor((np.arctan2(q[ok, 1], q[ok, 0]) + math.pi) / (2 * math.pi) * bins).astype(int)) % bins
    out = np.full(bins, np.inf)
    np.minimum.at(out, k, r[ok])
    gap = np.isinf(np.concatenate([out, out]))
    run = best = 0
    for g in gap:
        run = run + 1 if g else 0
        best = max(best, run)
    return None if best >= 3 else np.where(np.isinf(out), reach, out)


def passes(opening: np.ndarray, w: float, h: float, slack: float = 0.4) -> bool:
    """Does a w by h plug fit through the opening, turned any way and moved a little off the wire's middle?"""
    n = len(opening)
    a = -math.pi + (np.arange(n) + 0.5) * 2 * math.pi / n
    pts = np.stack([opening * np.cos(a), opening * np.sin(a)], 1)
    span = float(np.percentile(opening, 75))
    for t in np.linspace(0, math.pi, 12, endpoint=False):
        c, s = math.cos(t), math.sin(t)
        q = pts @ np.array([[c, -s], [s, c]])
        for dx in np.linspace(-span / 2, span / 2, 7):
            for dy in np.linspace(-span / 2, span / 2, 7):
                if not ((np.abs(q[:, 0] - dx) < w / 2 + slack) & (np.abs(q[:, 1] - dy) < h / 2 + slack)).any() and dx * dx + dy * dy < span * span:
                    return True
    return False


__all__ = ["AXES", "COARSE", "FINE", "Blocks", "Shade", "catches", "centerline", "cloud", "fingerprint", "frame", "gate", "lack", "passes", "screw", "slide", "tool_room", "way"]
