"""InvenTree JSON / CSV Inventory Adapter (`inventory_adapters.inventree`)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List

from inventory_adapters.base import InventoryAdapter, register_inventory_adapter
from inventory_core.elevation import enforce_known_cots_guardrail
from inventory_core.schema import DesignPolicy, InventoryItem, LocationNode, VALID_CATEGORIES, slugify_id

_CATEGORY_KEYWORDS = (
    ("fastener", ("fastener", "screw", "bolt", "nut", "washer", "insert", "rivet", "standoff")),
    ("bearing", ("bearing", "bushing", "shaft")),
    ("motor", ("motor", "stepper", "servo", "actuator", "thruster")),
    ("connector", ("connector", "header", "terminal", "plug", "socket", "jst", "molex")),
    ("sensor", ("sensor", "imu", "encoder", "lidar", "thermocouple", "thermistor")),
    ("wire", ("wire", "cable", "harness", "tubing", "sleeve")),
    ("electronics", ("electronic", "ic", "resistor", "capacitor", "inductor", "mosfet", "diode", "pcb", "mcu", "power", "regulat")),
    ("pneumatic_fluid", ("pneumatic", "fluid", "valve", "pump", "fitting", "oring", "o-ring", "seal")),
    ("optics", ("optic", "lens", "camera", "laser", "mirror")),
    ("raw_material", ("material", "filament", "sheet", "stock", "bar", "tube", "plate", "resin")),
    ("tool", ("tool", "driver", "wrench", "caliper", "meter", "drill")),
    ("mechanical", ("mechanical", "gear", "pulley", "belt", "bracket", "spring", "coupling")),
)


def _map_category(raw_cat: Any) -> str:
    s = str(raw_cat or "").strip().lower()
    if not s:
        return "misc"
    slug = slugify_id(s, "misc")
    if slug in VALID_CATEGORIES:
        return slug
    for cat, words in _CATEGORY_KEYWORDS:
        if any(w in s for w in words):
            return cat
    return "misc"


def _safe_float(raw: Any) -> float | None:
    if raw in (None, ""):
        return None
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _unique_id(base: str, prefix: str, seen: set[str]) -> str:
    iid = slugify_id(base, prefix)
    if iid in seen:
        suf = 2
        while f"{iid}_{suf}" in seen:
            suf += 1
        iid = f"{iid}_{suf}"
    seen.add(iid)
    return iid


class InvenTreeAdapter(InventoryAdapter):
    adapter_id = "inventree"
    display_name = "InvenTree"
    description = "Import/export InvenTree parts & stock-location trees (JSON API export or CSV)."

    def import_items(self, source: str, options: Dict[str, Any] | None = None) -> Dict[str, List[Any]]:
        src = Path(source).expanduser().resolve()
        loc_map: Dict[str, LocationNode] = {}
        items: List[InventoryItem] = []
        seen_ids: set[str] = set()

        if src.suffix.lower() == ".json":
            raw = json.loads(src.read_text(encoding="utf-8"))
            records = raw if isinstance(raw, list) else (raw.get("results") or raw.get("parts") or [])
            for idx, rec in enumerate(records):
                if not isinstance(rec, dict):
                    continue
                name = str(rec.get("name") or rec.get("IPN") or f"Part {idx}")
                mpn = str(rec.get("MPN") or rec.get("mpn") or "").strip()
                ipn = str(rec.get("IPN") or rec.get("part_number") or "").strip()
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
                qty = _safe_float(rec.get("in_stock") if rec.get("in_stock") is not None else rec.get("quantity"))
                datasheet = str(rec.get("link") or "").strip()
                cat = _map_category(rec.get("category_name"))
                pol = (
                    DesignPolicy.DESIGN_DEFAULT.value
                    if cat in ("fastener", "connector", "wire")
                    else (DesignPolicy.KNOWN_COTS.value if (mpn and datasheet) else DesignPolicy.PROTOTYPE_ONLY.value)
                )
                item = InventoryItem(
                    id=_unique_id(f"invt_{ipn or mpn or name}", "invt", seen_ids),
                    part_number=ipn,
                    name=name,
                    category=cat,
                    location_id=loc_id,
                    mpn=mpn,
                    manufacturer=str(rec.get("manufacturer_name") or ""),
                    datasheet_url=datasheet,
                    design_policy=pol,
                    quantity=qty,
                    quantity_estimate="exact" if qty is not None else "unknown",
                    location_confidence="verified" if loc_id else "photo_inferred",
                    notes=str(rec.get("description") or ""),
                )
                enforce_known_cots_guardrail(item, strict_all_categories=True)
                items.append(item)
            return {"items": items, "locations": list(loc_map.values())}

        with src.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                name = str(row.get("Name") or row.get("name") or "").strip()
                if not name:
                    continue
                ipn = str(row.get("IPN") or "").strip()
                mpn = str(row.get("MPN") or "").strip()
                qty = _safe_float(row.get("In Stock") or row.get("Stock"))
                datasheet = str(row.get("Link") or "").strip()
                cat = _map_category(row.get("Category") or row.get("category"))
                loc_str = str(row.get("Default Location") or "").strip()
                lid = slugify_id("invt_" + loc_str, "loc") if loc_str else None
                if lid and lid not in loc_map:
                    loc_map[lid] = LocationNode(id=lid, name=loc_str, kind="bin_box")
                pol = (
                    DesignPolicy.DESIGN_DEFAULT.value
                    if cat in ("fastener", "connector", "wire")
                    else (DesignPolicy.KNOWN_COTS.value if (mpn and datasheet) else DesignPolicy.PROTOTYPE_ONLY.value)
                )
                item = InventoryItem(
                    id=_unique_id(f"invt_{ipn or mpn or name}", "invt", seen_ids),
                    part_number=ipn,
                    name=name,
                    category=cat,
                    location_id=lid,
                    mpn=mpn,
                    datasheet_url=datasheet,
                    design_policy=pol,
                    quantity=qty,
                    quantity_estimate="exact" if qty is not None else "unknown",
                    notes=str(row.get("Description") or "").strip(),
                )
                enforce_known_cots_guardrail(item, strict_all_categories=True)
                items.append(item)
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
