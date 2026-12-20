# Adding a Custom External Inventory Adapter

Veriment keeps all inventory adapters lightweight and agent-agnostic so teams can plug in **Part-DB**, **PartsBox**, **Grocy**, **Odoo**, or internal company ERPs in one file.

## 1. Subclass `InventoryAdapter`
Create `inventory_adapters/<system>.py`:

```python
from inventory_adapters.base import InventoryAdapter, register_inventory_adapter
from inventory_core.schema import InventoryItem, LocationNode

class MySystemAdapter(InventoryAdapter):
    adapter_id = "my_system"
    display_name = "My Inventory System"
    description = "Syncs parts and locations via JSON or CSV."

    def import_items(self, source: str, options=None):
        # Parse `source` (file path, folder, or optional user-configured endpoint)
        return {"items": [...], "locations": [...]}

    def export_items(self, items, locations, destination: str, options=None):
        # Write `items` and `locations` cleanly
        return {"output_path": destination, "count": len(items)}

register_inventory_adapter(MySystemAdapter())
```

## 2. Import in `inventory_adapters/__init__.py`
Add `from inventory_adapters import <system>  # noqa: F401`.

## 3. Keep Core Policy Safe
Never bypass `DesignPolicy` tiers on unverified parts: imported motors, bearings, and electronics without both an `mpn` and datasheet/dims should default to `prototype_only` until verified.
