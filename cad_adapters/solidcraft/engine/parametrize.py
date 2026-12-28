"""Give a script-built `.sc` part named parameters (`agcad-parametrize`).

Build scripts keep design intent in Python constants, but the `.sc` they write holds only plain numbers.
`link` re-runs the build function with numbers that remember which constant they came from, matches them to the
part's own dimensions, and writes them in as SolidCraft parameters. It never rebuilds or overwrites the input.
`flex` nudges each parameter up and down and reports what broke, and what merely changed shape in a new way.

    agcad-parametrize link part.sc --script cad/build_x.py --function build_part --constants my_constants -o out.sc
    agcad-parametrize flex out.sc

`link` imports and runs the build script, so use it only on scripts you trust. Values that pass through `math`
functions, and numbers typed directly in the script, stay plain; the report lists them for a person to decide.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple
import zipfile

from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

_Float = float
NAME = re.compile(r"[A-Z][A-Z0-9_]{2,}")


# ------------------------------------------------------------------ numbers that remember where they came from
class Traced(_Float):
    """A float with the expression that produced it, in SolidCraft's syntax."""

    expr: str
    atom: bool

    def __new__(cls, value: float, expr: str, atom: bool = True) -> "Traced":
        o = _Float.__new__(cls, value)
        o.expr, o.atom = expr, atom
        return o

    @property
    def group(self) -> str:
        return self.expr if self.atom else f"({self.expr})"

    def __add__(self, b): return _add(self, b, "+")
    def __radd__(self, b): return _add(b, self, "+")
    def __sub__(self, b): return _add(self, b, "-")
    def __rsub__(self, b): return _add(b, self, "-")
    def __pos__(self): return self
    def __neg__(self): return Traced(-_Float(self), f"-{self.group}")

    def __abs__(self):
        if _Float(self) >= 0:
            return self
        return Traced(-_Float(self), self.expr[1:]) if self.atom and self.expr.startswith("-") else -self

    def __mul__(self, b):
        if not _number(b):
            return NotImplemented
        if isinstance(b, Traced):
            return _Float(self) * _Float(b)  # an area, not a length: leave it plain
        return self if b == 1 else Traced(_Float(self) * b, f"{b:g} * {self.group}")

    __rmul__ = __mul__

    def __truediv__(self, b):
        if not _number(b):
            return NotImplemented
        return _Float(self) / _Float(b) if isinstance(b, Traced) else Traced(_Float(self) / b, f"{self.group} / {b:g}")

    def __rtruediv__(self, b):
        if not _number(b):
            return NotImplemented
        if isinstance(b, Traced):
            return _Float(b) / _Float(self)
        return Traced(_Float(b) / _Float(self), f"{b:g} / {self.group}")

    def __round__(self, n=None):
        return self if n is not None and n >= 4 else round(_Float(self), n)

    def __format__(self, spec):
        formatted = _Float.__format__(self, spec)
        if not _TRACING:
            return formatted
        _SEEN.append(self.expr)
        return f"{formatted}@T{len(_SEEN) - 1}@"


_SEEN: List[str] = []
_TRACING: bool = False
_VALUE = re.compile(r"(-?\d+(?:\.\d+)?)(?:@T(\d+)@)?(?: mm)?")


def _number(x: Any) -> bool:
    return isinstance(x, (int, _Float)) and not isinstance(x, bool)


def _add(a, b, op):
    if not (_number(a) and _number(b)):
        return NotImplemented
    value = _Float(a) + _Float(b) if op == "+" else _Float(a) - _Float(b)
    if not isinstance(a, Traced) and a == 0:
        return b if op == "+" else -b
    if not isinstance(b, Traced):
        if b == 0:
            return a
        if b < 0:
            op, b = {"+": "-", "-": "+"}[op], -b
    left = a.expr if isinstance(a, Traced) else f"{a:g} mm"
    right = (b.expr if op == "+" else b.group) if isinstance(b, Traced) else f"{b:g} mm"
    return Traced(value, f"{left} {op} {right}", False)


class _KeepMeta(type):
    def __instancecheck__(cls, x):
        return isinstance(x, _Float)


class _KeepFloat(_Float, metaclass=_KeepMeta):
    """Stands in for `float` inside build scripts, so `float(x)` doesn't drop the trace."""

    def __new__(cls, x=0.0):
        if type(x) is Traced:
            return x
        if isinstance(x, str):
            m = _VALUE.fullmatch(x.strip())
            if m and m[2] is not None:
                return Traced(_Float(m[1]), _SEEN[int(m[2])])
        return _Float(x)


