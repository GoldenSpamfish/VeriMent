"""The 3D view of `env-cables`: each cable moves with the machine, the worst pose first. Writes a `kind: play` view under Analysis.

`soft(name, t, points, use, radius, limit)` makes one bending tube for any run of env_core/play.py: put a list of them in the run as `soft`.
The page draws them with `assets/soft.js`, colored by `use`: the smallest radius allowed, divided by the radius it has. 1 is the limit.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import yaml

from env_core import cable_rod as cr, cables as cb
from env_core.play import Recorder

TOP = 1.5
VIEW = "moving-cables"


def soft(name: str, t: Sequence[float], points: Sequence[np.ndarray], use: Sequence[np.ndarray], radius: float, limit: float, *, start: float = 0.0, end: float = 1e9, only: bool = False, nodes: int = 48) -> Dict[str, Any]:
    """One tube that bends: where it runs at each time. `only`: seen from `start` to `end`, hidden at other times."""
    P, U = [], []
    for p, u in zip(points, use):
        s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
        g = np.linspace(0, s[-1], nodes)
        P.append(np.stack([np.interp(g, s, p[:, k]) for k in range(3)], 1))
        q = np.interp(g, s, u)
        i = int(np.argmin(np.abs(g - s[int(np.argmax(u))])))
        q[i] = max(q[i], float(np.max(u)))  # the tightest spot stays, however few points are drawn
        U.append(q)
    P, U = np.array(P), np.array(U)
    lo, span = P.min((0, 1)), np.maximum(np.ptp(P.reshape(-1, 3), axis=0), 1e-6)
    return {"name": name, "t": [round(float(x), 3) for x in t], "n": nodes, "radius": round(float(radius), 2), "limit": round(float(limit)), "from": round(float(start), 3), "to": round(float(end), 3), "only": bool(only),
            "min": lo.round(3).tolist(), "span": span.round(4).tolist(), "points_q16_b64": base64.b64encode(np.round((P - lo) / span * 65535).astype("<u2").tobytes()).decode(),
            "use_b64": base64.b64encode(np.clip(np.round(U / TOP * 255), 0, 255).astype(np.uint8).tobytes()).decode()}


def _pick(leg: cb.Leg, first: int, most: int = 20) -> List[int]:
    """Poses to show: the whole travel if it was swept, otherwise spread over what the runs do."""
    swept = [i for i, p in enumerate(leg.poses) if not p["run"]]
    use = swept if len(swept) > 2 else list(range(len(leg.poses)))
    if len(use) > most:
        if swept and use is swept:
            use = [use[i] for i in np.unique(np.linspace(0, len(use) - 1, most).round().astype(int))]
        else:  # around the worst moment, as it really happens
            k = min(range(len(use)), key=lambda i: abs(use[i] - first))
            a = max(0, min(k - most // 2, len(use) - most))
            use = use[a:a + most]
    return use


def _then(l: cb.Leg, look: Tuple[int, Any, float], shown: cb.Leg) -> Dict[str, Any]:
    """The pose of another piece at the same moment of a run, or with its axis at home while another axis goes through its travel."""
    if look[1] is not None:
        q = [p for p in l.poses if p["run"] is look[1]]
        if q:
            return next((p for p in reversed(q) if p["t"] <= look[2] + 1e-9), q[0])
        return l.poses[0]
    v = shown.poses[look[0]]["values"] or {}
    far = lambda p: sum(abs((p["values"] or {}).get(k, 0.0) - v.get(k, 0.0)) for k in {*(p["values"] or {}), *v} if k in (l.poses[0]["values"] or {}))
    still = [p for p in l.poses if not p["run"]]
    return min(still, key=far) if still else l.poses[0]


def _camera(leg: cb.Leg, p: np.ndarray, M: cb.Machine, B: Optional[cb.Bodies], look: Tuple[int, Any, float]) -> Tuple[np.ndarray, np.ndarray]:
    """Where the cable can be seen from with the least in the way."""
    mid, size = (p.min(0) + p.max(0)) / 2, max(60.0, float(np.linalg.norm(np.ptp(p, axis=0))))
    far = 2.6 * size
    best = None
    for tilt in (25, 50, 5):
        for turn in range(-60, 300, 45):
            a, b = math.radians(turn - 90), math.radians(tilt)
            w = np.array([math.cos(a) * math.cos(b), math.sin(a) * math.cos(b), math.sin(b)])
            n = 0.0
            if B is not None:
                rays = np.concatenate([q + w * s for q in p[[len(p) // 5, len(p) // 2, -len(p) // 5]] for s in [np.linspace(leg.data["od"] + 6, far, 40)[:, None]]])
                for g in B.tri:
                    c, r = B.ball(g)
                    T = cb._where(M, g, [look], leg)[0]
                    if np.linalg.norm(T[:3, :3] @ c + T[:3, 3] - mid) < r + far:
                        d = B.closest(g, cb._apply(np.linalg.inv(T), rays), 5.0)[0]
                        n += float(sum(np.isfinite(x).any() for x in np.split(d, 3)))
            n += 0.1 * (tilt != 25)
            if best is None or n < best[0] - 1e-9:
                best = (n, w)
            if best[0] < 0.05:
                break
        if best[0] < 1:
            break
    return mid + best[1] * far, mid


def _step(leg: Any, checks: List[Dict[str, Any]], verdict: str, told: bool) -> str:
    """One step as a person reads it: which cable, where, how tight, and whether that is allowed. What it carries is said once."""
    at = lambda e: str(e["on"]).replace("_", " ") if str(e["on"]) != cb.WORLD else "the frame"
    what = "" if told else str(leg.cable.get("what") or "")
    fact = re.sub(r" \([^()]*softer or stiffer\)", "", "; ".join(c["says"] for c in checks[:2])).strip()
    n = re.fullmatch(r"(?:link ?(\d+)|the frame) to link ?(\d+)", f"{at(leg.a)} to {at(leg.b)}")  # an arm's links: people count its joints
    where = f"joint {n[2]}" if n and int(n[2]) == int(n[1] or 0) + 1 else f"{at(leg.a)} to {at(leg.b)}"
    return f"{leg.cable['id']}, {where}: {verdict}. {fact}{'.' if fact and not fact.endswith('.') else ''}" + (f" It carries: {what[0].lower() + what[1:]}." if what else "")


def write(root: Path, res: cb.Result, *, title: str = "Cables that move", cameras: bool = True) -> Path:
    root = Path(root)
    M = res.machine
    rec, tubes = Recorder(), []
    parts: Dict[str, List[str]] = {}
    for b, g in res.where.items():
        if g != cb.WORLD:
            parts.setdefault(g, []).append(b)
    order = sorted((l for l in res.legs if l.poses and l.kind != "tied"), key=lambda l: (-cb.ORDER.index(cb.worst(c["status"] for c in l.checks if c["id"] not in ("plug", "life", "chain"))), -_use(l)))
    word = {"ok": "good", "assumed": "good, if what is assumed holds", "unknown": "not known", "fail": "fails"}
    t = 0.0
    told: set = set()
    drawn = [l for l in res.legs if l.poses]
    lim = {id(l): max([float(c["limit"]) for c in l.checks if c["id"] == "bend" and c.get("limit")] or [1.0]) for l in drawn}  # the strictest cable in the bundle
    keys: Dict[int, List[Tuple[float, np.ndarray, np.ndarray]]] = {id(l): [] for l in drawn}
    mine: Dict[int, Tuple[float, float]] = {}
    for leg in order:
        bad = [c for c in leg.checks if c["status"] == "fail" and c["pose"] is not None] or [c for c in leg.checks if c["id"] == "bend" and c["pose"] is not None]
        first = bad[0]["pose"] if bad else 0
        show = [first, *_pick(leg, first)]
        times = [t] + [t + 1.6 + i * 0.28 for i in range(len(show) - 1)]
        end = times[-1] + 0.4
        looks = [(i, leg.poses[i]["run"] or None, leg.poses[i]["t"] or 0.0) for i in show]
        for g in parts:
            T = cb._where(M, g, looks, leg)
            if t > 0:
                rec.pose(parts[g], t - 0.001, rec.tracks[tuple(parts[g])][-1][1])
            for when, m in zip(times, T):
                rec.pose(parts[g], when, m)
        for l in drawn:  # every cable goes along, each in the shape it has at that moment
            A = cb._where(M, str(l.a["on"]), looks, leg)
            for when, look, m in zip(times, looks, A):
                p = leg.poses[look[0]] if l is leg else _then(l, look, leg)
                keys[id(l)].append((when, cb._apply(m, p["points"]), np.clip(lim[id(l)] / np.maximum(p["radius"], 1e-6), 0, TOP)))
        mine[id(leg)] = (t, end)
        state = cb.worst(c["status"] for c in leg.checks)
        why = [c for c in leg.checks if c["status"] == "fail"]
        b = next((c for c in leg.checks if c["id"] == "bend"), None)
        says = _step(leg, why or ([b] if b else []), word[state], str(leg.cable["id"]) in told)
        told.add(str(leg.cable["id"]))
        p0 = keys[id(leg)][-len(times)][1]
        rec.say(t, says, look=_camera(leg, p0, M, res.bodies if cameras else None, looks[0]))
        t = end + 0.2
    for l in drawn:
        k = keys[id(l)]
        same = lambda a, b: np.abs(a[1] - b[1]).max() < 0.05
        k = [q for i, q in enumerate(k) if i in (0, len(k) - 1) or not (same(q, k[i - 1]) and same(q, k[i + 1]))]
        start, stop = mine.get(id(l), (-1.0, -1.0))
        tubes.append(soft(l.name, [q[0] for q in k], [q[1] for q in k], [q[2] for q in k], float((l.opt.get("outer") if l.kind == "chain" else 0) or l.data["od"]) / 2, lim[id(l)], start=start, end=stop, nodes=150 if l.kind == "wound" else 8 if l.kind == "tied" else 36))
    d = rec.data(mm=0.5, deg=0.3)
    d["soft"] = tubes
    files = [cb.FILE]
    d["made_from"] = {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in files}
    (root / "views").mkdir(exist_ok=True)
    out = root / "views" / f"{VIEW}.play.json"
    out.write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
    n = res.data()["counts"]
    still = n["assumed"] + n["ok"]
    (root / "views" / f"{VIEW}.yaml").write_text(yaml.safe_dump({
        "title": title, "area": "Electrical", "kind": "play", "folder": "analysis", "order": 12, "play": out.name, "speed": 1,
        "summary": f"{n['cables']} cables cross something that moves. {n['fail']} fail, {n['unknown']} have an open question, {still} are good. Each starts in its worst pose and then goes through its travel. The shape of a free loop is solved as a bending rod with weight. Friction, swinging and wires that take a set are not.",
    }, sort_keys=False, width=200), encoding="utf-8")
    return out


def _use(leg: cb.Leg) -> float:
    b = next((c for c in leg.checks if c["id"] == "bend" and c.get("value")), None)
    return float(b["limit"]) / max(float(b["value"]), 1e-6) if b else 0.0
