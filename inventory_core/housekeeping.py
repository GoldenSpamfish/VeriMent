"""Data-Driven Shop Housekeeping & Declutter Assistant (`inventory_core.housekeeping`).

Turns guilt-driven hoarding decisions ("maybe I'll need this mystery bracket someday")
into calm, objective evidence: tier, age untouched, zero project reuse, replacement cost,
lack of reproducible specs, and physical bulk freed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from inventory_core.elevation import request_item_elevation
from inventory_core.schema import DesignPolicy, InventoryItem, ItemLifecycle, utc_now_iso
from inventory_core.store import InventoryStore


def score_cleanup_candidate(
    item: InventoryItem,
    store: InventoryStore,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Compute transparent 0..100 declutter score and concrete rationale."""
    if item.lifecycle in (ItemLifecycle.DISPOSED.value, ItemLifecycle.DONATE_SCRAP.value):
        return {"score": 0, "action": "already_cleared", "rationale": "Already removed from active shop stock."}
    if item.lifecycle == ItemLifecycle.SNOOZED.value and item.snooze_until:
        try:
            snooze_dt = datetime.fromisoformat(item.snooze_until.replace("Z", "+00:00"))
            if snooze_dt.tzinfo is None:
                snooze_dt = snooze_dt.replace(tzinfo=timezone.utc)
            ref_now = now or datetime.now(timezone.utc)
            if ref_now.tzinfo is None:
                ref_now = ref_now.replace(tzinfo=timezone.utc)
            if snooze_dt > ref_now:
                return {"score": 0, "action": "keep", "rationale": f"Snoozed until {item.snooze_until[:10]}."}
        except Exception:
            pass

    if item.design_policy in (DesignPolicy.DESIGN_DEFAULT.value, DesignPolicy.KNOWN_COTS.value):
        if item.quantity == 0 or item.quantity_estimate == "depleted":
            return {
                "score": 85,
                "action": "toss_recycle",
                "rationale": "Empty / depleted container—remove empty bag or restock.",
            }
        return {"score": 0, "action": "keep", "rationale": "Protected active standard/COTS stock."}

    score = 0
    reasons: List[str] = []

    if item.design_policy == DesignPolicy.REFERENCE_ONLY.value:
        score += 50
        reasons.append("Tagged reference-only")
    else:
        score += 20
        reasons.append("Unverified prototype-only")

    age_days = store.staleness_days(item.last_verified_at, now=now)
    if age_days >= 365:
        score += 20
        reasons.append(f"untouched {age_days} days")
    elif age_days >= 180:
        score += 14
        reasons.append(f"untouched {age_days} days")
    elif age_days >= 90:
        score += 8
        reasons.append(f"untouched {age_days} days")

    if item.times_used_in_projects == 0:
        score += 12
        reasons.append("0 project uses")

    if not item.mpn and not item.datasheet_url:
        score += 10
        reasons.append("no datasheet/MPN")

    if item.estimated_replacement_usd is not None:
        if item.estimated_replacement_usd <= 5.0:
            score += 12
            reasons.append(f"~${item.estimated_replacement_usd:.0f} to replace")
        elif item.estimated_replacement_usd <= 15.0:
            score += 6
            reasons.append(f"~${item.estimated_replacement_usd:.0f} to replace")
        elif item.estimated_replacement_usd >= 40.0:
            score -= 12
            reasons.append(f"~${item.estimated_replacement_usd:.0f} value (consider identifying)")

    if item.bulk_level == "bulky":
        score += 12
        reasons.append("frees significant shelf space")
    elif item.bulk_level == "medium":
        score += 6

    score = max(0, min(100, score))

    if item.design_policy == DesignPolicy.REFERENCE_ONLY.value:
        action = "toss_recycle" if score >= 65 else "donate_scrap"
    elif (item.estimated_replacement_usd or 0.0) >= 25.0 or item.category in ("motor", "bearing", "electronics", "sensor"):
        action = "identify_or_toss"
    else:
        action = "donate_scrap" if score >= 55 else "keep"

    rationale = " · ".join(reasons) + "."
    return {"score": score, "action": action, "rationale": rationale, "age_days": age_days}


def build_cleanup_queue(
    store: InventoryStore,
    *,
    location_id: Optional[str] = None,
    min_score: int = 30,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Return prioritized housekeeping queue + container clutter counts."""
    candidates: List[Dict[str, Any]] = []
    container_counts: Dict[str, Dict[str, Any]] = {}

    for item in store.items.values():
        if location_id:
            chain_ids = {n.id for n in store.get_location_chain(item.location_id)}
            if location_id not in chain_ids:
                continue
        scored = score_cleanup_candidate(item, store, now=now)
        if scored["score"] < min_score:
            continue

        loc_id = item.location_id or "unassigned"
        loc_name = store.format_location_path(item.location_id)
        if loc_id not in container_counts:
            container_counts[loc_id] = {"location_id": loc_id, "location_name": loc_name, "count": 0}
        container_counts[loc_id]["count"] += 1

        candidates.append({
            "item_id": item.id,
            "name": item.name,
            "category": item.category,
            "design_policy": item.design_policy,
            "location_id": item.location_id,
            "location_name": loc_name,
            "photo": item.photo,
            "bbox": item.bbox.to_dict() if item.bbox else None,
            "bulk_level": item.bulk_level,
            "estimated_replacement_usd": item.estimated_replacement_usd,
            "score": scored["score"],
            "suggested_action": scored["action"],
            "rationale": scored["rationale"],
        })

    candidates.sort(key=lambda c: (-c["score"], c["name"].lower()))
    rollups = sorted(container_counts.values(), key=lambda r: -r["count"])
    return {
        "total_candidates": len(candidates),
        "container_rollups": rollups,
        "candidates": candidates,
    }


def apply_cleanup_decision(
    store: InventoryStore,
    item_id: str,
    decision: str,
    *,
    note: str = "",
    snooze_days: int = 180,
) -> Dict[str, Any]:
    """Apply a crisp human housekeeping verdict (`keep`, `donate_scrap`, `toss_recycle`, `elevate`)."""
    item = store.items.get(item_id)
    if item is None:
        raise KeyError(f"Unknown inventory item '{item_id}'.")

    dec = decision.strip().lower()
    if dec == "keep":
        item.lifecycle = ItemLifecycle.SNOOZED.value
        item.snooze_until = (datetime.now(timezone.utc) + timedelta(days=snooze_days)).isoformat(timespec="seconds")
        item.last_verified_at = utc_now_iso()
        if note:
            item.notes = (item.notes + f" | Kept: {note}").strip(" |")
        store.save()
        return {"item_id": item.id, "decision": "keep", "snooze_until": item.snooze_until}

    if dec == "donate_scrap":
        item.lifecycle = ItemLifecycle.DONATE_SCRAP.value
        item.disposed_at = utc_now_iso()
        item.disposal_note = note or "Marked for donate / scrap bin"
        store.save()
        return {"item_id": item.id, "decision": "donate_scrap"}

    if dec == "toss_recycle":
        item.lifecycle = ItemLifecycle.DISPOSED.value
        item.disposed_at = utc_now_iso()
        item.disposal_note = note or "Disposed / recycled during shop housekeeping"
        store.save()
        return {"item_id": item.id, "decision": "toss_recycle"}

    if dec == "elevate":
        res = request_item_elevation(store, item.id)
        return {"item_id": item.id, "decision": "elevate", **res}

    raise ValueError(f"Unknown cleanup decision '{decision}'. Expected keep, donate_scrap, toss_recycle, or elevate.")
