"""Pluggable External Inventory System Adapters (`inventory_adapters`)."""

from inventory_adapters.base import (
    INVENTORY_ADAPTERS,
    InventoryAdapter,
    get_inventory_adapter,
    list_inventory_adapters,
    register_inventory_adapter,
)
from inventory_adapters import csv_sheets  # noqa: F401
from inventory_adapters import homebox  # noqa: F401
from inventory_adapters import inventree  # noqa: F401
from inventory_adapters import native_git  # noqa: F401

__all__ = [
    "INVENTORY_ADAPTERS",
    "InventoryAdapter",
    "get_inventory_adapter",
    "list_inventory_adapters",
    "register_inventory_adapter",
]