def _read(v: Any) -> List[Tuple[float, Optional[str]]]:
    if isinstance(v, Traced):
        return [(_Float(v), v.expr)]
    if isinstance(v, str):
        m = _VALUE.fullmatch(v)
        return [(_Float(m[1]), _SEEN[int(m[2])] if m[2] else None)] if m else []
    return [(_Float(v), None)] if _number(v) else []


def trace_build(script: Path, function: str, constants: str) -> Tuple[Dict[str, list], Dict[str, float]]:
    """Run the build function without writing anything. Returns dimensions by feature name, and the constants."""
    script = Path(script).resolve()
    for p in (str(script.parent), str(Path(__file__).resolve().parents[3])):
        if p not in sys.path:
            sys.path.insert(0, p)
    build = importlib.import_module(script.stem)
    consts = importlib.import_module(constants)
    if not callable(getattr(build, function, None)):
        raise ValueError(f"{script.name} has no function `{function}`")

    values: Dict[str, float] = {}
    captured: List[list] = []
    undo: List[Tuple[Any, str, Any, bool]] = []

    def swap(obj, key, new):
        undo.append((obj, key, getattr(obj, key, None), hasattr(obj, key)))
        setattr(obj, key, new)

    global _TRACING
    _SEEN.clear()
    _TRACING = True
    try:
        mods = [m for m in list(sys.modules.values()) if getattr(m, "__file__", None)
                and (Path(m.__file__).resolve().parent == script.parent or Path(m.__file__).name == "sc_client.py")]
        for m in mods:
            swap(m, "float", _KeepFloat)
            if hasattr(m, "run_script"):
                swap(m, "run_script", lambda cmds, **_: captured.append(list(cmds)) or {})
        shim = sys.modules.get("antigravity_cad.sc_client")
        if shim is not None and hasattr(shim, "run_script"):
            swap(shim, "run_script", lambda cmds, **_: captured.append(list(cmds)) or {})
        traced_consts: Dict[str, Traced] = {}
        for k, v in list(vars(consts).items()):
            if NAME.fullmatch(k) and type(v) in (_Float, int) and not k.endswith("_DEG"):
                values[k] = _Float(v)
                tr = Traced(v, k)
                traced_consts[k] = tr
                swap(consts, k, tr)
        # Also patch constants imported by value (`from my_constants import WIDTH`) in build/sibling modules!
        for m in mods:
            if m is consts:
                continue
            for k, tr in traced_consts.items():
                if hasattr(m, k):
                    cur_v = getattr(m, k)
                    if type(cur_v) in (_Float, int) and _Float(cur_v) == values[k]:
                        swap(m, k, tr)
        getattr(build, function)()
        if not captured:
            raise RuntimeError(f"`{function}` never called run_script, so there is nothing to trace")
        merged_dims: Dict[str, list] = {}
        for cmds in captured:
            for feat_name, dim_list in _dimensions(cmds).items():
                merged_dims.setdefault(feat_name, []).extend(dim_list)
        return merged_dims, values
    finally:
        _TRACING = False
        _SEEN.clear()
        for obj, key, old, had in reversed(undo):
            setattr(obj, key, old) if had else delattr(obj, key)


def _dimensions(cmds: Sequence[dict]) -> Dict[str, list]:
    out: Dict[str, list] = {}
    sketch: Optional[str] = None
    for c in cmds:
        name, p = c["command"], c["params"]
        if name == "sketch.create":
            sketch = p.get("name")
            out[sketch] = []
        elif name == "sketch.finish":
            sketch = None
        elif sketch is not None:
            if name == "sketch.dimension":
                out[sketch] += _read(p.get("value"))
            elif name == "sketch.fillet":
                out[sketch] += _read(p.get("radius"))
            elif name == "sketch.draw.dimensioned":
                q = p["params"]
                if "corner" in q:  # stored as width, height, then the lower-left corner
                    half = [abs(b - a) for a, b in zip(q["center"], q["corner"])]
                    for v in [2 * h for h in half] + [a - h for a, h in zip(q["center"], half)]:
                        out[sketch] += _read(v)
                else:
                    out[sketch] += _read(p.get("dimensions", {}).get("diameter"))
                    for v in q.get("center", []):
                        out[sketch] += _read(v)
        elif p.get("name"):
            for key in ("offset", "distance", "radius"):
                if key in p:
                    out.setdefault(p["name"], []).extend(_read(p[key]))
    return out


