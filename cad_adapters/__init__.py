"""Pluggable CAD Platform Adapters for VeriMent (`cad_adapters`)."""

from cad_adapters.base import (
    CAD_ADAPTERS,
    CADAdapter,
    list_cad_adapters,
    register_cad_adapter,
    resolve_cad_adapter,
)

# Register built-in adapters
from cad_adapters import step_stl  # noqa: F401
from cad_adapters import solidcraft  # noqa: F401

__all__ = [
    "CADAdapter",
    "CAD_ADAPTERS",
    "register_cad_adapter",
    "resolve_cad_adapter",
    "list_cad_adapters",
]
