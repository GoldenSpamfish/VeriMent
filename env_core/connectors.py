"""Connectors, and whether a harness is wired right.

A device (a board, a motor) has ports. A port has a type from the list below and a signal on each pin. A wire goes from
`device.PORT.pin` to `device.PORT.pin`. From that, the plug on each end follows, and these can be checked: every wire
lands on a real pin, no pin is used twice, power meets power, the wire fits the contact, and the current is within the
contact's rating.

In a harness view (`views/wiring.yaml`):

    devices:                         # by picture name, or any name
      skr3_ez:
        label: SKR 3 EZ
        ports:
          XM: {type: jst-xh-4, label: X motor, pins: {1: 2B, 2: 2A, 3: 1A, 4: 1B}}
          XSTOP: {type: jst-xh-3, pins: {1: +5V, 2: GND, 3: SIG}, leave: [1], confirm: Check the silkscreen first}
    harnesses:
      - id: H-Q-STEP-XY
        amps: 2                      # the most one wire carries. A wire can have its own
        wire: UL1332 FEP             # the wire style, so its thickness can be checked. Or give it: od: 1.3
        pins:
          - {color: BLK, a: skr3_ez.XM|YM.1, b: nema17.MOTOR.1}     # | means it fits either port
    connectors:                      # types this project adds or corrects
      my-plug-2: {label: My plug, rows: 1, count: 2, gauge: [18, 24], amps: 6, size: [12, 8]}

The workbench draws each plug from the wire side. A project can draw its own, in mm, from the top left:

      my-plug-2:
        art:
          size: [12, 8]
          pin: 2.2                   # how wide a cavity is
          pins: {1: [3.5, 4], 2: [8.5, 4]}
          shapes:                    # drawn in order. fill: white, black, yellow, green, gray, metal, dark
            - {at: [0, 0], size: [12, 8], round: 1, fill: black}
            - {at: [4, -1.2], size: [4, 1.6], fill: black}
            - {d: "M1 1h2v2h-2z", fill: metal}

Sizes and ratings come from the makers' data sheets where `source` says so. The others are typical values, and the
workbench says so. A two-row plug is drawn without its latch until a project sets `latch: top` or `latch: bottom`, because
which row holds pin 1 differs between families.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

XH = "JST eXH data sheet"
PH = "JST ePH data sheet"
MINI = "Molex 5557 data sheet"
MICRO = "Molex 43025 and 43030 data sheets"

FAMILIES: Dict[str, Dict[str, Any]] = {
    "jst-xh": {"label": "JST XH", "part": "XHP-{n}", "rows": 1, "gauge": [22, 30], "wire": 1.9, "amps": 3.0, "size": lambda n: (2.5 * (n - 1) + 4.9, 5.7), "how": "crimp", "mark": "The housing has a mark at pin 1", "source": XH},
    "jst-ph": {"label": "JST PH", "part": "PHR-{n}", "rows": 1, "gauge": [24, 32], "wire": 1.5, "amps": 2.0, "size": lambda n: (2.0 * (n - 1) + 3.8, 4.5), "how": "crimp", "mark": "The data sheet marks circuit 1 at one end", "source": PH},
    "micro-fit": {"label": "Molex Micro-Fit 3.0", "part": "43025-{n:02d}00", "rows": 2, "gauge": [18, 30], "wire": 1.85, "amps": 5.0, "amps_at": {18: 8.5}, "size": lambda n: (3.0 * (max(2, n) / 2 - 1) + 3.85, 11.6), "how": "crimp", "source": MICRO},
    "micro-fit-row": {"label": "Molex Micro-Fit 3.0, one row", "part": "43645-{n:02d}00", "rows": 1, "gauge": [18, 30], "wire": 1.85, "amps": 5.0, "amps_at": {18: 8.5}, "size": lambda n: (3.0 * (n - 1) + 3.85, 8.0), "how": "crimp", "source": MICRO},
    "mini-fit": {"label": "Molex Mini-Fit Jr", "part": "39-01-2{n:02d}0", "rows": 2, "gauge": [16, 24], "amps": 9.0, "size": lambda n: (4.2 * (max(2, n) / 2 - 1) + 5.4, 15.1), "how": "crimp", "source": MINI},
    "xt60": {"label": "XT60", "part": "XT60", "rows": 1, "gauge": [10, 16], "amps": 30.0, "size": lambda n: (16.0, 8.1), "how": "solder"},
    "screw": {"label": "Screw terminal", "part": "", "rows": 1, "gauge": [8, 30], "amps": 30.0, "size": None, "how": "ferrule", "bare": True},
    "stud": {"label": "Screw post, ring or fork", "part": "", "rows": 1, "gauge": [8, 22], "amps": 30.0, "size": lambda n: (8.0, 5.0), "how": "crimp", "bare": True, "share": True},
    "spade": {"label": "6.3 mm spade", "part": "", "rows": 1, "gauge": [10, 22], "amps": 15.0, "size": lambda n: (10.0, 7.0), "how": "crimp", "bare": True},
    "lever": {"label": "Lever connector", "part": "", "rows": 1, "gauge": [12, 24], "amps": 20.0, "size": None, "how": "strip", "bare": True},
    "solder": {"label": "Solder joint", "part": "", "rows": 1, "gauge": [10, 34], "amps": 30.0, "size": None, "how": "solder", "bare": True},
    "lead": {"label": "Leads fixed to the part", "part": "", "rows": 1, "gauge": [8, 34], "amps": 30.0, "size": None, "how": "fixed", "bare": True},
    "usb-a": {"label": "USB-A", "part": "", "rows": 1, "gauge": [20, 30], "amps": 3.0, "size": lambda n: (16.0, 8.0), "how": "fixed"},
    "usb-b": {"label": "USB-B", "part": "", "rows": 1, "gauge": [20, 30], "amps": 3.0, "size": lambda n: (12.0, 11.0), "how": "fixed"},
    "plug": {"label": "Plug", "part": "", "rows": 1, "gauge": [8, 34], "amps": 30.0, "size": None, "how": "crimp"},
}
# How thick common wire is over its insulation, in mm, from makers' tables. A crimp has to close around this.
WIRES: Dict[str, Dict[int, float]] = {
    "ul3135": {16: 3.1, 18: 2.8, 20: 2.5, 22: 2.3, 24: 2.2},
    "ul1332": {20: 1.6, 22: 1.45, 24: 1.3, 26: 1.15, 28: 1.05},
    "ul1007": {16: 2.4, 18: 2.0, 20: 1.8, 22: 1.6, 24: 1.4, 26: 1.3},
}
RAILS = ((r"^(gnd|0\s*v|ground|dc-|exc-|v-)", "0 V"), (r"^\+?\s*(\d+(?:\.\d+)?)\s*v", "+{} V"), (r"^(pe|earth|fg)\b", "earth"), (r"^(ac[_ ]?)?(l|line|hot)\b", "line"), (r"^(ac[_ ]?)?(n|neutral)\b", "neutral"))


def rail(signal: str) -> str:
    """The supply a signal belongs to, or nothing for a data line."""
    s = signal.strip().lower()
    for r, name in RAILS:
        m = re.search(r, s)
        if m:
            return name.format(m.group(1)) if "{}" in name else name
    return ""


def kind(name: str, extra: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """A connector type by name, such as jst-xh-4. Projects can add their own or correct one."""
    own = extra.get(name) if isinstance(extra.get(name), dict) else {}
    m = re.fullmatch(r"(.+?)-(\d+)", name)
    f = FAMILIES.get(m.group(1)) if m else FAMILIES.get(name)
    if not f and not own:
        return None
    n = int(own.get("count") or (m.group(2) if m else 1))
    if not 0 < n <= 200:
        return None
    f = f or {"label": name, "part": "", "rows": 1, "gauge": [8, 34], "amps": None, "size": None, "how": "crimp"}
    size = f["size"](n) if callable(f["size"]) else f["size"]
    out = {"type": name, "label": f["label"], "part": f["part"].format(n=n) if f["part"] else "", "rows": f["rows"], "count": n, "gauge": f["gauge"], "wire": f.get("wire"), "amps": f["amps"], "amps_at": f.get("amps_at", {}), "size": [round(x, 1) for x in size] if size else None, "how": f["how"], "mark": f.get("mark", ""), "bare": f.get("bare", False), "share": f.get("share", False), "source": f.get("source", ""), "latch": ""}
    for k in ("label", "part", "rows", "gauge", "wire", "amps", "size", "how", "mark", "latch", "source"):
        if k in own:
            out[k] = own[k]
    out["art"] = art(own.get("art"))
    return out


FILLS = ("white", "black", "yellow", "green", "gray", "metal", "dark", "body")


def art(v: Any) -> Optional[Dict[str, Any]]:
    """A plug drawing from a project: plain shapes only, or nothing if it can't be drawn."""
    num = lambda q: type(q) in (int, float) and abs(q) < 500  # noqa: E731
    two = lambda q: isinstance(q, list) and len(q) == 2 and all(num(x) for x in q)  # noqa: E731
    if not isinstance(v, dict) or not two(v.get("size")) or min(v["size"]) <= 0 or not isinstance(v.get("pins"), dict) or not isinstance(v.get("shapes"), list):
        return None
    pins = {str(k)[:8]: q for k, q in v["pins"].items() if two(q)}
    shapes = []
    for q in v["shapes"][:80]:
        if not isinstance(q, dict) or q.get("fill", "body") not in FILLS:
            return None
        row: Dict[str, Any] = {"fill": q.get("fill", "body")}
        if isinstance(q.get("d"), str) and re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz0-9 .,+\-eE]{3,2000}", q["d"]):
            row["d"] = q["d"]
        elif two(q.get("at")) and num(q.get("r")) and q["r"] > 0:
            row.update(at=q["at"], r=q["r"])
        elif two(q.get("at")) and two(q.get("size")) and min(q["size"]) > 0:
            row.update(at=q["at"], size=q["size"], round=q["round"] if num(q.get("round")) else 0)
        else:
            return None
        shapes.append(row)
    return {"size": v["size"], "pin": v["pin"] if num(v.get("pin")) and v["pin"] > 0 else 2.0, "pins": pins, "shapes": shapes} if pins and shapes else None


