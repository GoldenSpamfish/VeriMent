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

A line can say which drawn parts it pays for (`Covers`, or `covers.yaml`: see `env_core/covers.py`), so they don't count as
missing. A line whose supplier is "Made by us" is something you make: its cost goes to its drawn parts.

What a line costs comes from the best source there is: a price somebody put in `prices.yaml` (a quote, an invoice), then a
checked link's price and pack size, then the BOM's own total. Every cost says which one it is. `env-price` lists and sets them.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import quote_plus, urlsplit

import yaml

from env_core import covers

FILE = "buying.yaml"
PRICES = "prices.yaml"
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
    "unit": ("unit usd", "unit price", "unit cost", "price"),
    "ref": ("cad ref", "cad", "file"),
    "group": ("category", "group", "type"),
    "note": ("build notes", "notes", "note"),
    "covers": ("covers", "covers in cad"),
    "process": ("process", "how made"),
    "material": ("material",),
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


def _made(root: Path, part: str, sku: str, group: str, shop: str = "") -> bool:
    """A BOM line for something made from the project's own files: sheet metal, machining, circuit boards, or made by you."""
    return covers.made_here({"shop": shop}) or bool(re.search(r"\.(step|stp|sc|kicad_pcb)\b", part, re.I) or (sku and "/" in sku and (root / sku).exists()) or re.search(r"custom (sheet|cnc|pcb)", group, re.I))


number = _num


def bom_lines(root: Path) -> List[Dict[str, str]]:
    f = bom_file(root)
    if not f:
        return []
    with open(f, newline="", encoding="utf-8-sig") as fh:
        it = csv.reader(fh)
        c = _columns(next(it, []))
        return [{k: (line[c[k]].strip() if k in c and c[k] < len(line) else "") for k in _COLS} for line in it]


def made_lines(root: Path) -> List[Dict[str, Any]]:
    """The BOM's lines for made parts. `refs` are the file names they mention, to find the part they belong to."""
    out = []
    for i, q in enumerate(bom_lines(root)):
        if q["part"] and q["qty"] and _made(root, q["part"], q["sku"], q["group"], q["shop"]):
            refs = [m.lower() for m in re.findall(r"([\w-]+)\.(?:step|stp|sc|kicad_pcb)\b", f"{q['part']} {q['ref']}", re.I)] + [Path(q["sku"]).name.lower()] * ("/" in q["sku"])
            cost = _num(q["cost"])
            if cost is None and _num(q["unit"]) is not None:
                cost = _num(q["unit"]) * (_num(q["qty"]) or 1)
            out.append({"part": q["part"], "shop": q["shop"], "group": q["group"], "qty": round(_num(q["qty"]) or 1), "cost": cost, "refs": refs, "note": q["note"][:300], "line": i, "process": q["process"]})
    return out


