"""Backward-compatibility package shim for `antigravity_cad`.

All SolidCraft B-Rep verification engines now live inside Veriment at
`cad_adapters/solidcraft/engine/` so collaborators get the entire hardware
design & verification workflow in ONE repository.

This shim uses a `sys.meta_path` import aliaser so that importing any module via
`antigravity_cad.<mod>` resolves to the EXACT SAME module object in `sys.modules`
as `cad_adapters.solidcraft.engine.<mod>` — preventing dual module loading,
duplicated singletons (`_SC_VERSION_CACHE`, `_INTERFERENCE_CANARY_CACHE`, etc.),
and broken `isinstance()` checks across import paths, while preserving
`python -m antigravity_cad.<mod>` CLI invocations.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from typing import Any, Optional, Sequence

_ALIAS_PREFIX = "antigravity_cad."
_TARGET_PREFIX = "cad_adapters.solidcraft.engine."
_ENGINE_DIR = (Path(__file__).resolve().parent.parent / "cad_adapters" / "solidcraft" / "engine").resolve()


class _EngineAliasLoader(importlib.abc.Loader):
    """Loader that aliases `antigravity_cad.<submod>` to `cad_adapters.solidcraft.engine.<submod>`."""

    def __init__(self, target_name: str, target_spec: importlib.machinery.ModuleSpec) -> None:
        self.target_name = target_name
        self.target_spec = target_spec

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType:
        mod = importlib.import_module(self.target_name)
        sys.modules[spec.name] = mod
        return mod

    def exec_module(self, module: ModuleType) -> None:
        # Target module was already executed by `importlib.import_module(self.target_name)`.
        return None

    def get_code(self, fullname: str) -> Any:
        loader = self.target_spec.loader
        if loader is not None and hasattr(loader, "get_code"):
            return loader.get_code(self.target_name)
        return None

    def get_source(self, fullname: str) -> Optional[str]:
        loader = self.target_spec.loader
        if loader is not None and hasattr(loader, "get_source"):
            return loader.get_source(self.target_name)
        return None

    def is_package(self, fullname: str) -> bool:
        loader = self.target_spec.loader
        if loader is not None and hasattr(loader, "is_package"):
            return bool(loader.is_package(self.target_name))
        return self.target_spec.submodule_search_locations is not None


class _EngineAliasFinder(importlib.abc.MetaPathFinder):
    """MetaPathFinder aliasing `antigravity_cad.*` -> `cad_adapters.solidcraft.engine.*`."""

    def find_spec(
        self,
        fullname: str,
        path: Optional[Sequence[str]] = None,
        target: Optional[ModuleType] = None,
    ) -> Optional[importlib.machinery.ModuleSpec]:
        if not fullname.startswith(_ALIAS_PREFIX):
            return None
        target_name = _TARGET_PREFIX + fullname[len(_ALIAS_PREFIX) :]
        target_spec = importlib.util.find_spec(target_name)
        if target_spec is None:
            return None
        is_pkg = target_spec.submodule_search_locations is not None
        spec = importlib.machinery.ModuleSpec(
            name=fullname,
            loader=_EngineAliasLoader(target_name, target_spec),
            origin=target_spec.origin,
            is_package=is_pkg,
        )
        if is_pkg and target_spec.submodule_search_locations is not None:
            spec.submodule_search_locations = list(target_spec.submodule_search_locations)
        return spec


if not any(isinstance(f, _EngineAliasFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _EngineAliasFinder())

# Expose the real engine directory on `__path__` for callers/tests inspecting the shim location;
# `_EngineAliasFinder` at `sys.meta_path[0]` intercepts all `antigravity_cad.*` imports first so
# `PathFinder` never loads a duplicate second copy.
__path__: list[str] = [str(_ENGINE_DIR)]

import cad_adapters.solidcraft.engine as _engine  # noqa: E402
from cad_adapters.solidcraft.engine import (  # noqa: E402
    SolidCraftSession,
    __all__,
    __version__,
    get_solidcraft_version,
    paint_3mf_supports,
    render_gcode_3d_preview,
    sanitize_filename,
    sc_client,
    supports_068,
    textconv,
    warm_session,
)

# Pre-alias already-loaded engine submodules so `from antigravity_cad import sc_client`
# and `import antigravity_cad.sc_client` immediately share the exact module instance.
for _mod_name, _mod_obj in list(sys.modules.items()):
    if _mod_name.startswith(_TARGET_PREFIX) and _mod_obj is not None:
        sys.modules[_ALIAS_PREFIX + _mod_name[len(_TARGET_PREFIX) :]] = _mod_obj


def __getattr__(name: str) -> Any:
    if hasattr(_engine, name):
        return getattr(_engine, name)
    try:
        mod = importlib.import_module(_TARGET_PREFIX + name)
    except ModuleNotFoundError as exc:
        if exc.name == _TARGET_PREFIX + name:
            raise AttributeError(f"module 'antigravity_cad' has no attribute {name!r}") from exc
        raise
    sys.modules[_ALIAS_PREFIX + name] = mod
    setattr(sys.modules[__name__], name, mod)
    return mod