# ------------------------------------------------------------------ SolidCraft
def _run(args: Sequence[str], *, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        [resolve_solidcraft_exe(), *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _script(part: Path, commands: list, *extra: str) -> list:
    with tempfile.TemporaryDirectory() as td:
        s, o = Path(td) / "s.json", Path(td) / "o.json"
        s.write_text(json.dumps(commands), encoding="utf-8")
        r = _run(["run", s, "--in", part, "--results", "--quiet", "--json-out", o, *extra])
        if r.returncode:
            raise RuntimeError(r.stderr.strip()[-1500:] or "solidcraft-cli failed")
        return json.loads(o.read_text(encoding="utf-8"))


def measure(part: Path, **params: str) -> Dict[str, Any]:
    """Rebuild and measure. Returns `error` in place of figures when a feature fails."""
    with tempfile.TemporaryDirectory() as td:
        o = Path(td) / "o.json"
        flags = [x for k, v in params.items() for x in ("--param", f"{k}={v}")]
        r = _run(["eval", part, "--quiet", "--json-out", o, *flags])
        if r.returncode or not o.exists():
            return {"error": (r.stderr.strip().splitlines() or ["rebuild failed"])[-1][:300]}
        b = json.loads(o.read_text(encoding="utf-8"))["bodies"]
        return {"bodies": len(b), "faces": sum(x["faces"] for x in b), "volume_mm3": sum(x["volume_mm3"] for x in b)}


def _own_dims(feature: dict) -> List[str]:
    if isinstance(feature.get("sketch"), dict):
        return [k["param"] for k in feature["sketch"]["constraints"] if k.get("param")]
    return list(feature.get("param_names") or [])


def match(doc: dict, sizes: Dict[str, float], traced: Dict[str, list]) -> Tuple[Dict[str, str], List[str]]:
    """Pair traced dimensions with the part's own. A doubtful pair is reported, never guessed."""
    links: Dict[str, str] = {}
    unsure: List[str] = []
    same = lambda p, v: p in sizes and abs(abs(sizes[p]) - abs(v)) < 2e-4  # noqa: E731
    for f in doc["features"]:
        dims, own = traced.get(f["name"]), _own_dims(f)
        if not dims or not any(e for _, e in dims):
            continue
        pairs: List[Tuple[str, float, str]] = []
        if len(own) == len(dims) and all(same(p, v) for p, (v, _) in zip(own, dims)):
            pairs = [(p, v, e) for p, (v, e) in zip(own, dims) if e]
        else:
            for size in sorted({round(abs(v), 4) for v, e in dims if e}):
                here = [(v, e) for v, e in dims if abs(abs(v) - size) < 1e-4]
                mine = [p for p in own if same(p, size)]
                if len({e for _, e in here}) == 1 and len(mine) == len(here):
                    pairs += [(p, *here[0]) for p in mine]
                else:
                    unsure.append(f"{f['name']}: {size:g} mm")
        for p, v, e in pairs:
            links[p] = f"-({e})" if sizes[p] * v < 0 else e
    return links, unsure


def link(part: Path, script: Path, function: str, constants: str, out: Path) -> Dict[str, Any]:
    part, out = Path(part).resolve(), Path(out).resolve()
    if part == out:
        raise ValueError("Write to a new file: the original is what the result is checked against")
    traced, values = trace_build(script, function, constants)
    with zipfile.ZipFile(part) as zf:
        doc = json.loads(zf.read("document.json"))
    listed = _script(part, [{"command": "parameters.list", "params": {}}])[-1]["parameters"]
    if any(NAME.fullmatch(p["name"]) for p in listed):
        raise ValueError("This part already has named parameters")
    sizes = {p["name"]: p["value"] for p in listed if p.get("unit") == "mm"}
    links, unsure = match(doc, sizes, traced)
    if not links:
        raise RuntimeError("No dimension in this part traces back to a constant")
    used = sorted({n for e in links.values() for n in NAME.findall(e)})
    cmds = [{"command": "parameters.add", "params": {"name": n, "expression": f"{values[n]:.10g} mm", "unit": "mm"}} for n in used]
    cmds.append({"command": "parameters.change", "params": {"changes": links}})
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".unchecked.sc")
    _script(part, cmds, "--save", str(tmp))
    before, after = measure(part), measure(tmp)
    same = "error" not in after and "error" not in before and before["faces"] == after["faces"] and before["bodies"] == after["bodies"] \
        and abs(before["volume_mm3"] - after["volume_mm3"]) <= 1e-6 * abs(before["volume_mm3"])
    if not same:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"The shape changed, so nothing was written: {before} -> {after}")
    os.replace(tmp, out)
    # plain numbers close to a named size: often a relationship that nobody wrote down
    owner = {p: f["name"] for f in doc["features"] for p in _own_dims(f)}
    review = []
    for p, v in sizes.items():
        if p in links or abs(v) < 20:
            continue
        n = min(used, key=lambda k: abs(abs(values[k]) - abs(v)))
        gap = abs(v) - abs(values[n])
        if abs(gap) <= 16:
            review.append({"feature": owner.get(p, "?"), "dimension": p, "value_mm": v, "near": n, "offset_mm": round(gap, 4)})
    return {"out": str(out), "parameters": used, "dimensions": len(sizes), "linked": len(links), "unsure": unsure,
            "review": sorted(review, key=lambda r: (r["feature"], r["dimension"])), "shape": after}


