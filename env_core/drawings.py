"""A drawing for each part a shop makes: views, sizes, holes and tolerances, from its CAD file.

SolidCraft draws the views and the dimensions, so numbers come from the model and never from a picture. This picks what to
dimension: overall sizes, each hole size with how many there are, and where the holes sit from the part's lower left corner.
What a drawing can't show by itself is written on it: `parts.yaml` gives the tolerance, finish, threads and fits.
"""

from __future__ import annotations

from contextlib import contextmanager
import math
from pathlib import Path
import threading
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

# A view: its name in SolidCraft, the way it looks, and the model axes to the right and up on paper (third angle)
VIEWS = (("view", 1, 0, 2), ("top", 2, 0, 1), ("right", 0, 1, 2))
GENERAL = {"CNC": "ISO 2768-mK", "Sheet metal": "ISO 2768-m. Bends ±1°", "3D print": "±0.3 mm", "": "ISO 2768-m"}
_GMSH_LOCK = threading.RLock()


@contextmanager
def gmsh_session() -> Iterator[Any]:
    """Thread-safe, nested-safe gmsh singleton context manager."""
    import gmsh

    with _GMSH_LOCK:
        was_init = bool(gmsh.isInitialized())
        if not was_init:
            gmsh.initialize(interruptible=False)
        try:
            gmsh.clear()
            gmsh.option.setNumber("General.Terminal", 0)
            yield gmsh
        finally:
            try:
                gmsh.clear()
            except Exception:
                pass
            if not was_init and gmsh.isInitialized():
                gmsh.finalize()


def holes(step: Path) -> Tuple[List[Dict[str, Any]], List[List[float]]]:
    """Round holes square to a main axis, and every corner of the part."""
    with gmsh_session() as gmsh:
        gmsh.model.occ.importShapes(str(step))
        gmsh.model.occ.synchronize()
        solids = [t for _, t in gmsh.model.getEntities(3)]
        found: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        for _, e in gmsh.model.getEntities(1):
            if gmsh.model.getType(1, e) != "Circle":
                continue
            (a,), (b,) = gmsh.model.getParametrizationBounds(1, e)
            if abs(b - a) < 2 * math.pi - 1e-3:
                continue
            p = [gmsh.model.getValue(1, e, [a + (b - a) * k / 4]) for k in range(4)]
            c = [(p[0][k] + p[2][k]) / 2 for k in range(3)]
            r = math.dist(p[0], c)
            flat = [k for k in range(3) if max(q[k] for q in p) - min(q[k] for q in p) < 1e-4]
            if len(flat) != 1:
                continue
            k = flat[0]
            near = [[*c[:k], c[k] + d, *c[k + 1 :]] for d in (-0.05, 0.05)]
            if any(gmsh.model.isInside(3, s, q) for s in solids for q in near):
                continue  # a shaft or a boss, or the floor of a blind hole
            rest = tuple(round(c[j], 2) for j in range(3) if j != k)
            key = (k, round(2 * r, 2), rest)
            if key not in found or (c[k] < found[key]["c"][k]) == (k == 1):  # the rim nearest the reader: front looks along +y, top and right look back
                found[key] = {"axis": k, "d": round(2 * r, 3), "c": c, "rim": list(p[1])}
        corners = [list(gmsh.model.getValue(0, v, [])) for _, v in gmsh.model.getEntities(0)]
        return sorted(found.values(), key=lambda h: (h["axis"], h["d"], h["c"])), corners


def _place(at: Sequence[float], r: float, wide: float, taken: List[Tuple[float, float, float, float]], lines: Sequence[Tuple[float, float, float, float]], box: Tuple[float, float]) -> Tuple[float, float]:
    """A clear spot for a hole's size, in paper mm from the view's centre: off other labels first, then off holes and lines."""

    def hit(a: Sequence[float], b: Sequence[float]) -> bool:
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    best, cost = (at[0] + 12, at[1] + 12), math.inf
    for far in (7, 11, 16, 22, 30):
        for k in range(16):
            x, y = at[0] + (r + far) * math.cos(k * math.pi / 8 + 0.2), at[1] + (r + far) * math.sin(k * math.pi / 8 + 0.2)
            x += math.copysign(wide / 2, math.cos(k * math.pi / 8 + 0.2))
            me = (x - wide / 2 - 1, y - 3.2, x + wide / 2 + 1, y + 3.2)
            c = far * 0.4 + sum(60 * hit(me, t) for t in taken) + sum(12 * hit(me, q) for q in lines) + 4 * (abs(x) < box[0] and abs(y) < box[1]) + 14 * ((me[0] < -box[0] < me[2] or me[0] < box[0] < me[2]) and abs(y) < box[1] + 3 or (me[1] < -box[1] < me[3] or me[1] < box[1] < me[3]) and abs(x) < box[0] + wide / 2)
            if c < cost:
                best, cost = (x, y), c
    taken.append((best[0] - wide / 2 - 1, best[1] - 3.2, best[0] + wide / 2 + 1, best[1] + 3.2))
    return best


