"""C-accelerated YAML loading (`CSafeLoader`) with mtime+size file caching (`env_core.fast_yaml`).

Drop-in replacement for `yaml.safe_load` that uses libyaml's `CSafeLoader` (~7x faster than
pure-Python `SafeLoader`) and caches parsed read-only YAML files keyed by `(path, mtime_ns, size)`.
Returns deep copies by default on cached reads when `copy_result=True` so callers can mutate safely.
"""

from __future__ import annotations

import copy
from pathlib import Path
import threading
from typing import Any, Dict, Tuple

import yaml

_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)

_LOCK = threading.Lock()
_FILE_CACHE: Dict[str, Tuple[int, int, Any]] = {}
_MAX_CACHE = 256


def safe_load(stream: str | bytes) -> Any:
    """Parse YAML text/bytes using C-accelerated CSafeLoader when available."""
    return yaml.load(stream, Loader=_LOADER)


def safe_dump(data: Any, **kwargs: Any) -> str:
    """Dump YAML using C-accelerated CSafeDumper when available."""
    kwargs.setdefault("Dumper", _DUMPER)
    return yaml.dump(data, **kwargs)


def load_yaml_file(path: str | Path, *, copy_result: bool = True) -> Any:
    """Load a YAML file with C-accelerated parsing and `(mtime_ns, size)` caching."""
    p = Path(path)
    try:
        st = p.stat()
        key = str(p.resolve())
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return safe_load(p.read_text(encoding="utf-8"))

    with _LOCK:
        hit = _FILE_CACHE.get(key)
        if hit is not None and hit[0] == sig[0] and hit[1] == sig[1]:
            val = hit[2]
            return copy.deepcopy(val) if copy_result else val

    parsed = safe_load(p.read_text(encoding="utf-8"))
    with _LOCK:
        if len(_FILE_CACHE) >= _MAX_CACHE:
            _FILE_CACHE.pop(next(iter(_FILE_CACHE)))
        _FILE_CACHE[key] = (sig[0], sig[1], parsed)
    return copy.deepcopy(parsed) if copy_result else parsed


def clear_cache() -> None:
    """Clear the YAML file cache (primarily for tests)."""
    with _LOCK:
        _FILE_CACHE.clear()
