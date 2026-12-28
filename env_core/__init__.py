"""Antigravity Hardware Verification Environment (`env_core`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from env_core.schema import (
        ArtifactRef,
        CoverageItem,
        CoverageReport,
        Culprit,
        DesignIR,
        GradeCard,
        Metric,
        Status,
        Tier,
    )

__all__ = [
    "ArtifactRef",
    "CoverageItem",
    "CoverageReport",
    "Culprit",
    "DesignIR",
    "GradeCard",
    "Metric",
    "Status",
    "Tier",
]

_LAZY_SCHEMA_EXPORTS = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name in _LAZY_SCHEMA_EXPORTS:
        from env_core import schema

        val = getattr(schema, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _LAZY_SCHEMA_EXPORTS)
