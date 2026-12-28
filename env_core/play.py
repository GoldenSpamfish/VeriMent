"""A recorded run of a machine, played on the 3D model: `kind: play` in a view.

A script in the project works out the run and records where each part is. The workbench then plays it on the real CAD parts:

    from env_core.play import Recorder
    r = Recorder()
    r.say(0, "The lift takes a frame")          # a step: what a person reads, and can jump to
    r.pose(["Lift", "Hook"], 0, drawn)          # 4x4, from where the CAD draws the part to where it is now. mm
    r.pose(["Lift", "Hook"], 2.5, raised)       # in between, parts move straight and turn evenly
    r.show(["Frame_2"], 2.5, False)             # parts can come and go
    r.save("views/build-run.play.json", made_from=["sim/build_run.py"], root=project)

    # views/build-run.yaml
    title: Build run
    kind: play
    play: build-run.play.json
    speed: 10                                   # how much faster than real it starts
    camera: {from: [900, 1700, 2000], at: [700, 300, 950]}    # optional. mm, where the reader looks from
    summary: One sentence. Say what the run doesn't show or check.

A part belongs to one group: record parts that move together with one call, always in the same grouping.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import uuid

import numpy as np
from scipy.spatial.transform import Rotation, Slerp

MOST_BYTES = 20 * 1024**2


class Recorder:
    def __init__(self) -> None:
        self.steps: List[Dict[str, Any]] = []
        self.tracks: Dict[Tuple[str, ...], List[Tuple[float, np.ndarray]]] = {}
        self.seen: Dict[Tuple[str, ...], List[Tuple[float, bool]]] = {}

    def say(self, t: float, text: str) -> None:
        self.steps.append({"t": round(float(t), 3), "say": text})

    def pose(self, parts: Iterable[str], t: float, m: Any) -> None:
        parts_t = tuple(parts)
        if not parts_t:
            raise ValueError("pose requires at least one part name")
        m = np.asarray(m, float)
        rows = self.tracks.setdefault(parts_t, [])
        if rows and t < rows[-1][0] - 1e-9:
            raise ValueError(f"{parts_t[0]}: record poses in order of time")
        rows.append((float(t), m if m.shape == (4, 4) else np.vstack([m, [0, 0, 0, 1]])))

    def show(self, parts: Iterable[str], t: float, on: bool) -> None:
        self.seen.setdefault(tuple(parts), []).append((float(t), bool(on)))

    def seconds(self) -> float:
        return max([r[-1][0] for r in self.tracks.values()] + [s["t"] for s in self.steps] + [0.0])

    def data(self, mm: float = 0.3, deg: float = 0.15) -> Dict[str, Any]:
        """The run without the poses a straight move between its neighbors gives anyway, to within `mm` and `deg`."""
        where: Dict[str, Tuple[str, ...]] = {}
        for k in self.tracks:
            for p in k:
                if where.setdefault(p, k) != k:
                    raise ValueError(f"{p} is in two groups that move")
        out = []
        for parts, rows in self.tracks.items():
            t = np.array([r[0] for r in rows])
            t = t + np.arange(len(t)) * 1e-9
            pos, rot = np.array([r[1][:3, 3] for r in rows]), Rotation.from_matrix(np.array([r[1][:3, :3] for r in rows]))
            keep = _needed(t, pos, rot, mm, deg)
            q = rot.as_quat()
            for a, b in zip(keep, keep[1:]):  # the short way round
                if np.dot(q[a], q[b]) < 0:
                    q[b] = -q[b]
            out.append({"parts": list(parts), "keys": [[round(float(t[i]), 3), *np.round(pos[i], 2).tolist(), *np.round(q[i], 5).tolist()] for i in keep]})
        return {"schema": 1, "seconds": round(self.seconds(), 2), "steps": sorted(self.steps, key=lambda s: s["t"]), "tracks": out,
                "shown": [{"parts": list(k), "keys": [[round(t, 3), int(on)] for t, on in v]} for k, v in self.seen.items()]}

    def save(self, path: str | Path, *, root: str | Path = ".", made_from: Sequence[str] = (), mm: float = 0.3, deg: float = 0.15) -> Dict[str, Any]:
        d = self.data(mm, deg)
        d["made_from"] = {m: hashlib.sha256((Path(root) / m).read_bytes()).hexdigest() for m in made_from}
        dst = Path(root, path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.parent / f".{dst.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp.write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
            last_exc: Optional[OSError] = None
            for attempt in range(6):
                try:
                    os.replace(tmp, dst)
                    return d
                except PermissionError as exc:
                    last_exc = exc
                    time.sleep(0.005 * (attempt + 1))
            if last_exc is not None:
                raise last_exc
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise
        return d


def _needed(t: np.ndarray, pos: np.ndarray, rot: Rotation, mm: float, deg: float) -> List[int]:
    keep, todo = {0, len(t) - 1}, [(0, len(t) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        f = (t[a + 1:b] - t[a]) / (t[b] - t[a])
        off = np.linalg.norm(pos[a] + f[:, None] * (pos[b] - pos[a]) - pos[a + 1:b], axis=1) / mm
        turn = np.degrees((Slerp([0, 1], rot[[a, b]])(f).inv() * rot[a + 1:b]).magnitude()) / deg
        e = np.maximum(off, turn)
        i = int(np.argmax(e))
        if e[i] > 1:
            keep.add(a + 1 + i)
            todo += [(a, a + 1 + i), (a + 1 + i, b)]
    return sorted(keep)


def read(path: Path) -> Tuple[Dict[str, Any], str]:
    """The run, and what is wrong with it."""
    try:
        if path.stat().st_size > MOST_BYTES:
            return {}, f"{path.name} is over 20 MB"
        d = json.loads(path.read_text(encoding="utf-8"))
        ok = d["seconds"] > 0 and all(isinstance(x["parts"], list) and all(len(k) == 8 for k in x["keys"]) and x["keys"] for x in d["tracks"]) and all("say" in s and "t" in s for s in d["steps"])
    except (OSError, ValueError, KeyError, TypeError):
        ok = False
    return (d, "") if ok else ({}, f"{path.name} isn't a run made with env_core.play")
