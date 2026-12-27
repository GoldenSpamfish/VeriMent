"""How a result was solved, and a hand calculation beside it. Every simulation view carries both.

`method` says how, in a few short lines (all optional but `solver` and `analysis`):

    method:
      solver: CalculiX 2.21
      analysis: Static structural
      mesh: 27,000 ten-node tets, 3 mm, finer at fillets
      loads: 38.6 N on the tip
      held: Four bolt faces, fixed
      assumes: Solid ABS. Screws not modeled
      accuracy: About 10% on deflection. Not checked on a real part

`hand` is a list of checks a person could redo with a calculator:

    hand:
      - {what: Tip deflection, by_hand: 0.16, solved: 0.17, unit: mm, how: "F L³ / 3 E I, arm as a bar 85 mm long"}

The page works out how far apart the two are. A big gap is worth explaining, not hiding: say why in `note`.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np

FIELDS = ("solver", "analysis", "mesh", "loads", "held", "assumes", "checked", "accuracy")
MISSING = "This view shows solved numbers but not how. Add method: (solver, analysis, mesh, loads, held, assumes)"


def _t(v: Any, most: int = 300) -> str:
    return " ".join(str(v).split())[:most] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def _n(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def clean(method: Any) -> Dict[str, str]:
    """Only the known lines, in a fixed order."""
    return {k: t for k in FIELDS if (t := _t(method.get(k)))} if isinstance(method, Mapping) else {}


def clean_hand(rows: Any) -> List[Dict[str, Any]]:
    out = []
    for r in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(r, Mapping) or not _t(r.get("what")) or _n(r.get("by_hand")) is None:
            continue
        out.append({"what": _t(r["what"], 80), "by_hand": _n(r["by_hand"]), "solved": _n(r.get("solved")), "unit": _t(r.get("unit"), 16), "how": _t(r.get("how")), "note": _t(r.get("note"))})
    return out[:12]


def problems(method: Any, hand: Any) -> List[str]:
    """What an author should fix. Shown on the view itself."""
    out = []
    if method is not None and not isinstance(method, Mapping):
        out.append("method should be named fields: " + ", ".join(FIELDS))
    elif method:
        odd = [str(k) for k in method if k not in FIELDS]
        if odd:
            out.append(f"method doesn't know {', '.join(odd)}. It takes: {', '.join(FIELDS)}")
        lost = [k for k in ("solver", "analysis") if not _t(method.get(k))]
        if lost:
            out.append(f"method needs {' and '.join(lost)}")
    if hand is not None and (not isinstance(hand, (list, tuple)) or len(clean_hand(hand)) != len(hand)):
        out.append("Each hand calculation needs what and by_hand (a number), at most 12 in all")
    return out


# --- Hand calculations a solver can fill in by itself ---------------------------------


def section(mesh: Any, origin: Sequence[float], normal: Sequence[float]) -> Optional[Dict[str, Any]]:
    """Area, centroid and second moments where a plane cuts a closed mesh, from the outline alone."""
    import trimesh

    n = np.asarray(normal, float)
    n = n / np.linalg.norm(n)
    seg, faces = trimesh.intersections.mesh_plane(mesh, n, np.asarray(origin, float), return_faces=True)
    if not len(seg):
        return None
    u = np.cross(n, [1.0, 0, 0] if abs(n[0]) < 0.9 else [0, 1.0, 0])
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    # Walk every outline with the material on its left, so holes subtract
    way = np.cross(n, mesh.face_normals[faces])
    flip = np.einsum("ij,ij->i", seg[:, 1] - seg[:, 0], way) < 0
    seg[flip] = seg[flip][:, ::-1]
    p = seg - np.asarray(origin, float)
    x0, y0, x1, y1 = p[:, 0] @ u, p[:, 0] @ v, p[:, 1] @ u, p[:, 1] @ v
    c = x0 * y1 - x1 * y0
    area = c.sum() / 2
    if area <= 1e-9:
        return None
    cx, cy = ((x0 + x1) * c).sum() / 6 / area, ((y0 + y1) * c).sum() / 6 / area
    ixx = ((y0 * y0 + y0 * y1 + y1 * y1) * c).sum() / 12 - area * cy * cy
    iyy = ((x0 * x0 + x0 * x1 + x1 * x1) * c).sum() / 12 - area * cx * cx
    ixy = ((x0 * y1 + 2 * x0 * y0 + 2 * x1 * y1 + x1 * y0) * c).sum() / 24 - area * cx * cy
    return {"area": float(area), "at": np.asarray(origin, float) + cx * u + cy * v, "u": u, "v": v, "I": np.array([[ixx, -ixy], [-ixy, iyy]]), "pts": np.c_[np.r_[x0, x1] - cx, np.r_[y0, y1] - cy]}


def cantilever(mesh: Any, held_at: Sequence[float], load_at: Sequence[float], force: Sequence[float], e_mpa: float, cuts: int = 40) -> Optional[Dict[str, float]]:
    """Beam theory on the real, changing cross-section: tip deflection and the highest bending stress. mm, N, MPa.

    Returns None when the part is too stubby for beam theory (shorter than twice its depth), or the load barely bends it.
    """
    a, b, f = (np.asarray(q, float) for q in (held_at, load_at, force))
    axis = b - a
    length = float(np.linalg.norm(axis))
    if length < 1e-6 or not np.linalg.norm(f):
        return None
    axis /= length
    side = f - (f @ axis) * axis
    if np.linalg.norm(side) < 0.2 * np.linalg.norm(f):
        return None
    step = length / cuts
    bend = np.zeros(2)
    worst, deep, used = 0.0, 0.0, 0
    for i in range(cuts):
        s = (i + 0.5) * step
        cut = section(mesh, a + axis * s, axis)
        if cut is None:
            continue
        used += 1
        fu, fv = side @ cut["u"], side @ cut["v"]
        m = np.array([-fv, fu]) * (length - s)  # moment about u, then about v
        curve = np.linalg.solve(cut["I"], m)
        p = cut["pts"]
        worst = max(worst, float(np.abs(curve[0] * p[:, 1] - curve[1] * p[:, 0]).max()))
        w = side / np.linalg.norm(side)
        span = p @ np.array([w @ cut["u"], w @ cut["v"]])
        deep = max(deep, float(np.ptp(span)))
        bend += np.array([curve[1], -curve[0]]) * (length - s) * step / e_mpa
    if used < cuts * 0.8 or length < 2 * deep:
        return None
    return {"deflection_mm": float(np.linalg.norm(bend)), "stress_mpa": worst, "length_mm": length, "depth_mm": deep}
