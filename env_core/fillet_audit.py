"""Finds fillets that went wrong and corners that should have one, from the CAD's own faces.

A CAD program reports a fillet feature as fine even when the result looks broken, because each feature did what it was
told. What goes wrong is where two features meet. This reads the finished faces instead and looks for:

- `stops`: a rounded corner that turns square partway along, which leaves a ledge
- `clash`: one corner with two different radii along its length
- `near`: a shape that stands just short of the rim below it, so a corner balances on the edge
- `inside`: a sharp inside corner, where stress gathers. Seats for bearings and screw heads are left out
- `scrap`: a face too thin to be meant, left over where two shapes almost line up

It only knows shape. How much an inside corner matters depends on the load, so check the worst ones with FEA.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Tuple

import numpy as np
from scipy.spatial import cKDTree
import trimesh

from env_core.cad_surface import Surface

FLUSH_MM = 0.3  # corners this close were meant to line up
NEAR_MM = 0.6  # closer to a rim than this, but not on it, is a miss
INSIDE_MIN_MM = 6.0  # shorter inside corners are left out
SCRAP_MM = 0.35  # a flat strip narrower than this and longer than SCRAP_LONG times its width wasn't meant
Vec = np.ndarray


def _unit(v: Vec) -> Vec:
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


def faces(s: Surface) -> Tuple[np.ndarray, List[Dict[str, Any]]]:
    """Which CAD face each triangle is on, and what each face is: flat, round (with radius and axis) or free."""
    P, N, F = s
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    lab = np.unique(trimesh.graph.connected_component_labels(e, node_count=len(P))[F[:, 0]], return_inverse=True)[1].reshape(-1)
    area = np.linalg.norm(np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]]), axis=1) / 2
    out = []
    order = np.argsort(lab, kind="stable")
    for tri in np.split(order, np.flatnonzero(np.diff(lab[order])) + 1):
        v = np.unique(F[tri])
        p, n = P[v], N[v]
        f: Dict[str, Any] = {"kind": "free", "area": float(area[tri].sum()), "lo": p.min(axis=0), "hi": p.max(axis=0), "n": _unit(n.mean(axis=0)), "p": p}
        if (n @ f["n"]).min() > 0.9999:
            f["kind"] = "flat"
        else:
            axis = np.linalg.svd(n, full_matrices=False)[2][-1]
            if np.abs(n @ axis).max() < 0.02 and len(v) >= 4:
                x = _unit(np.cross(axis, [1, 0, 0] if abs(axis[0]) < 0.8 else [0, 1, 0]))
                y = np.cross(axis, x)
                q, m = np.c_[p @ x, p @ y], np.c_[n @ x, n @ y]  # q = center + radius * m
                A = np.r_[np.c_[np.ones(len(v)), np.zeros(len(v)), m[:, 0]], np.c_[np.zeros(len(v)), np.ones(len(v)), m[:, 1]]]
                sol, *_ = np.linalg.lstsq(A, np.r_[q[:, 0], q[:, 1]], rcond=None)
                if np.abs(A @ sol - np.r_[q[:, 0], q[:, 1]]).max() < 0.02 + 0.01 * abs(sol[2]):
                    t = np.sort(np.arctan2(m[:, 1], m[:, 0]))
                    gap = np.diff(np.r_[t, t[0] + 2 * np.pi])
                    k = int(gap.argmax())
                    a, b = t[(k + 1) % len(t)], t[k]
                    sweep = (b - a) % (2 * np.pi)
                    ends = [np.cos(a) * x + np.sin(a) * y, np.cos(b) * x + np.sin(b) * y]
                    c = sol[0] * x + sol[1] * y
                    h = p @ axis
                    f.update(kind="round", axis=axis, r=float(sol[2]), sweep=float(np.degrees(sweep)), ends=ends, c=c, h=(float(h.min()), float(h.max())))
                    if f["sweep"] < 170 and 1 + ends[0] @ ends[1] > 0.02:
                        f["corner"] = c + sol[2] * (ends[0] + ends[1]) / (1 + ends[0] @ ends[1])  # where the edge would be without the round
        out.append(f)
    return lab, out


def seams(s: Surface, lab: np.ndarray) -> Dict[Tuple[int, int, int], Dict[str, Any]]:
    """Where two faces meet at an angle, one entry per straight or curved run. The third key is 1 inside, 0 outside."""
    P, N, F = s
    at = np.unique(np.round(P, 3), axis=0, return_inverse=True)[1].reshape(-1)
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    t = np.tile(np.arange(len(F)), 3)
    k = np.sort(at[e], axis=1)
    order = np.lexsort((k[:, 1], k[:, 0]))
    k, e, t = k[order], e[order], t[order]
    first = np.flatnonzero(np.r_[True, (k[1:] != k[:-1]).any(axis=1)])
    size = np.diff(np.r_[first, len(k)])
    i = first[(size == 2) & (k[first, 0] != k[first, 1])]
    i = i[lab[t[i]] != lab[t[i + 1]]]
    mid = P[F].mean(axis=1)
    here = P[e[i]].mean(axis=1)
    na, nb = _unit(N[e[i]].mean(axis=1)), _unit(N[e[i + 1]].mean(axis=1))
    turn = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", na, nb), -1, 1)))
    inside = np.einsum("ij,ij->i", na, _unit(mid[t[i + 1]] - here)) > 0.02
    runs: Dict[Tuple[int, int, int], List[int]] = defaultdict(list)
    for j in np.flatnonzero(turn > 20):
        a, b = sorted((int(lab[t[i[j]]]), int(lab[t[i[j] + 1]])))
        runs[a, b, int(inside[j])].append(int(j))
    out = {}
    for key, js in runs.items():
        seg = P[e[i[js]]]
        d = seg[:, 1] - seg[:, 0]
        L = np.linalg.norm(d, axis=1)
        main = d[L.argmax()] / L.max()
        out[key] = {"length": float(L.sum()), "turn": float(np.average(turn[js], weights=L)), "straight": bool((np.abs(_unit(d) @ main) > 0.9995).all()), "dir": main,
                    "seg": seg, "at": seg.reshape(-1, 3)[np.abs(seg.reshape(-1, 3) - np.average(seg.mean(axis=1), axis=0, weights=L)).sum(axis=1).argmin()], "na": na[js[0]], "nb": nb[js[0]]}
    return out


def audit(s: Surface) -> List[Dict[str, Any]]:
    """Every fault in one body, worst first. Each has `kind`, `at` in mm, `length`, and a sentence."""
    lab, fs = faces(s)
    meet = seams(s, lab)
    out: List[Dict[str, Any]] = []
    rounds = [f for f in fs if f["kind"] == "round" and "corner" in f and 0.25 <= abs(f["r"]) <= 30 and 40 < f["sweep"]]

    def same(ends: List[Vec], a: Vec, b: Vec) -> bool:
        return (ends[0] @ a > 0.98 and ends[1] @ b > 0.98) or (ends[0] @ b > 0.98 and ends[1] @ a > 0.98)

    for f in rounds:
        ax = f["axis"]
        for (_, _, inside), m in meet.items():
            if not m["straight"] or abs(m["dir"] @ ax) < 0.999 or inside != (f["r"] < 0) or not same(f["ends"], m["na"], m["nb"]):
                continue
            p = m["seg"].reshape(-1, 3)
            off = p[0] - f["corner"]
            if np.linalg.norm(off - (off @ ax) * ax) > FLUSH_MM:
                continue
            h = p @ ax
            gap = max(h.min() - f["h"][1], f["h"][0] - h.max())
            if -0.05 <= gap < 0.8 and np.ptp(h) >= 0.8:
                end = p[np.abs(h - (f["h"][1] if h.min() > sum(f["h"]) / 2 else f["h"][0])).argmin()]
                out.append({"kind": "stops", "at": end, "length": float(np.ptp(h)), "r": abs(f["r"]), "text": f"A {abs(f['r']):.1f} mm round stops here, and the next {np.ptp(h):.0f} mm of the same corner is square"})
    for i, f in enumerate(rounds):
        for g in rounds[i + 1 :]:
            if f["r"] * g["r"] < 0 or abs(abs(f["r"]) - abs(g["r"])) < 0.15 or abs(f["axis"] @ g["axis"]) < 0.999 or not same(f["ends"], *g["ends"]):
                continue
            ax = f["axis"]
            off = f["corner"] - g["corner"]
            h = sorted(float(q @ ax) for q in (g["p"][(g["p"] @ ax).argmin()], g["p"][(g["p"] @ ax).argmax()]))
            gap = max(h[0] - f["h"][1], f["h"][0] - h[1])
            if np.linalg.norm(off - (off @ ax) * ax) < FLUSH_MM and -0.05 <= gap < 0.8:
                at = f["p"][np.abs(f["p"] @ ax - (f["h"][1] if h[0] > sum(f["h"]) / 2 else f["h"][0])).argmin()]
                out.append({"kind": "clash", "at": at, "length": min(np.ptp(h), np.ptp(f["h"])), "r": max(abs(f["r"]), abs(g["r"])), "text": f"The radius jumps from {abs(f['r']):.1f} to {abs(g['r']):.1f} mm along one corner"})
    rims: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for (a, b, inside), m in meet.items():
        if not inside:
            rims[a].append(m)
            rims[b].append(m)
    for (a, b, inside), m in meet.items():
        if not inside or m["length"] < INSIDE_MIN_MM or m["turn"] < 50:
            continue
        for f in (a, b):
            edge = [_dense(q["seg"]) for q in rims[f] if q["length"] > 3 and not 25 < q["turn"] < 65]  # a chamfered or eased rim is meant to stop there
            if fs[f]["kind"] != "flat" or not edge:
                continue
            p = m["seg"].reshape(-1, 3)
            d = cKDTree(np.concatenate(edge)).query(p)[0]
            k = int(d.argmin())
            if 0.06 < d[k] < NEAR_MM and d.max() > 3:
                out.append({"kind": "near", "at": p[k], "length": m["length"], "text": f"This corner stops {d[k]:.2f} mm short of the rim it stands on"})
    bore = lambda q: q["kind"] == "round" and q["sweep"] > 170  # noqa: E731
    for (a, b, inside), m in meet.items():
        if inside and m["turn"] > 50 and m["length"] >= INSIDE_MIN_MM and not bore(fs[a]) and not bore(fs[b]):
            wall = min(_reach(fs[a], m), _reach(fs[b], m))
            if wall >= 2.0:
                out.append({"kind": "inside", "at": m["at"], "length": m["length"], "wall": wall, "text": f"A sharp inside corner, {m['length']:.0f} mm long"})
    for f in fs:
        if f["kind"] == "flat":
            p = f["p"] - f["p"].mean(axis=0)
            w = np.ptp(p @ np.linalg.svd(p, full_matrices=False)[2][:2].T, axis=0)
            long, wide = max(w), f["area"] / max(max(w), 1e-9)
            if wide < SCRAP_MM and long > 1.0:
                out.append({"kind": "scrap", "at": f["p"][0], "length": float(long), "text": f"A leftover strip {wide:.2f} mm wide and {long:.0f} mm long"})
    rank = {"stops": 0, "near": 1, "clash": 2, "inside": 3, "scrap": 4}
    for q in out:
        q["at"] = [round(float(x), 2) for x in q["at"]]
        q["length"] = round(float(q["length"]), 1)
    return sorted(out, key=lambda q: (rank[q["kind"]], -q["length"]))


def _dense(seg: np.ndarray, step: float = 0.1) -> np.ndarray:
    n = np.maximum(1, np.ceil(np.linalg.norm(seg[:, 1] - seg[:, 0], axis=1) / step)).astype(int)
    return np.concatenate([a + (b - a) * np.linspace(0, 1, k + 1)[:, None] for (a, b), k in zip(seg, n)])


def _reach(f: Dict[str, Any], m: Dict[str, Any]) -> float:
    """How far a face stands away from the corner."""
    p = m["seg"][0, 0]
    v = f["p"] - p
    return float(np.linalg.norm(v - np.outer(v @ m["dir"], m["dir"]), axis=1).max())


__all__ = ["audit", "faces", "seams"]
