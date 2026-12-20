"""Canonical Data Schema for Standalone Photo-First Parts Inventory (`inventory_core.schema`)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify_id(raw: str, prefix: str = "id") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return slug or f"{prefix}_{int(datetime.now(timezone.utc).timestamp())}"


class DesignPolicy(str, Enum):
    """4-tier reuse policy guarding against blind scrap substitution."""

    DESIGN_DEFAULT = "design_default"    # Level 1: Fasteners, inserts, connectors, wire, filament
    KNOWN_COTS = "known_cots"            # Level 2: Verified MPN + datasheet + dimensions
    PROTOTYPE_ONLY = "prototype_only"    # Level 3: Salvaged/unmarked motors/bearings/boards; elevate via SN
    REFERENCE_ONLY = "reference_only"    # Level 4: Unidentifiable, broken, depleted, or clutter


class ElevationStatus(str, Enum):
    NONE = "none"
    CANDIDATE = "candidate"
    REQUESTED = "requested"
    PHOTO_SUBMITTED = "photo_submitted"
    READY_FOR_REVIEW = "ready_for_review"
    PROMOTED = "promoted"


class ItemLifecycle(str, Enum):
    ACTIVE = "active"
    SNOOZED = "snoozed"
    DONATE_SCRAP = "donate_scrap"
    DISPOSED = "disposed"


VALID_LOCATION_KINDS = (
    "room",
    "wall",
    "shelf",
    "tool_chest",
    "cabinet",
    "workbench",
    "drawer",
    "bin_box",
    "tote",
    "organizer",
    "compartment",
    "bag",
)

VALID_CATEGORIES = (
    "fastener",
    "bearing",
    "motor",
    "electronics",
    "connector",
    "sensor",
    "wire",
    "mechanical",
    "raw_material",
    "pneumatic_fluid",
    "optics",
    "tool",
    "misc",
)

ELEVATION_WORTHY_CATEGORIES = {
    "bearing",
    "motor",
    "electronics",
    "sensor",
    "mechanical",
    "pneumatic_fluid",
    "optics",
}


@dataclass
class BBox:
    """Normalized [0..1] bounding box `(x, y, w, h)` relative to photo top-left."""

    x: float
    y: float
    w: float
    h: float

    def clamped(self) -> "BBox":
        x = max(0.0, min(1.0, float(self.x)))
        y = max(0.0, min(1.0, float(self.y)))
        w = max(0.01, min(1.0 - x, float(self.w)))
        h = max(0.01, min(1.0 - y, float(self.h)))
        return BBox(round(x, 4), round(y, 4), round(w, 4), round(h, 4))

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        c = self.clamped()
        x0 = max(0, min(width - 1, int(round(c.x * width))))
        y0 = max(0, min(height - 1, int(round(c.y * height))))
        x1 = max(x0 + 2, min(width, int(round((c.x + c.w) * width))))
        y1 = max(y0 + 2, min(height, int(round((c.y + c.h) * height))))
        return x0, y0, x1, y1

    def to_dict(self) -> Dict[str, float]:
        c = self.clamped()
        return {"x": c.x, "y": c.y, "w": c.w, "h": c.h}

    @classmethod
    def from_any(cls, raw: Any) -> Optional["BBox"]:
        if raw is None:
            return None
        if isinstance(raw, BBox):
            return raw.clamped()
        if isinstance(raw, dict):
            return cls(
                x=float(raw.get("x", 0.0)),
                y=float(raw.get("y", 0.0)),
                w=float(raw.get("w", 0.1)),
                h=float(raw.get("h", 0.1)),
            ).clamped()
        if isinstance(raw, (list, tuple)) and len(raw) == 4:
            return cls(float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])).clamped()
        return None


@dataclass
class LocationNode:
    id: str
    name: str
    kind: str = "bin_box"
    parent_id: Optional[str] = None
    archetype: str = ""
    overview_photo: Optional[str] = None
    parent_photo: Optional[str] = None
    parent_bbox: Optional[BBox] = None
    notes: str = ""
    last_verified_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "parent_id": self.parent_id,
            "archetype": self.archetype,
            "overview_photo": self.overview_photo,
            "parent_photo": self.parent_photo,
            "parent_bbox": self.parent_bbox.to_dict() if self.parent_bbox else None,
            "notes": self.notes,
            "last_verified_at": self.last_verified_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "LocationNode":
        return cls(
            id=str(d["id"]),
            name=str(d.get("name") or d["id"]),
            kind=str(d.get("kind") or "bin_box"),
            parent_id=d.get("parent_id") or None,
            archetype=str(d.get("archetype") or ""),
            overview_photo=d.get("overview_photo") or None,
            parent_photo=d.get("parent_photo") or None,
            parent_bbox=BBox.from_any(d.get("parent_bbox")),
            notes=str(d.get("notes") or ""),
            last_verified_at=str(d.get("last_verified_at") or utc_now_iso()),
        )


@dataclass
class InventoryItem:
    id: str
    name: str
    category: str = "misc"
    location_id: Optional[str] = None
    part_number: str = ""
    tags: List[str] = field(default_factory=list)
    system_of_units: str = "metric"  # metric | imperial | na
    mpn: str = ""
    manufacturer: str = ""
    datasheet_url: str = ""
    key_specs: Dict[str, Any] = field(default_factory=dict)
    missing_specs: List[str] = field(default_factory=list)
    photo: Optional[str] = None
    bbox: Optional[BBox] = None
    verification_photos: List[str] = field(default_factory=list)
    design_policy: str = DesignPolicy.PROTOTYPE_ONLY.value
    elevation_status: str = ElevationStatus.NONE.value
    elevation_prompt: str = ""
    quantity: Optional[float] = None
    quantity_estimate: str = "unknown"  # exact | approx | plenty | few | single | unknown
    location_confidence: str = "photo_inferred"  # verified | photo_inferred | possibly_moved
    lifecycle: str = ItemLifecycle.ACTIVE.value
    estimated_replacement_usd: Optional[float] = None
    bulk_level: str = "small"  # tiny | small | medium | bulky
    times_used_in_projects: int = 0
    snooze_until: Optional[str] = None
    disposed_at: Optional[str] = None
    disposal_note: str = ""
    notes: str = ""
    last_verified_at: str = field(default_factory=utc_now_iso)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "part_number": self.part_number,
            "name": self.name,
            "category": self.category,
            "location_id": self.location_id,
            "tags": list(self.tags),
            "system_of_units": self.system_of_units,
            "mpn": self.mpn,
            "manufacturer": self.manufacturer,
            "datasheet_url": self.datasheet_url,
            "key_specs": dict(self.key_specs),
            "missing_specs": list(self.missing_specs),
            "photo": self.photo,
            "bbox": self.bbox.to_dict() if self.bbox else None,
            "verification_photos": list(self.verification_photos),
            "design_policy": self.design_policy,
            "elevation_status": self.elevation_status,
            "elevation_prompt": self.elevation_prompt,
            "quantity": self.quantity,
            "quantity_estimate": self.quantity_estimate,
            "location_confidence": self.location_confidence,
            "lifecycle": self.lifecycle,
            "estimated_replacement_usd": self.estimated_replacement_usd,
            "bulk_level": self.bulk_level,
            "times_used_in_projects": int(self.times_used_in_projects),
            "snooze_until": self.snooze_until,
            "disposed_at": self.disposed_at,
            "disposal_note": self.disposal_note,
            "notes": self.notes,
            "last_verified_at": self.last_verified_at,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "InventoryItem":
        pol = str(d.get("design_policy") or DesignPolicy.PROTOTYPE_ONLY.value)
        if pol not in {p.value for p in DesignPolicy}:
            pol = DesignPolicy.PROTOTYPE_ONLY.value
        cat = str(d.get("category") or "misc")
        if cat not in VALID_CATEGORIES:
            cat = "misc"
        qty_raw = d.get("quantity")
        qty_val = float(qty_raw) if qty_raw not in (None, "") else None
        usd_raw = d.get("estimated_replacement_usd")
        usd_val = float(usd_raw) if usd_raw not in (None, "") else None
        return cls(
            id=str(d["id"]),
            part_number=str(d.get("part_number") or ""),
            name=str(d.get("name") or d["id"]),
            category=cat,
            location_id=d.get("location_id") or None,
            tags=[str(x) for x in (d.get("tags") or [])],
            system_of_units=str(d.get("system_of_units") or "metric"),
            mpn=str(d.get("mpn") or ""),
            manufacturer=str(d.get("manufacturer") or ""),
            datasheet_url=str(d.get("datasheet_url") or ""),
            key_specs=dict(d.get("key_specs") or {}),
            missing_specs=[str(x) for x in (d.get("missing_specs") or [])],
            photo=d.get("photo") or None,
            bbox=BBox.from_any(d.get("bbox")),
            verification_photos=[str(x) for x in (d.get("verification_photos") or [])],
            design_policy=pol,
            elevation_status=str(d.get("elevation_status") or ElevationStatus.NONE.value),
            elevation_prompt=str(d.get("elevation_prompt") or ""),
            quantity=qty_val,
            quantity_estimate=str(d.get("quantity_estimate") or "unknown"),
            location_confidence=str(d.get("location_confidence") or "photo_inferred"),
            lifecycle=str(d.get("lifecycle") or ItemLifecycle.ACTIVE.value),
            estimated_replacement_usd=usd_val,
            bulk_level=str(d.get("bulk_level") or "small"),
            times_used_in_projects=int(d.get("times_used_in_projects") or 0),
            snooze_until=d.get("snooze_until") or None,
            disposed_at=d.get("disposed_at") or None,
            disposal_note=str(d.get("disposal_note") or ""),
            notes=str(d.get("notes") or ""),
            last_verified_at=str(d.get("last_verified_at") or utc_now_iso()),
            created_at=str(d.get("created_at") or utc_now_iso()),
        )


@dataclass
class FollowUpRequest:
    id: str
    kind: str = "container_closeup"  # container_closeup | elevation_sn | glare_occluded | closed_drawer
    target_location_id: Optional[str] = None
    target_item_id: Optional[str] = None
    source_photo: Optional[str] = None
    source_bbox: Optional[BBox] = None
    reason: str = ""
    prompt_for_human: str = ""
    status: str = "open"  # open | photo_attached | resolved
    attached_photos: List[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "target_location_id": self.target_location_id,
            "target_item_id": self.target_item_id,
            "source_photo": self.source_photo,
            "source_bbox": self.source_bbox.to_dict() if self.source_bbox else None,
            "reason": self.reason,
            "prompt_for_human": self.prompt_for_human,
            "status": self.status,
            "attached_photos": list(self.attached_photos),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "FollowUpRequest":
        return cls(
            id=str(d["id"]),
            kind=str(d.get("kind") or "container_closeup"),
            target_location_id=d.get("target_location_id") or None,
            target_item_id=d.get("target_item_id") or None,
            source_photo=d.get("source_photo") or None,
            source_bbox=BBox.from_any(d.get("source_bbox")),
            reason=str(d.get("reason") or ""),
            prompt_for_human=str(d.get("prompt_for_human") or ""),
            status=str(d.get("status") or "open"),
            attached_photos=[str(x) for x in (d.get("attached_photos") or [])],
            created_at=str(d.get("created_at") or utc_now_iso()),
        )
