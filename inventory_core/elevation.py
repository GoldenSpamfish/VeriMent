"""Cooperative COTS Elevation Workflow (`inventory_core.elevation`).

Helps move high-value salvaged/unverified hardware (`prototype_only`, e.g. motors, bearings,
controllers) up to verified `known_cots` by showing the user a highlighted photo overlay
of *which* item to hold up and photograph (serial number, nameplate, or caliper measurement).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from inventory_core.overlay import render_elevation_overlay
from inventory_core.part_numbers import assign_part_number
from inventory_core.schema import (
    DesignPolicy,
    ELEVATION_WORTHY_CATEGORIES,
    ElevationStatus,
    FollowUpRequest,
    InventoryItem,
    ItemLifecycle,
    utc_now_iso,
)
from inventory_core.store import InventoryStore


def infer_missing_specs(item: InventoryItem) -> List[str]:
    missing: List[str] = []
    if not item.mpn:
        missing.append("mpn_or_part_number")
    if not item.datasheet_url:
        missing.append("datasheet_or_vendor_url")
    if item.category in ("bearing", "motor", "mechanical", "pneumatic_fluid") and not item.key_specs:
        missing.append("critical_dimensions_or_ratings")
    return missing


def enforce_known_cots_guardrail(item: InventoryItem, *, strict_all_categories: bool = False) -> bool:
    """Enforce Level-2 anti-scrap guardrail: `known_cots` requires MPN AND (datasheet_url or key_specs).

    Returns True if the item was downgraded to `prototype_only`.
    """
    needs_check = strict_all_categories or (item.category in ELEVATION_WORTHY_CATEGORIES)
    if (
        item.design_policy == DesignPolicy.KNOWN_COTS.value
        and needs_check
        and (not str(item.mpn or "").strip() or (not str(item.datasheet_url or "").strip() and not item.key_specs))
    ):
        item.design_policy = DesignPolicy.PROTOTYPE_ONLY.value
        item.missing_specs = infer_missing_specs(item)
        item.elevation_status = ElevationStatus.CANDIDATE.value
        return True
    if item.design_policy == DesignPolicy.PROTOTYPE_ONLY.value and item.category in ELEVATION_WORTHY_CATEGORIES:
        if not item.missing_specs:
            item.missing_specs = infer_missing_specs(item)
        if item.elevation_status == ElevationStatus.NONE.value:
            item.elevation_status = ElevationStatus.CANDIDATE.value
    return False


def find_elevation_candidates(store: InventoryStore) -> List[Dict[str, Any]]:
    """Return `prototype_only` items worth elevating to `known_cots` with clear guidance."""
    out: List[Dict[str, Any]] = []
    for item in store.items.values():
        if item.lifecycle != ItemLifecycle.ACTIVE.value:
            continue
        if item.design_policy != DesignPolicy.PROTOTYPE_ONLY.value:
            continue
        if item.category not in ELEVATION_WORTHY_CATEGORIES and item.elevation_status == ElevationStatus.NONE.value:
            continue
        missing = item.missing_specs or infer_missing_specs(item)
        out.append({
            "item_id": item.id,
            "name": item.name,
            "category": item.category,
            "location": store.format_location_path(item.location_id),
            "elevation_status": item.elevation_status,
            "missing_specs": missing,
            "has_verification_photo": bool(item.verification_photos),
            "suggested_prompt": item.elevation_prompt or (
                f"Hold up {item.name} and snap a clear photo of the nameplate/label or side-by-side ruler measurement."
            ),
        })
    out.sort(key=lambda r: (0 if r["has_verification_photo"] else 1, r["name"].lower()))
    return out


def request_item_elevation(
    store: InventoryStore,
    item_id: str,
    *,
    custom_prompt: Optional[str] = None,
    out_png: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Mark an item for cooperative elevation, file a follow-up request, and render overlay PNG."""
    item = store.items.get(item_id)
    if item is None:
        raise KeyError(f"Unknown inventory item '{item_id}'.")

    prompt = custom_prompt or (
        f"Hold up '{item.name}' from {store.format_location_path(item.location_id)} and photograph the model/SN label or key dimensions."
    )
    item.elevation_status = ElevationStatus.REQUESTED.value
    item.elevation_prompt = prompt
    if not item.missing_specs:
        item.missing_specs = infer_missing_specs(item)

    fu_id = f"elev_{item.id}"
    fu = store.followups.get(fu_id)
    if fu is None:
        fu = FollowUpRequest(
            id=fu_id,
            kind="elevation_sn",
            target_location_id=item.location_id,
            target_item_id=item.id,
            source_photo=item.photo,
            source_bbox=item.bbox,
            reason=f"Missing {', '.join(item.missing_specs) or 'verified specs'} to promote from prototype_only to known_cots.",
            prompt_for_human=prompt,
            status="open",
        )
    else:
        fu.status = "open"
        fu.prompt_for_human = prompt
    store.followups[fu_id] = fu
    store.save()

    overlay_path = render_elevation_overlay(store, item.id, prompt, out_path=out_png)
    return {
        "item_id": item.id,
        "followup_id": fu_id,
        "elevation_status": item.elevation_status,
        "overlay_png": str(overlay_path),
        "prompt": prompt,
    }


def approve_item_elevation(
    store: InventoryStore,
    item_id: str,
    *,
    mpn: str,
    manufacturer: str = "",
    datasheet_url: str = "",
    key_specs: Optional[Dict[str, Any]] = None,
    name: Optional[str] = None,
) -> InventoryItem:
    """Promote a verified item from `prototype_only` (or `reference_only`) to `known_cots`."""
    item = store.items.get(item_id)
    if item is None:
        raise KeyError(f"Unknown inventory item '{item_id}'.")
    if not str(mpn or "").strip():
        raise ValueError("Promoting to `known_cots` requires a verified MPN / model identifier.")

    if name:
        item.name = name
    item.mpn = str(mpn).strip()
    if manufacturer:
        item.manufacturer = str(manufacturer).strip()
    if datasheet_url:
        item.datasheet_url = str(datasheet_url).strip()
    if key_specs:
        item.key_specs.update(key_specs)
    item.missing_specs = []
    item.design_policy = DesignPolicy.KNOWN_COTS.value
    item.elevation_status = ElevationStatus.PROMOTED.value
    item.location_confidence = "verified"
    item.lifecycle = ItemLifecycle.ACTIVE.value
    item.last_verified_at = utc_now_iso()
    assign_part_number(store, item, overwrite=False)

    fu_id = f"elev_{item.id}"
    if fu_id in store.followups:
        store.followups[fu_id].status = "resolved"

    store.save()
    return item