def flex(part: Path, *, step: float = 2.0, small_step: float = 0.2, only: Sequence[str] = (), jobs: int = 2) -> Dict[str, Any]:
    """Nudge each named parameter both ways. `check` means it rebuilt but gained or lost faces or bodies."""
    listed = _script(Path(part), [{"command": "parameters.list", "params": {}}])[-1]["parameters"]
    named = {p["name"]: p["value"] for p in listed if NAME.fullmatch(p["name"]) and p.get("unit") == "mm"}
    if not named:
        raise ValueError("This part has no named parameters: run `link` first")
    missing = set(only) - set(named)
    if missing:
        raise ValueError(f"No such parameter: {', '.join(sorted(missing))}")
    base = measure(Path(part))
    if "error" in base:
        raise RuntimeError(f"The part fails before any change: {base['error']}")
    todo = [(n, v + s * (small_step if abs(v) < 20 else step)) for n, v in named.items() if not only or n in only for s in (1, -1)]

    def one(t):
        m = measure(Path(part), **{t[0]: f"{t[1]:.10g} mm"})
        verdict = "fail" if "error" in m else "check" if (m["faces"], m["bodies"]) != (base["faces"], base["bodies"]) else "ok"
        return {"parameter": t[0], "value_mm": round(t[1], 4), "result": verdict, **m}

    with ThreadPoolExecutor(max(1, jobs)) as ex:
        rows = list(ex.map(one, todo))
    return {"base": base, "rows": rows}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Give a script-built .sc part named parameters, and test that it adapts.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("link", help="Write a copy of the part whose dimensions follow the script's constants")
    a.add_argument("part")
    a.add_argument("--script", required=True, help="Python file that built the part (it is run)")
    a.add_argument("--function", required=True, help="Function in it that builds this part")
    a.add_argument("--constants", required=True, help="Module that holds the named constants")
    a.add_argument("-o", "--out", required=True)
    b = sub.add_parser("flex", help="Nudge every named parameter up and down and report what breaks")
    b.add_argument("part")
    b.add_argument("--step", type=float, default=2.0, help="mm, for sizes of 20 mm and up (default 2)")
    b.add_argument("--small-step", type=float, default=0.2, help="mm, for smaller sizes (default 0.2)")
    b.add_argument("--only", nargs="*", default=[])
    b.add_argument("--jobs", type=int, default=2)
    for s in (a, b):
        s.add_argument("--report", help="Also write the full result as JSON")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "link":
            r = link(Path(args.part), Path(args.script), args.function, args.constants, Path(args.out))
            print(f"{r['linked']} of {r['dimensions']} dimensions now follow {len(r['parameters'])} named parameters. Shape unchanged.\n{r['out']}")
            print(f"{len(r['review'])} plain numbers sit near a named size and need a decision.")
            if r["unsure"]:
                print("Not linked, because the match was unclear: " + "; ".join(r["unsure"]))
            code = 0
        else:
            r = flex(Path(args.part), step=args.step, small_step=args.small_step, only=args.only, jobs=args.jobs)
            for x in r["rows"]:
                note = x.get("error") or (f"{x['faces'] - r['base']['faces']:+d} faces: look at it" if x["result"] == "check" else "")
                print(f"{x['result']:5} {x['parameter']} = {x['value_mm']:g} mm  {note}")
            code = 1 if any(x["result"] == "fail" for x in r["rows"]) else 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.report:
        Path(args.report).write_text(json.dumps(r, indent=2), encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
