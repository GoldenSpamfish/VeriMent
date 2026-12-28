"""Move an axis through its travel and find where it hits something.

An axis is either a joint made in SolidCraft, or an entry in `system.yaml` for motion the CAD file doesn't describe, such as
a rail and its carriage that sit in one linked part:

    motion:
      flexible: ["Wire_*", "Belt_*"]     # bends in reality: stays where it is drawn, and is never checked
      axes:
        - name: Z
          type: slide                    # or turn, with `point` on its axis and `travel` in degrees
          direction: [0, 0, 1]
          travel: [0, 200]               # from the pose the assembly is drawn in, in mm
          moves: ["Q1_LGantry_*", "MGN12H_*"]   # parts or bodies
          stays: ["*_Leadscrew_*"]       # exceptions to `moves`

The answer comes from SolidCraft (`joint.sweep`) on a copy, so no project file changes. SolidCraft takes at most 256 bodies,
so bodies whose path never meets anything are left out first, using the meshes the workbench has already drawn.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
import gzip
import hashlib
import json
import math
from pathlib import Path
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import yaml

from env_core import cad_context, cad_model
from env_core.live_viewer import _atomic_write_json, _safe_read_json

VERSION = 1
CELL_MM = 0.5
MAX_BODIES = 240  # SolidCraft refuses more than 256 in one sweep
TIMEOUT_S = 600
STEPS = 300
Vec = Sequence[float]


class MotionError(ValueError):
    """Shown to the user as is."""


# --- Axes --------------------------------------------------------------------


def _numbers(v: Any, n: int) -> Optional[List[float]]:
    try:
        out = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return out if len(out) == n and all(math.isfinite(x) for x in out) else None


def _patterns(v: Any) -> List[str]:
    return [str(x) for x in ([v] if isinstance(v, str) else v if isinstance(v, list) else [])]


def _given(root: Path, tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    try:
        cfg = (yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}).get("motion") or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError, AttributeError):
        return []
    if not isinstance(cfg, dict) or not isinstance(cfg.get("axes"), list):
        return []

    def pick(patterns: Sequence[str]) -> Tuple[List[str], List[str]]:
        got, unused = [], []
        for q in patterns:
            hit = [b for p in tree for b in p["bodies"] if fnmatchcase(p["name"], q) or fnmatchcase(b, q)]
            got += hit
            if not hit:
                unused.append(q)
        return list(dict.fromkeys(got)), unused

    soft, _ = pick(_patterns(cfg.get("flexible")))
    out = []
    for i, a in enumerate(x for x in cfg["axes"] if isinstance(x, dict)):
        kind = str(a.get("type") or "slide").lower()
        d, at, travel = _numbers(a.get("direction"), 3), _numbers(a.get("point") or [0, 0, 0], 3), _numbers(a.get("travel"), 2)
        moves, unused = pick(_patterns(a.get("moves")))
        stays, unused2 = pick(_patterns(a.get("stays")))
        problems = []
        if kind not in ("slide", "turn"):
            problems.append("`type` must be slide or turn")
        if not d or not any(d):
            problems.append("`direction` must be three numbers")
        if at is None or (kind == "turn" and not a.get("point")):
            problems.append("`point` must be three numbers on the axis it turns about")
        if not travel or travel[0] > 0 or travel[1] < 0 or travel[0] == travel[1]:
            problems.append("`travel` must be two numbers with 0, the drawn pose, between them")
        if unused or unused2:
            problems.append(f"no part or body is called {', '.join(unused + unused2)}")
        bodies = [b for b in moves if b not in set(stays) | set(soft)]
        if not bodies and not unused:
            problems.append("`moves` names nothing")
        n = math.sqrt(sum(x * x for x in d)) if d else 0
        out.append({
            "id": f"y{i}", "name": str(a.get("name") or f"Axis {i + 1}"), "type": kind, "unit": "deg" if kind == "turn" else "mm",
            "direction": [x / n for x in d] if n else [0, 0, 1], "point": at or [0, 0, 0], "travel": travel or [0, 0], "bodies": bodies,
            "flexible": soft, "source": "system.yaml", "problem": "; ".join(problems),
        })
    return out


def _joints(asm: Path) -> List[Dict[str, Any]]:
    """Joints of the assembly that slide or turn. How the parts follow is only known after SolidCraft has solved them."""
    doc = cad_context._document(asm)
    found = (doc.get("assembly") or {}).get("joints") if isinstance(doc.get("assembly"), dict) else None
    out = []
    for j in found if isinstance(found, list) else []:
        kind = {"revolute": "turn", "slider": "slide"}.get(str(j.get("type") or j.get("kind") or "").lower())
        if kind and not j.get("suppressed"):
            out.append({"id": f"j{j.get('id')}", "name": str(j.get("name") or f"Joint {j.get('id')}"), "type": kind, "unit": "deg" if kind == "turn" else "mm",
                        "travel": None, "bodies": [], "flexible": [], "source": "cad", "problem": ""})
    return out


def _own_parts(asm: Path, tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Bodies made in the assembly itself, by component. The part tree lists only linked parts."""
    doc = cad_context._document(asm)
    known = {b for p in tree for b in p["bodies"]}
    names = {c.get("id"): str(c.get("name") or "") for c in doc.get("components") or [] if isinstance(c, dict)}
    out: Dict[Any, Dict[str, Any]] = {}
    for f in doc.get("features") or []:
        for b in f.get("body_names") or []:
            if b not in known and not f.get("suppressed"):
                known.add(b)
                out.setdefault(f.get("component"), {"name": names.get(f.get("component"), ""), "bodies": []})["bodies"].append(b)
    return list(out.values())