def prices(root: Path) -> Dict[str, Dict[str, Any]]:
    """Prices somebody entered, for one piece, by part number, CAD file name, board name or wire."""
    try:
        d = yaml.safe_load((Path(root) / PRICES).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    ok = lambda v: isinstance(v, dict) and isinstance(v.get("each"), (int, float)) and not isinstance(v.get("each"), bool) and 0 <= v["each"] < 1e7  # noqa: E731
    return {str(k): {"each": float(v["each"]), "from": str(v.get("from") or "")[:120], "on": str(v.get("on") or "")[:10]} for k, v in d.items() if ok(v)} if isinstance(d, dict) else {}


def set_price(root: Path, key: str, each: Any, source: str = "") -> None:
    """Write one price, or take it out with None."""
    key = str(key or "").strip()[:160]
    if not key:
        raise ValueError("Say which part")
    now: Dict[str, Any] = prices(root)
    if each in (None, ""):
        now.pop(key, None)
    else:
        try:
            v = float(each)
        except (TypeError, ValueError):
            raise ValueError("A price is a number") from None
        if not 0 <= v < 1e7:
            raise ValueError("A price is a number from 0 up")
        now[key] = {"each": round(v, 4), "from": " ".join(str(source or "").split())[:120], "on": date.today().isoformat()}
    head = "# What one piece costs, where somebody has a quote or an invoice. Change it in the workbench's BOM, or with env-price\n"
    (Path(root) / PRICES).write_text(head + (yaml.safe_dump({k: {a: b for a, b in v.items() if b != ""} for k, v in now.items()}, sort_keys=False, allow_unicode=True, width=9999) if now else ""), encoding="utf-8")


def cost_of(book: Mapping[str, Any], key: str, bom: Optional[float], links: Sequence[Mapping[str, Any]] = ()) -> Optional[Dict[str, Any]]:
    """Where a line's cost comes from. `price` is for `pack` pieces; `total` is for the quantity one machine needs."""
    if key in book:
        return {"by": "set", "price": book[key]["each"], "pack": 1, "from": book[key]["from"], "on": book[key]["on"]}
    q = next((q for q in links if q["checked"] and q["price"] is not None), None)
    if q:
        return {"by": "shop", "price": q["price"], "pack": q["pack"] or 1, "from": q["shop"], "on": q["checked"]}
    return {"by": "bom", "total": bom} if bom is not None else None


def _covered(book: Mapping[str, Any], r: Dict[str, Any], ents: Sequence[Mapping[str, Any]], mine: Mapping[int, Mapping[str, Any]]) -> Dict[str, Any]:
    """The cost of drawn parts that the list already knows: their share of a line you make, or a word on where they are paid."""
    share, names, by = 0.0, [], {"by": "bom"}
    for i, (_, n) in r["claims"].items():
        m = mine.get(ents[int(i)]["line"]) if ents[int(i)]["by"] == "line" else None
        c = m and cost_of(book, m["part"], m["cost"])
        if c and n:
            share += (line_total({"cost": c, "qty": m["qty"]}) or 0) * n / max(1, ents[int(i)]["count"])
            names.append(m["part"])
            r["key"] = m["part"]  # a price somebody sets is for the line, not for the CAD file
            if c["by"] == "set":
                by = {"by": "set", "each": c["price"], "on": c["on"]}
    if names:
        return {**by, "total": round(share, 4), "from": ", ".join(names)[:120]}
    e = ents[int(max(r["claims"], key=lambda i: r["claims"][i][0]))]
    return {"by": e["by"], "from": e["name"]}


def add_costs(root: Path, d: Dict[str, Any], bought: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Put a cost on every line of the parts list. Returns the BOM's made lines that no CAD part or board claims."""
    from env_core import make

    book, left = prices(root), made_lines(root)
    ents = (d.get("covers") or {}).get("entries") or []
    mine = {m["line"]: m for m in left}
    for r in [*d.get("boards", []), *d.get("parts", [])]:
        stem = Path(r["file"]).stem.lower()
        r["key"] = r["file"] if r["file"] != "hardware" else str(r.get("body") or r.get("name") or "")
        if r.get("claims") and not r.get("open"):
            r["cost"] = _covered(book, r, ents, mine)
            continue
        hit = next((m for m in left if stem in m["refs"]), None) if r.get("kind") != "buy" else None  # a stand-in shape for something bought
        if hit:
            left.remove(hit)
        r["cost"] = cost_of(book, r["key"], hit and hit["cost"])
        if hit and r["cost"] and r["cost"]["by"] == "bom":
            r["cost"]["from"] = hit["shop"]
        if not r["cost"] and r.get("kind") == "print" and r.get("material"):  # the spools are on the list themselves
            word = re.compile(rf"\b{re.escape(str(r['material']))}\b", re.I)
            if any(re.search("filament|spool", b["part"] + b["sku"], re.I) and word.search(b["part"] + " " + b["sku"]) for b in bought):
                r["cost"] = {"by": "spool"}
    for w in d.get("wires", []):
        w["key"] = str(w["id"])
        w["cost"] = cost_of(book, w["key"], None) or (w.get("claims") and _covered(book, w, ents, {})) or None
    drawn = {e["line"] for e in ents if e["by"] == "line" and e["bodies"]}
    left = [m for m in left if m["line"] not in drawn]
    out = []
    for m in left:
        kind = "boards" if re.search("pcb", m["group"], re.I) else "cnc" if re.search("cnc", m["group"], re.I) else "sheet" if re.search("sheet", m["group"], re.I) else make.kind_of(m["process"]).replace("undecided", "other").replace("buy", "other")
        out.append({**{k: v for k, v in m.items() if k not in ("refs", "line", "process")}, "kind": kind, "key": m["part"], "cost": cost_of(book, m["part"], m["cost"]) and {"from": m["shop"], **(cost_of(book, m["part"], m["cost"]) or {})}})
    return out


def rows(root: Path, sets: int = 1) -> List[Dict[str, Any]]:
    """The BOM's bought lines. Parts made from the project's own files (sheet metal, boards) are left out: they're made, not bought."""
    book, set_ = _book(root), prices(root)
    out = []
    for i, q in enumerate(bom_lines(root)):
        part, sku = q["part"], q["sku"]
        if not part or not q["qty"] or _made(root, part, sku, q["group"], q["shop"]):
            continue
        key, wrong, links = key_of(sku, part), (book.get("wrong") or {}), []
        links = _links(book, key)
        bom = _num(q["cost"])
        if bom is None and _num(q["unit"]) is not None:
            bom = _num(q["unit"]) * (_num(q["order"]) or _num(q["qty"]) or 1)
        out.append({"part": part, "sku": sku, "key": key, "shop": q["shop"], "group": q["group"], "qty": round((_num(q["qty"]) or 1) * sets), "order": round((_num(q["order"]) or 0) * sets) or None,
                    "cost": cost_of(set_, key, bom, links), "note": q["note"][:300], "links": links, "wrong": str(wrong.get(key) or "")[:200], "line": i})  # fmt: skip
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


def main(argv: Optional[Sequence[str]] = None) -> int:
    from env_core import make

    ap = argparse.ArgumentParser(prog="env-price", description="What the parts list costs, and which lines have no price yet.")
    ap.add_argument("--project", default=".")
    ap.add_argument("key", nargs="?", help="a part number, CAD file, board file or wire, as the list prints it")
    ap.add_argument("each", nargs="?", help="what one piece costs. Leave it out to see the list")
    ap.add_argument("--from", dest="source", default="", help='where the price comes from: "SendCutSend quote 1182"')
    ap.add_argument("--covers", action="store_true", help="also say which drawn parts each line pays for, and where the counts differ")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(a.project).resolve()
    try:
        if a.key and a.each is not None:
            if not a.source.strip():
                raise ValueError("Say where the price comes from with --from. Never guess one")
            set_price(root, a.key, a.each, a.source)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    d = make.ask(root)
    every = [*d["parts"], *d["boards"], *d["wires"], *d["buying"]["rows"], *d["only_bom"]]
    total = sum(line_total(r) or 0 for r in every)
    none = [r for r in every if not r.get("cost") and not (r.get("kind") == "buy" and d["buying"]["rows"] and not r.get("open"))]
    print(f"About ${total:,.2f} for one machine. {len(none)} lines have no price{':' if none else '.'}")
    for r in none:
        print(f"  {r['key'] if not r.get('body') else r['body'] + ('' if r['file'] in (r['key'], 'hardware') and r['key'] == r['body'] else ', ' + r['file'])}")
    if rep := d.get("covers"):
        print("\n".join(covers.describe(rep) if a.covers else [f"To sort out: {p}" for p in rep["problems"]]))
    return 0


def line_total(r: Mapping[str, Any]) -> Optional[float]:
    """What a line costs for one machine. Whole packs, because that's how shops sell them."""
    c = r.get("cost") or {}
    if "price" in c:
        return -(-int(r["qty"]) // c["pack"]) * c["price"]
    return c.get("total")


if __name__ == "__main__":
    raise SystemExit(main())
