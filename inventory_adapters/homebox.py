"""Homebox JSON / CSV Inventory Adapter (`inventory_adapters.homebox`)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List

from inventory_adapters.base import InventoryAdapter, register_inventory_adapter
from inventory_core.schema import DesignPolicy, InventoryItem, LocationNode, slugify_id


class HomeboxAdapter(InventoryAdapter):
    adapter_id = "homebox"
    display_name = "Homebox"
    description = "Import/export Homebox home/shop inventory JSON & CSV exports."

    def import_items(self, source: str, options: Dict[str, Any] | None = None) -> Dict[str, List[Any]]:
        src = Path(source).expanduser().resolve()
        loc_map: Dict[str, LocationNode] = {}
        items: List[InventoryItem] = []

        if src.suffix.lower() == ".json":
            raw = json.loads(src.read_text(encoding="utf-8"))
            records = raw if isinstance(raw, list) else (raw.get("items") or [])
            for idx, rec in enumerate(records):
                name = str(rec.get("name") or f"Item {idx}")
                loc_obj = rec.get("location") or {}
                loc_name = str(loc_obj.get("name") if isinstance(loc_obj, dict) else loc_obj or "").strip()
                lid = slugify_id("hb_" + loc_name, "loc") if loc_name else None
                if lid and lid not in loc_map:
                    loc_map[lid] = LocationNode(id=lid, name=loc_name, kind="bin_box")
                mpn = str(rec.get("modelNumber") or rec.get("serialNumber") or "")
                qty = rec.get("quantity")
                items.append(
                    InventoryItem(
                        id=slugify_id(f"hb_{name}_{idx}", "hb"),
                        part_number=str(rec.get("assetId") or ""),
                        name=name,
                        location_id=lid,
                        mpn=mpn,
                        manufacturer=str(rec.get("manufacturer") or ""),
                        design_policy=DesignPolicy.KNOWN_COTS.value if mpn else DesignPolicy.PROTOTYPE_ONLY.value,
                        quantity=float(qty) if qty is not None else None,
                        quantity_estimate="exact" if qty is not None else "unknown",
                        notes=str(rec.get("description") or rec.get("notes") or ""),
                    )
                )
            return {"items": items, "locations": list(loc_map.values())}

        with src.open("r", encoding="utf-8-sig", newline="") as fh:
            for idx, row in enumerate(csv.DictReader(fh)):
                name = str(row.get("name") or row.get("HB.name") or "").strip()
                if not name:
                    continue
                loc_name = str(row.get("location") or row.get("HB.location") or "").strip()
                lid = slugify_id("hb_" + loc_name, "loc") if loc_name else None
                if lid and lid not in loc_map:
                    loc_map[lid] = LocationNode(id=lid, name=loc_name, kind="bin_box")
                mpn = str(row.get("model_number") or row.get("HB.model_number") or "").strip()
                qty_raw = str(row.get("quantity") or row.get("HB.quantity") or "").strip()
                qty = float(qty_raw) if qty_raw else None
                items.append(
                    InventoryItem(
                        id=slugify_id(f"hb_{name}_{idx}", "hb"),
                        part_number=str(row.get("asset_id") or row.get("HB.asset_id") or "").strip(),
                        name=name,
                        location_id=lid,
                        mpn=mpn,
                        manufacturer=str(row.get("manufacturer") or "").strip(),
                        design_policy=DesignPolicy.KNOWN_COTS.value if mpn else DesignPolicy.PROTOTYPE_ONLY.value,
                        quantity=qty,
                        notes=str(row.get("description") or "").strip(),
                    )
                )
        return {"items": items, "locations": list(loc_map.values())}

    def export_items(
        self,
        items: List[InventoryItem],
        locations: List[LocationNode],
        destination: str,
        options: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        dst = Path(destination).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        loc_by_id = {l.id: l.name for l in locations}
        if dst.suffix.lower() == ".json":
            payload = {
                "items": [
                    {
                        "assetId": it.part_number or it.id,
                        "name": it.name,
                        "description": it.notes,
                        "manufacturer": it.manufacturer,
                        "modelNumber": it.mpn,
                        "quantity": it.quantity if it.quantity is not None else 1,
                        "location": {"name": loc_by_id.get(it.location_id or "", "Unassigned")},
                    }
                    for it in items
                ]
            }
            dst.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        else:
            with dst.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["asset_id", "name", "description", "manufacturer", "model_number", "quantity", "location"])
                for it in items:
                    w.writerow([it.part_number or it.id, it.name, it.notes, it.manufacturer, it.mpn, "" if it.quantity is None else it.quantity, loc_by_id.get(it.location_id or "", "Unassigned")])
        return {"output_path": str(dst), "count": len(items)}


register_inventory_adapter(HomeboxAdapter())
