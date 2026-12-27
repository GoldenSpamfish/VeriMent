"""What to buy, from the project's own BOM, with a link to the exact part where someone has checked it.

The BOM is a CSV in the project: `bom:` in parts.yaml, or the first `*bom*.csv` that has part and quantity columns.
Links sit beside it in `buying.yaml`, by part number, so a rewritten BOM keeps them:

    links:
      91290A115:
        - {shop: McMaster-Carr, url: "https://www.mcmaster.com/91290A115/", title: "Socket head screw, M3 x 0.5, 10 mm long",
           checked: 2026-12-26, price: 13.23, pack: 100}
    wrong:
      91290A033: M2.6 x 10, not M3 x 35      # a number that turned out to be something else

`checked` is the day somebody opened that page and compared it with the BOM line: size, length, material, voltage. Never
fill it in from memory or from a search result. A part with no checked link gets a search at the shops you prefer, and says so.
"""

from __future__ import annotations

import csv
from pathlib import Path
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import quote_plus, urlsplit

import yaml

FILE = "buying.yaml"
# id in your workshop profile -> name, and where a search goes
SHOPS = {
    "mcmaster": ("McMaster-Carr", "https://www.mcmaster.com/{slug}/"),
    "misumi": ("Misumi", "https://us.misumi-ec.com/vona2/result/?Keyword={}"),
    "amazon": ("Amazon", "https://www.amazon.com/s?k={}"),
    "digikey": ("DigiKey", "https://www.digikey.com/en/products/result?keywords={}"),
    "mouser": ("Mouser", "https://www.mouser.com/c/?q={}"),
    "lcsc": ("LCSC", "https://www.lcsc.com/search?q={}"),
    "boltdepot": ("Bolt Depot", "https://boltdepot.com/Search?q={}"),
    "aliexpress": ("AliExpress", "https://www.aliexpress.com/wholesale?SearchText={}"),
    "west3d": ("West3D", "https://west3d.com/search?q={}"),
}
_COLS = {
    "shop": ("supplier", "vendor", "shop", "source"),
    "part": ("part description", "description", "part", "item", "name"),
    "sku": ("sku / spec", "sku", "part number", "mpn", "order code"),
    "qty": ("req qty", "required", "qty", "quantity", "count"),
    "order": ("order qty", "packs"),
    "cost": ("ext usd", "total", "ext cost"),
    "group": ("category", "group", "type"),
    "note": ("build notes", "notes", "note"),
}
_SKU = re.compile(r"(?=\S*[A-Za-z])(?=\S*\d)[A-Za-z0-9][A-Za-z0-9.\-]*")


def _columns(head: Sequence[str]) -> Dict[str, int]:
    low = [h.strip().lower() for h in head]
    return {k: low.index(hit) for k, names in _COLS.items() if (hit := next((n for n in names if n in low), None))}


def bom_file(root: Path) -> Optional[Path]:
    try:
        named = (yaml.safe_load((root / "parts.yaml").read_text(encoding="utf-8")) or {}).get("bom")
    except (OSError, AttributeError, yaml.YAMLError):
        named = None
    if named and (root / str(named)).resolve().is_relative_to(root.resolve()) and (root / str(named)).is_file():
        return root / str(named)
    for f in sorted([*root.glob("*bom*.csv"), *root.glob("docs/*bom*.csv"), *root.glob("manufacturing/*bom*.csv"), *root.glob("manufacturing/*BOM*.csv")], key=lambda p: (len(p.parts), len(p.name), p.name)):
        try:
            with open(f, newline="", encoding="utf-8-sig") as fh:
                c = _columns(next(csv.reader(fh), []))
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
        if {"shop", "part", "qty"} <= set(c):
            return f
    return None


def _num(x: str) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", x.replace(",", ""))
    return float(m[0]) if m else None


def _book(root: Path) -> Dict[str, Any]:
    try:
        d = yaml.safe_load((root / FILE).read_text(encoding="utf-8")) or {}
        return d if isinstance(d, dict) else {}
    except (OSError, yaml.YAMLError):
        return {}


