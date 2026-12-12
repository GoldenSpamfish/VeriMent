"""Abstract CAD Platform Adapter Contract & Registry (`cad_adapters`).

Decouples VeriMent's multi-domain verification core from any single CAD kernel.
Out of the box, VeriMent ships with two built-in adapters:
  1. `solidcraft` — First-class bundled SolidCraft (`.sc`) B-Rep adapter (sketch hygiene,
     DFM lint, mate continuity, retention graph, cavity flood-fill, voxel FEA, STL export).
  2. `step_stl`   — Universal kernel-agnostic adapter for `.step` / `.stp` / `.stl` / `.3mf` / `.obj`
     exports from Fusion 360, FreeCAD, Onshape, SolidWorks, OpenSCAD, or build123d.

Contributors can add new CAD platforms (e.g., `freecad`, `onshape`, `fusion360`, `build123d`)
by subclassing `CADAdapter` and registering via `@register_cad_adapter` (see `cad_adapters/CONTRIBUTING.md`).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import importlib.util
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Type

import trimesh

from env_core.schema import DesignIR, GradeCard


class CADAdapter(ABC):
    """Interface implemented by every CAD platform adapter in `cad_adapters/`."""

    adapter_id: str = "base"
    display_name: str = "Base CAD Adapter"
    file_extensions: Tuple[str, ...] = ()

    @abstractmethod
    def is_available(self) -> Tuple[bool, str]:
        """Return `(available, detail_str)` probing whether this CAD backend is installed."""

    @abstractmethod
    def discover_bodies(self, source_path: Path, cache_root: Path) -> List[str]:
        """Return body / part names contained in a CAD assembly or geometry source."""

    @abstractmethod
    def export_meshes(
        self,
        source_path: Path,
        body_names: Sequence[str],
        cache_root: Path,
        *,
        quality: str = "standard",
    ) -> Dict[str, trimesh.Trimesh]:
        """Return watertight `trimesh.Trimesh` objects keyed by body name (content-cached)."""

    @abstractmethod
    def run_cad_checks(self, design: DesignIR, out_dir: Path) -> List[GradeCard]:
        """Execute CAD-level DFM, sketch, mate, retention, assembly, and FEA checks for `design`."""


CAD_ADAPTERS: Dict[str, Type[CADAdapter]] = {}


def register_cad_adapter(cls: Type[CADAdapter]) -> Type[CADAdapter]:
    """Class decorator registering a `CADAdapter` implementation by its `adapter_id`."""
    CAD_ADAPTERS[cls.adapter_id.lower()] = cls
    return cls


def list_cad_adapters() -> List[Dict[str, object]]:
    """Return availability & metadata for every registered CAD adapter."""
    out: List[Dict[str, object]] = []
    for aid, cls in sorted(CAD_ADAPTERS.items()):
        inst = cls()
        ok, detail = inst.is_available()
        out.append({
            "adapter_id": aid,
            "display_name": inst.display_name,
            "file_extensions": list(inst.file_extensions),
            "available": ok,
            "detail": detail,
        })
    return out


def _load_custom_adapter_file(plugin_path: Path) -> CADAdapter:
    """Dynamically load a project-local `CADAdapter` subclass from a Python file."""
    spec = importlib.util.spec_from_file_location(f"veriment_cad_{plugin_path.stem}", str(plugin_path))
    if not spec or not spec.loader:
        raise ImportError(f"Could not load CAD adapter plugin: {plugin_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for obj in vars(mod).values():
        if isinstance(obj, type) and issubclass(obj, CADAdapter) and obj is not CADAdapter:
            return obj()
    raise ValueError(f"No CADAdapter subclass found in {plugin_path}")


def resolve_cad_adapter(design: DesignIR) -> CADAdapter:
    """Resolve the active `CADAdapter` for `design` (explicit config, plugin path, or file-extension auto-detect)."""
    mech = design.mechanical or {}
    explicit = str(mech.get("cad_adapter") or "").strip()
    if explicit:
        key = explicit.lower()
        if key in CAD_ADAPTERS:
            return CAD_ADAPTERS[key]()
        cand = design.resolve_path(explicit)
        if cand.exists() and cand.suffix.lower() == ".py":
            return _load_custom_adapter_file(cand)
        raise ValueError(
            f"Unknown mechanical.cad_adapter={explicit!r}. Registered: {sorted(CAD_ADAPTERS.keys())}"
        )

    # Auto-detect from declared files in system.yaml
    has_sc = bool(mech.get("assembly_sc")) or any(
        str(p).lower().endswith(".sc") for p in (mech.get("part_files") or [])
    )
    if has_sc and "solidcraft" in CAD_ADAPTERS:
        return CAD_ADAPTERS["solidcraft"]()
    if "step_stl" in CAD_ADAPTERS:
        return CAD_ADAPTERS["step_stl"]()
    # Fallback to first registered adapter
    first_cls = next(iter(CAD_ADAPTERS.values()))
    return first_cls()
