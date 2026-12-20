"""Abstract Inventory Adapter Contract & Global Registry (`inventory_adapters.base`)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List

from inventory_core.schema import InventoryItem, LocationNode


class InventoryAdapter(ABC):
    """Interface allowing external inventory systems to sync with Veriment."""

    adapter_id: str = "base"
    display_name: str = "Base Inventory Adapter"
    description: str = ""
    supports_export: bool = True

    @abstractmethod
    def import_items(self, source: str, options: Dict[str, Any] | None = None) -> Dict[str, List[Any]]:
        """Import items & locations from `source`, returning `{'items': [...], 'locations': [...]}`."""

    @abstractmethod
    def export_items(
        self,
        items: List[InventoryItem],
        locations: List[LocationNode],
        destination: str,
        options: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Export items & locations to `destination`, returning summary metadata."""


INVENTORY_ADAPTERS: Dict[str, InventoryAdapter] = {}


def register_inventory_adapter(adapter: InventoryAdapter) -> InventoryAdapter:
    INVENTORY_ADAPTERS[adapter.adapter_id] = adapter
    return adapter


def get_inventory_adapter(adapter_id: str) -> InventoryAdapter:
    aid = adapter_id.strip().lower()
    if aid not in INVENTORY_ADAPTERS:
        raise KeyError(f"Unknown inventory adapter '{adapter_id}'. Registered: {sorted(INVENTORY_ADAPTERS)}")
    return INVENTORY_ADAPTERS[aid]


def list_inventory_adapters() -> List[Dict[str, Any]]:
    return [
        {
            "adapter_id": ad.adapter_id,
            "display_name": ad.display_name,
            "description": ad.description,
            "supports_export": ad.supports_export,
        }
        for ad in INVENTORY_ADAPTERS.values()
    ]
