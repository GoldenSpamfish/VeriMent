"""InvenTree JSON / CSV Inventory Adapter (`inventory_adapters.inventree`)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List

from inventory_adapters.base import InventoryAdapter, register_inventory_adapter
from inventory_core.schema import DesignPolicy, InventoryItem, LocationNode, slugify_id


class InvenTreeAdapter(InventoryAdapter):
    adapter_id = "inventree"
    display_name = "InvenTree"
    description = "Import/export InvenTree parts & stock-location trees (JSON API export or CSV)."

    def import_items(self, source: str, options: Dict[str, Any] | None = None) -> Dict[str, List[Any]]:
        src = Path(source).expanduser().resolve()
        loc_map: Dict[str, LocationNode] = {}
        items: List[InventoryItem] = []

        if src.suffix.lower() == ".json":
            raw = json.loads(src.read_text(encoding="utf-8"))
            records = raw if isinstance(raw, list) else (raw.get("results") or raw.get("parts") or [])
            for idx, rec in enumerate(records):
                name = str(rec.get("name") or rec.get("IPN") or f"Part {idx}")
                mpn = str(rec.get("MPN") or rec.get("mpn") or "")
                ipn = str(rec.get("IPN") or rec.get("part_number") or "")
                loc_name = str(rec.get("location_name") or (rec.get("default_location_detail") or {}).get("pathstring") or "")
                loc_id = None
                if loc_name:
                    parts = [p.strip() for p in loc_name.split("/") if p.strip()]
                    parent_id = None
                    for i, part in enumerate(parts):
                        lid = slugify_id("invt_" + "_".join(parts[: i + 1]), "loc")
                        if lid not in loc_map:
                            loc_map[lid] = LocationNode(id=lid, name=part, kind="bin_box", parent_id=parent_id)
                        parent_id = lid
                    loc_id = parent_id
                qty = rec.get("in_stock") if rec.get("in_stock") is not None else rec.get("quantity")
                items.append(
                    InventoryItem(
                        id=slugify_id(f"invt_{ipn or name}_{idx}", "invt"),
                        part_number=ipn,
                        name=name,
                        category=slugify_id(str(rec.get("category_name") or "misc"), "cat") if rec.get("category_name") else "misc",
                        location_id=loc_id,
                        mpn=mpn,
                        manufacturer=str(rec.get("manufacturer_name") or ""),
                        datasheet_url=str(rec.get("link") or ""),
                        design_policy=DesignPolicy.KNOWN_COTS.value if mpn else DesignPolicy.PROTOTYPE_ONLY.value,
                        quantity=float(qty) if qty is not None else None,
                        quantity_estimate="exact" if qty is not None else "unknown",
                        location_confidence="verified" if loc_id else "photo_inferred",
                        notes=str(rec.get("description") or ""),
                    )
                )
            return {"items": items, "locations": list(loc_map.values())}

        with src.open("r", encoding="utf-8-sig", newline="") as fh:
            for idx, row in enumerate(csv.DictReader(fh)):
                name = str(row.get("Name") or row.get("name") or "").strip()
                if not name:
                    continue
                ipn = str(row.get("IPN") or "").strip()
                mpn = str(row.get("MPN") or "").strip()
                qty_raw = str(row.get("In Stock") or row.get("Stock") or "").strip()
                qty = float(qty_raw) if qty_raw else None
                loc_str = str(row.get("Default Location") or "").strip()
                lid = slugify_id("invt_" + loc_str, "loc") if loc_str else None
                if lid and lid not in loc_map:
                    loc_map[lid] = LocationNode(id=lid, name=loc_str, kind="bin_box")
                items.append(
                    InventoryItem(
                        id=slugify_id(f"invt_{ipn or name}_{idx}", "invt"),
                        part_number=ipn,
                        name=name,
                        location_id=lid,
                        mpn=mpn,
                        design_policy=DesignPolicy.KNOWN_COTS.value if mpn else DesignPolicy.PROTOTYPE_ONLY.value,
                        quantity=qty,
                        quantity_estimate="exact" if qty is not None else "unknown",
                        notes=str(row.get("Description") or "").strip(),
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
        loc_by_id = {l.id: l for l in locations}

        def _slash_loc(lid: str | None) -> str:
            parts: List[str] = []
            seen = set()
            cur = lid
            while cur and cur in loc_by_id and cur not in seen:
                seen.add(cur)
                parts.append(loc_by_id[cur].name)
                cur = loc_by_id[cur].parent_id
            parts.reverse()
            return "/".join(parts)

        if dst.suffix.lower() == ".json":
            payload = [
                {
                    "IPN": it.part_number or it.id,
                    "name": it.name,
                    "description": it.notes,
                    "MPN": it.mpn,
                    "link": it.datasheet_url,
                    "in_stock": it.quantity,
                    "location_name": _slash_loc(it.location_id),
                }
                for it in items
            ]
            dst.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        else:
            with dst.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["IPN", "Name", "Description", "MPN", "Link", "In Stock", "Default Location"])
                for it in items:
                    w.writerow([it.part_number or it.id, it.name, it.notes, it.mpn, it.datasheet_url, "" if it.quantity is None else it.quantity, _slash_loc(it.location_id)])
        return {"output_path": str(dst), "count": len(items)}


register_inventory_adapter(InvenTreeAdapter())
