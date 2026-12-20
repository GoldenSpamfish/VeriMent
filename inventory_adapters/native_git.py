"""Built-in Standalone Git YAML Inventory Adapter (`inventory_adapters.native_git`)."""

from __future__ import annotations

from typing import Any, Dict, List

from inventory_adapters.base import InventoryAdapter, register_inventory_adapter
from inventory_core.schema import InventoryItem, LocationNode
from inventory_core.store import InventoryStore, init_inventory_repo


class NativeGitAdapter(InventoryAdapter):
    adapter_id = "native_git"
    display_name = "Veriment Standalone Git Repo"
    description = "YAML + compressed web photo previews stored in an independent Git repo."

    def import_items(self, source: str, options: Dict[str, Any] | None = None) -> Dict[str, List[Any]]:
        store = InventoryStore(source)
        return {"items": list(store.items.values()), "locations": list(store.locations.values())}

    def export_items(
        self,
        items: List[InventoryItem],
        locations: List[LocationNode],
        destination: str,
        options: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        init_inventory_repo(destination, init_git=True)
        store = InventoryStore(destination)
        for loc in locations:
            store.locations[loc.id] = loc
        for it in items:
            store.items[it.id] = it
        store.save()
        return {"output_path": str(store.root), "count": len(items)}


register_inventory_adapter(NativeGitAdapter())
