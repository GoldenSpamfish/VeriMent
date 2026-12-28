"""How long something takes, learned from the last times this computer did it.

    with waits.on(live_dir, "model", kind="draw", size=sc.stat().st_size, what=str(sc)) as w:
        ...
        w.at(3, 10)          # optional: real progress, when the work can count it

    waits.active(live_dir)   # what is running now: [{"key", "for_s", "expect_s", "share"}]

An estimate comes from the same file last time, or else from how fast this kind of work usually goes here for its size, or
else from a rough first guess, which is marked as one. Times are kept per computer in `~/.veriment/timings.json`.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import statistics
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

KEEP = 16
# Seconds to start with, and seconds for each unit of size, before this computer has done one. Measured on a 2-core cloud session
FIRST = {
    "draw": (4, 2.4e-6), "draw_cold": (10, 6e-6), "compare": (10, 5e-6), "plan": (3, 0.02), "plan_first": (6, 0.15), "links": (3, 1.2e-6), "volumes": (2, 9),
    "preview": (4, 4e-6), "apply": (8, 5e-6), "motion": (10, 0.2), "sync": (4, 0), "combine": (12, 4e-6), "relink": (15, 3e-6), "slim": (2, 7e-8),
    "board": (2, 1.6e-5), "fea": (2.6, 0.028), "cfd": (30, 730),
}
_lock = threading.Lock()
_now: Dict[str, Dict[str, "Wait"]] = {}
_file_cache_key: Optional[tuple[str, int, int]] = None
_file_cache_val: Dict[str, List[List[Any]]] = {}


def _file() -> Path:
    return Path(os.environ.get("VERIMENT_HOME") or Path.home() / ".veriment") / "timings.json"


def _load() -> Dict[str, List[List[Any]]]:
    global _file_cache_key, _file_cache_val
    p = _file()
    try:
        st = p.stat()
    except OSError:
        return {}
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _file_cache_key == key:
        return {k: list(v) for k, v in _file_cache_val.items()}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        out = d if isinstance(d, dict) else {}
        _file_cache_key = key
        _file_cache_val = out
        return {k: list(v) for k, v in out.items()}
    except (OSError, ValueError):
        return {}


def _id(what: str) -> str:
    return hashlib.sha256(what.encode()).hexdigest()[:12]


def guess(kind: str, size: float = 0, what: str = "") -> Optional[Dict[str, Any]]:
    """`{"s": seconds, "sure": bool}`, or None when nothing is known."""
    rows = [r for r in _load().get(kind) or [] if isinstance(r, list) and len(r) == 3]
    same = [r for r in rows if what and r[0] == _id(what) and (not size or 0.7 * size <= r[1] <= 1.4 * size)]
    if same:
        return {"s": float(same[-1][2]), "sure": True}
    base, each = FIRST.get(kind, (0, 0))
    if rows:
        if size and each:  # how much faster or slower than the first guess this computer turned out to be
            return {"s": (base + each * size) * statistics.median(r[2] / max(base + each * r[1], 0.1) for r in rows), "sure": True}
        return {"s": statistics.median(r[2] for r in rows), "sure": True}
    return {"s": base + each * size, "sure": False} if base else None


def learn(kind: str, size: float, what: str, took: float) -> None:
    global _file_cache_key, _file_cache_val
    with _lock:
        d = _load()
        raw_rows = d.get(kind) or []
        rows = [r for r in raw_rows if isinstance(r, list) and len(r) == 3 and r[0] != _id(what)]
        d[kind] = [*rows, [_id(what), size, round(took, 2)]][-KEEP:]
        p = _file()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            t = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            t.write_text(json.dumps(d), encoding="utf-8")
            os.replace(t, p)
            st = p.stat()
            _file_cache_key = (str(p), st.st_mtime_ns, st.st_size)
            _file_cache_val = d
        except OSError:
            pass  # an estimate is never worth an error


class Wait:
    def __init__(self, key: str, expect: Optional[Dict[str, Any]]) -> None:
        self.key, self.t, self.expect, self.share, self.note = key, time.time(), expect, None, ""

    def at(self, done: float, total: float, note: str = "") -> None:
        self.share, self.note = (min(1.0, done / total) if total else None), note

    def row(self) -> Dict[str, Any]:
        went = time.time() - self.t
        expect, sure = (self.expect["s"], self.expect["sure"]) if self.expect else (None, False)
        if self.share and self.share > 0.08 and went > 2:  # real progress knows better than the last time
            by_share = went / self.share
            expect = by_share if expect is None else expect * (1 - self.share) + by_share * self.share
            sure = True
        return {"key": self.key, "for_s": round(went, 1), "expect_s": round(expect, 1) if expect else None, "sure": sure, "share": self.share, "note": self.note}


@contextmanager
def on(live_dir: Any, key: str, *, kind: str, size: float = 0, what: str = "") -> Iterator[Wait]:
    w, at = Wait(key, guess(kind, size, what)), str(live_dir)
    with _lock:
        _now.setdefault(at, {})[key] = w
    try:
        yield w
        learn(kind, size, what or key, time.time() - w.t)  # not after an error, which ends early
    finally:
        with _lock:
            bucket = _now.get(at)
            if bucket is not None and bucket.get(key) is w:
                del bucket[key]
                if not bucket:
                    del _now[at]


def active(live_dir: Any) -> List[Dict[str, Any]]:
    with _lock:
        return [w.row() for w in _now.get(str(live_dir), {}).values()]


def words(s: float) -> str:
    """12 s, 3 min, 1.5 hours: as exact as an estimate deserves."""
    if s < 50:
        return f"{max(5, round(s / 5) * 5)} s"
    if s < 55 * 60:
        return f"{max(1, round(s / 60))} min"
    h = round(s / 1800) / 2
    return f"{h:g} hour{'' if h == 1 else 's'}"


__all__ = ["active", "guess", "learn", "on", "words"]
