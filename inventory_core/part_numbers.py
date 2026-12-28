"""Optional Part Numbering Engine (`inventory_core.part_numbers`).

Disabled by default (`scheme: none`) so hobbyists and makers aren't forced into PLM codes,
while giving engineering teams deterministic structured, sequential, or custom schemes.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Dict, List

if TYPE_CHECKING:
    from inventory_core.schema import InventoryItem
    from inventory_core.store import InventoryStore

VALID_SCHEMES = ("none", "smart_structured", "sequential_plm", "custom_template")

_CAT_PREFIX: Dict[str, str] = {
    "fastener": "FAST",
    "bearing": "BRG",
    "motor": "MOT",
    "electronics": "ELEC",
    "connector": "CONN",
    "sensor": "SENS",
    "wire": "WIRE",
    "mechanical": "MECH",
    "raw_material": "MAT",
    "pneumatic_fluid": "FLUID",
    "optics": "OPT",
    "tool": "TOOL",
    "misc": "PART",
}


def _clean_token(raw: str, max_len: int = 16) -> str:
    tok = re.sub(r"[^A-Z0-9]+", "-", str(raw or "").upper()).strip("-")
    return tok[:max_len].strip("-") or "ITEM"


def generate_part_number(store: "InventoryStore", item: "InventoryItem") -> str:
    """Generate a deterministic unique part number according to `inventory_manifest.yaml`."""
    pn_cfg = store.manifest.setdefault("part_numbering", {})
    if not isinstance(pn_cfg, dict):
        pn_cfg = {}
        store.manifest["part_numbering"] = pn_cfg
    scheme = str(pn_cfg.get("scheme") or "none").lower()
    if scheme == "none":
        return ""

    existing = {it.part_number for it in store.items.values() if it.part_number and it.id != item.id}
    seq = int(pn_cfg.get("next_sequence") or 100001)
    prefix = str(pn_cfg.get("prefix") or "PN").upper()
    cat3 = _CAT_PREFIX.get(item.category, "PART")

    if scheme == "sequential_plm":
        while True:
            cand = f"{prefix}-{seq:06d}"
            seq += 1
            if cand not in existing:
                pn_cfg["next_sequence"] = seq
                return cand

    if scheme == "custom_template":
        tmpl = str(pn_cfg.get("template") or "{PREFIX}-{CAT3}-{SEQ:05d}")
        prev_cand = None
        while True:
            cand = tmpl.format(
                PREFIX=prefix,
                CAT3=cat3,
                SEQ=seq,
                NAME=_clean_token(item.name, 10),
                MPN=_clean_token(item.mpn, 12),
            )
            seq += 1
            if cand not in existing:
                pn_cfg["next_sequence"] = seq
                return cand
            if cand == prev_cand:
                # Template does not include {SEQ}; disambiguate with deterministic numeric suffix
                idx = 2
                while f"{cand}-{idx:02d}" in existing:
                    idx += 1
                return f"{cand}-{idx:02d}"
            prev_cand = cand

    # Default: smart_structured
    if item.mpn:
        base = f"{cat3}-{_clean_token(item.mpn, 18)}"
    else:
        base = f"{cat3}-{_clean_token(item.name, 18)}"

    if base not in existing:
        return base
    idx = 2
    while f"{base}-{idx:02d}" in existing:
        idx += 1
    return f"{base}-{idx:02d}"


def assign_part_number(store: "InventoryStore", item: "InventoryItem", *, overwrite: bool = False) -> str:
    if item.part_number and not overwrite:
        return item.part_number
    pn = generate_part_number(store, item)
    if pn:
        item.part_number = pn
    return pn


def backfill_part_numbers(store: "InventoryStore", *, overwrite: bool = False) -> List[str]:
    updated_ids: List[str] = []
    pn_cfg = store.manifest.get("part_numbering") or {}
    if str(pn_cfg.get("scheme") or "none").lower() == "none":
        return updated_ids
    for iid in sorted(store.items):
        item = store.items[iid]
        if overwrite or not item.part_number:
            pn = assign_part_number(store, item, overwrite=overwrite)
            if pn:
                updated_ids.append(iid)
    if updated_ids:
        store.save()
    return updated_ids
