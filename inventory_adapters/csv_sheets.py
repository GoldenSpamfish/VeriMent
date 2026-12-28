"""CSV & Excel (.xlsx) Universal Inventory Adapter (`inventory_adapters.csv_sheets`).

Supports Google Sheets CSV exports, Microsoft Excel (.xlsx / .csv), and vendor order
CSVs (McMaster-Carr, DigiKey, Mouser, LCSC) with customizable column maps.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List

from inventory_adapters.base import InventoryAdapter, register_inventory_adapter
from inventory_core.elevation import enforce_known_cots_guardrail
from inventory_core.schema import DesignPolicy, InventoryItem, LocationNode, VALID_CATEGORIES, slugify_id

COLUMN_PRESETS: Dict[str, Dict[str, str]] = {
    "google_sheets": {
        "name": "name",
        "part_number": "part_number",
        "mpn": "mpn",
        "manufacturer": "manufacturer",
        "category": "category",
        "quantity": "quantity",
        "location": "location",
        "design_policy": "design_policy",
        "datasheet_url": "datasheet_url",
        "notes": "notes",
    },
    "excel": {
        "name": "Item",
        "part_number": "Part Number",
        "mpn": "MPN",
        "manufacturer": "Manufacturer",
        "category": "Category",
        "quantity": "Qty",
        "location": "Location",
        "design_policy": "Tier",
        "datasheet_url": "Datasheet",
        "notes": "Notes",
    },
    "digikey": {
        "name": "Description",
        "mpn": "Manufacturer Part Number",
        "manufacturer": "Manufacturer",
        "quantity": "Quantity",
        "datasheet_url": "Datasheet",
        "notes": "DigiKey Part Number",
    },
    "mouser": {
        "name": "Desc.",
        "mpn": "Mfr. No",
        "manufacturer": "Manufacturer",
        "quantity": "Qty",
        "notes": "Mouser No",
    },
    "lcsc": {
        "name": "Package",
        "mpn": "Manufacture Part Number",
        "manufacturer": "Manufacturer",
        "quantity": "Order Qty",
        "notes": "LCSC Part Number",
    },
    "mcmaster": {
        "name": "Product",
        "mpn": "Part Number",
        "quantity": "Quantity",
        "notes": "Notes",
    },
}

_SYNONYMS: Dict[str, List[str]] = {
    "name": ["name", "item", "description", "title", "part_name", "product", "desc."],
    "part_number": ["part_number", "part number", "internal_pn", "pn", "sku"],
    "mpn": ["mpn", "manufacturer part number", "mfr. no", "manufacture part number", "model"],
    "manufacturer": ["manufacturer", "mfr", "brand", "vendor"],
    "category": ["category", "type", "group"],
    "quantity": ["quantity", "qty", "stock", "count", "order qty"],
    "location": ["location", "location_path", "bin", "drawer", "storage"],
    "design_policy": ["design_policy", "tier", "policy"],
    "datasheet_url": ["datasheet_url", "datasheet", "url", "link"],
    "notes": ["notes", "note", "comment", "comments"],
}


def _pick_col(headers: List[str], field: str, custom_map: Dict[str, str]) -> str | None:
    if field in custom_map and custom_map[field] in headers:
        return custom_map[field]
    lower_map = {h.strip().lower(): h for h in headers}
    if field in custom_map and custom_map[field].strip().lower() in lower_map:
        return lower_map[custom_map[field].strip().lower()]
    for syn in _SYNONYMS.get(field, [field]):
        if syn in lower_map:
            return lower_map[syn]
    return None


def _ensure_location_chain(loc_str: str, loc_map: Dict[str, LocationNode]) -> str | None:
    parts = [p.strip() for p in str(loc_str or "").split(">") if p.strip()]
    if not parts:
        return None
    parent_id = None
    for idx, part in enumerate(parts):
        lid = slugify_id("_".join(parts[: idx + 1]), "loc")
        if lid not in loc_map:
            kind = "shelf" if idx == 0 else ("drawer" if idx == 1 else "bin_box")
            loc_map[lid] = LocationNode(id=lid, name=part, kind=kind, parent_id=parent_id)
        parent_id = lid
    return parent_id


def _rows_from_file(path: Path) -> List[Dict[str, str]]:
    if path.suffix.lower() == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                return []
            headers = [str(c or "").strip() for c in rows[0]]
            out: List[Dict[str, str]] = []
            for r in rows[1:]:
                if not any(r):
                    continue
                out.append({headers[i]: ("" if i >= len(r) or r[i] is None else str(r[i])) for i in range(len(headers)) if headers[i]})
            return out
        finally:
            wb.close()

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        return [{str(k).strip(): str(v or "").strip() for k, v in row.items() if k is not None} for row in reader]


class CsvSheetsAdapter(InventoryAdapter):
    adapter_id = "csv_sheets"
    display_name = "CSV / Google Sheets / Microsoft Excel (.xlsx)"
    description = "Bidirectional tabular import/export for spreadsheets and vendor order BOMs."

    def import_items(self, source: str, options: Dict[str, Any] | None = None) -> Dict[str, List[Any]]:
        opts = dict(options or {})
        src = Path(source).expanduser().resolve()
        rows = _rows_from_file(src)
        if not rows:
            return {"items": [], "locations": []}

        headers = list(rows[0].keys())
        preset_name = str(opts.get("preset") or "").strip().lower()
        cmap = dict(COLUMN_PRESETS.get(preset_name, {}))
        if isinstance(opts.get("column_map"), dict):
            cmap.update(opts["column_map"])

        col = {f: _pick_col(headers, f, cmap) for f in _SYNONYMS}
        loc_map: Dict[str, LocationNode] = {}
        items: List[InventoryItem] = []
        seen_ids: set[str] = set()

        for row in rows:
            name = row.get(col["name"] or "", "").strip()
            mpn = row.get(col["mpn"] or "", "").strip()
            if not name and not mpn:
                continue
            if not name:
                name = mpn
            loc_id = _ensure_location_chain(row.get(col["location"] or "", ""), loc_map)
            qty_raw = row.get(col["quantity"] or "", "").strip()
            try:
                qty_val = float(qty_raw) if qty_raw else None
            except ValueError:
                qty_val = None

            cat_raw = row.get(col["category"] or "", "").strip().lower()
            cat = cat_raw if cat_raw in VALID_CATEGORIES else "misc"
            datasheet = row.get(col["datasheet_url"] or "", "").strip()
            part_num = row.get(col["part_number"] or "", "").strip()

            pol_raw = row.get(col["design_policy"] or "", "").strip().lower()
            if pol_raw not in {p.value for p in DesignPolicy}:
                if cat in ("fastener", "connector", "wire"):
                    pol_raw = DesignPolicy.DESIGN_DEFAULT.value
                elif mpn and datasheet:
                    pol_raw = DesignPolicy.KNOWN_COTS.value
                else:
                    pol_raw = DesignPolicy.PROTOTYPE_ONLY.value

            base_key = part_num or (f"{mpn}_{name}" if mpn else name)
            iid = slugify_id(base_key, "csv")
            if iid in seen_ids:
                suf = 2
                while f"{iid}_{suf}" in seen_ids:
                    suf += 1
                iid = f"{iid}_{suf}"
            seen_ids.add(iid)

            item = InventoryItem(
                id=iid,
                part_number=part_num,
                name=name,
                category=cat,
                location_id=loc_id,
                mpn=mpn,
                manufacturer=row.get(col["manufacturer"] or "", "").strip(),
                datasheet_url=datasheet,
                design_policy=pol_raw,
                quantity=qty_val,
                quantity_estimate="exact" if qty_val is not None else "unknown",
                location_confidence="verified" if loc_id else "photo_inferred",
                notes=row.get(col["notes"] or "", "").strip(),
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

        def _loc_path(lid: str | None) -> str:
            parts: List[str] = []
            seen = set()
            cur = lid
            while cur and cur in loc_by_id and cur not in seen:
                seen.add(cur)
                parts.append(loc_by_id[cur].name)
                cur = loc_by_id[cur].parent_id
            parts.reverse()
            return " > ".join(parts)

        cols = ["id", "part_number", "name", "category", "design_policy", "mpn", "manufacturer", "quantity", "location", "datasheet_url", "last_verified_at", "notes"]
        rows = [
            [
                it.id, it.part_number, it.name, it.category, it.design_policy, it.mpn,
                it.manufacturer, "" if it.quantity is None else it.quantity,
                _loc_path(it.location_id), it.datasheet_url, it.last_verified_at, it.notes,
            ]
            for it in items
        ]

        if dst.suffix.lower() == ".xlsx":
            import openpyxl

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Inventory"
            ws.append(cols)
            for r in rows:
                ws.append(r)
            wb.save(dst)
        else:
            with dst.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(cols)
                w.writerows(rows)
        return {"output_path": str(dst), "count": len(items)}


register_inventory_adapter(CsvSheetsAdapter())