def draw(session: Any, step: Path, out: Path, *, title: str, number: str = "", body: str = "", say: Mapping[str, Any] = {}, qty: int = 1, mass: str = "") -> Dict[str, Any]:  # noqa: B006
    """Draw the part open in `session`. `step` is the same part, to find its holes. Writes a PDF and a DXF, and returns what's on it."""
    found, corners = holes(step)
    missed: List[str] = []
    call = lambda c, **p: session.call_command(c, p)  # noqa: E731

    def tried(what: str, c: str, **p: Any) -> bool:
        try:
            call(c, **p)
            return True
        except Exception as exc:  # noqa: BLE001 - one dimension SolidCraft can't place mustn't lose the drawing, but it's counted
            missed.append(f"{what}: {str(exc).splitlines()[0][:160]}")
            return False

    call("drawing.create", name=title, template="iso-a3-part", units="mm")
    sheet = call("drawing.inspect")["sheets"][0]
    placed = call("drawing.view.standard", sheet=sheet["id"])
    scale = float((placed.get("scale") or {}).get("factor") or 1)
    def _float_map(raw: Any) -> Dict[float, Any]:
        out_m: Dict[float, Any] = {}
        if not isinstance(raw, Mapping):
            return out_m
        for k, val in raw.items():
            try:
                fk = float(k)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fk):
                out_m[round(fk, 3)] = val
        return out_m

    fits = _float_map(say.get("fits"))
    taps = _float_map(say.get("threads"))
    for name, axis, right, up in VIEWS:
        v = placed.get(name)
        v = v.get("id") if isinstance(v, dict) else v
        if not v:
            continue
        lo, hi = (call("drawing.view.inspect", view=v)["boundary_mm"][k] for k in ("min", "max"))
        for d in ("horizontal", "vertical") if name == "view" else ("vertical",) if name == "top" else ():
            beside = [lo[0] - 12, (lo[1] + hi[1]) / 2] if d == "vertical" else [(lo[0] + hi[0]) / 2, lo[1] - 12]
            tried("overall size", "drawing.dimension.add", view=v, kind={"overall": {"body": body, "direction": d}}, line_through_mm=beside)
        mine = [h for h in found if h["axis"] == axis]
        if not mine or not corners:
            continue
        mid = {k: (min(c[k] for c in corners) + max(c[k] for c in corners)) / 2 for k in (right, up)}
        half = tuple((max(c[k] for c in corners) - min(c[k] for c in corners)) / 2 * scale for k in (right, up))
        spot = lambda h: ((h["c"][right] - mid[right]) * scale, (h["c"][up] - mid[up]) * scale)  # noqa: E731
        lines = []  # the holes themselves, and the lines from them to the numbers above and to the right
        for h in mine:
            (x, y), r = spot(h), h["d"] / 2 * scale
            lines += [(x - r, y - r, x + r, y + r), (x - 0.3, y, x + 0.3, half[1] + 22), (x, y - 0.3, half[0] + 22, y + 0.3)]
        taken: List[Tuple[float, float, float, float]] = []
        for size in sorted({h["d"] for h in mine}):
            same = [h for h in mine if h["d"] == size]
            word = f"{len(same)}× {{value}}" if len(same) > 1 else "{value}"
            if tap := taps.get(round(size, 3)):
                word += f" ({tap})"
            extra = {"tolerance": {"fit": fits[round(size, 3)]}} if round(size, 3) in fits else {}
            h = min(same, key=lambda h: spot(h)[0] - spot(h)[1])
            at = _place(spot(h), size / 2 * scale, 2.4 * (len(word) - 2 + (4 if extra else 0)), taken, lines, half)
            tried(f"hole {size:g}", "drawing.dimension.add", view=v, kind={"radial": {"edge": h["rim"], "diameter": True}}, override_text=word, text={"at": list(at)}, **extra)
        for k, d, off in ((right, "horizontal", 9), (up, "vertical", -9)):
            places = {}
            for h in mine:
                places.setdefault(round(h["c"][k], 2), h)
            if not places or len(places) > 24:
                continue
            low = min(c[k] for c in corners)
            origin = min((c for c in corners if abs(c[k] - low) < 1e-3), key=lambda c: (c[up if k == right else right], abs(c[axis])))
            tried(f"hole places, {d}", "drawing.dimension.add", view=v, kind={"ordinate": {"origin": origin, "targets": [{"centre": h["rim"]} for h in places.values()], "direction": d}}, offset_mm=off, decimals=2)
    general = str(say.get("tolerance") or GENERAL.get(str(say.get("process") or ""), GENERAL[""]))
    cells = {c["name"] for c in sheet.get("title_block_cells") or []}
    fill = {"title": title, "identification_number": number, "material": say.get("material"), "finish": say.get("finish"), "mass": mass, "general_tolerances": f"Unless stated: {general}. Break sharp edges 0.2 mm. Shapes not dimensioned: see the STEP file."}
    call("drawing.sheet.set", sheet=sheet["id"], title_block_overrides={k: str(v) for k, v in fill.items() if v and k in cells})
    notes = ([f"Make {qty}."] if qty > 1 else []) + [str(x) for x in say.get("notes") or []]
    if notes:
        tried("notes", "drawing.note.add", anchor={"sheet": sheet["id"]}, at=[16, 12 + 6 * len(notes)], content="\n".join(notes), wrap_mm=150)
    out.parent.mkdir(parents=True, exist_ok=True)
    check = call("drawing.check")
    call("drawing.export", sheet=sheet["id"], format="pdf", path=str(out.with_suffix(".pdf")))
    call("drawing.export", sheet=sheet["id"], format="svg", path=str(out.with_suffix(".svg")))
    return {"pdf": str(out.with_suffix(".pdf")), "holes": len(found), "missed": missed, "check": check}
