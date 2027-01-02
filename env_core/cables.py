"""Cables, hoses and ribbons that cross something that moves: `cables.yaml`, beside `system.yaml`.

It has its own file because it is long, the person who wires the machine edits it, and `system.yaml` holds what the machine must do.
Places are in mm on the drawn assembly. Better than numbers: `at: {part: Base_Plate, spot: [1, 0.5, 1], off: [5, 0, 0]}`, a spot of a
named part's box (0 is its low side, 1 its high side) and mm from there. Then the route follows when the part is drawn anew, and a part that is
gone is reported. A group is everything that moves together.

    runs:                                     # recorded runs the machine really makes (env_core/play.py)
      - {file: views/build.play.json, per_day: 24}
    groups:
      link1: {part: Shoulder_Plate, turn: {point: [0, 0, 300], direction: [0, 0, 1], travel: [-145, 145]}}    # part: where to find it in a run
      link2: {on: link1, part: Upper_Arm, turn: {...}}          # on: what carries it. slide: {direction, travel} in mm
      lid:   {turn: {...}, by_hand: A person opens it once a day}
      tool:  {part: Tool_Plate, carried: The arm takes it out of its dock}
      tray:  {part: Tray, nothing: Only plastic parts ride on it}                # no cable goes there, and why
    devices:                                  # where each thing of the wiring view sits. Every one, or it is listed as not said
      motor_board: world                      # world: stands still
      servos: [link1, link2]                  # several of them, on several groups
    stays: {T08: Plate and board sit in the same tool}   # a harness that looks as if it crossed, and why it doesn't
    rules: {reserve: 0.1, gap: 3}             # a tenth longer than the farthest pose needs, 3 mm to everything
    cables:
      - id: ARM-1
        what: Motor power and bus
        harnesses: [T01, T02]                 # from the wiring view
        wires: [{count: 4, od: 1.42, gauge: 22 AWG, jacket: FEP}]     # or od, weight_g_m and ei (N mm2) of the whole cable
        parts: [{what: USB cable, od: 5.5, bend: {...}, twist: {...}, life: {...}}]   # several cables in one bundle, each with its own limits
        cut: {length: 3500, fixed: 1200}      # mm as bought, and what lies still outside the path. Then the sum is checked too
        sleeve: 0.5                           # wall, mm
        bend: {min: 20, from: "igus CF9 page 88, moving 5 x d"}       # mm, in moving use. Without `from` it counts as assumed
        twist: {max: 180, from: ...}          # degrees for each metre
        life: {strokes: 5000000, from: ...}
        path:
          - {on: world, at: [60, 0, 310], way: [0, 0, 1], tie: Clip on the base plate, plug_slack: 15, then: {kind: loop, length: 320, bulge: [1, 0, 0]}}
          - {on: link1, at: [60, 0, 420], way: [0, 0, 1], tie: Cable tie through two holes}
          - ...                               # every place it is held, in order. `way`: the way the cable runs there

Kinds of `then`, the piece to the next place:
    loop     hangs free. Its shape is solved as a bending rod with weight, from pose to pose
    flat     the same, kept in one plane by two sides: {length, normal: [0, 1, 0], room: 20}
    chain    drag chain: {length, radius, inner: [width, height], outer: height, pitch, out: [0, 0, 1], unsupported: 800, strokes, part, from}
    drum     wound on a drum: {radius, length (what the store holds), free: how far from the axis there is room, from}
    wound    lies in turns round the axis and opens and closes as a clock spring: {length, turns, inner, wall}: turns with the axis in the middle, and the radii it has to stay between
    coil     spiral cable: {relaxed, longest, from}
    contacts pins that meet. No cable crosses
    tied     both ends on the same group. With `at` at both, the straight piece between them is checked against everything that moves past it
Also for `then`: rests_on: [[x, y, z], [0, 0, 1]] a surface it may lie on (rests_with: the group that carries it). touches: [Part_*] parts it may touch, and why in `touches_why`.
bend: {times: 5, from: ...} the smallest bend of this piece as a multiple of each cable's diameter, where it hardly moves and the sheet has a number for cables that lie still.
A place can have `feels: {force: 0.2, moment: 10, what: Force sensor}`: how much the cable's own pull may change there, in N and N mm.
`stand_ins: [{name, on, box: [[x, y, z], [x, y, z]]}]` are brackets and rooms not drawn in CAD yet. They count as bodies.

`gone: [names]` are axes of `system.yaml` whose parts no longer exist, with `gone_why`. `same_as: [names]` in a group: the axes it stands for.

What is never passed in silence: a moving part with something electric on it and no entry, a device nobody placed, an entry with a number missing.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import yaml

from env_core import cable_rod as cr

FILE = "cables.yaml"
WORLD = "world"
SHEAR = 0.005  # of the jacket, where no data sheet says how far a cable may twist: 104 degrees for each metre at 5.5 mm, 380 at 1.5
KINDS = ("loop", "flat", "chain", "drum", "wound", "coil", "contacts", "tied")
POWERED = re.compile(r"(servo|stepper|motor|switch|sensor|camera|cam_|_cam$|oak|light_?bar|lamp|led_|_led|laser|fan_|_fan|pump|solenoid|valve|heater|barrier|encoder|load_?cell|gauge|xl330|xl430|nema|contact_)", re.I)
ORDER = ("ok", "assumed", "unknown", "fail")
# Young's modulus in MPa and weight in g/cm3. Typical values, so every stiffness made from them is an estimate
JACKETS = {"FEP": (480, 2.15), "PTFE": (450, 2.17), "PVC": (25, 1.35), "SILICONE": (4, 1.2), "PUR": (30, 1.15), "TPE": (20, 1.1)}
COPPER = (117000.0, 8.96)
AWG_MM = {14: 1.63, 16: 1.29, 18: 1.02, 20: 0.81, 22: 0.644, 24: 0.511, 26: 0.405, 28: 0.321, 30: 0.255, 32: 0.202}  # of solid copper with the same section


class CableError(ValueError):
    """Shown to the user as is."""


# --- Reading -------------------------------------------------------------------


def _vec(v: Any) -> Optional[np.ndarray]:
    try:
        a = np.asarray([float(x) for x in v])
    except (TypeError, ValueError):
        return None
    return a if a.shape == (3,) and np.all(np.isfinite(a)) else None


def _list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else [] if v is None else [v]


def _yaml(p: Path) -> Dict[str, Any]:
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return {}
    except yaml.YAMLError as e:
        raise CableError(f"{p.name} can't be read: {' '.join(str(e).split())[:160]}") from None
    return d if isinstance(d, dict) else {}


def load(root: Path) -> Dict[str, Any]:
    return _yaml(Path(root) / FILE)


@dataclass
class Group:
    name: str
    on: str = WORLD
    part: str = ""
    bodies: List[str] = field(default_factory=list)
    joint: Optional[Dict[str, Any]] = None
    by_hand: str = ""
    carried: str = ""
    nothing: str = ""
    problems: List[str] = field(default_factory=list)


def places(d: Dict[str, Any], boxes: Dict[str, Tuple[np.ndarray, np.ndarray]]) -> List[str]:
    """Turn every `{part, spot, off}` into numbers, from the box of the drawn part. -> what could not be found"""
    lost: List[str] = []

    def put(v: Any, where: str) -> Any:
        if not isinstance(v, dict) or "part" not in v:
            return v
        b = boxes.get(str(v["part"]))
        if b is None:
            lost.append(f"{where} sits on {v['part']}, and no part is called that")
            return None
        spot, off = _vec(v.get("spot") or [0.5, 0.5, 0.5]), _vec(v.get("off") or [0, 0, 0])
        if spot is None or off is None:
            lost.append(f"{where}: `spot` and `off` are three numbers each")
            return None
        return [round(float(x), 2) for x in b[0] + (b[1] - b[0]) * spot + off]

    for c in _list(d.get("cables")):
        for p in _list(c.get("path")) if isinstance(c, dict) else []:
            if isinstance(p, dict):
                p["at"] = put(p.get("at"), str(c.get("id")))
                t = p.get("then")
                if isinstance(t, dict):
                    for k in ("middle",):
                        if k in t:
                            t[k] = put(t[k], str(c.get("id")))
                    if isinstance(t.get("rests_on"), list) and t["rests_on"]:
                        t["rests_on"] = [put(t["rests_on"][0], str(c.get("id"))), *t["rests_on"][1:]]
    for s in _list(d.get("stand_ins")):
        if isinstance(s, dict) and isinstance(s.get("box"), list):
            s["box"] = [put(v, str(s.get("name"))) for v in s["box"]]
    return list(dict.fromkeys(lost))


def groups(root: Path, d: Dict[str, Any]) -> Dict[str, Group]:
    """The moving groups of `cables.yaml`, and the axes of `system.yaml` nobody took up there."""
    axes = {str(a.get("name") or f"Axis {i + 1}"): a for i, a in enumerate(x for x in _list(((_yaml(Path(root) / "system.yaml").get("motion") or {}).get("axes"))) if isinstance(x, dict))}
    out: Dict[str, Group] = {}
    used = set()
    for name, g in (d.get("groups") or {}).items():
        g = g if isinstance(g, dict) else {}
        q = Group(str(name), str(g.get("on") or WORLD), str(g.get("part") or ""), [str(x) for x in _list(g.get("bodies"))], None, str(g.get("by_hand") or ""), str(g.get("carried") or ""), str(g.get("nothing") or ""))
        src = None
        if g.get("axis"):
            a = axes.get(str(g["axis"]))
            if a is None:
                q.problems.append(f"system.yaml has no axis called {g['axis']}")
            else:
                used.add(str(g["axis"]))
                src = ("turn" if str(a.get("type")) == "turn" else "slide", a)
                q.bodies = q.bodies or [str(x) for x in _list(a.get("moves"))]
        for k in ("turn", "slide"):
            if isinstance(g.get(k), dict):
                src = (k, g[k])
        if src:
            k, a = src
            way, at, t = _vec(a.get("direction")), _vec(a.get("point")), a.get("travel")
            if way is None or not way.any() or (k == "turn" and at is None) or not (isinstance(t, list) and len(t) == 2):
                q.problems.append("its movement needs `direction`, `travel` and, to turn, `point`")
            else:
                q.joint = {"kind": k, "way": cr.unit(way), "at": at if at is not None else np.zeros(3), "travel": [float(x) for x in t]}
        for x in _list(g.get("same_as")):
            used.add(str(x))
        out[q.name] = q
    used |= {str(x) for x in _list(d.get("gone"))}
    for name in axes:
        if name not in used and name not in out:
            a = axes[name]
            out[name] = Group(name, bodies=[str(x) for x in _list(a.get("moves"))], problems=["moves, but cables.yaml doesn't say what runs there"])
    for q in out.values():
        if q.on != WORLD and q.on not in out:
            q.problems.append(f"is carried by {q.on}, which is not in the list")
            q.on = WORLD
    return out


def chain_of(G: Dict[str, Group], g: str) -> List[str]:
    """From what stands still to this group."""
    out: List[str] = []
    while g != WORLD and g in G and g not in out:
        out.append(g)
        g = G[g].on
    return out[::-1]


# --- What the cable is ------------------------------------------------------------


def _gauge(v: Any) -> Optional[int]:
    m = re.search(r"\d+", str(v or ""))
    return int(m.group()) if m else None


def bundle(c: Dict[str, Any]) -> Dict[str, Any]:
    """Diameter, weight and stiffness of a cable, and what of it is an estimate."""
    if _list(c.get("parts")):
        q = [bundle({**p, "id": c.get("id")}) for p in c["parts"]]
        od = float(c.get("od") or 0) or (q[0]["od"] if len(q) == 1 else 1.15 * math.sqrt(sum(x["od"] ** 2 for x in q) / 0.78)) + 2 * float(c.get("sleeve") or 0)
        return {"od": od, "weight": sum(x["weight"] for x in q) * (1.1 if c.get("sleeve") else 1), "g_m": sum(x["g_m"] for x in q), "ei": float(c.get("ei") or 0) or sum(x["ei"] for x in q) * (1.2 if c.get("sleeve") else 1),
                "guess": list(dict.fromkeys(g for x in q for g in x["guess"])), "strand": max(x["strand"] for x in q), "thickest": max(x["od"] for x in q)}
    od, area, mass, stiff, thickest, guess, strand = float(c.get("od") or 0), 0.0, 0.0, 0.0, 0.0, [], 0.0
    for w in _list(c.get("wires")):
        n, d = int(w.get("count") or 1), float(w.get("od") or 0)
        if d <= 0:
            raise CableError(f"{c.get('id')}: every wire needs `od`, its outer diameter in mm")
        E, rho = JACKETS.get(str(w.get("jacket") or "PVC").upper(), JACKETS["PVC"])
        cu = AWG_MM.get(_gauge(w.get("gauge")) or 0, 0.0)
        s = float(w.get("strand") or 0.13 if cu else 0)
        k = (cu / s) ** 2 if s else 0
        I = math.pi / 64
        stiff += n * (E * I * (d**4 - (1.15 * cu) ** 4) + COPPER[0] * k * I * s**4) if cu else n * E * I * d**4
        mass += n * math.pi / 4 * (rho * (d * d - cu * cu) + COPPER[1] * cu * cu) * 1e-3
        area += n * d * d
        thickest = max(thickest, d)
        strand = max(strand, s)
    if not od:
        m = sum(int(w.get("count") or 1) for w in _list(c.get("wires")))
        od = (thickest if m == 1 else 1.15 * math.sqrt(area / 0.78)) + 2 * float(c.get("sleeve") or 0)
    if od <= 0:
        raise CableError(f"{c.get('id')}: give its `wires` or its `od`")
    w = float(c["weight_g_m"]) / 1000 if c.get("weight_g_m") else mass * (1.1 if c.get("sleeve") else 1.0) or 1.6 * math.pi / 4 * od * od * 1e-3
    ei = float(c["ei"]) if c.get("ei") else stiff * (1.5 if c.get("sleeve") else 1.0) or 20 * math.pi / 64 * od**4 * 2  # a soft jacket, and as much again from what is in it
    if not c.get("ei"):
        guess.append("its stiffness is estimated from strands that slide and the insulation")
    return {"od": od, "weight": w * 1e-3 * cr.G, "g_m": w * 1000, "ei": ei, "guess": guess, "strand": strand, "thickest": thickest or od}


# --- Poses ----------------------------------------------------------------------------


I4 = np.eye(4)


def _move(j: Dict[str, Any], v: float) -> np.ndarray:
    m = np.eye(4)
    if j["kind"] == "slide":
        m[:3, 3] = j["way"] * v
    else:
        R = cr._rot(j["way"] * math.radians(v))
        m[:3, :3], m[:3, 3] = R, j["at"] - R @ j["at"]
    return m


class Run:
    """A recorded run: where a part is at time t, as the page plays it."""

    def __init__(self, path: Path, per_day: float = 0) -> None:
        from scipy.spatial.transform import Rotation

        from env_core import play
        d, wrong = play.read(path)
        if wrong:
            raise CableError(wrong)
        self.name, self.per_day, self.seconds, self.steps = path.name, per_day, float(d["seconds"]), d["steps"]
        self.parts = {p: i for i, t in enumerate(d["tracks"]) for p in t["parts"]}
        self.tracks = [np.asarray(t["keys"], float) for t in d["tracks"]]
        self.names = [t["parts"] for t in d["tracks"]]
        self._R = Rotation

    def at(self, i: int, ts: np.ndarray) -> np.ndarray:
        k = self.tracks[i]
        a = np.clip(np.searchsorted(k[:, 0], ts, side="right") - 1, 0, len(k) - 1)
        b = np.minimum(a + 1, len(k) - 1)
        u = np.clip((ts - k[a, 0]) / np.maximum(k[b, 0] - k[a, 0], 1e-9), 0, 1)
        u[b == a] = 0
        p = k[a, 1:4] + (k[b, 1:4] - k[a, 1:4]) * u[:, None]
        q0, q1 = k[a, 4:8], k[b, 4:8]
        dot = (q0 * q1).sum(1)
        q1 = np.where(dot[:, None] < 0, -q1, q1)
        w = np.arccos(np.clip(np.abs(dot), 0, 1))
        s = np.sin(w)
        small = s < 1e-5
        f0 = np.where(small, 1 - u, np.sin((1 - u) * w) / np.where(small, 1, s))
        f1 = np.where(small, u, np.sin(u * w) / np.where(small, 1, s))
        m = np.tile(np.eye(4), (len(ts), 1, 1))
        m[:, :3, :3] = self._R.from_quat(q0 * f0[:, None] + q1 * f1[:, None]).as_matrix()
        m[:, :3, 3] = p
        return m

    def step_at(self, t: float) -> str:
        return next((s["say"] for s in reversed(self.steps) if s["t"] <= t + 1e-6), "")


class Machine:
    """Where every group is, in a pose given by its axes or by a moment of a run."""

    def __init__(self, root: Path, d: Dict[str, Any], runs: Optional[List[Run]] = None) -> None:
        self.root, self.d, self.G = Path(root), d, groups(root, d)
        self.problems: List[str] = []
        self.runs = runs if runs is not None else []
        if runs is None:
            for r in _list(d.get("runs")):
                r = r if isinstance(r, dict) else {"file": r}
                p = self.root / str(r.get("file"))
                if not p.is_file():
                    self.problems.append(f"The run {r.get('file')} is missing")
                    continue
                self.runs.append(Run(p, float(r.get("per_day") or 0)))
        for g in self.G.values():
            if g.part and not any(g.part in r.parts for r in self.runs):
                g.problems.append(f"no run moves a part called {g.part}")
        self.home = {n: self._home(n) for n in self.G}

    def _home(self, n: str) -> np.ndarray:
        """Where the group stands when its axis is at 0: as drawn, unless a run put the whole thing somewhere else."""
        g = self.G[n]
        if g.part and g.joint is None:
            for r in self.runs:
                if g.part in r.parts:
                    return r.at(r.parts[g.part], np.zeros(1))[0]
        return I4

    def axes(self, n: str) -> List[str]:
        return [x for x in chain_of(self.G, n) if self.G[x].joint]

    def pose(self, n: str, v: Dict[str, float]) -> np.ndarray:
        m = I4
        for x in chain_of(self.G, n):
            g = self.G[x]
            m = m @ (_move(g.joint, v.get(x, 0.0)) if g.joint else self.home[x] if m is I4 else I4)
        return m

    def track(self, r: Run, n: str, ts: np.ndarray) -> Optional[np.ndarray]:
        """In a run. None when the run doesn't know this group and it can move."""
        if n == WORLD:
            return np.tile(I4, (len(ts), 1, 1))
        for x in chain_of(self.G, n)[::-1]:
            if self.G[x].part in r.parts and self.G[x].part:
                return r.at(r.parts[self.G[x].part], ts)
            if self.G[x].joint or self.G[x].part:
                return None
        return np.tile(I4, (len(ts), 1, 1))


