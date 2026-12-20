"""Standalone Git-managed Photo-First Parts Inventory & Visual Locator (`inventory_core`)."""

from inventory_core.schema import (
    BBox,
    DesignPolicy,
    ElevationStatus,
    FollowUpRequest,
    InventoryItem,
    ItemLifecycle,
    LocationNode,
)
from inventory_core.store import InventoryStore, init_inventory_repo

__all__ = [
    "BBox",
    "DesignPolicy",
    "ElevationStatus",
    "FollowUpRequest",
    "InventoryItem",
    "InventoryStore",
    "ItemLifecycle",
    "LocationNode",
    "init_inventory_repo",
]