def _links(book: Mapping[str, Any], key: str) -> List[Dict[str, str]]:
    out = []
    for q in (book.get("links") or {}).get(key) or []:
        url = str((q or {}).get("url") or "") if isinstance(q, dict) else ""
        if urlsplit(url).scheme == "https" and urlsplit(url).netloc:
            out.append({"shop": str(q.get("shop") or urlsplit(url).netloc), "url": url, "title": str(q.get("title") or "")[:200], "checked": str(q.get("checked") or "")[:10], "price": q.get("price") if isinstance(q.get("price"), (int, float)) else None, "pack": q.get("pack") if isinstance(q.get("pack"), int) else None})
    return out


def key_of(sku: str, part: str) -> str:
    """The part number a link is filed under: the first word of the SKU that has a digit, or the whole text."""
    m = _SKU.match(sku.strip())
    return m[0] if m else (sku.strip() or part.strip())


def rows(root: Path, sets: int = 1) -> List[Dict[str, Any]]:
    """The BOM's bought lines. Parts made from the project's own files (sheet metal, boards) are left out: they're made, not bought."""
    f, book = bom_file(root), _book(root)
    if not f:
        return []
    out = []
    with open(f, newline="", encoding="utf-8-sig") as fh:
        it = csv.reader(fh)
        c = _columns(next(it, []))
        for line in it:
            get = lambda k: line[c[k]].strip() if k in c and c[k] < len(line) else ""  # noqa: B023, E731 - used right here
            part, sku = get("part"), get("sku")
            if not part or not get("qty") or re.search(r"\.(step|stp|sc|kicad_pcb)\b", part, re.I) or (sku and (root / sku).exists() and "/" in sku) or re.search(r"custom (sheet|cnc|pcb)", get("group"), re.I):
                continue
            key, wrong = key_of(sku, part), (book.get("wrong") or {})
            out.append({"part": part, "sku": sku, "key": key, "shop": get("shop"), "group": get("group"), "qty": round((_num(get("qty")) or 1) * sets), "order": round((_num(get("order")) or 0) * sets) or None,
                        "cost": _num(get("cost")), "note": get("note")[:300], "links": _links(book, key), "wrong": str(wrong.get(key) or "")[:200]})  # fmt: skip
    return out


def search(shop: str, text: str) -> str:
    return SHOPS[shop][1].format(quote_plus(text), slug=re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-"))


def words(row: Mapping[str, Any]) -> str:
    """What to type into a shop's search: the plain name, without the notes people add to it."""
    t = re.split(r"\s[—–-]\s|\(|;", str(row["part"]))[0]
    return re.sub(r"\s+", " ", t.replace("×", "x").replace("Ø", "")).strip()[:90]


def preferred() -> List[str]:
    """The shops you like, in order, from your workshop profile. They're yours, so they're never kept in the project."""
    from env_core import user_profile

    try:
        got = (user_profile.load_profile().get("vendors") or {}).get("preferred") or []
    except (OSError, ValueError):
        return []
    return [str(s) for s in got if s in SHOPS]


def prefer(shops: Sequence[str]) -> List[str]:
    from env_core import user_profile

    want = [s for s in dict.fromkeys(shops) if s in SHOPS]
    prof = user_profile.load_profile()
    v = prof.setdefault("vendors", {})
    v["preferred"] = want + [s for s in v.get("preferred") or [] if s not in SHOPS]  # shops this page doesn't list stay as they were
    user_profile.save_profile(prof)
    return want


def ask(root: Path, sets: int = 1) -> Dict[str, Any]:
    got = rows(root, sets)
    f = bom_file(root)
    for r in got:
        r["search"] = {k: search(k, words(r)) for k in SHOPS}
    return {"rows": got, "bom": f.relative_to(root).as_posix() if f else "", "shops": [{"id": k, "name": n} for k, (n, _) in SHOPS.items()], "prefer": preferred(),
            "checked": sum(any(q["checked"] for q in r["links"]) for r in got)}  # fmt: skip
