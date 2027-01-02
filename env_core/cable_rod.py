"""The shape a free cable takes: a bending, twisting rod with weight between two clamps.

Solved: bending, weight, twist, a surface the cable may lie on, and a flat room that keeps it in one plane. The cable keeps its length.
Not solved: friction, wires that slide or stay bent after a while, movement so fast that the loop swings.

    rod = Rod(length=300, ei=900.0, weight=4e-4)            # mm, N mm2, N for each mm
    shape = rod.start(a, ta, b, tb, bulge=(0, 0, -1))       # a clamp: a point and the way the cable runs there
    shape = rod.follow(shape, a2, ta2, b2, tb2)             # the next pose, starting from the last shape, so that it doesn't jump
    shape.radius.min(), shape.twist_deg, shape.pull

The model is the discrete elastic rod (Bergou and others, 2008). `tests/test_cables.py` compares it with known answers.
Units: mm, N. Young's modulus in MPa is N/mm2, so EI is in N mm2.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, List, Optional, Sequence, Tuple

import numpy as np
from scipy.linalg import LinAlgError, cholesky_banded, cho_solve_banded

G = 9.81
DOWN = np.array([0.0, 0.0, -1.0])


def unit(v: Any) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise ValueError("A direction needs a length")
    return v / n


def across(t: np.ndarray) -> np.ndarray:
    """Some direction square to t."""
    return unit(np.cross(t, [1.0, 0, 0] if abs(t[0]) < 0.8 else [0, 1.0, 0]))


def carry(u: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """u, square to direction a, carried to direction b without twisting."""
    c, x = float(a @ b), np.cross(a, b)
    if c < -1 + 1e-9:  # straight back: no single answer. Seen only when a cable folds flat
        return u
    return u * c + np.cross(x, u) + x * (x @ u) / (1 + c)


def turn(v: Any, axis: Any, deg: float) -> np.ndarray:
    v, k, t = np.asarray(v, float), unit(axis), math.radians(deg)
    return v * math.cos(t) + np.cross(k, v) * math.sin(t) + k * (k @ v) * (1 - math.cos(t))


@dataclass
class Shape:
    points: np.ndarray                 # from clamp to clamp
    ends: Tuple[np.ndarray, ...]       # a, ta, b, tb
    sides: Tuple[np.ndarray, np.ndarray]  # a mark on the cable's side at each clamp, to measure twist
    radius: np.ndarray                 # mm, at each point
    twist_deg: float                   # over the whole length, whole turns counted
    pull: float                        # N, the highest along the cable. Negative: pressed together everywhere
    force_b: np.ndarray                # N, on the clamp at the far end
    moment_b: np.ndarray               # N mm, there
    energy: float
    left: float                        # what is left of the forces that should cancel, as a share of the largest one
    jumped: float = 0.0                # mm the cable moved more than its clamps did
    ok: bool = True
    notes: List[str] = field(default_factory=list)


class Rod:
    """A cable of one length between two clamps.

    `down` is the way weight pulls, in the frame the clamps are given in. `rests_on` (point, up) is a surface it may lie on.
    `flat` (point, normal, half room) keeps it between two sides. `gj` is how hard it twists; left out, as for a solid round rod.
    """

    def __init__(self, length: float, ei: float, weight: float, *, gj: Optional[float] = None, od: float = 0.0, n: Optional[int] = None, down: Any = DOWN,
                 rests_on: Any = None, flat: Any = None, free_end: bool = False) -> None:
        if not (length > 0 and ei > 0 and weight >= 0):
            raise ValueError("A cable needs a length and a stiffness")
        self.L, self.EI, self.w = float(length), float(ei), float(weight)
        self.GJ = float(gj) if gj is not None else self.EI / 1.3
        self.od, self.down, self.free = float(od), unit(down), free_end
        self.n = int(n or min(90, max(36, round(length / max(6.0, od)))))
        self.l = self.L / self.n
        self.rests = None if rests_on is None else (np.asarray(rests_on[0], float), unit(rests_on[1]))
        self.flat = None if flat is None else (np.asarray(flat[0], float), unit(flat[1]), float(flat[2]))
        # Hardly stretches: a few hundred times stiffer than anything that loads it
        self.scale = max(40 * self.EI / self.L**2, self.w * self.L)
        self.EA = 1500 * self.scale
        n_, free = self.n, self.n - 1 + int(free_end)
        self.at = np.arange(1, 1 + free)  # the nodes that move
        self.size = 3 * free
        # node k of the joint at i is i-1+k. Ghost nodes -1 and n+1 hold the direction at the clamps
        joints = np.arange(0, n_ + (0 if free_end else 1))
        self.joints = joints
        self.k = self.EI / self.l * np.where((joints == 0) | (joints == n_), 2.0, 1.0)  # the end joints stand for half a piece
        J = np.stack([joints - 1, joints, joints + 1], 1)
        self._bend_map = self._map(J)
        self._seg_map = self._map(np.stack([np.arange(n_), np.arange(1, n_ + 1)], 1))
        self._node = (np.arange(free)[:, None] * 3 + np.arange(3)).ravel()

    # --- Assembly: element matrices into the upper bands ---------------------
    BAND = 8

    def _map(self, nodes: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        d = ((nodes - 1)[:, :, None] * 3 + np.arange(3)).reshape(len(nodes), -1)
        d[(d < 0) | (d >= self.size)] = -1
        r, c = np.repeat(d[:, :, None], d.shape[1], 2), np.repeat(d[:, None, :], d.shape[1], 1)
        use = (r >= 0) & (c >= r)
        return d, use, (self.BAND + r - c)[use], c[use]

    def _add(self, g: np.ndarray, H: np.ndarray, m: Any, ge: np.ndarray, He: np.ndarray) -> None:
        d, use, r, c = m
        ok = d >= 0
        np.add.at(g, d[ok], ge[ok])
        np.add.at(H, (r, c), He[use])

    # --- Energy and its slopes -----------------------------------------------
    def _full(self, x: np.ndarray, ends: Any) -> np.ndarray:
        a, ta, b, tb = ends
        last = [] if self.free else [b[None], (b + self.l * tb)[None]]
        return np.concatenate([(a - self.l * ta)[None], a[None], x.reshape(-1, 3), *last])

    @staticmethod
    def _joint(e: np.ndarray, f: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        ne, nf = np.sqrt((e * e).sum(-1)), np.sqrt((f * f).sum(-1))
        P, D = ne * nf, (e * f).sum(-1)
        q = P + D
        A, B = (4 * D / q**2)[..., None], (-4 * P / q**2)[..., None]
        ge, gf = A * (nf / ne)[..., None] * e + B * f, A * (ne / nf)[..., None] * f + B * e
        kb = 2 * np.cross(e, f) / q[..., None]
        return 2 * (P - D) / q, ge, gf, kb, kb / (2 * ne[..., None]), kb / (2 * nf[..., None])

    def _energy(self, x: np.ndarray, ends: Any, sides: Any, turns: float) -> Tuple[float, float]:
        p = self._full(x, ends)
        e = np.diff(p, axis=0)
        ne = np.linalg.norm(e, axis=1)
        j = self.joints
        P, D = ne[j] * ne[j + 1], (e[j] * e[j + 1]).sum(1)
        if np.any(P + D < 1e-9 * P):
            return math.inf, turns
        s = ne[1 : 1 + self.n] / self.l - 1
        y = p[1:]
        mass = np.full(self.n + 1, self.w * self.l)
        mass[[0, -1]] *= 0.5
        E = float((self.k * 2 * (P - D) / (P + D)).sum() + 0.5 * self.EA * self.l * (s * s).sum() - (mass * (y[: self.n + 1] @ self.down)).sum())
        E += self._walls(y[1 : 1 + len(self.at)])[0]
        t = turns
        if self.GJ > 0 and not self.free:
            t = self._twist(e, ne, sides, turns)
            E += 0.5 * self.GJ / self.L * t * t
        return E, t

    def _walls(self, y: np.ndarray) -> Tuple[float, np.ndarray, np.ndarray]:
        E, g, h = 0.0, np.zeros_like(y), np.zeros((len(y), 3, 3))
        k = 30 * self.scale / self.L
        for w in ("rests", "flat"):
            q = getattr(self, w)
            if q is None:
                continue
            n = q[1]
            s = (y - q[0]) @ n
            for sign, s_ in ((1, s - self.od / 2),) if w == "rests" else ((1, s + q[2]), (-1, q[2] - s)):
                d = np.minimum(s_, 0)
                E += 0.5 * k * float((d * d).sum())
                g += (sign * k * d)[:, None] * n
                h += ((d < 0) * k)[:, None, None] * np.outer(n, n)
        return E, g, h

    def _twist(self, e: np.ndarray, ne: np.ndarray, sides: Any, near: float) -> float:
        """Radians from clamp to clamp, the whole turns taken from the last pose."""
        t = e / ne[:, None]
        u = sides[0]
        u = unit(u - t[0] * (u @ t[0]))
        for i in range(len(t) - 1):
            a, b = t[i], t[i + 1]
            c = a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
            x = np.array([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])
            u = u * c + np.array([x[1] * u[2] - x[2] * u[1], x[2] * u[0] - x[0] * u[2], x[0] * u[1] - x[1] * u[0]]) + x * (x @ u) / (1 + c)
        v = sides[1]
        a = math.atan2(float(np.cross(u, v) @ t[-1]), float(u @ v))
        return a + 2 * math.pi * round((near - a) / (2 * math.pi))

    def _slopes(self, x: np.ndarray, ends: Any, twist: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        p = self._full(x, ends)
        e = np.diff(p, axis=0)
        j = self.joints
        a, b = e[j], e[j + 1]
        M = self.GJ / self.L * twist if not self.free else 0.0
        _, ge, gf, _, te, tf = self._joint(a, b)
        k = self.k[:, None]
        # Second slopes by a complex step: exact to rounding
        h = 1e-30
        da = np.repeat(a[None].astype(complex), 6, 0)
        db = np.repeat(b[None].astype(complex), 6, 0)
        for i in range(3):
            da[i, :, i] += 1j * h
            db[i + 3, :, i] += 1j * h
        _, he, hf, _, qe, qf = self._joint(da, db)
        H6 = (np.concatenate([k * he + M * qe, k * hf + M * qf], -1).imag / h).transpose(1, 2, 0)
        H6 = 0.5 * (H6 + H6.transpose(0, 2, 1))
        I = np.eye(3)
        S = np.block([[-I, I, 0 * I], [0 * I, -I, I]])
        g, H = np.zeros(self.size), np.zeros((self.BAND + 1, self.size))
        self._add(g, H, self._bend_map, np.concatenate([k * ge, k * gf], 1) @ S, S.T @ H6 @ S)
        gt = np.zeros(self.size)
        d = self._bend_map[0]
        t9 = np.concatenate([te, tf], 1) @ S
        np.add.at(gt, d[d >= 0], t9[d >= 0])
        g += M * gt
        s = e[1 : 1 + self.n]
        ns = np.linalg.norm(s, axis=1)
        t = s / ns[:, None]
        q = self.EA * (ns / self.l - 1)
        tt = t[:, :, None] * t[:, None, :]
        K = self.EA / self.l * tt + (q / ns)[:, None, None] * (I - tt)
        f = q[:, None] * t
        self._add(g, H, self._seg_map, np.concatenate([-f, f], 1), np.block([[K, -K], [-K, K]]))
        y = x.reshape(-1, 3)
        _, gw, hw = self._walls(y)
        m = np.full(len(y), self.w * self.l)
        if self.free:
            m[-1] *= 0.5
        g += (gw - m[:, None] * self.down).ravel()
        for r in range(3):
            for c in range(r, 3):
                H[self.BAND + r - c, self._node.reshape(-1, 3)[:, c]] += hw[:, r, c]
        return g, H, gt

    # --- Solving ---------------------------------------------------------------
    def _solve(self, x: np.ndarray, ends: Any, sides: Any, twist: float, most: int = 120, tol: float = 2e-6) -> Tuple[np.ndarray, float, float, float]:
        E, tw = self._energy(x, ends, sides, twist)
        lam, unitH, left, pushed = 0.0, self.EI / self.l**3, 1.0, False
        for _ in range(most):
            g, H, gt = self._slopes(x, ends, tw)
            left = float(np.abs(g).max()) / self.scale
            if left < tol:
                # Balanced on an edge, such as a straight cable twisted too far? A small push shows it
                try:
                    cholesky_banded(H, check_finite=False)
                except LinAlgError:
                    if not pushed:
                        pushed = True
                        y = x.reshape(-1, 3)
                        u = across(unit(y[-1] - y[0] + 1e-9 * self.down + 1e-6))
                        x = (y + 0.004 * self.L * np.sin(np.linspace(0, math.pi, len(y)))[:, None] ** 2 * (u + 0.3 * np.cross(unit(y[-1] - y[0] + 1e-6), u))).ravel()
                        E, tw = self._energy(x, ends, sides, tw)
                        continue
                break
            c = self.GJ / self.L if not self.free else 0.0
            moved = False
            for _try in range(14):
                A = H.copy()
                A[self.BAND] += lam * unitH
                try:
                    ch = (cholesky_banded(A, check_finite=False), False)
                except LinAlgError:
                    lam = max(4 * lam, 1e-4)
                    continue
                s = cho_solve_banded(ch, g, check_finite=False)
                if c > 0:
                    z = cho_solve_banded(ch, gt, check_finite=False)
                    s = s - z * (c * (gt @ s) / (1 + c * (gt @ z)))
                top = float(np.abs(s).max())
                s *= min(1.0, 0.12 * self.L / max(top, 1e-12))
                slope = float(g @ s)
                if slope <= 0:
                    lam = max(4 * lam, 1e-4)
                    continue
                for a in (1.0, 0.5, 0.2, 0.05):
                    E2, t2 = self._energy(x - a * s, ends, sides, tw)
                    if E2 <= E - 1e-4 * a * slope or (top * a < 1e-5 * self.L and E2 <= E + 1e-9 * (abs(E) + self.scale * self.L)):
                        x, E, tw, moved = x - a * s, E2, t2, True
                        lam = lam / 6 if a == 1.0 else lam
                        lam = lam if lam > 1e-7 else 0.0
                        break
                if moved:
                    break
                lam = max(6 * lam, 1e-4)
            if not moved:
                break
        return x, E, tw, left

    def _report(self, x: np.ndarray, ends: Any, sides: Any, E: float, tw: float, left: float) -> Shape:
        p = self._full(x, ends)
        e = np.diff(p, axis=0)
        _, ge, gf, kb, te, tf = self._joint(e[self.joints], e[self.joints + 1])
        bend = np.linalg.norm(kb, axis=1) / np.where((self.joints == 0) | (self.joints == self.n), self.l / 2, self.l)
        if self.free:
            bend = np.r_[bend, 0.0]
        s = np.linalg.norm(e[1 : 1 + self.n], axis=1) / self.l - 1
        pull = float(self.EA * s.max())
        F = M = np.zeros(3)
        if not self.free:
            # Force on the far clamp: what bending, pull and twist hand to its two nodes
            m = self.GJ / self.L * tw
            last = e[self.n]
            t = last / np.linalg.norm(last)
            f = -(self.EA * s[-1]) * t
            gk, gq = self.k[:, None] * ge + m * te, self.k[:, None] * gf + m * tf
            fb = gk[-1] + gf[-2] * self.k[-2] + m * tf[-2]  # slope of the energy along the last piece
            F = f - fb + 0.5 * self.w * self.l * self.down
            M = -self.EI * kb[-1] / (self.l / 2) - m * ends[3]
        return Shape(p[1 : 2 + self.n], ends, sides, 1 / np.maximum(bend, 1e-9), math.degrees(tw), pull, F, M, E, left, ok=left < 2e-3)

    def start(self, a: Any, ta: Any, b: Any = None, tb: Any = None, *, bulge: Any = None, sides: Any = None) -> Shape:
        """The first pose. `bulge` is the way the loop hangs out. The cable is put in without twist here, unless `sides` says how it sits."""
        a, ta = np.asarray(a, float), unit(ta)
        if self.free:
            ends = (a, ta, a, ta)
            x = (a + np.arange(1, self.n + 1)[:, None] * self.l * ta).ravel()
            sides = (across(ta), across(ta))
            return self._report(*self._pack(self._solve(x, ends, sides, 0.0), ends, sides))
        b, tb = np.asarray(b, float), unit(tb)
        ends = (a, ta, b, tb)
        p = self._guess(a, ta, b, tb, unit(bulge) if bulge is not None else self.down)
        if sides is None:
            u = across(ta)
            t = np.diff(np.concatenate([(a - self.l * ta)[None], p, (b + self.l * tb)[None]]), axis=0)
            t /= np.linalg.norm(t, axis=1)[:, None]
            v = u
            for i in range(len(t) - 1):
                v = carry(v, t[i], t[i + 1])
            free = Rod(self.L, self.EI, self.w, gj=0.0, od=self.od, n=self.n, down=self.down, rests_on=self.rests, flat=self.flat)
            x, _, _, _ = free._solve(p[1:-1].ravel(), ends, (u, v), 0.0)
            e = np.diff(self._full(x, ends), axis=0)
            v = u
            t = e / np.linalg.norm(e, axis=1)[:, None]
            for i in range(len(t) - 1):
                v = carry(v, t[i], t[i + 1])
            sides, x0 = (u, unit(v - tb * (v @ tb))), x
        else:
            sides, x0 = tuple(np.asarray(s, float) for s in sides), p[1:-1].ravel()
        return self._report(*self._pack(self._solve(x0, ends, sides, 0.0, most=300), ends, sides))

    @staticmethod
    def _pack(got: Any, ends: Any, sides: Any) -> Tuple[Any, ...]:
        x, E, tw, left = got
        return x, ends, sides, E, tw, left

    def _guess(self, a: np.ndarray, ta: np.ndarray, b: np.ndarray, tb: np.ndarray, out: np.ndarray) -> np.ndarray:
        s = np.linspace(0, 1, 400)[:, None]
        chord = float(np.linalg.norm(b - a))

        def curve(m: float, q: float) -> np.ndarray:
            c1, c2 = a + ta * m, b - tb * m
            p = (1 - s) ** 3 * a + 3 * s * (1 - s) ** 2 * c1 + 3 * s**2 * (1 - s) * c2 + s**3 * b
            return p + out * q * (16 * s**2 * (1 - s) ** 2)

        long = lambda p: float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())
        m = min(0.35 * self.L, max(0.25 * chord, 0.15 * self.L))
        while m > 1e-3 * self.L and long(curve(m, 0)) > self.L:
            m *= 0.8
        lo, hi = 0.0, self.L
        for _ in range(40):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if long(curve(m, mid)) < self.L else (lo, mid)
        p = curve(m, lo)
        along = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
        g = np.linspace(0, along[-1], self.n + 1)
        return np.stack([np.interp(g, along, p[:, k]) for k in range(3)], 1)

    def follow(self, last: Shape, a: Any, ta: Any, b: Any, tb: Any, sides: Any = None, *, step: float = 0.06, deg: float = 12.0) -> Shape:
        """The next pose, reached in steps small enough that the cable stays in the same kind of loop. `sides`: how the marks at the clamps moved with the machine."""
        a, ta, b, tb = np.asarray(a, float), unit(ta), np.asarray(b, float), unit(tb)
        A, TA, B, TB = last.ends
        if sides is None:
            sides = (carry(last.sides[0], TA, ta), carry(last.sides[1], TB, tb))
        sides = tuple(unit(s - t * (np.asarray(s) @ t)) for s, t in zip(sides, (ta, tb)))
        ang = lambda p, q: math.degrees(math.acos(max(-1.0, min(1.0, float(p @ q)))))
        R1, R2 = _turn_between(TA, last.sides[0], ta, sides[0]), _turn_between(TB, last.sides[1], tb, sides[1])
        far = max(np.linalg.norm((b - a) - (B - A)) / (step * self.L), np.linalg.norm(R1) / math.radians(deg), np.linalg.norm(R2) / math.radians(deg))
        k = max(1, min(60, math.ceil(far)))
        x, tw, before = last.points[1:-1], math.radians(last.twist_deg), last
        E = left = 0.0
        s = np.linspace(0, 1, self.n + 1)[1:-1, None]
        s = s * s * (3 - 2 * s)
        ea, eb = last.ends[:2], last.ends[2:]
        for i in range(1, k + 1):
            f = i / k
            na, nb = A + (a - A) * f, B + (b - B) * f
            r1, r2 = _rot(R1 * f), _rot(R2 * f)
            na_t, nb_t = r1 @ TA, r2 @ TB
            if i == k:
                na_t, nb_t = ta, tb
            d1, d2 = _rot(R1 / k), _rot(R2 / k)
            x = (1 - s) * ((x - ea[0]) @ d1.T + na) + s * ((x - eb[0]) @ d2.T + nb)
            ends, sd = (na, na_t, nb, nb_t), (r1 @ last.sides[0], r2 @ last.sides[1])
            if i == k:
                sd = sides
            sd = tuple(unit(q - t * (q @ t)) for q, t in zip(sd, (na_t, nb_t)))
            x, E, tw, left = self._solve(x.ravel(), ends, sd, tw)
            x = x.reshape(-1, 3)
            ea, eb = ends[:2], ends[2:]
        out = self._report(x.ravel(), ends, sd, E, tw, left)
        ghost = np.linalg.norm(out.points - before.points, axis=1).max()
        allow = max(np.linalg.norm(a - A), np.linalg.norm(b - B)) + self.L * max(np.linalg.norm(R1), np.linalg.norm(R2))
        out.jumped = max(0.0, float(ghost - allow))
        return out


def _rot(w: np.ndarray) -> np.ndarray:
    t = float(np.linalg.norm(w))
    if t < 1e-12:
        return np.eye(3)
    k = w / t
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(t) * K + (1 - math.cos(t)) * K @ K


def _turn_between(t0: np.ndarray, u0: np.ndarray, t1: np.ndarray, u1: np.ndarray) -> np.ndarray:
    """The turn that takes one clamp to another, as an axis times its angle."""
    from scipy.spatial.transform import Rotation

    f = lambda t, u: np.stack([t, u, np.cross(t, u)], 1)
    return Rotation.from_matrix(f(t1, u1) @ f(t0, u0).T).as_rotvec()


def room_needed(points: Sequence[np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
    """The box all shapes of a cable stay inside."""
    p = np.concatenate([np.asarray(q, float) for q in points])
    return p.min(0), p.max(0)