def axes(root: Path, model: Dict[str, Any], tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return _joints(model["path"]) + _given(Path(root), tree + _own_parts(model["path"], tree))


# --- Which bodies can meet ---------------------------------------------------


def _triangles(body: Dict[str, Any]) -> np.ndarray:
    """One drawn body as (n, 3, 3) mm."""
    def raw(k: str) -> bytes:
        b = base64.b64decode(body[k])
        return gzip.decompress(b) if "_gz_" in k else b

    if "positions_q16_gz_b64" in body:
        q = np.frombuffer(raw("positions_q16_gz_b64"), "<u2").reshape(3, -1).T
        v = np.asarray(body["pos_min"]) + q / 65535.0 * np.asarray(body["pos_span"])
    else:
        v = np.frombuffer(raw("positions_b64"), "<f4").reshape(-1, 3).astype(float)
    if "indices_u16_shuf_gz_b64" in body:
        r = np.frombuffer(raw("indices_u16_shuf_gz_b64"), np.uint8)
        f = r[: len(r) // 2].astype(np.uint32) * 256 + r[len(r) // 2:]
    elif "indices_gz_b64" in body or "indices_b64" in body:
        f = np.frombuffer(raw("indices_gz_b64" if "indices_gz_b64" in body else "indices_b64"), "<u4")
    else:
        return v.reshape(-1, 3, 3)
    return v[f.reshape(-1, 3)]


def _frame(axis: Dict[str, Any]) -> np.ndarray:
    """Rows u, v, w with w along the axis."""
    w = np.asarray(axis["direction"], dtype=float)
    u = np.cross(w, [1.0, 0, 0] if abs(w[0]) < 0.8 else [0, 1.0, 0])
    u /= np.linalg.norm(u)
    return np.array([u, np.cross(w, u), w])


def _samples(tri: np.ndarray, axis: Dict[str, Any], cell: float) -> Tuple[np.ndarray, np.ndarray]:
    """The surface as (cell across the motion, place along it). Faces that lie along the motion only slide, so they are skipped."""
    turn = axis["type"] == "turn"
    p = (tri - np.asarray(axis["point"], dtype=float)) @ _frame(axis).T
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    size = np.maximum(np.linalg.norm(n, axis=1), 1e-12)
    if turn:
        c = p.mean(axis=1)
        r = np.maximum(np.hypot(c[:, 0], c[:, 1]), 1e-9)
        along = np.abs(n[:, 1] * c[:, 0] - n[:, 0] * c[:, 1]) / r
        flat = p
    else:
        along, flat = np.abs(n[:, 2]), p[:, :, :2]
    keep = along > (0.02 if turn else 1e-3) * size
    p, flat = p[keep], flat[keep]
    if not len(p):
        return np.zeros(0, np.int64), np.zeros(0)
    k = np.ceil(np.linalg.norm(flat - np.roll(flat, 1, 1), axis=2).max(axis=1) / (cell * 0.7)).astype(int).clip(1, 1500)
    parts = []
    for m in np.unique(k):
        i, j = np.meshgrid(np.arange(m + 1), np.arange(m + 1), indexing="ij")
        ok = i + j <= m
        a, b = i[ok] / m, j[ok] / m
        t = p[k == m]
        for s in range(0, len(t), max(1, 4_000_000 // len(a))):  # keeps memory in bounds on big flat parts
            q = t[s:s + max(1, 4_000_000 // len(a))]
            x = (q[:, 0, None] * (1 - a - b)[None, :, None] + q[:, 1, None] * a[None, :, None] + q[:, 2, None] * b[None, :, None]).reshape(-1, 3)
            across = np.stack([np.hypot(x[:, 0], x[:, 1]), x[:, 2]], 1) if turn else x[:, :2]
            place = np.degrees(np.arctan2(x[:, 1], x[:, 0])) % 360.0 if turn else x[:, 2]
            c = np.floor(across / cell).astype(np.int64)
            key = (c[:, 0] + (1 << 24)) * (1 << 26) + c[:, 1] + (1 << 24)
            row = np.unique(np.stack([key, np.round(place * 20).astype(np.int64)], 1), axis=0)  # to 0.05
            parts.append(row)
    row = np.unique(np.concatenate(parts), axis=0)
    return row[:, 0], row[:, 1] / 20.0


def candidates(tris: Dict[str, np.ndarray], moving: Sequence[str], fixed: Sequence[str], axis: Dict[str, Any], reach: float) -> List[Tuple[float, str, str]]:
    """Pairs that could meet within `reach` (signed), nearest first, with about how far that is.

    Parts that slide along each other show up near 0. SolidCraft decides about those.
    """
    sign = 1.0 if reach > 0 else -1.0
    pts = [t.reshape(-1, 3) for t in tris.values() if len(t)]
    span = float(np.max(np.concatenate([p.max(0) for p in pts]).reshape(-1, 3).max(0) - np.concatenate([p.min(0) for p in pts]).reshape(-1, 3).min(0))) if pts else 0
    cell = max(CELL_MM, span / 2500.0)

    def join(names: Sequence[str]) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        got = [_samples(tris[n], axis, cell) for n in names]
        return np.concatenate([g[0] for g in got]), np.concatenate([g[1] for g in got]), np.repeat(np.arange(len(got)), [len(g[0]) for g in got])

    if not moving or not fixed:
        return []
    (fk, fp, fi), (mk, mp, mi) = join(fixed), join(moving)
    fp, mp = fp * sign, mp * sign
    if axis["type"] == "turn":  # once round, so that 350 degrees finds 10
        fp, mp = fp % 360.0, mp % 360.0
        fk, fp, fi = np.concatenate([fk, fk]), np.concatenate([fp, fp + 360.0]), np.concatenate([fi, fi])
    cells = np.unique(fk)
    here = np.isin(mk, cells)
    mk, mp, mi = mk[here], mp[here], mi[here]
    if not len(mk):
        return []
    base = min(fp.min(), mp.min()) - 1.0
    width = max(fp.max(), mp.max()) - base + 2.0
    order = np.lexsort((fp, fk))
    fk, fp, fi = fk[order], fp[order], fi[order]
    line = np.searchsorted(cells, fk) * width + (fp - base)
    ask = np.searchsorted(cells, mk) * width + (mp - base) - 0.02
    best: Dict[Tuple[int, int], float] = {}
    at = np.searchsorted(line, ask)
    todo = np.arange(len(mk))
    # Walk on past the nearest body, so that a rail in front doesn't hide the frame behind it
    for _ in range(400):
        ok = at < len(line)
        ok[ok] &= fk[at[ok]] == mk[todo[ok]]
        todo, at = todo[ok], at[ok]
        gap = fp[at] - mp[todo]
        ok = gap <= abs(reach)
        todo, at, gap = todo[ok], at[ok], gap[ok]
        if not len(todo):
            break
        pair = mi[todo] * len(fixed) + fi[at]
        o = np.lexsort((gap, pair))
        u, first = np.unique(pair[o], return_index=True)
        for x, g in zip(u.tolist(), gap[o][first].tolist()):
            key = divmod(x, len(fixed))
            best[key] = min(best.get(key, math.inf), g)
        at = at + 1
    return sorted((max(0.0, round(g, 2)), moving[m], fixed[f]) for (m, f), g in best.items())


# --- Asking SolidCraft -------------------------------------------------------


def _solidcraft(asm: Path, commands: List[Tuple[str, Dict[str, Any]]]) -> List[Any]:
    from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

    try:
        r = subprocess.run(
            [resolve_solidcraft_exe(), "run", "-", "--in", str(asm), "--results", "--quiet", "--allow-errors"],
            input=json.dumps({"commands": [{"command": c, "params": p} for c, p in commands]}),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
        )
    except subprocess.TimeoutExpired:
        raise MotionError("SolidCraft took too long to check this axis") from None
    try:
        got = json.loads(r.stdout)
    except ValueError:
        got = None
    if not isinstance(got, list):
        why = got["error"].get("error") if isinstance(got, dict) and isinstance(got.get("error"), dict) else r.stderr
        raise MotionError("SolidCraft can't check this axis: " + " ".join(str(why or "no reason given").split())[:300])
    return got


def _ask(asm: Path, axis: Dict[str, Any], moving: List[str], fixed: List[str], to: float, step: float) -> Dict[str, Any]:
    group = [("VM_Fixed", fixed), ("VM_Moving", moving)]
    cmds: List[Tuple[str, Dict[str, Any]]] = []
    for name, bodies in group:
        cmds += [("component.create", {"name": name, "parent": "root", "activate": False}), ("component.move_bodies", {"component": name, "bodies": bodies})]
    turn = axis["type"] == "turn"
    big = [[-360, 360]] if turn else [[-1e6, 1e6]]
    return _solidcraft(asm, [
        *cmds, ("occurrence.ground", {"occurrence": "VM_Fixed:1", "grounded": True}),
        ("joint.as_built", {"type": "revolute" if turn else "slider", "a": "VM_Fixed", "b": "VM_Moving", "name": "VM_Axis", "limits": big, "quiet": True,
                            "at": {"occurrence": "VM_Fixed", "point": list(axis["point"]), "z": list(axis["direction"])}}),
        ("joint.sweep", {"joint": "VM_Axis", "from": 0, "to": to, "step": step, "refine": 0.05, "occurrences": ["VM_Moving"], "against": ["VM_Fixed"], "budget_s": TIMEOUT_S - 60}),
    ])[-1]


def _step(reach: float, radius: float = 0.0) -> float:
    """Between samples. At most 1 mm of movement for the outermost point, so that two thin parts can't pass each other unseen."""
    per_mm = math.degrees(1.0 / max(radius, 1.0)) if radius else 1.0  # mm, or degrees for 1 mm at that radius
    return min(per_mm, max(0.25 * per_mm, abs(reach) / STEPS))


def _groups(pairs: List[Tuple[float, str, str]]) -> List[Tuple[List[str], List[str]]]:
    """Split the pairs so that each sweep stays within SolidCraft's limit."""
    out: List[Tuple[set, set]] = []
    by: Dict[str, set] = {}
    for _, m, f in pairs:
        by.setdefault(m, set()).add(f)
    for m, fs in by.items():
        for i in range(0, len(fs), MAX_BODIES - 1):
            part = set(sorted(fs)[i:i + MAX_BODIES - 1])
            spot = next((g for g in out if len(g[0] | {m}) + len(g[1] | part) <= MAX_BODIES), None)
            if spot is None:
                out.append(({m}, part))
            else:
                spot[0].add(m)
                spot[1].update(part)
    return [(sorted(a), sorted(b)) for a, b in out]


def _near(tri: np.ndarray, at: Vec) -> bool:
    p = tri.reshape(-1, 3)
    return bool(np.all(p.min(0) - 0.5 <= at) and np.all(p.max(0) + 0.5 >= at))


def _back(axis: Dict[str, Any], at: Vec, value: float) -> np.ndarray:
    """Where a point of a moving part is in the drawn pose."""
    d, p = np.asarray(axis["direction"], dtype=float), np.asarray(at, dtype=float)
    if axis["type"] != "turn":
        return p - d * value
    o, t = np.asarray(axis["point"], dtype=float), math.radians(-value)
    v = p - o
    return o + v * math.cos(t) + np.cross(d, v) * math.sin(t) + d * np.dot(d, v) * (1 - math.cos(t))


def _one_way(asm: Path, axis: Dict[str, Any], tris: Dict[str, np.ndarray], fixed: List[str], want: float) -> Dict[str, Any]:
    """How far the axis gets towards `want`, looking a little further to say how much room is left."""
    sign = 1.0 if want > 0 else -1.0
    reach = want + sign * max(5.0, abs(want) * 0.1)
    if axis["type"] == "turn":
        reach = max(-360.0, min(360.0, reach))
    pairs = candidates(tris, axis["bodies"], fixed, axis, reach)
    radius = 0.0
    if axis["type"] == "turn":
        pts_list = [tris[b].reshape(-1, 3) for b in axis["bodies"] if b in tris and len(tris[b])]
        if pts_list:
            p = np.concatenate(pts_list) - np.asarray(axis["point"], dtype=float)
            if len(p):
                radius = float(np.linalg.norm(np.cross(p, np.asarray(axis["direction"], dtype=float)), axis=1).max())
    step = _step(reach, radius)
    out: Dict[str, Any] = {"want": want, "looked_to": round(reach, 2), "stop": None, "hits": [], "at": None, "step": round(step, 3)}
    if not pairs:
        return out
    groups = _groups(pairs)
    with ThreadPoolExecutor(min(3, len(groups))) as ex:
        got = list(ex.map(lambda g: _ask(asm, axis, g[0], g[1], reach, step), groups))
    if any(g.get("budget_exceeded") for g in got):
        raise MotionError("SolidCraft ran out of time on this axis, so its stops are unknown")
    stops = [g for g in got if g.get("stopped_at") is not None and g.get("stopped_by") not in ("limit", None)]
    if stops:
        first = min(stops, key=lambda g: abs(g["stopped_at"]))
        out["stop"], out["at"] = round(first["stopped_at"], 2), (first["stopped_by"] or {}).get("at")
        near = sorted((abs(g - abs(out["stop"])), m, f) for g, m, f in pairs)
        near = [x for x in near if x[0] < max(1.0, 2 * step)]
        spot = [x for x in near if out["at"] and _near(tris[x[2]], out["at"]) and _near(tris[x[1]], _back(axis, out["at"], first["stopped_at"]))]
        out["hits"] = [[m, f] for _, m, f in spot or near][:3]
    return out


def _check_given(asm: Path, axis: Dict[str, Any], scene: Dict[str, Any]) -> Dict[str, Any]:
    skip = set(axis["flexible"])
    tris = {b["name"]: _triangles(b) for b in scene["bodies"] if b["name"] not in skip}
    axis = {**axis, "bodies": [b for b in axis["bodies"] if b in tris]}
    if not axis["bodies"]:
        raise MotionError("None of the parts on this axis are in the drawing")
    fixed = [b for b in tris if b not in set(axis["bodies"])]
    ways = [t for t in axis["travel"] if t]
    with ThreadPoolExecutor(2) as ex:
        got = list(ex.map(lambda w: _one_way(asm, axis, tris, fixed, w), ways))
    return {"ways": got}


def _rows(pose: Dict[str, Any]) -> np.ndarray:
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = pose["x"], pose["y"], pose["z"], pose["origin"]
    return m


def _check_joint(asm: Path, axis: Dict[str, Any]) -> Dict[str, Any]:
    """A joint made in SolidCraft: solve it, with its links and loops, and let SolidCraft find the stops."""
    init = _solidcraft(asm, [("joint.list", {"moving_only": True, "quiet": True}), ("component.list", {})])
    if len(init) < 2 or not isinstance(init[0], dict) or not isinstance(init[1], dict) or "joints" not in init[0] or "components" not in init[1]:
        raise MotionError("SolidCraft returned an incomplete response while listing joints")
    listed, comps = init[0], init[1]
    j = next((x for x in listed["joints"] if f"j{x['id']}" == axis["id"]), None)
    if j is None:
        raise MotionError("That joint is not in the assembly any more")
    v = j["values"][0]
    now, limits = float(v["value"]), v.get("limits")
    if not limits or limits[0] is None or limits[1] is None:
        if axis["type"] == "slide":
            raise MotionError("Give this joint limits in SolidCraft first, so its travel is known")
        limits = [now - 180.0, now + 180.0]
    n = 60
    cmds: List[Tuple[str, Dict[str, Any]]] = [
        ("motion.study", {"name": "VM_Study", "steps": n, "keys": [{"joint": j["id"], "points": [[0, limits[0]], [n, limits[1]]]}]}),
        ("motion.export", {"study": "VM_Study", "samples": n + 1}),
    ]
    ways = [w for w in limits if abs(w - now) > 1e-9]
    cmds += [("joint.sweep", {"joint": j["id"], "from": now, "to": w, "refine": 0.05, "budget_s": (TIMEOUT_S - 60) / 2}) for w in ways]  # SolidCraft picks a safe step
    got = _solidcraft(asm, cmds)
    if len(got) < 2 or not isinstance(got[1], dict) or "samples" not in got[1]:
        raise MotionError("SolidCraft returned an incomplete response while exporting motion samples")
    if any(isinstance(g, dict) and g.get("budget_exceeded") for g in got[2:]):
        raise MotionError("SolidCraft ran out of time on this joint, so its stops are unknown")
    bodies: Dict[str, List[str]] = {}
    where = {}
    for c in comps["components"]:
        for o in c.get("occurrences") or []:
            bodies[o["name"]] = c["bodies"] if len(c["occurrences"]) == 1 else []
        for o in c.get("children") or []:
            where[o["name"]] = _rows({"origin": [r[3] for r in o["transform"][:3]], **{k: [r[i] for r in o["transform"][:3]] for i, k in enumerate("xyz")}})
    poses, unseen = [], set()
    for i, s in enumerate(got[1]["samples"]):
        moves = {}
        for p in s["positions"]:
            base_tf = where.get(p["occurrence"], np.eye(4))
            try:
                base_inv = np.linalg.inv(base_tf)
            except np.linalg.LinAlgError:
                base_inv = np.eye(4)
            m = _rows(p["pose"]) @ base_inv
            if not np.allclose(m, np.eye(4), atol=1e-6):
                if not bodies.get(p["occurrence"]):
                    unseen.add(p["occurrence"])
                for b in bodies.get(p["occurrence"]) or []:
                    moves[b] = [round(float(x), 6) for x in m[:3].ravel()]
        poses.append({"value": round(limits[0] + (limits[1] - limits[0]) * i / n - now, 4), "moves": moves})
    out = []
    for w, g in zip(ways, got[2:]):
        by = g.get("stopped_by")
        stop = g.get("stopped_at") if by not in (None, "limit") else None
        names = [[(bodies.get(x) or [x])[0] for x in (by["a"], by["b"])]] if isinstance(by, dict) else []
        out.append({"want": round(w - now, 4), "looked_to": round(w - now, 4), "stop": round(stop - now, 2) if stop is not None else None, "hits": names,
                    "at": by.get("at") if isinstance(by, dict) else None, "loop": by == "loop"})
    return {"ways": out, "poses": poses, "travel": [round(x - now, 4) for x in limits], "unseen": sorted(unseen)}


# --- Results -----------------------------------------------------------------


def _key(model: Dict[str, Any], axis: Dict[str, Any]) -> str:
    text = json.dumps([VERSION, model["path"].stat().st_mtime_ns, {k: axis[k] for k in sorted(axis) if k != "result"}], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _file(live_dir: Path, model: Dict[str, Any], axis: Dict[str, Any]) -> Path:
    return Path(live_dir) / "motion" / f"{model['id']}.{axis['id']}.json"


def state(root: Path, live_dir: Path, model: Dict[str, Any], tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every axis with its last result. `old` means the CAD or the axis changed since."""
    out = axes(root, model, tree)
    for a in out:
        kept = _safe_read_json(_file(live_dir, model, a))
        res = dict(kept["result"]) if isinstance(kept, dict) and isinstance(kept.get("result"), dict) else None
        a["result"] = res
        a["old"] = bool(res is not None) and kept.get("key") != _key(model, {k: v for k, v in a.items() if k != "result"})
        if a["old"] and isinstance(a["result"], dict):
            a["result"].pop("poses", None)
    return out


def check(root: Path, live_dir: Path, model_id: str, axis_id: str) -> Dict[str, Any]:
    from env_core import workbench_modes

    root = Path(root).resolve()
    model = next((m for m in cad_model.find_models(root) if m["id"] == model_id), None)
    if model is None:
        raise MotionError("That assembly is not in this project")
    axis = next((a for a in axes(root, model, workbench_modes.product_tree(root, model["path"])) if a["id"] == axis_id), None)
    if axis is None:
        raise MotionError("That axis is not in this project any more")
    if axis["problem"]:
        raise MotionError(axis["problem"])
    key = _key(model, axis)
    if axis["source"] == "cad":
        result = _check_joint(model["path"], axis)
    else:
        if cad_model.model_status(live_dir, model)["state"] != "ready":
            raise MotionError("Wait until the model has been drawn from the current CAD file")
        scene = _safe_read_json(cad_model._files(live_dir, model["id"])[0])
        result = {**_check_given(model["path"], axis, scene or {"bodies": []}), "unseen": cad_model.model_status(live_dir, model)["missing_parts"]}
    _atomic_write_json(_file(live_dir, model, axis), {"key": key, "result": result})
    return result
