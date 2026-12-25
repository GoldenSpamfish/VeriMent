"""The tools an assembly can be built with, and who is holding them.

A tool is a shape and a few facts. The shape is a list of cylinders in the screw's frame: z runs out of the screw head
in mm, x points along the handle. The sizes are typical ones. Change them to match what you own, or add tools, in
`tools.yaml` in the project or in your VeriMent home folder (the project wins):

    tools:
      my_drill:
        label: Makita 12 V drill
        kind: power                # power | reach | angle | hand | bent | nut | heat | robot
        torque: 30                 # N·m, the most it can give
        shape:
          - {from: [0, 0, 0.8], to: [0, 0, 40], dia: 11}
          - {from: [0, 0, 40], to: [0, 0, 190], dia: 50}
          - {from: [16, 0, 150], to: [130, 0, 150], dia: 36}
        swing: 0                   # degrees the handle needs to swing. 0 for none
    favor: [my_drill]              # tried first
    avoid: [hex_l_key_short]       # used only when nothing else fits
    own: [my_drill, manual_hex_driver]   # leave out to allow every tool
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

import yaml

from env_core import assembleability

KINDS = {
    "power": "Power tools", "reach": "Power, with an extension", "angle": "Right-angle power", "hand": "Hand drivers", "bent": "Keys and ratchets",
    "nut": "Nut tools", "heat": "Heat and solder", "robot": "Robot toolheads",
}
STYLES: Dict[str, Dict[str, Any]] = {
    "power": {"label": "Power tools", "order": ["power", "reach", "angle", "hand", "bent"], "note": "Drills and electric drivers first, hand tools where they don't fit."},
    "hand": {"label": "Light touch", "order": ["hand", "bent", "power", "reach", "angle"], "note": "Hand drivers first, for feel."},
    "shop": {"label": "Production line", "order": ["shop", "power", "angle", "reach", "hand", "bent"], "note": "Clutch and torque-controlled drivers first."},
    "robot": {"label": "Robot", "order": ["robot"], "note": "Only what a robot arm can reach. The rest is left for a person."},
}
_KIND = {"power": "power", "power_ext": "reach", "right_angle_power": "angle", "manual": "hand", "right_angle": "bent", "angled": "bent"}


def _rod(a: Sequence[float], b: Sequence[float], dia: float) -> Dict[str, Any]:
    return {"from": [round(float(x), 2) for x in a], "to": [round(float(x), 2) for x in b], "dia": dia}


def _from_profile(t: assembleability.ToolProfile) -> Dict[str, Any]:
    c, s = math.cos(math.radians(t.tilt_deg)), math.sin(math.radians(t.tilt_deg))
    shape = [_rod((z0 * s, 0, z0 * c), (z1 * s, 0, z1 * c), d) for z0, z1, d in t.axial_segments]
    turns, swing = (16 if t.tilt_deg else 1), 0.0
    if t.radial_handle:
        z, long, dia, arc = t.radial_handle
        shape.append(_rod((0, 0, z), (long, 0, z), dia))
        turns, swing = 24, arc
    if t.fixed_radial_body:
        z, long, dia = t.fixed_radial_body
        shape.append(_rod((0, 0, z), (long, 0, z), dia))
        turns = 24
    if t.pistol_grip:
        z, long, dia, bl, bh = t.pistol_grip
        z = max(z, t.axial_segments[-1][0] + dia / 2)
        shape += [_rod((s * z, 0, c * z), (s * z + long, 0, c * z), dia), _rod((s * z + long + bh / 2, 0, c * z - bl / 2), (s * z + long + bh / 2, 0, c * z + bl / 2), bh)]
        turns = 16
    if t.flex_bend_radius_mm:
        r, z = t.flex_bend_radius_mm, t.axial_segments[-1][1]
        p = [(r * (1 - math.cos(q)), 0, z + r * math.sin(q)) for q in (0, math.pi / 6, math.pi / 3, math.pi / 2)]
        shape += [_rod(p[i], p[i + 1], 11.2) for i in range(3)] + [_rod(p[3], (p[3][0] + 85, 0, p[3][2]), 14.0)]
        turns = 16
    return {"label": t.label, "kind": _KIND[t.category], "torque": t.max_torque_nm, "ease": t.ergonomic_score, "level": t.shop_tier, "cost": t.cost_hint, "note": t.notes, "turns": turns, "swing": swing, "shape": shape}


def _more() -> Dict[str, Dict[str, Any]]:
    z = lambda a, b, d: _rod((0, 0, a), (0, 0, b), d)  # noqa: E731
    x = lambda h, b, d, a=0: _rod((a, 0, h), (b, 0, h), d)  # noqa: E731
    wrist = _rod((130, 0, 20), (130, 0, 260), 90)
    return {
        "inline_torque_driver": {"label": "Inline clutch driver", "kind": "power", "torque": 4.5, "ease": 97, "level": "industrial", "cost": "about $300 to $900", "note": "Stops at a set torque. The common choice on a production line.", "shape": [z(0.8, 60, 7), z(60, 270, 38)]},
        "low_profile_torque_driver": {"label": "Low-profile torque driver", "kind": "angle", "torque": 8.0, "ease": 93, "level": "industrial", "cost": "about $1,000 to $3,000", "note": "A flat powered head for screws under an overhang.", "shape": [z(0.8, 19, 20), x(10, 320, 22)], "turns": 24},
        "torque_ratchet_low": {"label": "Low-profile torque ratchet", "kind": "bent", "torque": 10.0, "ease": 70, "level": "industrial", "cost": "about $150", "note": "Clicks at a set torque in 25 mm of headroom.", "shape": [z(0.8, 25, 16), x(15, 160, 16)], "swing": 25.0, "turns": 24},
        "nut_driver": {"label": "Nut driver", "kind": "nut", "torque": 6.0, "ease": 84, "level": "standard", "cost": "", "note": "", "shape": [z(-3, 85, 0), z(85, 185, 26)]},
        "socket_ratchet": {"label": "Socket and small ratchet", "kind": "nut", "torque": 30.0, "ease": 70, "level": "standard", "cost": "", "note": "", "shape": [z(-3, 28, 0), z(28, 44, 24), x(36, 130, 16)], "swing": 25.0, "turns": 24},
        "open_wrench": {"label": "Open wrench", "kind": "nut", "torque": 20.0, "ease": 55, "level": "standard", "cost": "", "note": "", "shape": [x(-1.5, 95, 5, 5)], "swing": 40.0, "turns": 24},
        "insert_iron": {"label": "Soldering iron with insert tip", "kind": "heat", "torque": 0, "ease": 90, "level": "standard", "cost": "", "note": "Keep the hot part clear of plastic walls.", "shape": [z(0.5, 42, 9), z(42, 165, 24)]},
        "soldering_iron": {"label": "Soldering iron", "kind": "heat", "torque": 0, "ease": 85, "level": "standard", "cost": "", "note": "Held at an angle, with the solder coming from the other side.", "shape": [_rod((0, 0, 0.5), (15, 0, 26), 5), _rod((15, 0, 26), (85, 0, 147), 20)], "turns": 16},
        "robot_inline_driver": {"label": "Robot screwdriver, straight", "kind": "robot", "torque": 5.0, "ease": 90, "level": "robot", "cost": "", "note": "Feeds a screw on a vacuum or magnetic bit. The arm's wrist sits behind it.", "shape": [z(0.8, 55, 8), z(55, 230, 60), z(230, 400, 100)]},
        "robot_long_driver": {"label": "Robot screwdriver, long nose", "kind": "robot", "torque": 5.0, "ease": 80, "level": "robot", "cost": "", "note": "120 mm slim nose for deep pockets.", "shape": [z(0.8, 122, 9), z(122, 300, 60), z(300, 470, 100)]},
        "robot_angle_driver": {"label": "Robot screwdriver, right angle", "kind": "robot", "torque": 8.0, "ease": 70, "level": "robot", "cost": "", "note": "The wrist stands beside the screw instead of over it.", "shape": [z(0.8, 36, 26), x(24, 130, 30), wrist], "turns": 24},
    }


def built_in() -> Dict[str, Dict[str, Any]]:
    out = {t.tool_id: _from_profile(t) for t in assembleability.TOOL_CATALOG}
    out.update(_more())
    for i, t in out.items():
        t.setdefault("turns", 1)
        t.setdefault("swing", 0.0)
        t["own"] = True
        if i in ("nut_driver", "socket_ratchet"):  # the socket is as wide as the nut
            t["fit"] = "nut"
    return out


def _read(p: Path, bad: List[str]) -> Dict[str, Any]:
    if not p.is_file():
        return {}
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if isinstance(d, dict):
            return d
        bad.append(f"{p.name} should be a list of settings")
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
        bad.append(f"{p.name} can't be read: {str(e).splitlines()[0]}")
    return {}


def _shape(v: Any) -> Optional[List[Dict[str, Any]]]:
    num = lambda q: isinstance(q, list) and len(q) == 3 and all(type(c) in (int, float) and abs(c) < 2000 for c in q)  # noqa: E731
    ok = isinstance(v, list) and 0 < len(v) < 40 and all(isinstance(r, dict) and num(r.get("from")) and num(r.get("to")) and r["from"] != r["to"] and type(r.get("dia")) in (int, float) and 0 < r["dia"] < 1000 for r in v)
    return [{"from": r["from"], "to": r["to"], "dia": r["dia"]} for r in v] if ok else None


def load(root: Path, home: Optional[Path] = None) -> Dict[str, Any]:
    """Built-in tools, then your own, then the project's. Mistakes are named and left out."""
    bad: List[str] = []
    out: Dict[str, Any] = {"tools": built_in(), "favor": [], "avoid": [], "own": None}
    for p in ([Path(home) / "tools.yaml"] if home else []) + [Path(root) / "tools.yaml"]:
        d = _read(p, bad)
        for i, t in (d.get("tools") if isinstance(d.get("tools"), dict) else {}).items():
            i, base = str(i), out["tools"].get(str(i), {})
            if not isinstance(t, dict):
                bad.append(f"{i}: a tool needs a shape")
                continue
            shape = _shape(t["shape"]) if "shape" in t else base.get("shape")
            kind = str(t.get("kind") or base.get("kind") or "hand")
            if not shape or kind not in KINDS:
                bad.append(f"{i}: " + ("the shape needs cylinders with from, to and dia" if not shape else f"there is no kind called {kind}"))
                continue
            num = lambda k, d_: float(t[k]) if type(t.get(k)) in (int, float) else float(base.get(k, d_))  # noqa: E731,B023
            turned = any(abs(r[k][0]) + abs(r[k][1]) > 1e-6 for r in shape for k in ("from", "to"))
            out["tools"][i] = {**{"cost": "", "note": "", "level": "standard"}, **base, "label": str(t.get("label") or base.get("label") or i)[:60], "kind": kind, "shape": shape, "torque": num("torque", 5), "ease": num("ease", 95), "swing": num("swing", 0), "turns": 24 if turned else 1, "own": True, "yours": True}
        for k in ("favor", "avoid", "own"):
            if isinstance(d.get(k), list):
                out[k] = [str(q) for q in d[k]]
                for q in out[k]:
                    if q not in out["tools"]:
                        bad.append(f"{k}: there is no tool called {q}")
    if out["own"] is not None:
        for i, t in out["tools"].items():
            t["own"] = i in out["own"]
    out["problems"] = bad
    return out


def rank(book: Mapping[str, Any], style: str, only: Optional[Sequence[str]] = None) -> List[str]:
    """Tool names, best first for this way of working. Tools you said you don't own are left out."""
    order = STYLES.get(style, STYLES["power"])["order"]

    def key(i: str) -> Any:
        t = book["tools"][i]
        kind = "shop" if "shop" in order and t["level"] == "industrial" else t["kind"]
        place = order.index(kind) if kind in order else (0 if t["kind"] in ("nut", "heat") else 9)
        return (i not in book["favor"], i in book["avoid"], place, -t["ease"])

    robot = style == "robot"
    return sorted((i for i, t in book["tools"].items() if (only is None or i in only) and (t["own"] or robot) and (t["kind"] == "robot") == robot and (t["level"] != "industrial" or style == "shop" or i in book["favor"] or t.get("yours") or book["own"] is not None)), key=key)