def parse(s: Any) -> Optional[Tuple[str, List[str], str]]:
    """device.PORT.pin, where PORT may be A|B"""
    p = str(s or "").split(".")
    return (p[0], [x for x in p[1].split("|") if x], p[2]) if len(p) == 3 and all(p) else None


def awg(v: Any) -> Optional[int]:
    m = re.search(r"(\d{1,2})\s*(?:awg|g\b)", str(v or ""), re.I)
    return int(m.group(1)) if m else None


def thick(h: Mapping[str, Any], w: Mapping[str, Any], g: Optional[int]) -> Optional[float]:
    """Wire thickness over the insulation: what the project says, or a typical value for that wire style."""
    for q in (w.get("od"), h.get("od")):
        if type(q) in (int, float):
            return float(q)
    m = re.search(r"ul\s*-?(\d{4,5})", str(w.get("wire") or h.get("wire") or ""), re.I)
    return WIRES.get(f"ul{m.group(1)}", {}).get(g) if m and g else None


def devices(raw: Any, extra: Mapping[str, Any], bad: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for d, v in (raw if isinstance(raw, dict) else {}).items():
        if not isinstance(v, dict):
            bad.append(f"{d}: a device needs ports")
            continue
        ports = {}
        for p, q in (v.get("ports") if isinstance(v.get("ports"), dict) else {}).items():
            q = q if isinstance(q, dict) else {}
            t = kind(str(q.get("type") or ""), extra)
            if t is None:
                bad.append(f"{d}.{p}: there is no connector type called {q.get('type') or 'nothing'}")
                t = kind("plug-" + str(max(1, len(q.get("pins") or {}))), {})
            assert t is not None
            pins = {str(k): str(s)[:60] for k, s in (q.get("pins") if isinstance(q.get("pins"), dict) else {}).items()}
            for k in pins:
                if k.isdigit() and int(k) > t["count"]:
                    bad.append(f"{d}.{p}: pin {k} doesn't exist on a {t['label']} with {t['count']}")
            ports[str(p)] = {**t, "name": str(q.get("label") or p)[:60], "pins": pins, "leave": [str(x) for x in q.get("leave") or []] if isinstance(q.get("leave"), list) else [], "confirm": str(q.get("confirm") or "")[:200]}
        out[str(d)] = {"label": str(v.get("label") or d)[:60], "ports": ports}
    return out


def check(h: Dict[str, Any], devs: Mapping[str, Any]) -> None:
    """Add the plugs on each end of one harness, and what is wrong with it."""
    say: List[Dict[str, str]] = []
    plugs: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    seen: Dict[Tuple[str, str, str], str] = {}
    base = awg(h.get("gauge"))
    open_ends = 0
    done = set()

    def note(level: str, text: str) -> None:
        if text not in done:
            done.add(text)
            say.append({"level": level, "text": text})

    for w in h["pins"]:
        g = awg(w.get("gauge")) or base
        amps = w.get("amps") or h.get("amps")
        rails = []
        for e in ("a", "b"):
            if not w.get(e):
                open_ends += 1
                continue
            p = parse(w[e])
            dev = devs.get(p[0]) if p else None
            ports = [(n, dev["ports"][n]) for n in p[1] if n in dev["ports"]] if dev and p else []
            if not p or not dev or len(ports) != len(p[1]):
                note("fail", f"{w[e]} isn't a port in the drawing")
                continue
            n, t = ports[0]
            pin = p[2]
            if len({x[1]["type"] for x in ports}) > 1:
                note("fail", f"{'|'.join(p[1])} are different connectors, so one plug can't fit both")
            if pin.isdigit() and int(pin) > t["count"]:
                note("fail", f"{w[e]}: {t['label']} has only {t['count']} pins")
                continue
            key = (e, p[0], "|".join(p[1]))
            pl = plugs.setdefault(key, {"end": e, "device": p[0], "on": dev["label"], "ports": p[1], "name": " or ".join(x[1]["name"] for x in ports), **{k: t[k] for k in ("type", "label", "part", "rows", "count", "size", "how", "mark", "bare", "latch", "source", "confirm", "art")}, "pins": {}, "leave": t["leave"], "signals": t["pins"]})
            if pin in t["leave"]:
                note("fail", f"{t['name']} pin {pin} ({t['pins'].get(pin, 'no signal given')}) must stay empty, but has a {w.get('color') or ''} wire")
            twice = seen.get((*key, pin))
            if twice and not t["share"] and not w.get("pair"):
                note("fail", f"{t['name']} pin {pin} has two wires, {twice} and {w.get('color') or 'another'}. If they share one contact, set pair: true on both")
            seen[(*key, pin)] = str(w.get("color") or "a wire")
            pl["pins"][pin] = {"color": w.get("color", ""), "signal": t["pins"].get(pin, "")}
            if pin not in t["pins"]:
                note("warn", f"{t['name']} pin {pin} has no signal written down")
            rails.append((rail(t["pins"].get(pin, "")), t["pins"].get(pin, ""), f"{t['name']} pin {pin}"))
            if g and not t["gauge"][0] <= g <= t["gauge"][1]:
                note("fail", f"{g} AWG wire doesn't suit {t['label']}{' (' + t['part'] + ')' if t['part'] else ''} at {dev['label']}. It takes {t['gauge'][1]} to {t['gauge'][0]} AWG")
            od = thick(h, w, g)
            if od and t.get("wire") and od > t["wire"] + 0.02:
                note("fail", f"The wire is about {od:g} mm thick with its insulation, and {t['label']} at {dev['label']} holds {t['wire']:g} mm at most. Use a thin-wall wire, such as UL1332")
            top = t["amps_at"].get(g, t["amps"]) if g else t["amps"]
            if amps and top and amps > top:
                note("fail", f"{amps:g} A is over the {top:g} A limit of {t['label']} at {dev['label']}")
            elif amps and top and amps > 0.95 * top:
                note("warn", f"{amps:g} A is right at the {top:g} A limit of {t['label']} at {dev['label']}")
        if len(rails) == 2 and rails[0][0] and rails[1][0] and rails[0][0] != rails[1][0]:
            note("fail", f"{'The ' + w['color'] if w.get('color') else 'A'} wire joins {rails[0][1]} ({rails[0][2]}) to {rails[1][1]} ({rails[1][2]})")
    if open_ends:
        note("warn", f"{open_ends} wire {'end has' if open_ends == 1 else 'ends have'} no pin given")
    if h["type"] != "hose" and not h["pins"]:
        note("warn", "No pins are written down")
    for pl in plugs.values():
        if pl["confirm"]:
            note("warn", f"{pl['name']}: {pl['confirm']}")
    for pl in plugs.values():  # the plug a hole has to let through is the widest one on that end
        pl["pins"] = [{"n": k, **v} for k, v in sorted(pl["pins"].items(), key=lambda q: (not q[0].isdigit(), int(q[0]) if q[0].isdigit() else 0, q[0]))]
    h["plugs"] = list(plugs.values())
    h["checks"] = sorted(say, key=lambda s: {"fail": 0, "warn": 1}.get(s["level"], 2))


__all__ = ["FAMILIES", "awg", "check", "devices", "kind", "parse", "rail"]