# --- Who was forgotten ------------------------------------------------------------------


def wiring(root: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Devices and harnesses of every wiring view of the project."""
    D: Dict[str, Any] = {}
    H: List[Dict[str, Any]] = []
    for p in sorted((Path(root) / "views").glob("*.yaml")):
        d = _yaml(p)
        if d.get("kind") == "harness":
            D.update(d.get("devices") or {})
            H += [h for h in _list(d.get("harnesses")) if isinstance(h, dict) and h.get("id")]
    return D, H


def _ends(h: Dict[str, Any], side: str) -> List[str]:
    return sorted({str(p[side]).split(".")[0] for p in _list(h.get("pins")) if isinstance(p, dict) and p.get(side)})


def forgotten(root: Path, d: Dict[str, Any], G: Dict[str, Group], bodies: Iterable[str] = ()) -> List[Dict[str, str]]:
    """Everything that moves and nobody has said how its cable does."""
    D, H = wiring(root)
    out: List[Dict[str, str]] = []
    say = lambda what, text, fix: out.append({"what": what, "says": text, "fix": fix})
    entries = [c for c in _list(d.get("cables")) if isinstance(c, dict)]
    covers: Dict[str, List[set]] = {}
    touched = set()
    for c in entries:
        on = {str(p.get("on")) for p in _list(c.get("path")) if isinstance(p, dict)}
        for x in list(on):
            on |= set(chain_of(G, x)) if x in G else set()
        direct = {str(p.get("on")) for p in _list(c.get("path")) if isinstance(p, dict)}
        touched |= direct
        for h in _list(c.get("harnesses")):
            covers.setdefault(str(h), []).append(direct)
    place = {str(k): [str(x) for x in _list(v)] for k, v in (d.get("devices") or {}).items()}
    for dev in D:
        if dev not in place:
            say(dev, f"Nobody has said whether {D[dev].get('label') or dev} moves", f"devices: {{{dev}: world}} in {FILE}, or the group it sits on")
    for dev, gs in place.items():
        if dev not in D and D:
            say(dev, f"{dev} is placed in {FILE}, but no wiring view has it", "Correct its name")
        for g in gs:
            if g != WORLD and g not in G:
                say(dev, f"{dev} sits on {g}, which is not a group", "Add the group")
    stays = {str(k): str(v) for k, v in (d.get("stays") or {}).items() if v} if isinstance(d.get("stays"), dict) else {}
    for h in H:
        hid = str(h["id"])
        ends = [(s, x) for s in "ab" for x in _ends(h, s)]
        if not ends:
            if hid not in covers and hid not in {str(x) for x in _list(d.get("still"))}:
                say(hid, f"The wiring view doesn't say where {hid}, {h.get('label', '')}, goes, so nobody knows whether it moves", f"Give its pins, or list it under `still:` in {FILE}")
            continue
        where = {g for _, x in ends for g in place.get(x, []) if g in G or g == WORLD}
        moving = {g for g in where if g != WORLD}
        if len(where) < 2:
            continue
        for g in sorted(moving):
            if stays.get(hid):
                continue
            if not any(g in on and len(on) > 1 for on in covers.get(hid, [])):
                say(f"{hid} to {g}", f"Nobody has said how {hid}, {h.get('label', '')}, moves at {g}", "Add it under `cables:` with where it is tied and what loop it has")
    for g in G.values():
        for p in g.problems:
            say(g.name, f"{g.name} {p}", f"Correct it under `groups:` in {FILE}")
        if g.name not in touched and not g.nothing and not g.problems:
            say(g.name, f"{g.name} moves and no cable is listed there", "Add its cable, or write `nothing:` with the reason")
    names = {b: n for n, g in G.items() for b in bodies if any(fnmatchcase(b, q) for q in g.bodies + ([g.part] if g.part else []))}
    quiet = {str(x) for x in _list(d.get("no_wires"))}
    for n in G:
        looks = sorted(b for b, k in names.items() if k == n and POWERED.search(b) and not re.search(r"screw|bracket|nut_|_pin|cover|holder|magnet|foot|spacer|clip|collar", b, re.I))
        looks = [b for b in looks if not any(fnmatchcase(b, q) for q in quiet)]
        devs = [x for x, gs in place.items() if n in gs]
        if looks and not devs:
            say(n, f"{', '.join(looks[:3])} on {n} looks powered, and the wiring view has nothing there", "Put it into the wiring view, or list it under `no_wires:`")
    return out


# --- Bodies near a cable -------------------------------------------------------------------


class Bodies:
    """Distance from points to drawn surfaces, group by group."""

    def __init__(self, step: float = 6.0) -> None:
        self.step = step
        self.tri: Dict[str, List[Tuple[str, np.ndarray]]] = {}
        self._all: Dict[str, Tuple[np.ndarray, np.ndarray, List[str]]] = {}

    def add(self, group: str, name: str, tri: np.ndarray) -> None:
        if len(tri):
            self.tri.setdefault(group, []).append((name, np.asarray(tri, float)))
            self._all.pop(group, None)

    def ball(self, group: str) -> Tuple[np.ndarray, float]:
        T = self._of(group)[0].reshape(-1, 3)
        lo, hi = T.min(0), T.max(0)
        return (lo + hi) / 2, float(np.linalg.norm(hi - lo)) / 2

    def _of(self, group: str) -> Tuple[np.ndarray, np.ndarray, List[str]]:
        if group not in self._all:
            q = self.tri[group]
            self._all[group] = (np.concatenate([t for _, t in q]), np.repeat(np.arange(len(q)), [len(t) for _, t in q]), [n for n, _ in q])
        return self._all[group]

    def closest(self, group: str, p: np.ndarray, reach: float, skip: Sequence[str] = ()) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[str]]:
        """For each of p, in the group's own frame: distance to its surface, the point there, and which body. inf: farther than `reach`."""
        from scipy.spatial import cKDTree

        T, N, names = self._of(group)
        d, out, who = np.full(len(p), np.inf), np.zeros_like(p), np.full(len(p), -1)
        bad = np.array([any(fnmatchcase(n, q) for q in skip) for n in names])
        tree = cKDTree(p)

        def near(T: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
            c = T.mean(1)
            r = np.linalg.norm(T - c[:, None], axis=2).max(1)
            ok = np.all((T.min(1) <= p.max(0) + reach) & (T.max(1) >= p.min(0) - reach), 1)
            e = np.full(len(T), np.inf)
            for lim in (30.0, 300.0, 1e9):  # a far look only for the few big ones
                k = ok & (r <= lim) & (r > (0 if lim == 30.0 else 30.0 if lim == 300.0 else 300.0))
                if k.any():
                    e[k] = tree.query(c[k], distance_upper_bound=float(r[k].max()) + reach)[0]
            return ok & (e <= r + reach), r

        k = ~bad[N]
        T, N = T[k], N[k]
        k, r = near(T)
        T, N, r = T[k], N[k], r[k]
        for _ in range(14):  # halve what is long, and drop at once what isn't near the cable
            big = r > self.step
            if not big.any():
                break
            t = T[big]
            m = (t + np.roll(t, -1, 1)) / 2
            new = np.concatenate([np.stack([t[:, 0], m[:, 0], m[:, 2]], 1), np.stack([m[:, 0], t[:, 1], m[:, 1]], 1), np.stack([m[:, 2], m[:, 1], t[:, 2]], 1), m])
            n = np.tile(N[big], 4)
            k, q = near(new)
            T, N, r = np.concatenate([T[~big], new[k]]), np.concatenate([N[~big], n[k]]), np.concatenate([r[~big], q[k]])
        if not len(T):
            return d, out, who, names
        sm = cKDTree(T.mean(1))
        e, idx = sm.query(p, k=min(24, len(T)), distance_upper_bound=reach + float(r.max()))
        idx = idx.reshape(len(p), -1)
        use = np.flatnonzero(idx[:, 0] < len(T))
        for s in range(0, len(use), 8000):
            u = use[s:s + 8000]
            j = idx[u]
            ok = j < len(T)
            q = _on_triangles(p[u][:, None], T[np.where(ok, j, 0)])
            g = np.where(ok, np.linalg.norm(q - p[u][:, None], axis=2), np.inf)
            b = g.argmin(1)
            row = np.arange(len(u))
            g = g[row, b]
            hit = g < reach
            d[u[hit]], out[u[hit]], who[u[hit]] = g[hit], q[row, b][hit], N[j[row, b]][hit]
        return d, out, who, names


def _on_triangles(p: np.ndarray, t: np.ndarray) -> np.ndarray:
    """The nearest point to p on each triangle. p [..., 3], t [..., 3, 3]."""
    a, b, c = t[..., 0, :], t[..., 1, :], t[..., 2, :]

    def seg(u: np.ndarray, v: np.ndarray) -> np.ndarray:
        e = v - u
        s = np.clip(((p - u) * e).sum(-1) / np.maximum((e * e).sum(-1), 1e-18), 0, 1)
        return u + e * s[..., None]

    n = np.cross(b - a, c - a)
    flat = p - n * (((p - a) * n).sum(-1) / np.maximum((n * n).sum(-1), 1e-18))[..., None]
    inside = (n * n).sum(-1) > 1e-18
    for u, v in ((a, b), (b, c), (c, a)):
        inside &= (np.cross(v - u, flat - u) * n).sum(-1) >= 0
    best = np.stack([seg(a, b), seg(b, c), seg(c, a)])
    k = np.argmin(np.linalg.norm(best - p, axis=-1), 0)
    edge = np.take_along_axis(best, k[None, ..., None], 0)[0]
    return np.where(inside[..., None], flat, edge)


def box_tri(a: Any, b: Any) -> np.ndarray:
    a, b = np.minimum(a, b).astype(float), np.maximum(a, b).astype(float)
    v = np.array([[(a, b)[i][0], (a, b)[j][1], (a, b)[k][2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
    f = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])
    return v[f]


def scene_file(root: Path, d: Dict[str, Any]) -> Optional[Path]:
    """The drawn model: the one the workbench made, or the file named in `scene:`."""
    if d.get("scene"):
        p = Path(root) / str(d["scene"])
        return p if p.is_file() else None
    from env_core import cad_model
    from env_core.live_viewer import resolve_project_live_dir

    live = resolve_project_live_dir(root, create=False)
    for m in cad_model.find_models(root):
        p = cad_model._files(live, m["id"])[0]
        if p.is_file():
            return p
    return None


def _box(t: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    return t.reshape(-1, 3).min(0), t.reshape(-1, 3).max(0)


def read_bodies(M: Machine, scene: Optional[Path]) -> Tuple[Bodies, List[str], Dict[str, str]]:
    """Every drawn body in the group that moves it. -> bodies, all names, {body: group}"""
    from env_core.motion import _triangles

    B, where, names = Bodies(), {}, []
    data = json.loads(scene.read_text(encoding="utf-8"))["bodies"] if scene else []
    names = [b["name"] for b in data]
    for n, g in M.G.items():
        for q in g.bodies:
            for b in names:
                if fnmatchcase(b, q):
                    where[b] = n
    for r in M.runs:
        lead = {r.parts[g.part]: n for n, g in M.G.items() if g.part in r.parts}
        for b, i in r.parts.items():
            where.setdefault(b, lead.get(i, f"run:{i}"))
    hide = [str(x) for x in _list(M.d.get("not_there"))]
    boxes = {}
    for b in data:
        t = _triangles(b)
        if len(t):
            boxes[b["name"]] = _box(t)
        if not any(fnmatchcase(b["name"], q) for q in hide):
            B.add(where.get(b["name"], WORLD), b["name"], t)
    M.problems += places(M.d, boxes)
    for s in _list(M.d.get("stand_ins")):
        if isinstance(s, dict) and isinstance(s.get("box"), list) and all(_vec(v) is not None for v in s["box"]):
            B.add(str(s.get("on") or WORLD), str(s.get("name")), box_tri(*s["box"]))
            names.append(str(s.get("name")))
    return B, names, where


# --- One piece of a cable ---------------------------------------------------------------------


@dataclass
class Leg:
    cable: Dict[str, Any]
    data: Dict[str, Any]
    i: int
    a: Dict[str, Any]
    b: Dict[str, Any]
    kind: str
    opt: Dict[str, Any]
    poses: List[Dict[str, Any]] = field(default_factory=list)   # {label, t, values, A, B (4x4), points (in A's frame), radius, ...}
    checks: List[Dict[str, Any]] = field(default_factory=list)
    problem: str = ""

    @property
    def name(self) -> str:
        return f"{self.cable.get('id')}, {self.a.get('on')} to {self.b.get('on')}"

    @property
    def key(self) -> str:
        return f"{self.cable.get('id')}.{self.i + 1}"


def legs(d: Dict[str, Any], G: Dict[str, Group]) -> List[Leg]:
    out = []
    for c in _list(d.get("cables")):
        if not isinstance(c, dict):
            continue
        c.setdefault("id", f"Cable {len(out) + 1}")
        path = [p for p in _list(c.get("path")) if isinstance(p, dict)]
        try:
            data, wrong = bundle(c), ""
        except (CableError, ValueError, TypeError) as e:
            data, wrong = {}, str(e)
        if len(path) < 2:
            out.append(Leg(c, data, 0, {"on": "?"}, {"on": "?"}, "", {}, problem=wrong or "`path` needs at least two places where the cable is held"))
            continue
        for i, (a, b) in enumerate(zip(path, path[1:])):
            t = a.get("then")
            t = {"kind": "loop", "length": t} if isinstance(t, (int, float)) else dict(t) if isinstance(t, dict) else {}
            same = a.get("on") == b.get("on")
            kind = str(t.get("kind") or ("tied" if same else "loop"))
            leg = Leg(c, data, i, a, b, kind, t, problem=wrong)
            lost = [str(p.get("on")) for p in (a, b) if p.get("on") != WORLD and p.get("on") not in G]
            if not wrong:
                if kind not in KINDS:
                    leg.problem = f"{kind} is not a kind of guide. There are: {', '.join(KINDS)}"
                elif lost:
                    leg.problem = f"{lost[0]} is not a group"
                elif kind == "tied" and not same:
                    leg.problem = "it is called tied, but its two ends move against each other"
                elif kind in ("loop", "flat", "chain") and any(_vec(p.get("at")) is None or (kind != "chain" and _vec(p.get("way")) is None) for p in (a, b)):
                    leg.problem = "`at` and `way` are missing at one of its ends"
                elif kind in ("loop", "flat") and not float(t.get("length") or 0) > 0:
                    leg.problem = "its `length` is missing"
            out.append(leg)
    return out


def _apply(m: np.ndarray, p: np.ndarray) -> np.ndarray:
    return p @ m[:3, :3].T + m[:3, 3]


def _sweep(M: Machine, leg: Leg, tight: float) -> List[Tuple[str, Dict[str, float]]]:
    """The whole travel of every axis between the two ends. It starts and ends at the drawn pose, so the cable can be followed."""
    a, b = M.axes(str(leg.a["on"])), M.axes(str(leg.b["on"]))
    ax = [x for x in a + b if (x in a) != (x in b)]
    if not ax:
        return []

    def line(x: str) -> List[float]:
        lo, hi = M.G[x].joint["travel"]
        h = max(6.0 * tight, (hi - lo) / 60) if M.G[x].joint["kind"] == "turn" else max((hi - lo) / 40, 2.0)
        up = list(np.linspace(0, hi, max(2, math.ceil(abs(hi) / h) + 1)))
        down = list(np.linspace(hi, lo, max(2, math.ceil((hi - lo) / h) + 1)))
        return up + down[1:]

    unit = lambda x: "mm" if M.G[x].joint["kind"] == "slide" else "degrees"
    if len(ax) == 1:
        return [(f"{ax[0]} at {v:.0f} {unit(ax[0])}", {ax[0]: float(v)}) for v in line(ax[0])]
    out: List[Tuple[str, Dict[str, float]]] = []
    ends = [M.G[x].joint["travel"] for x in ax]
    now = np.zeros(len(ax))
    stops = [np.array([e[(k >> i) & 1] for i, e in enumerate(ends)]) for k in range(2 ** min(len(ax), 4))]
    stops = [s if len(s) == len(ax) else np.r_[s, np.zeros(len(ax) - len(s))] for s in stops]
    size = np.array([e[1] - e[0] for e in ends])
    for s in stops + [np.zeros(len(ax))]:
        k = max(2, math.ceil(float(np.max(np.abs(s - now) / np.maximum(size, 1e-9))) * 24))
        for f in np.linspace(0, 1, k + 1)[0 if not out else 1:]:
            v = now + (s - now) * f
            out.append((", ".join(f"{x} at {q:.0f} {unit(x)}" for x, q in zip(ax, v)), {x: float(q) for x, q in zip(ax, v)}))
        now = s
    return out


def _from_run(M: Machine, r: Run, leg: Leg, every: float = 0.25) -> Optional[Dict[str, np.ndarray]]:
    ts = np.arange(0, r.seconds + every, every)
    A, B = M.track(r, str(leg.a["on"]), ts), M.track(r, str(leg.b["on"]), ts)
    if A is None or B is None:
        return None
    return {"t": ts, "A": A, "B": B}


def _u_shape(a: np.ndarray, b: np.ndarray, way: np.ndarray, out: np.ndarray, L: float, R: float, n: int = 60) -> Tuple[np.ndarray, float]:
    """A drag chain: one run on the fixed side, half a circle, one run back to the moving end. -> points, room left before it is stretched straight"""
    xa, xb = a @ way, b @ way
    far = (L - math.pi * R + xa + xb) / 2
    left = far - max(xa, xb)
    far = max(far, xa, xb)
    base = a - way * xa
    c = base + way * far + out * R
    p = [a]
    for f in np.linspace(0, 1, max(4, n // 3))[1:]:
        p.append(base + way * (xa + (far - xa) * f))
    for t in np.linspace(0, math.pi, n // 3)[1:]:
        p.append(c + way * R * math.sin(t) - out * R * math.cos(t))
    top = c + out * R
    for f in np.linspace(0, 1, max(4, n // 3))[1:]:
        p.append(top + (b - top) * f)
    return np.array(p), float(left)


def _angle(R: np.ndarray, w: np.ndarray) -> float:
    return math.atan2(float(np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]]) @ w) / 2, (float(np.trace(R)) - 1) / 2)


def solve(M: Machine, leg: Leg) -> None:
    """The shape of the piece in every pose. Shapes are kept in the frame of the end they start from."""
    if leg.problem or leg.kind in ("contacts", "drum", "coil"):
        return
    if leg.kind == "tied":
        a, b, g = _vec(leg.a.get("at")), _vec(leg.b.get("at")), str(leg.a["on"])
        if a is not None and b is not None and np.linalg.norm(b - a) > 1:
            still = {"points": a + (b - a) * np.linspace(0, 1, max(4, int(np.linalg.norm(b - a) / 15) + 2))[:, None], "twist": 0.0, "pull": 0.0, "force": np.zeros(3), "moment": np.zeros(3), "off": 0.0, "jumped": 0.0}
            still["radius"] = np.full(len(still["points"]), 1e6)
            leg.poses = [{"label": "as drawn", "values": {}, "t": None, "run": "", "A": M.pose(g, {}), "B": M.pose(g, {}), **still}]
            for r in M.runs:
                T = M.track(r, g, np.zeros(1))
                if T is not None:
                    leg.poses.append({"label": "", "values": None, "t": 0.0, "run": r, "A": T[0], "B": T[0], **still})
        return
    a0, b0 = _vec(leg.a["at"]), _vec(leg.b["at"])
    wa = cr.unit(_vec(leg.a["way"])) if _vec(leg.a.get("way")) is not None else None
    wb = cr.unit(_vec(leg.b["way"])) if _vec(leg.b.get("way")) is not None else None
    L = float(leg.opt.get("length") or 0)
    ga, gb = str(leg.a["on"]), str(leg.b["on"])
    todo: List[Dict[str, Any]] = [{"label": n, "values": v, "t": None, "run": "", "A": M.pose(ga, v), "B": M.pose(gb, v)} for n, v in _sweep(M, leg, 1.0)]
    for r in M.runs:
        q = _from_run(M, r, leg)
        if q is None:
            continue
        rel = np.linalg.inv(q["A"]) @ q["B"]
        down = -q["A"][:, 2, :3]
        last = None
        for i in range(len(q["t"])):
            if last is not None:
                j = last
                far = np.linalg.norm((rel[i] - rel[j])[:3, :3] @ b0 + (rel[i] - rel[j])[:3, 3])
                ang = math.degrees(math.acos(np.clip((np.trace(rel[i][:3, :3] @ rel[j][:3, :3].T) - 1) / 2, -1, 1)))
                tip = math.degrees(math.acos(np.clip(down[i] @ down[j], -1, 1)))
                if far < max(2.0, 0.02 * L) and ang < 4 and tip < 8:
                    continue
            todo.append({"label": "", "values": None, "t": float(q["t"][i]), "run": r, "A": q["A"][i], "B": q["B"][i]})
            last = i
    if not todo:
        todo = [{"label": "as drawn", "values": {}, "t": None, "run": "", "A": M.pose(ga, {}), "B": M.pose(gb, {})}]
    if leg.kind == "chain":
        R = float(leg.opt.get("radius") or 0)
        ax = [x for x in M.axes(gb) + M.axes(ga) if (x in M.axes(gb)) != (x in M.axes(ga))]
        way = _vec(leg.opt.get("way"))
        way = cr.unit(way) if way is not None else M.G[ax[0]].joint["way"] if ax else None
        side = _vec(leg.opt.get("out"))
        if not R or way is None or side is None or not L:
            leg.problem = "a chain needs `length`, `radius`, and `out`: the side its bend stands up to"
            return
        side = cr.unit(side)
        if leg.opt.get("back"):
            way = -way
        for p in todo:
            X = np.linalg.inv(p["A"]) @ p["B"]
            b = _apply(X, b0)
            p["points"], p["left"] = _u_shape(a0, b, way, side, L, R)
            p["radius"] = np.full(len(p["points"]), R)
            p["along"] = float(b @ way)
            p.update(twist=0.0, pull=0.0, force=np.zeros(3), moment=np.zeros(3), off=0.0, jumped=0.0)
        leg.poses = todo
        return
    if leg.kind == "wound":
        ax = [x for x in M.axes(gb) + M.axes(ga) if (x in M.axes(gb)) != (x in M.axes(ga))]
        n, Lw = float(leg.opt.get("turns") or 0), L
        if len(ax) != 1 or M.G[ax[0]].joint["kind"] != "turn" or not n or not Lw:
            leg.problem = "a wound cable needs `length` and `turns`, and one axis that turns between its ends"
            return
        j = M.G[ax[0]].joint
        w, c, (lo, hi) = j["way"], j["at"], j["travel"]
        sign = -1.0 if leg.opt.get("back") else 1.0
        for p in todo:
            X = np.linalg.inv(p["A"]) @ p["B"]
            v = math.degrees(_angle(X[:3, :3], w)) if p["run"] else p["values"][ax[0]]
            v = min((v + k * 360 for k in (-1, 0, 1)), key=lambda q: max(lo - q, q - hi, 0))
            turns = n + sign * (v - (lo + hi) / 2) / 360
            r = Lw / (2 * math.pi * turns)
            b = _apply(X, b0)
            u0 = a0 - c - w * ((a0 - c) @ w)
            u0 = u0 / max(np.linalg.norm(u0), 1e-9)
            f = np.linspace(0, 1, 90)[:, None]
            a = 2 * math.pi * turns * f * sign
            p["points"] = c + w * ((a0 - c) @ w + ((b - a0) @ w) * f) + r * (np.cos(a) * u0 + np.sin(a) * np.cross(w, u0))
            p["radius"] = np.full(90, r)
            p.update(twist=0.0, pull=0.0, force=np.zeros(3), moment=np.zeros(3), off=0.0, jumped=0.0, turns=turns)
        leg.poses = todo
        return
    d = leg.data
    rest, flat = leg.opt.get("rests_on"), None
    if leg.kind == "flat":
        n = _vec(leg.opt.get("normal"))
        if n is None:
            leg.problem = "a flat loop needs `normal`, the way across its plane"
            return
        flat = (_vec(leg.opt.get("middle")) if _vec(leg.opt.get("middle")) is not None else a0, n, max(0.0, float(leg.opt.get("room") or d["od"]) / 2 - d["od"] / 2))
    carrier = str(leg.opt.get("rests_with") or WORLD)
    if rest and carrier != WORLD:
        for p in todo:
            p["S"] = M.pose(carrier, p["values"] or {})
        for r in M.runs:
            ix = [p for p in todo if p["run"] is r]
            T = M.track(r, carrier, np.array([p["t"] for p in ix])) if ix else None
            for i, p in enumerate(ix):
                p["S"] = T[i] if T is not None else M.pose(carrier, {})
    bulge = _vec(leg.opt.get("bulge"))
    done: Dict[Any, Any] = {}
    shape, prev = None, None
    for p in todo:
        X = np.linalg.inv(p["A"]) @ p["B"]
        down = p["A"][:3, :3].T @ cr.DOWN
        b, tb = _apply(X, b0), X[:3, :3] @ wb
        key = (*np.round(b / max(2.0, 0.015 * L)).astype(int), *np.round(X[:3, :3].ravel() * 14).astype(int), *np.round(down * 8).astype(int))
        if key in done and p["run"]:
            shape = done[key]
        else:
            rod = cr.Rod(L, d["ei"], d["weight"], gj=d["ei"] * float(leg.cable.get("twist_stiffness") or 0.5), od=d["od"], down=down, flat=flat,
                         rests_on=None if not rest else (_apply(np.linalg.inv(p["A"]) @ p.get("S", I4), np.asarray(rest[0], float)), p["A"][:3, :3].T @ p.get("S", I4)[:3, :3] @ np.asarray(rest[1], float)))
            if shape is None:
                shape = rod.start(a0, wa, b, tb, bulge=bulge)
                u0, v0 = shape.sides[0], X[:3, :3].T @ shape.sides[1]  # marks that ride on the two groups
            else:
                shape = rod.follow(shape, a0, wa, b, tb, (u0, X[:3, :3] @ v0))
            done[key] = shape
        p.update(points=shape.points, radius=shape.radius, twist=shape.twist_deg, pull=shape.pull, force=p["A"][:3, :3] @ shape.force_b, moment=p["A"][:3, :3] @ shape.moment_b, off=shape.left, jumped=shape.jumped)
    leg.poses = todo


# --- Judging -------------------------------------------------------------------------------------


def _label(p: Dict[str, Any]) -> str:
    if p.get("run"):
        t = p["t"]
        return f"{p['run'].name} at {int(t // 60)}:{int(t % 60):02d}, {p['run'].step_at(t)}"
    return p["label"] or "as drawn"


def _say(leg: Leg, cid: str, status: str, says: str, *, value: Any = None, limit: Any = None, unit: str = "", pose: Optional[int] = None, at: Any = None, how: str = "solved", fix: str = "") -> None:
    leg.checks.append({"id": cid, "status": status, "says": says, "value": value, "limit": limit, "unit": unit, "pose": pose, "when": _label(leg.poses[pose]) if pose is not None and leg.poses else "", "at": None if at is None else [round(float(x), 1) for x in at], "how": how, "fix": fix})


def _cut(L: List[Leg]) -> None:
    """Is the cable as bought long enough for its whole way: loops, pieces that are tied down, both plugs, and what lies still elsewhere?"""
    by: Dict[int, List[Leg]] = {}
    for l in L:
        by.setdefault(id(l.cable), []).append(l)
    for ls in by.values():
        cut = ls[0].cable.get("cut")
        cuts = [cut] if isinstance(cut, dict) else _list(cut)
        if not cuts or any(l.problem for l in ls):
            continue
        need = sum(float(p.get("plug_slack") or 0) for p in (ls[0].a, ls[-1].b))
        for l in ls:
            a, b = _vec(l.a.get("at")), _vec(l.b.get("at"))
            need += float(l.opt.get("length") or 0) or (1.1 * float(np.linalg.norm(a - b)) if a is not None and b is not None else 0)
        for q in cuts:
            have, still = float(q.get("length") or 0), float(q.get("fixed") or 0)
            ok = have >= need + still
            _say(ls[0], "cut", ("assumed" if q.get("assumed") else "ok") if ok else "fail", (f"{q['what']}: " if q.get("what") else "") + f"{have:.0f} mm as bought. {need:.0f} on the moving way and {still:.0f} that lie still" + (f": {have - need - still:.0f} left" if ok else f": {need + still - have:.0f} too short"), value=round(have - need - still), limit=0, unit="mm", how="added up", fix="" if ok else f"At least {math.ceil((need + still) / 100) * 100} mm")


NAMES = {"cut": "Length as bought", "entry": "Written down", "length": "Long enough", "loop": "Loop stays clear", "bend": "Bend", "twist": "Twist", "plug": "No pull at the plugs", "gap": "Room to everything", "pinch": "Nothing closes on it", "chain": "Drag chain", "life": "Life", "force": "Push on what feels it", "cables": "Room to other cables"}


def strokes(leg: Leg, M: Machine) -> Tuple[float, str]:
    """Back and forth in a day, counted in the runs. A turn round after less than a tenth of the travel doesn't count."""
    if leg.cable.get("strokes_per_day"):
        return float(leg.cable["strokes_per_day"]), "given"
    n, how = 0.0, ""
    b0 = _vec(leg.b.get("at"))
    if b0 is None:
        return 0.0, ""
    for r in M.runs:
        q = _from_run(M, r, leg)
        if q is None or not r.per_day:
            continue
        rel = np.linalg.inv(q["A"]) @ q["B"]
        x = np.concatenate([rel[:, :3, :3] @ b0 + rel[:, :3, 3], rel[:, :3, :3].reshape(-1, 9) * 100], 1)
        x = x - x.mean(0)
        if np.abs(x).max() < 1e-6:
            continue
        s = x @ np.linalg.svd(x, full_matrices=False)[2][0]
        big = max(np.ptp(s) * 0.1, 1e-6)
        turns, last, way = 0, s[0], 0
        for v in s:
            if way >= 0 and v > last or way <= 0 and v < last:
                way = way or (1 if v > last + big else -1 if v < last - big else 0)
                last = v if way else last
            elif abs(v - last) > big:
                turns, way, last = turns + 1, -way, v
        n += (turns + 1) / 2 * r.per_day
        how = "counted in the runs"
    return n, how


def copper_life(strand: float, r0: float, r1: float) -> Tuple[float, float]:
    """Bends until copper strands break, roughly. From the change of strain between two radii, by the universal slopes of soft copper. -> if strands slide, if seven of them stick"""
    def life(e: float) -> float:
        lo, hi = 1.0, 1e12
        for _ in range(100):
            n = math.sqrt(lo * hi)
            lo, hi = (n, hi) if 3.5 * 220 / 117e3 * n**-0.12 + math.log(1 / 0.4) ** 0.6 * n**-0.6 > e else (lo, n)
        return n
    de = lambda d: d / 2 * abs(1 / r0 - (1 / r1 if math.isfinite(r1) else 0))
    return life(max(de(strand), 1e-6)), life(max(de(3 * strand), 1e-6))


def judge(M: Machine, leg: Leg, B: Optional[Bodies], where: Dict[str, str], rules: Dict[str, Any]) -> None:
    c, o, d = leg.cable, leg.opt, leg.data
    if leg.problem:
        _say(leg, "entry", "unknown", leg.problem[0].upper() + leg.problem[1:], how="")
        return
    ends = [(leg.a, leg.i == 0, "first"), (leg.b, leg.i == len([p for p in _list(c.get("path")) if isinstance(p, dict)]) - 2, "last")]
    for p, edge, word in ends:
        if edge and leg.kind != "contacts":
            if not p.get("tie"):
                _say(leg, "plug", "fail", f"Nothing holds the cable before the {word} plug, on {p.get('on')}, so the plug takes every pull", how="read", fix="A tie or clamp, and a little slack behind it")
            elif p.get("plug_slack") is None:
                _say(leg, "plug", "unknown", f"Held on {p.get('on')} by {p['tie']}, but nobody says how much slack is left to the plug", how="read", fix="`plug_slack` in mm")
            else:
                ok = float(p["plug_slack"]) >= 5
                _say(leg, "plug", "ok" if ok else "fail", f"Held on {p.get('on')} by {p['tie']}, {float(p['plug_slack']):.0f} mm slack to the plug" + ("" if ok else ": too little"), how="read")
        elif not edge and word == "last" and leg.kind != "contacts" and not p.get("tie"):
            _say(leg, "plug", "unknown", f"Nobody says what holds the cable on {p.get('on')}", how="read", fix="`tie`")
    if leg.kind in ("tied", "contacts"):
        _say(leg, "length", "ok", "Pins meet here, no cable crosses" if leg.kind == "contacts" else "Both ends ride on the same part, so it doesn't move itself", how="read")
        _still_bend(leg)
        if leg.poses and B is not None:
            _gaps(M, leg, B, rules, own=str(leg.a["on"]))
        elif leg.kind == "tied":
            _say(leg, "gap", "assumed", "Nobody gave its route, so nothing says what moves past it", how="", fix="`at` at both ends")
        return
    inside = [_limits({**c, **q, "what": q.get("what") or ""}, q) for q in _list(c.get("parts"))] or [_limits(c, c)]
    lies = o.get("bend") if isinstance(o.get("bend"), dict) else {}
    if lies.get("times"):
        inside = [{**x, "bend": float(lies["times"]) * x["od"], "bend_from": lies.get("from")} if float(lies["times"]) * x["od"] < x["bend"] else x for x in inside]

    def bend_say(r: float, k: Optional[int], at: Any, how: str) -> None:
        for x in inside:
            lim, src = x["bend"], x["bend_from"]
            _say(leg, "bend", "fail" if r < lim - 0.05 else "ok" if src else "assumed", (f"{x['what']}: " if x["what"] else "") + f"Tightest bend {min(r, 9999):.0f} mm, {lim:.0f} mm allowed" + ("" if src else ", assumed: no data sheet"), value=round(min(r, 9999.0), 1), limit=round(lim, 1), unit="mm", pose=k, at=at, how=how,
                 fix="A longer loop, a wider bend at the clip, or a cable for tighter bends" if r < lim - 0.05 else "")

    if leg.kind == "drum":
        R, room = float(o.get("radius") or 0), float(o.get("length") or 0)
        ax = [x for x in M.axes(str(leg.a["on"])) + M.axes(str(leg.b["on"])) if (x in M.axes(str(leg.a["on"]))) != (x in M.axes(str(leg.b["on"])))]
        t = M.G[ax[0]].joint["travel"] if len(ax) == 1 and M.G[ax[0]].joint["kind"] == "turn" else None
        if not R or not t:
            _say(leg, "entry", "unknown", "A drum needs `radius`, and one axis that turns between its ends", how="")
            return
        need = math.radians(t[1] - t[0]) * (R + d["thickest"] / 2)
        _say(leg, "length", "ok" if room >= need else "fail", f"{need:.0f} mm go on and off the drum, the store holds {room:.0f}", value=round(room - need), limit=0, unit="mm", how="formula")
        bend_say(R, None, None, "formula")
        _say(leg, "twist", "ok", "A drum bends the cable and doesn't twist it", value=0, unit="degrees for each metre", how="formula")
        out = R + d["thickest"] + 0.5
        if o.get("free"):
            left = float(o["free"]) - out
            _say(leg, "gap", "ok" if left >= 0.5 else "fail", f"The wound cable reaches {out:.1f} mm from the axis, {float(o['free']):.1f} are free", value=round(left, 1), limit=0.5, unit="mm", how="formula", fix="" if left >= 0.5 else "A thinner cable or drum")
        _say(leg, "gap", "assumed" if o.get("room_checked") else "unknown", f"Its room is checked elsewhere: {o['room_checked']}" if o.get("room_checked") else "The loop of a drum isn't solved here, and nobody says who checked its room", how="read", fix="" if o.get("room_checked") else "`room_checked`")
        _life(M, leg, R, math.inf, inside)
        return
    if leg.kind == "wound":
        _wound(leg, bend_say)
        if B is not None:
            _gaps(M, leg, B, rules)
        r = np.array([p["radius"][0] for p in leg.poses])
        _life(M, leg, float(r.min()), float(r.max()), inside)
        return
    if leg.kind == "coil":
        rel, longest = float(o.get("relaxed") or 0), float(o.get("longest") or 0)
        a0, b0 = _vec(leg.a.get("at")), _vec(leg.b.get("at"))
        if not (rel and longest) or a0 is None or b0 is None:
            _say(leg, "entry", "unknown", "A spiral cable needs `relaxed` and `longest` in mm, and the place of both ends", how="")
            return
        Q = [(n, np.linalg.norm(_apply(M.pose(str(leg.a["on"]), v), a0) - _apply(M.pose(str(leg.b["on"]), v), b0))) for n, v in _sweep(M, leg, 1.0)] or [("as drawn", float(np.linalg.norm(b0 - a0)))]
        far = max(Q, key=lambda q: q[1])
        use = float(rules.get("reserve", 0.1))
        _say(leg, "length", "ok" if far[1] <= longest * (1 - use) else "fail", f"Pulled to {far[1]:.0f} mm at most, {longest:.0f} allowed ({far[0]})", value=round(longest - far[1]), limit=round(longest * use), unit="mm", how="formula")
        _say(leg, "gap", "unknown", "How a spiral cable sags isn't solved", how="", fix="Look at it in the built machine")
        _life(M, leg, max(x["bend"] for x in inside), math.inf, inside)
        return
    P = leg.poses
    A0, B0 = _vec(leg.a["at"]), _vec(leg.b["at"])
    L = float(o.get("length"))
    if leg.kind == "chain":
        _chain(M, leg, rules)
        bend_say(float(o["radius"]), None, None, "formula")
        _say(leg, "twist", "ok", "A chain bends the cable and doesn't twist it", value=0, unit="degrees for each metre", how="formula")
    else:
        far = np.array([np.linalg.norm(_apply(np.linalg.inv(p["A"]) @ p["B"], B0) - A0) for p in P])
        k = int(np.argmax(far))
        want = max(float(rules.get("reserve", 0.1)) * L, float(rules.get("reserve_mm", 10)))
        spare = L - far[k]
        _say(leg, "length", "ok" if spare >= want else "fail", f"{L:.0f} mm long, {far[k]:.0f} needed straight at the farthest pose: {spare:.0f} to spare, {want:.0f} asked for", value=round(spare), limit=round(want), unit="mm", pose=k, how="measured on the poses",
             fix=f"At least {math.ceil((far[k] + want) / 10) * 10 if spare < want else 0} mm" if spare < want else "")
        bad = [i for i, p in enumerate(P) if p["off"] > 2e-3]
        r = np.array([p["radius"].min() for p in P])
        k = int(np.argmin(r))
        n = int(np.argmin(P[k]["radius"]))
        bend_say(float(r[k]), k, _apply(P[k]["A"], P[k]["points"][n]), "solved")
        if bad:
            _say(leg, "bend", "unknown", f"The shape didn't settle in {len(bad)} of {len(P)} poses", pose=bad[0], how="solved", fix="Look at that pose in the 3D view")
        jump = int(np.argmax([p["jumped"] for p in P]))
        if P[jump]["jumped"] > 0.12 * L:
            _say(leg, "loop", "assumed", f"The loop flips over by about {P[jump]['jumped']:.0f} mm in one pose", pose=jump, how="solved", fix="A clip that turns it, or a stiffer sleeve, keeps it on one side")
        q = np.array([abs(p["twist"]) / (L / 1000) for p in P])
        k = int(np.argmax(q))
        for x in inside:
            tl, src = x["twist"], x["twist_from"]
            _say(leg, "twist", "fail" if q[k] > tl else "ok" if src else "assumed", (f"{x['what']}: " if x["what"] else "") + f"Twisted by {abs(P[k]['twist']):.0f} degrees over {L:.0f} mm, {q[k]:.0f} for each metre. {tl:.0f} allowed" + ("" if src else ", assumed"), value=round(float(q[k])), limit=round(tl), unit="degrees for each metre", pose=k, how="solved",
                 fix="Longer, or wound round the axis, or the clips turned so that it starts half way" if q[k] > tl else "")
        pull = np.array([p["pull"] for p in P])
        k = int(np.argmax(pull))
        most = float(rules.get("pull", 5.0))
        if pull[k] > most:
            _say(leg, "length", "fail", f"Pulled with {pull[k]:.0f} N", value=round(float(pull[k]), 1), limit=most, unit="N", pose=k, how="solved", fix="Longer")
    _force(leg)
    if B is not None:
        _gaps(M, leg, B, rules)
    else:
        _say(leg, "gap", "unknown", "No drawn model to measure against", how="", fix="Open the workbench once, or name the file under `scene:`")
    rr = np.array([[p["radius"].min()] for p in P]) if leg.kind != "chain" else np.array([[float(o["radius"])]])
    _life(M, leg, float(rr.min()), float(rr.max()) if leg.kind != "chain" else math.inf, inside)


def _limits(c: Dict[str, Any], own: Dict[str, Any]) -> Dict[str, Any]:
    """Smallest bend, twist and life of one cable, with where each comes from. Without a source it counts as assumed."""
    data = bundle({**own, "id": c.get("id")})
    d = lambda k: c.get(k) if isinstance(c.get(k), dict) else {"min": c.get(k), "max": c.get(k)} if c.get(k) else {}
    b, t, l = d("bend"), d("twist"), d("life")
    return {"what": str(c.get("what") or "") if own is not c else "", "bend": float(b.get("min") or 0) or 10 * data["thickest"], "bend_from": b.get("from") if b.get("min") else None, "twist": float(t.get("max") or 0) or round(math.degrees(SHEAR / (data["thickest"] / 2)) * 1000), "twist_from": t.get("from") if t.get("max") else None,
            "strokes": float(l.get("strokes") or 0), "life_from": l.get("from"), "strand": data["strand"] or 0.13, "copper": bool(data["strand"]) or not _list(own.get("wires")), "od": data["thickest"]}


def _wound(leg: Leg, bend_say: Any) -> None:
    P, od = leg.poses, leg.data["od"]
    r = np.array([p["radius"][0] for p in P])
    lo, hi = int(np.argmin(r)), int(np.argmax(r))
    a, b = float(leg.opt.get("inner") or 0), float(leg.opt.get("wall") or 0)
    if a and b:
        ok = r[lo] >= a + od / 2 and r[hi] <= b - od / 2
        _say(leg, "length", "ok" if ok else "fail", f"{float(leg.opt['length']):.0f} mm in {P[lo]['turns']:.1f} to {P[hi]['turns']:.1f} turns: radius {r[lo]:.0f} to {r[hi]:.0f} mm. Room from {a:.0f} to {b:.0f}", value=round(min(r[lo] - a - od / 2, b - od / 2 - r[hi]), 1), limit=0, unit="mm", pose=lo if r[lo] < a + od / 2 else hi, how="formula", fix="" if ok else "Another length or number of turns")
    else:
        _say(leg, "length", "unknown", "A wound cable needs the radii it has to stay between", how="", fix="`inner` and `wall`")
    bend_say(float(r[lo]), lo, None, "formula")
    _say(leg, "twist", "ok", "It opens and closes as a clock spring, so it bends and hardly twists", value=0, unit="degrees for each metre", how="formula")


def _still_bend(leg: Leg) -> None:
    """Two ties on one part: does the cable get from one to the other without a kink? The smoothest curve between them, by its tightest spot."""
    a, b, ta, tb = (_vec(leg.a.get("at")), _vec(leg.b.get("at")), _vec(leg.a.get("way")), _vec(leg.b.get("way")))
    if leg.kind != "tied" or any(v is None for v in (a, b, ta, tb)):
        return
    c, L = leg.cable, max(float(np.linalg.norm(b - a)), 0.1)
    ta, tb = cr.unit(ta), cr.unit(tb)
    if L < 1.0 and ta @ tb > 0.995:
        return
    s = np.linspace(0, 1, 200)[:, None]
    best = 0.0
    for m in np.linspace(0.3, 2.5, 23):
        d1 = 3 * L * ((1 - s) ** 2 * (ta * m / 3) + 2 * s * (1 - s) * ((b - a) / L - (ta + tb) * m / 3) + s**2 * (tb * m / 3))
        d2 = np.gradient(d1, s[:, 0], axis=0)
        k = np.linalg.norm(np.cross(d1, d2), axis=1) / np.maximum(np.linalg.norm(d1, axis=1) ** 3, 1e-9)
        best = max(best, 1 / max(float(k.max()), 1e-6))
    inside = [_limits({**c, **q, "what": q.get("what") or ""}, q) for q in _list(c.get("parts"))] or [_limits(c, c)]
    for x in inside:
        lim = min(x["bend"], 5 * x["od"])  # lying still
        if best < 1000:
            _say(leg, "bend", "fail" if best < lim - 0.05 else "assumed", (f"{x['what']}: " if x["what"] else "") + f"Between two ties on {leg.a['on']} it has to bend to {best:.0f} mm, and {lim:.0f} are allowed lying still (five times its thickness, or its own number if that is smaller)", value=round(best, 1), limit=round(lim, 1), unit="mm", how="formula", fix="One saddle for both, or the two ties further apart and turned to each other" if best < lim - 0.05 else "")


def _force(leg: Leg) -> None:
    for p, sign in ((leg.a, -1), (leg.b, 1)):
        f = p.get("feels")
        if not isinstance(f, dict) or not leg.poses:
            continue
        w = np.array([q["force"] for q in leg.poses]) * sign
        m = np.array([q["moment"] for q in leg.poses])
        if sign < 0:  # what the other end doesn't carry of the weight, this one does
            w = w + np.array([0, 0, -1.0]) * leg.data["weight"] * float(leg.opt.get("length") or 0)
        dw, dm = np.linalg.norm(w - w.mean(0), axis=1), np.linalg.norm(m - m.mean(0), axis=1)
        k, j = int(np.argmax(dw)), int(np.argmax(dm))
        lf, lm = float(f.get("force") or 0), float(f.get("moment") or 0)
        bad = (lf and dw[k] > lf) or (lm and dm[j] > lm)
        _say(leg, "force", "fail" if bad else "assumed", f"{f.get('what') or p.get('on')} feels the cable change by {dw[k]:.2f} N and {dm[j]:.1f} N mm. {lf:g} N and {lm:g} N mm allowed. Rests on the estimated stiffness", value=round(float(dw[k]), 3), limit=lf, unit="N", pose=k, how="solved",
             fix="A longer, softer loop, tied the same way each time" if bad else "")


def _chain(M: Machine, leg: Leg, rules: Dict[str, Any]) -> None:
    o, d, P = leg.opt, leg.data, leg.poses
    R, L = float(o["radius"]), float(o["length"])
    left = np.array([p["left"] for p in P])
    k = int(np.argmin(left))
    pitch = float(o.get("pitch") or 0)
    want = max(2 * pitch, 0.02 * L)
    _say(leg, "length", "ok" if left[k] >= want else "fail", f"At the far end {left[k]:.0f} mm of chain lie straight before the bend, {want:.0f} wanted (two links)", value=round(float(left[k])), limit=round(want), unit="mm", pose=k, how="formula",
         fix=f"{math.ceil(2 * (want - left[k]) / max(pitch, 1)) * max(pitch, 1):.0f} mm more chain, or the fixed end nearer the middle of the travel" if left[k] < want else "")
    x = np.array([p["along"] for p in P])
    inner = o.get("inner")
    if isinstance(inner, list) and len(inner) == 2:
        w, h = float(inner[0]), float(inner[1])
        own = [(int(q.get("count") or 1), float(q["od"])) for q in _list(leg.cable.get("wires"))] or [(1, d["od"])]
        for q in _list(o.get("shares")):  # other cables in the same chain
            own += [(int(q.get("count") or 1), float(q["od"]))]
        area = sum(n * math.pi / 4 * (od * 1.1) ** 2 for n, od in own)
        fill, top = area / (w * h), max(od for _, od in own)
        ok = fill <= 0.6 and top * 1.1 <= h
        _say(leg, "chain", "ok" if ok else "fail", f"{100 * fill:.0f} % full with a tenth of air round each cable, 60 allowed. Thickest {top:.1f} mm in {h:.0f} mm height", value=round(100 * fill), limit=60, unit="%", how="formula", fix="" if ok else "A wider chain")
    else:
        _say(leg, "chain", "unknown", "Nobody says how wide and high the chain is inside", how="", fix="`inner: [width, height]`")
    span = max(0.0, float(np.ptp(x)) / 2 + math.pi * R / 2)
    free = float(o.get("unsupported") or 0)
    _say(leg, "chain", ("ok" if o.get("from") else "assumed") if free and span <= free else "fail" if free else "unknown", f"{span:.0f} mm hang free, {free:.0f} allowed" if free else f"{span:.0f} mm hang free, and nobody says how much this chain can", value=round(span), limit=round(free) or None, unit="mm", how="formula", fix="" if free else "`unsupported`, from its data sheet")
    if not o.get("brackets"):
        _say(leg, "chain", "unknown", "Nobody says what holds the two ends of the chain", how="read", fix="`brackets`")


def _life(M: Machine, leg: Leg, r0: float, r1: float, inside: Sequence[Dict[str, Any]]) -> None:
    n, _ = strokes(leg, M)
    days, want = float(M.d.get("days_per_year") or 250), float(M.d.get("years") or 2)
    start = len(leg.checks)
    _life_of(leg, inside, n, days, want, r0, r1, bool(M.runs) and any(r.per_day for r in M.runs) and any(p["run"] for p in leg.poses))
    for c in leg.checks[start:]:
        c["per_day"] = round(n, 1)


def _life_of(leg: Leg, inside: Sequence[Dict[str, Any]], n: float, days: float, want: float, r0: float, r1: float, seen: bool) -> None:
    for x in inside:
        who = f"{x['what']}: " if x["what"] else ""
        if not n:
            still = seen
            _say(leg, "life", "ok" if still else "unknown", who + ("It doesn't move in the runs" if still else "Nobody says how often it moves"), how="counted in the runs" if still else "", fix="" if still else "`strokes_per_day`, or `per_day` at the run")
            continue
        y = n * days
        if x["strokes"]:
            t = x["strokes"] / y
            low = r0 < x["bend"] - 0.05  # the maker counts only bends as wide as he allows
            la, lb = copper_life(x["strand"], r0, r1)
            _say(leg, "life", "fail" if t < want else "assumed" if low or not x["life_from"] else "ok", who + f"{n:.0f} times a day, {y:,.0f} a year. Good for {x['strokes']:,.0f}, so {_years(t)}" + (f", but the maker doesn't promise that for so tight a bend. Rough guess for the copper: {_big(lb)} to {_big(la)} bends, {_years(lb / y)} to {_years(la / y)}" if low else ""), value=round(t, 1), limit=want, unit="years", how="formula", fix="A cable for more strokes, or change it in time" if t < want else "")
            continue
        if not x["copper"]:
            _say(leg, "life", "assumed", who + f"{n:.0f} times a day, {y:,.0f} a year. No data, and no copper to work it out from: look at it each month", how="")
            continue
        a, b = copper_life(x["strand"], r0, r1)
        _say(leg, "life", "fail" if a < y * want / 4 else "assumed", who + f"{n:.0f} times a day, {y:,.0f} a year. Rough guess without a data sheet: the copper lasts {_big(b)} to {_big(a)} bends, {_years(b / y)} to {_years(a / y)}", value=round(b / y, 2), unit="years", how="rough")


def _big(n: float) -> str:
    return "over ten million" if n > 1e7 else f"{float(f'{n:.1g}'):,.0f}"


def _years(y: float) -> str:
    return "over 20 years" if y > 20 else f"{y:.0f} years" if y >= 2 else f"{y * 12:.0f} months" if y * 12 >= 1.5 else f"{y * 365:.0f} days"


def _fine(p: np.ndarray, step: float) -> np.ndarray:
    s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
    g = np.linspace(0, s[-1], max(8, int(s[-1] / step) + 1))
    return np.stack([np.interp(g, s, p[:, k]) for k in range(3)], 1)


LOOK_S = 0.5  # between two looks at a run


def _looks(M: Machine, leg: Leg) -> List[Tuple[int, Optional[Run], float]]:
    """Every pose of the travel, and every half second of the runs: other parts move while this cable stands still."""
    out: List[Tuple[int, Optional[Run], float]] = [(i, None, 0.0) for i, p in enumerate(leg.poses) if not p["run"]]
    for r in M.runs:
        ix = np.array([i for i, p in enumerate(leg.poses) if p["run"] is r])
        if len(ix):
            t = np.array([leg.poses[i]["t"] for i in ix])
            at = np.unique(np.r_[t, np.arange(0, r.seconds, LOOK_S)])
            out += [(int(ix[max(0, k)]), r, float(x)) for k, x in zip(np.searchsorted(t, at, side="right") - 1, at)]
    return out


def _where(M: Machine, g: str, looks: List[Tuple[int, Optional[Run], float]], leg: Leg) -> np.ndarray:
    """The group in each look."""
    out = np.tile(I4, (len(looks), 1, 1))
    if g == WORLD:
        return out
    part = int(g[4:]) if g.startswith("run:") else None
    for r in {id(x[1]): x[1] for x in looks}.values():
        ix = [i for i, x in enumerate(looks) if x[1] is r]
        ts = np.array([looks[i][2] for i in ix])
        if r is None:
            first = M.runs[0].at(part, np.zeros(1))[0] if part is not None else None
            for i in ix:
                out[i] = first if part is not None else M.pose(g, leg.poses[looks[i][0]]["values"] or {})
        elif part is not None:
            out[ix] = r.at(part, ts) if r is M.runs[0] else I4
        else:
            T = M.track(r, g, ts)
            out[ix] = M.pose(g, {}) if T is None else T
    return out


def _gaps(M: Machine, leg: Leg, B: Bodies, rules: Dict[str, Any], own: str = "") -> None:
    """Distance to every body in every pose, and two that close on the cable from both sides."""
    P, d = leg.poses, leg.data
    half = (float(leg.opt.get("outer") or 0) or d["od"]) / 2
    want = float(rules.get("gap", 3.0))
    reach = half + max(want, 5.0) + 1
    skip = [str(x) for x in _list(leg.opt.get("touches"))]
    looks = _looks(M, leg)
    local = []
    for p in P:
        W = _fine(p["points"], max(3.0, d["od"] / 2))
        s = np.linspace(0, 1, len(W))
        L = float(np.linalg.norm(np.diff(W, axis=0), axis=1).sum())
        cut = 0.0 if own else min(0.25, (half + want + 4) / max(L, 1))  # the clamp itself stands right beside the cable
        local.append(W[(s >= cut) & (s <= 1 - cut)])
    most = max(len(q) for q in local)
    local = np.array([q[np.round(np.linspace(0, len(q) - 1, most)).astype(int)] for q in local])
    of = np.array([x[0] for x in looks])
    A = _where(M, str(leg.a["on"]), looks, leg)
    W = np.einsum("lij,lpj->lpi", A[:, :3, :3], local[of]) + A[:, None, :3, 3]
    mid = (W.min(1) + W.max(1)) / 2
    far = np.linalg.norm(W - mid[:, None], axis=2).max(1)
    hits: Dict[str, Tuple[float, int, Any]] = {}
    best: Optional[Tuple[float, int, str, Any]] = None
    sides: Dict[str, Tuple[np.ndarray, np.ndarray, np.ndarray, List[str]]] = {}
    for g in B.tri:
        if own and g == own:  # it is tied to this one
            continue
        T = _where(M, g, looks, leg)
        c, r = B.ball(g)
        close = np.flatnonzero(np.linalg.norm(np.einsum("lij,j->li", T[:, :3, :3], c) + T[:, :3, 3] - mid, axis=1) < r + far + reach)
        if not len(close):
            continue
        inv = np.linalg.inv(T[close])
        q = np.einsum("lij,lpj->lpi", inv[:, :3, :3], W[close]) + inv[:, None, :3, 3]
        u, back = np.unique(np.round(q.reshape(-1, 3), 1), axis=0, return_inverse=True)
        e, at, who, names = B.closest(g, u, reach, skip)
        back = back.ravel()
        e, at, who = e[back].reshape(len(close), most), at[back].reshape(len(close), most, 3), who[back].reshape(len(close), most)
        if not np.isfinite(e).any():
            continue
        D, Q = np.full((len(looks), most), np.inf), np.zeros((len(looks), most, 3))
        D[close] = e
        Q[close] = np.einsum("lij,lpj->lpi", T[close][:, :3, :3], at) + T[close][:, None, :3, 3]
        N = np.full((len(looks), most), -1)
        N[close] = who
        sides[g] = (D, Q, N, names)
        for j in np.unique(N[D < half + want]):
            x = np.where(N == j, D, np.inf)
            l, k = np.unravel_index(int(np.argmin(x)), x.shape)
            hits[names[j]] = min(hits.get(names[j], (np.inf, 0, None)), (float(x[l, k]) - half, int(l), W[l, k]), key=lambda v: v[0])
        l, k = np.unravel_index(int(np.argmin(D)), D.shape)
        if best is None or D[l, k] - half < best[0]:
            best = (float(D[l, k]) - half, int(l), names[N[l, k]], W[l, k])

    def when(l: int) -> Dict[str, Any]:
        i, r, t = looks[l]
        return {"pose": i, "when": _label({"run": r, "t": t}) if r else _label(P[i])}

    def tell(cid: str, status: str, says: str, l: int, **k: Any) -> None:
        w = when(l)
        _say(leg, cid, status, says, pose=w["pose"], how="measured on the solved shape", **k)
        leg.checks[-1]["when"] = w["when"]

    tail = f". May touch: {', '.join(skip)}" + (f", {leg.opt['touches_why']}" if leg.opt.get("touches_why") else "") if skip else ""
    if best is None:
        _say(leg, "gap", "ok", f"More than {reach - half:.0f} mm from everything in all {len(looks)} poses{tail}", limit=want, unit="mm", how="measured on the solved shape")
    elif best[0] < want:
        names = ", ".join(f"{n} ({max(g, 0):.0f} mm)" for n, (g, _, _) in sorted(hits.items(), key=lambda q: q[1][0])[:4])
        tell("gap", "fail", f"{'Runs into' if best[0] <= 0.3 else 'Comes too close to'} {names}{tail}", best[1], value=round(max(best[0], 0.0), 1), limit=want, unit="mm", at=best[3], fix="Another length, another side, or one more clip")
    else:
        tell("gap", "ok", f"Nearest is {best[2]}, {best[0]:.0f} mm away{tail}", best[1], value=round(best[0], 1), limit=want, unit="mm", at=best[3])
    pinch = None
    gs = list(sides)
    for x in range(len(gs)):
        for y in range(x + 1, len(gs)):
            (d1, q1, n1, m1), (d2, q2, n2, m2) = sides[gs[x]], sides[gs[y]]
            w = d1 + d2
            if w.min() >= 2 * half + 2 * want:
                continue
            v1, v2 = q1 - W, q2 - W
            w = np.where((v1 * v2).sum(2) < -0.5 * np.maximum(np.linalg.norm(v1, axis=2) * np.linalg.norm(v2, axis=2), 1e-9), w, np.inf)
            l, k = np.unravel_index(int(np.argmin(w)), w.shape)
            if w[l, k] < 2 * half + 2 * want and (pinch is None or w[l, k] < pinch[0]):
                pinch = (float(w[l, k]), int(l), m1[n1[l, k]], m2[n2[l, k]], W[l, k])
    if pinch:
        tell("pinch", "fail", f"{pinch[2]} and {pinch[3]} close to {pinch[0]:.0f} mm round it, and it is {2 * half:.0f} thick", pinch[1], value=round(pinch[0], 1), limit=round(2 * half + 2 * want, 1), unit="mm", at=pinch[4], fix="Keep the loop out of that gap")
    else:
        _say(leg, "pinch", "ok", "No two parts that move against each other close on it", how="measured on the solved shape")


def _pairs(L: List[Leg], M: Machine, rules: Dict[str, Any]) -> None:
    """Cables against each other, at the same moments of the runs and, for cables on the same axes, over the travel."""
    use = [l for l in L if l.poses and not l.problem and l.kind != "tied"]
    want = float(rules.get("between", 0.0))
    best: Dict[int, Tuple[float, str, int]] = {}
    for r in M.runs + [None]:
        ts = {id(l): [(i, p) for i, p in enumerate(l.poses) if (p["run"] is r if r else not p["run"])] for l in use}
        for x, a in enumerate(use):
            for b in use[x + 1:]:
                if a.cable is b.cable or not ts[id(a)] or not ts[id(b)]:
                    continue
                pa, pb = ts[id(a)], ts[id(b)]
                if r:
                    tb = np.array([p["t"] for _, p in pb])
                    join = [(i, p, *pb[max(0, int(np.searchsorted(tb, p["t"], side="right")) - 1)]) for i, p in pa]
                else:
                    same = lambda p, q: set(p["values"] or {}) == set(q["values"] or {}) and all(abs(v - q["values"][k]) < 1e-6 for k, v in (p["values"] or {}).items())
                    if set(pa[0][1]["values"] or {}) != set(pb[0][1]["values"] or {}) or len(pa) != len(pb):
                        continue
                    join = [(i, p, j, q) for (i, p), (j, q) in zip(pa, pb) if same(p, q)]
                for i, p, j, q in join[:: max(1, len(join) // 300)]:
                    U, V = _apply(p["A"], p["points"])[::2], _apply(q["A"], q["points"])[::2]
                    if np.any(U.min(0) > V.max(0) + 20) or np.any(V.min(0) > U.max(0) + 20):
                        continue
                    e = np.linalg.norm(U[:, None] - V[None], axis=2).min() - (a.data["od"] + b.data["od"]) / 2
                    for s, o, k in ((a, b, i), (b, a, j)):
                        if id(s) not in best or e < best[id(s)][0]:
                            best[id(s)] = (float(e), o.name, k)
    for l in use:
        if id(l) in best:
            e, n, k = best[id(l)]
            ties = float(rules.get("gap", 3.0))
            _say(l, "cables", "ok" if e >= ties + want else "assumed", f"{max(e, 0):.0f} mm to {n}" + ("" if e >= ties else ": they can rub"), value=round(max(e, 0.0), 1), limit=ties, unit="mm", pose=k, how="measured on the solved shapes", fix="" if e >= ties else "Tie them together or keep them apart")
        else:
            _say(l, "cables", "ok", "No other cable comes near", how="measured on the solved shapes")


def _sense(M: Machine, leg: Leg) -> None:
    """How much the answer hangs on a stiffness nobody measured: the worst pose again, two and a half times softer and stiffer."""
    k = next((c["pose"] for c in leg.checks if c["id"] == "bend" and c["pose"] is not None), None)
    if leg.kind not in ("loop", "flat") or k is None or leg.cable.get("ei") or not leg.poses:
        return
    p = leg.poses[k]
    X = np.linalg.inv(p["A"]) @ p["B"]
    wa, wb = cr.unit(_vec(leg.a["way"])), X[:3, :3] @ cr.unit(_vec(leg.b["way"]))
    got = []
    for f in (0.4, 2.5):
        r = cr.Rod(float(leg.opt["length"]), leg.data["ei"] * f, leg.data["weight"], gj=0, od=leg.data["od"], down=p["A"][:3, :3].T @ cr.DOWN)
        s = cr.Shape(p["points"], (_vec(leg.a["at"]), wa, _apply(X, _vec(leg.b["at"])), wb), (cr.across(wa), cr.across(wb)), p["radius"], 0, 0, np.zeros(3), np.zeros(3), 0, 0)
        got.append(float(r.follow(s, *s.ends, s.sides).radius.min()))
    for c in leg.checks:
        if c["id"] == "bend" and c["pose"] == k:
            lo, hi = min(got), max(got)
            c["range"] = [round(lo, 1), round(hi, 1)]
            c["says"] += f" ({lo:.0f} to {hi:.0f} if it is 2.5 times softer or stiffer)"
            if c["status"] == "ok" and lo < float(c["limit"]) - 0.05:
                c["status"] = "assumed"
            if lo > 1.5 * float(c["value"]):
                c["says"] += ". It can lie in two shapes here, and this is the tighter one: say with `bulge` which way the loop goes, and make a clip that decides it"


# --- All of it ---------------------------------------------------------------------------------------


def worst(states: Iterable[str]) -> str:
    return max(states, key=ORDER.index, default="ok")


@dataclass
class Result:
    legs: List[Leg]
    missing: List[Dict[str, str]]
    problems: List[str]
    machine: Machine
    bodies: Optional[Bodies]
    where: Dict[str, str]
    scene: str = ""

    def cables(self) -> List[Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for l in self.legs:
            q = out.setdefault(str(l.cable.get("id")), {"id": str(l.cable.get("id")), "what": str(l.cable.get("what") or ""), "harnesses": [str(x) for x in _list(l.cable.get("harnesses"))], "od": round(l.data.get("od", 0), 1), "fix": str(l.cable.get("fix") or ""), "assumed": _list(l.cable.get("assumed")) + l.data.get("guess", []), "pieces": []})
            q["pieces"].append({"key": l.key, "from": l.a.get("on"), "to": l.b.get("on"), "kind": l.kind, "length": l.opt.get("length"), "poses": len(l.poses), "status": worst(c["status"] for c in l.checks), "checks": l.checks})
        for q in out.values():
            q["status"] = worst(p["status"] for p in q["pieces"])
        return list(out.values())

    def data(self) -> Dict[str, Any]:
        c = self.cables()
        n = lambda s: sum(q["status"] == s for q in c)
        return {"schema": 1, "cables": c, "missing": self.missing, "problems": self.problems, "counts": {"cables": len(c), **{s: n(s) for s in ORDER}, "forgotten": len(self.missing)},
                "said_to_stay": self.machine.d.get("stays") or {}, "looked_at": {"model": self.scene, "runs": [r.name for r in self.machine.runs], "poses": sum(len(l.poses) for l in self.legs)}, "how": HOW}


HOW = {
    "solved": "The shape of a free or flat loop: bending, twist, weight and length of a rod between its two clips, followed from pose to pose",
    "formula": "Drag chains, drums, spiral cables, how full a chain is, years from strokes",
    "assumed": "Where no data sheet is named: bend radius ten times the thickest wire, as much twist as shears the jacket by half a percent, stiffness from sliding strands and insulation",
    "not_checked": "Friction, wires that take a set, loops that swing when the machine brakes, what a hand does to a cable, and a cable that starts inside a solid part",
}


def run(root: Path, *, scene: Optional[Path] = None, only: Sequence[str] = (), log: Any = None) -> Result:
    root = Path(root).resolve()
    d = load(root)
    M = Machine(root, d)
    sc = scene or scene_file(root, d)
    B, names, where = read_bodies(M, sc) if sc or d.get("stand_ins") else (None, [], {})
    rules = d.get("rules") if isinstance(d.get("rules"), dict) else {}
    L = [l for l in legs(d, M.G) if not only or any(fnmatchcase(str(l.cable.get("id")), q) for q in only)]
    for l in L:
        try:
            solve(M, l)
        except (ValueError, CableError, ArithmeticError) as e:
            l.problem = str(e)
        judge(M, l, B, where, {**rules, **(l.cable.get("rules") or {})})
        _sense(M, l)
        if log:
            log(f"{l.key:10} {l.name:44} {len(l.poses):4} poses  {worst(c['status'] for c in l.checks)}")
    _pairs(L, M, rules)
    _cut(L)
    return Result(L, [] if only else forgotten(root, d, M.G, names), M.problems, M, B, where, str(sc or ""))


def moves_anything(root: Path) -> bool:
    """Whether this project has something that moves, by its own words."""
    root = Path(root)
    if (root / FILE).is_file():
        return True
    if _list((_yaml(root / "system.yaml").get("motion") or {}).get("axes")):
        return True
    return any(_yaml(p).get("kind") == "play" for p in (root / "views").glob("*.yaml"))


def rooms(res: Result, air: float = 3.0) -> List[Dict[str, Any]]:
    """The room each loop needs, as boxes that ride on the group the piece starts from. For collision checks of the machine."""
    out = []
    for l in res.legs:
        if l.poses:
            if l.kind == "tied":
                continue
            lo, hi = cr.room_needed([p["points"] for p in l.poses])
            h = (float(l.opt.get("outer") or 0) or l.data["od"]) / 2 + air
            out.append({"name": f"Cable_Room_{re.sub(r'[^A-Za-z0-9]+', '_', l.key)}", "on": l.a["on"], "box": [[round(float(x - h), 1) for x in lo], [round(float(x + h), 1) for x in hi]], "cable": str(l.cable.get("id"))})
    return out


def draft(root: Path) -> str:
    """A start for `cables.yaml`, with a question mark wherever a person or a data sheet has to answer."""
    root, Q = Path(root), "'?'"
    d = load(root)
    G, (D, H) = groups(root, d), wiring(root)
    out = [f"# Made by env-cables draft. Every ? is open. Format: the top of env_core/cables.py\n"]
    if not d.get("groups") and G:
        out.append("groups:\n" + "".join(f"  {json.dumps(n)}: {{axis: {json.dumps(n)}}}\n" for n in G))
    place = d.get("devices") or {}
    lost = [x for x in D if x not in place]
    if lost:
        out.append("devices:            # world, or the group each one rides on\n" + "".join(f"  {x}: '?'          # {D[x].get('label', '')}\n" for x in lost))
    miss = [m for m in forgotten(root, d, G) if " to " in m["what"]]
    if miss:
        out.append("cables:\n")
        for m in miss:
            hid, g = m["what"].split(" to ", 1)
            h = next((x for x in H if str(x["id"]) == hid), {})
            out.append(f"  - id: {hid}-{re.sub(r'[^A-Za-z0-9]+', '-', g)}\n    what: {json.dumps(h.get('label', '?'))}\n    harnesses: [{hid}]\n    wires: [{{count: {len(_list(h.get('colors'))) or Q}, gauge: {h.get('gauge', Q)}, od: {Q}, jacket: {Q}}}]\n"
                       f"    bend: {{min: {Q}, from: {Q}}}\n    path:\n      - {{on: {Q}, at: [{Q}, {Q}, {Q}], way: [{Q}, {Q}, {Q}], tie: {Q}, plug_slack: {Q}, then: {{kind: loop, length: {Q}}}}}\n      - {{on: {g}, at: [{Q}, {Q}, {Q}], way: [{Q}, {Q}, {Q}], tie: {Q}, plug_slack: {Q}}}\n")
    return "\n".join(out)


def text(res: Result, full: bool = False) -> str:
    D = res.data()
    word = {"ok": "good", "assumed": "good, if what we assumed holds", "unknown": "not known", "fail": "FAILS"}
    out = []
    for q in sorted(D["cables"], key=lambda q: -ORDER.index(q["status"])):
        out.append(f"{q['id']}  {q['what']}: {word[q['status']]}")
        for p in q["pieces"]:
            for c in p["checks"]:
                if full or c["status"] in ("fail", "unknown"):
                    out.append(f"    {p['from']} to {p['to']}. {NAMES[c['id']]}: {c['says']}" + (f" [{c['when']}]" if c["when"] else "") + (f" Fix: {c['fix']}" if c["fix"] else ""))
    if D["missing"]:
        out.append("\nNobody has said how these move:")
        out += [f"    {m['says']}. {m['fix']}" for m in D["missing"]]
    out += [f"    {p}" for p in D["problems"]]
    n = D["counts"]
    out.append(f"\n{n['cables']} cables that move: {n['ok']} good, {n['assumed']} good if what we assumed holds, {n['unknown']} not known, {n['fail']} fail. {n['forgotten']} forgotten.")
    return "\n".join(out)


def save(res: Result, root: Path) -> Path:
    """`cables.result.json`, with fingerprints of what it was made from."""
    root = Path(root)
    files = [FILE, "system.yaml", *[f"views/{r.name}" for r in res.machine.runs]]
    d = {**res.data(), "made_from": {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in files if (root / f).is_file()}, "rooms": rooms(res)}
    p = root / "cables.result.json"
    p.write_text(json.dumps(d, indent=1, default=lambda x: x.item() if hasattr(x, "item") else str(x)), encoding="utf-8")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-cables", description="Cables, hoses and ribbons that cross something that moves: long enough, not bent, twisted, pulled or pinched, and none forgotten.")
    ap.add_argument("what", nargs="?", default="check", choices=("check", "missing", "draft", "view", "rooms", "format"))
    ap.add_argument("project", nargs="?", default=".")
    ap.add_argument("--only", nargs="*", default=[], help="some cables, by id")
    ap.add_argument("--scene", help="the drawn model as the workbench stores it, if it isn't in its usual place")
    ap.add_argument("--all", action="store_true", help="every check, not only what is wrong")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.what == "format":
        print(__doc__)
        return 0
    root = Path(a.project).resolve()
    root = root.parent if root.is_file() else root
    try:
        if a.what == "draft":
            print(draft(root))
            return 0
        if a.what == "missing":
            d = load(root)
            m = forgotten(root, d, groups(root, d))
            print("\n".join(f"{q['says']}. {q['fix']}" for q in m) or "Nothing is missing.")
            return 1 if m else 0
        res = run(root, scene=Path(a.scene) if a.scene else None, only=a.only, log=None if a.json else lambda s: print(s, flush=True))
    except CableError as e:
        print(e, file=sys.stderr)
        return 2
    if a.what == "rooms":
        print(json.dumps(rooms(res), indent=1))
        return 0
    if a.what == "view":
        from env_core import cable_view

        print(cable_view.write(root, res))
        return 0
    print(json.dumps(res.data(), default=float) if a.json else "\n" + text(res, a.all))
    if not a.only:
        save(res, root)
    return 1 if res.missing or res.problems or any(q["status"] in ("fail", "unknown") for q in res.cables()) else 0


if __name__ == "__main__":
    sys.exit(main())
