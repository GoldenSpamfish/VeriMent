"""How a design goes together: which order, which tool, who or what does it, and what gets in the way.

The plan is `assembly.yaml` in the project. Agents write it, people edit it in the Build tab, and this module checks it
against the CAD model: every part has to slide in past what is already there, and a tool has to reach every screw.

    model: cad/asm_corner.sc          # leave out if the project has one assembly
    style: power                      # power | hand | shop | robot: who is building. See env_core/tools.py
    kinds: {screw: [Bolt_*], press: [Dowel_*, Mag_*], wire: [Wire_*], loose: [Belt_*], slide: [MGN12H_*]}    # only where names don't say it. slide: carriages, which move out of a tool's way
    steps:
      - id: tower
        title: Bolt the tower to the base
        stage: Frame                  # groups steps in the list
        place: [Q1_Frame_Tower_ASA]   # CAD parts, bodies, or a group from parts.yaml. * works
        path: [[0, 0, -40], [0, -1, 0]]    # for a part that goes round a corner: the moves that take it out again. The last one goes all the way
        from: [0, 0, 1]               # the side it comes in from. Leave out to let the checker find one
        screws: [Bolt_BaseTower_*]
        tool: cordless_drill          # leave out to let the checker pick
        thread: insert                # metal | insert | plastic: sets the torque
        bench: gantry                 # built separately, on its own. Leave out for the main build
        joins: [gantry]               # a finished bench build that goes in here, as one piece
        after: [base]                 # steps that must come first, for reasons the geometry can't show
        do:                           # work that isn't placing or screwing
          - {what: crimp, harness: H-Q-UMB, end: b, note: Crimp after pulling it through}    # crimp | solder | plug | glue | insert | tap | test | note
        wires: [H-Q-UMB]              # harnesses pulled through in this step
        note: Tighten in a cross pattern
        why: Later the rails cover these screws

`env-build check` prints what is wrong and what would be easier. `env-build try` answers "what if" without changing the
plan. The model is measured once. After that a question takes milliseconds, so an agent can try many.

What this does not check: hands and fingers, parts that bend, and tilting a part in. Wires and belts never count as
being in the way.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
import uuid

import numpy as np
import yaml

from env_core import assembleability, cad_model, motion, reach, tools, waits, whatchanged

FILE = "assembly.yaml"
ROUND_MM = 14.0  # a part this close to a wire is one the wire goes around
VERSION = 15  # change it when the measurements change meaning
KINDS = {
    "screw": r"^(bolt|screw(?!_?term)|shcs|bhcs|fhcs|capscrew)|(_|\b)screw(?!_?term)", "nut": r"^nut|hex_?nut", "insert": r"heat_?set|(^|_)insert", "press": r"^(dowel|pin(?!_?hdr|_?head)|mag|magnet)(_|\d|$)",
    "wire": r"^(wire|harness|cable)|(_|\b)(wire|cable)(_|$)", "loose": r"belt|hose|tube|ptfe", "slide": r"carriage",
}
THREADS = {"metal": "machine_metal", "insert": "heat_set_insert", "plastic": "machine_direct_plastic"}
WHAT = ("crimp", "solder", "plug", "glue", "insert", "tap", "test", "note")
LIP = 6.0  # mm: narrower catches are reported as a lip, which tilting the part may clear
GRIP, SUCK = 110.0, 300.0  # a common gripper's opening in mm, and the flat area a suction cup needs in mm²

# Populated PCBs & COTS electronics modules arrive pre-soldered as one rigid unit (never drop SMT parts one by one).
_STRUCTURAL_HOST_RE = re.compile(
    r"(?:^|_|\s)(?:chassis|enclosure|housing|frame|case|cover|lid|base|wall|bracket|plate|spreader|slab|bolster|"
    r"shroud|deck|shell|spacer|foot|feet|strap|gasket|seal|cork|heater|tim|insulation|rail|gantry|beam|truss|"
    r"extrusion|tower|arm|link|mount|standoff|panel|door|skirt|bed|carriage|nut|washer|bolt|screw)(?:$|_|\s|\d)",
    re.I,
)
_PCB_HOST_RE = re.compile(
    r"(?:^|_|\s)(?:pcb|pcba|board|fr4|substrate|breakout|shield|hat|carrier|driver|controller|module|esc|pdb|"
    r"bms|charger|buck|boost|regulator|mosfet|relay|sensor|mcu|teensy|arduino|esp32|stm32|pico|rpi|skr|pololu|"
    r"tmp\d+|ip\d+|ina\d+|bme\d+|imu|gps|lidar|radar|switch|toggle|fuse_?holder|battery|pack|display|oled|lcd|tft)(?:$|_|\s|\d)",
    re.I,
)
_SMT_REFDES_RE = re.compile(
    r"^(?:[A-Za-z0-9_]+[:/.-])?(?:U|IC|R|RN|RP|C|CP|L|FB|D|DZ|DS|LED|Q|FET|J|P|JP|CN|CON|SW|BTN|Y|X|XTAL|"
    r"F|FU|TP|MH|BT|BZ|SPK|LS|T|K|RLY|RV|VR|TVS|ESD|REG|LDO|ANT)\d+(?:$|[\s_.-])"
)
_BOARD_SUB_RE = re.compile(
    r"(?:^|_|\s)(?:ic\d*|mcu\d*|cpu\d*|soc\d*|fpga\d*|chip\d*|cap\d*|res\d*|inductor\d*|coil\d*|choke\d*|"
    r"opto\d*|fet\d*|diode\d*|led\d*|xtal\d*|crystal\d*|osc\d*|usb(?:c|_?c)?\d*|jst\d*|qt(?:_[lr])?\d*|"
    r"stemma\d*|hdr[a-z0-9]*|header\d*|pin_?hdr\d*|pin_?head\d*|term(?:inal)?(?:in|out|\d+)?|screw_?term\d*|"
    r"prog\d*|bms\d*|lug\d*|bat\d*|blade\d*|smd\d*|smt\d*|conn(?:ector)?\d*|socket\d*|jack\d*|pot\d*|"
    r"trim(?:mer)?\d*|heatsink\d*|copper\d*|silk(?:screen)?\d*|mask\d*|solder\d*|pad\d+|room)(?:$|_|\s)",
    re.I,
)
_GENERIC_STEMS = frozenset({"ref", "part", "body", "solid", "comp", "assy", "asm", "sub", "left", "right", "top", "bottom", "front", "rear", "upper", "lower"})


def _is_structural_name(name: str) -> bool:
    return bool(_STRUCTURAL_HOST_RE.search(name))


def _is_pcb_host_name(name: str) -> bool:
    return bool(_PCB_HOST_RE.search(name)) and not _is_structural_name(name)


def _is_smt_or_sub_name(name: str) -> bool:
    return (bool(_SMT_REFDES_RE.match(name)) or bool(_BOARD_SUB_RE.search(name))) and not _is_structural_name(name)


def _is_pcb_or_module_group(group_name: str, bodies: Sequence[str]) -> bool:
    """True when a linked/imported multi-body part is a populated PCB or COTS electronics module."""
    if len(bodies) < 2:
        return False
    if _is_pcb_host_name(group_name):
        return True
    smt_cnt = sum(1 for b in bodies if _is_smt_or_sub_name(b))
    if smt_cnt >= 2:
        return True
    return smt_cnt >= 1 and any(_is_pcb_host_name(b) for b in bodies)


def _module_stems(name: str) -> Set[str]:
    clean_n = re.sub(r"^(?:Q\d|SCS|Ref|REF)_", "", name)
    toks = {re.sub(r"\d+$", "", t.lower()) for t in re.split(r"[^A-Za-z0-9]+", clean_n) if t}
    return {t for t in toks if len(t) >= 3 and t not in _GENERIC_STEMS}


# --- The model ------------------------------------------------------------------------------------------------------

class Model:
    """The CAD model as bodies and units (what a person would pick up), with its measurements."""

    def __init__(self, scene: Mapping[str, Any], tree: Sequence[Mapping[str, Any]], kinds: Optional[Mapping[str, Any]] = None, loose: Sequence[str] = ()) -> None:
        self.tri: Dict[str, np.ndarray] = {}
        for b in scene.get("bodies") or []:
            t = motion._triangles(b)
            if len(t):
                self.tri[str(b["name"])] = t
        self.names = list(self.tri)
        self.fp = {n: reach.fingerprint(t) for n, t in self.tri.items()}
        self.box = {n: (t.reshape(-1, 3).min(axis=0), t.reshape(-1, 3).max(axis=0)) for n, t in self.tri.items()}
        given = {k: [str(p) for p in v] for k, v in (kinds or {}).items() if k in KINDS and isinstance(v, list)}
        self.kind: Dict[str, str] = {}
        for n in self.names:
            hand = next((k for k, v in given.items() if any(fnmatch.fnmatchcase(n, p) for p in v)), None)
            self.kind[n] = hand or next((k for k, r in KINDS.items() if re.search(r, n, re.I)), "part")
            if self.kind[n] == "part" and any(p.lower() in n.lower() for p in loose):
                self.kind[n] = "loose"
        self.unit: Dict[str, str] = {}
        self.units: Dict[str, List[str]] = {}
        small = ("screw", "nut", "press", "insert")
        for p in tree:
            own = [b for b in p.get("bodies") or [] if b in self.tri]
            rest = [b for b in own if self.kind[b] not in small]
            pcb_unit = _is_pcb_or_module_group(str(p.get("name") or ""), own)
            bag = (not pcb_unit) and len(rest) < len(own) and (len(rest) != 1)  # a bag of hardware comes apart. A bought part or PCB with onboard pins/terminals doesn't
            for b in own:
                alone = self.kind[b] in ("wire",) or (bag and len(own) - len(rest) > 1) or (self.kind[b] in small and bag)
                self.unit[b] = b if alone else str(p["name"])
        for b in self.names:
            self.unit.setdefault(b, b)
        self._coalesce_pcb_units()
        for b in self.names:
            self.units.setdefault(self.unit[b], []).append(b)
        self.small = [b for b in self.names if self.kind[b] in small and self.unit[b] == b]
        self.soft = {b for b in self.names if self.kind[b] in ("wire", "loose")}
        self.aside = self.soft | {b for b in self.names if self.kind[b] == "slide"}  # never in a tool's way
        self.clouds: Dict[Tuple[str, float], np.ndarray] = {}
        self.shades: Dict[str, Dict[str, reach.Shade]] = {}
        self.data: Dict[str, Any] = {}
        self.took = 0.0
        self._lock = threading.RLock()

    def _coalesce_pcb_units(self) -> None:
        """Group flat-tree populated PCB substrates and their touching SMT/module sub-bodies into one rigid unit each."""
        counts: Dict[str, int] = {}
        for u in self.unit.values():
            counts[u] = counts.get(u, 0) + 1
        # Only consider standalone non-structural 'part' bodies (never touch screws/nuts/inserts/wires/linked subassemblies)
        cands = [
            b for b in self.names
            if counts.get(self.unit[b], 0) == 1
            and self.unit[b] == b
            and self.kind[b] == "part"
            and not _is_structural_name(b)
        ]
        if len(cands) < 2:
            return

        is_ref = {b: bool(re.match(r"^ref_", b, re.I)) for b in cands}
        is_host = {b: _is_pcb_host_name(b) for b in cands}
        is_smt = {b: _is_smt_or_sub_name(b) for b in cands}
        stems = {b: _module_stems(b) for b in cands}

        # Detect flat unnamed PCB substrates (thin slab touching >= 2 SMT/RefDes parts)
        smt_touch_cnt: Dict[str, int] = {b: 0 for b in cands}
        pairs: List[Tuple[str, str]] = []
        for i, a in enumerate(cands):
            for b in cands[i + 1 :]:
                if self.touch(a, b, 1.2):
                    pairs.append((a, b))
                    if is_smt[b] and not is_smt[a]:
                        smt_touch_cnt[a] += 1
                    if is_smt[a] and not is_smt[b]:
                        smt_touch_cnt[b] += 1
        if not pairs:
            return

        for b in cands:
            if not is_host[b] and not is_smt[b] and smt_touch_cnt[b] >= 2:
                lo, hi = self.box[b]
                span = np.sort(np.maximum(hi - lo, 1e-3))
                if span[2] / span[0] >= 3.5:
                    is_host[b] = True

        parent = {b: b for b in cands}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(x: str, y: str) -> None:
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[ry] = rx

        for a, b in pairs:
            same_stem = bool(stems[a] & stems[b])
            host_a, host_b = is_host[a], is_host[b]
            smt_a, smt_b = is_smt[a], is_smt[b]
            # Rule 1: PCB/module host + touching SMT/electronic sub-component
            if (host_a and smt_b and not host_b) or (host_b and smt_a and not host_a):
                union(a, b)
            # Rule 2: Same-module Ref_* bodies touching in 3D (e.g. switch+nut+lugs, battery+BMS, board+sub)
            elif is_ref[a] and is_ref[b] and (same_stem or (smt_a != smt_b)):
                if not (host_a and host_b and not smt_a and not smt_b and not same_stem):
                    union(a, b)
            # Rule 3: Two touching SMT/sub-parts sharing a module stem (e.g. Ref_IP2368_Cap0 + Ref_IP2368_IC)
            elif smt_a and smt_b and same_stem:
                union(a, b)
            # Rule 4: Host + non-SMT body that is explicitly a Ref_* or shares module stem with the host (not two distinct hosts)
            elif same_stem and ((host_a and not host_b) or (host_b and not host_a)):
                union(a, b)

        groups: Dict[str, List[str]] = {}
        for b in cands:
            groups.setdefault(find(b), []).append(b)

        for comp in groups.values():
            if len(comp) < 2:
                continue

            def _host_rank(name: str) -> Tuple[int, int, float]:
                lo, hi = self.box[name]
                vol = float(np.prod(np.maximum(hi - lo, 0.1)))
                return (
                    1 if not is_smt[name] else 0,
                    1 if is_host[name] else 0,
                    vol,
                )

            canonical = max(comp, key=_host_rank)
            for b in comp:
                self.unit[b] = canonical

    def cloud(self, names: Iterable[str], step: float) -> List[np.ndarray]:
        with self._lock:
            for n in names:
                if (n, step) not in self.clouds:
                    self.clouds[(n, step)] = reach.cloud(self.tri[n], step)
            return [self.clouds[(n, step)] for n in names]

    def shade(self, d: str, f: np.ndarray, n: str) -> reach.Shade:
        with self._lock:
            m = self.shades.setdefault(d, {})
            existing = m.get(n)
        if existing is not None:
            return existing
        built = reach.Shade(self.tri[n], f)
        with self._lock:
            m = self.shades.setdefault(d, {})
            return m.setdefault(n, built)

    # Measuring. Everything is stored by body name, so a changed body only replaces its own answers.

    def measure(self, book: Mapping[str, Any], old: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        t0 = time.perf_counter()
        gear = {i: t for i, t in book["tools"].items()}
        sig = {i: json.dumps([t["shape"], t["turns"]], sort_keys=True) for i, t in gear.items()}
        if not old or old.get("version") != VERSION:
            old = {"version": VERSION, "fp": {}, "tools": {}, "screws": {}, "reach": {}, "holds": {}, "block": {}}
        same = {n for n, h in self.fp.items() if old["fp"].get(n) == h}
        gone = set(old["fp"]) - set(self.fp)
        new = [n for n in self.names if n not in same]
        screws = {n: s for n, s in old["screws"].items() if n in same and n in self.small}
        fresh = [n for n in self.small if n not in screws]
        for n in fresh:
            s = reach.screw(self.tri[n])
            if s:
                screws[n] = s
        fresh = [n for n in fresh if n in screws]
        stale = {i for i in gear if old["tools"].get(i) != sig[i]}
        room = {n: {i: [{b: m for b, m in w.items() if b in same} for w in v] for i, v in old["reach"].get(n, {}).items() if i in gear and i not in stale} for n in screws}

        def fill(who: List[str], bodies: List[str], which: Dict[str, Any]) -> None:
            if not (who and bodies and which):
                return
            fine, far = (reach.Blocks(self.cloud(bodies, s), side) for s, side in ((reach.FINE, 16.0), (reach.COARSE, 40.0)))
            at = {b: i for i, b in enumerate(bodies)}

            def one(n: str) -> None:
                s = screws[n]
                if self.kind[n] == "nut":  # a tool can come from either side of a nut
                    s = {**s, "length": min(s["length"], 6)}
                r = reach.tool_room(s["at"], s["axis"], s["length"], self.fit(which, s), fine, far, [at[n]] if n in at else [])
                for i, m in r.items():
                    was = room[n].setdefault(i, [{}, {}])
                    for w, x in zip(was, m):
                        w.update({bodies[j]: v for j, v in x.items()})

            with ThreadPoolExecutor() as pool:
                list(pool.map(one, who))

        kept = [n for n in screws if n not in fresh]
        fill(kept, new, {i: t for i, t in gear.items() if i not in stale})
        fill(fresh, self.names, gear)
        fill(kept, self.names, {i: gear[i] for i in stale})
        # what each screw goes through, from the head down
        holds = {n: old["holds"][n] for n in kept if n in old["holds"] and not any(b in gone or b in new for b in old["holds"][n]) and not self.near(n, new)}
        need = [n for n in screws if n not in holds]
        if need:
            for n in need:
                s = screws[n]
                z = np.asarray(s["axis"])
                close = [b for b in self.names if b != n and self.touch(n, b, 2.0) and self.kind[b] not in ("wire",)]
                ring = []
                for b, p in zip(close, self.cloud(close, reach.FINE)):
                    q = p - np.asarray(s["at"])
                    h = q @ z
                    ring.append((b, q, h, np.linalg.norm(q - h[:, None] * z, axis=1)))

                def round_it(wide: float, top: float) -> List[Tuple[float, str]]:
                    """Bodies that go round the screw, so the screw goes through them."""
                    u, v = reach.frame(z)[:2]
                    found = []
                    for b, q, h, r in ring:
                        m = (r < s["shank"] / 2 + wide) & (h < top) & (h > -s["length"] - 1.0)
                        if m.sum() >= 5 and len(np.unique(np.floor((np.arctan2(q[m] @ v, q[m] @ u) + math.pi) / (2 * math.pi) * 8).astype(int) % 8)) >= 5:
                            found.append((-float(h[m].max()), b))
                    return found

                got = round_it(0.8, -0.2)
                if self.kind[n] == "screw" and sum(b not in self.soft for _, b in got) < 2:
                    # The far end is missing. A heat-set insert that nobody drew leaves a hole wider than the screw.
                    got += [x for x in round_it(1.4, -0.3 * s["length"]) if x[1] not in {b for _, b in got}]
                holds[n] = [b for _, b in sorted(got)]
        # what stops each body from sliding out, seen along x, y and z
        block = {d: {a: {b: w for b, w in v.items() if b in same} for a, v in m.items() if a in same} for d, m in old["block"].items() if d in reach.AXES}
        jobs = [(ax, a, b) for ax in "xyz" for a in self.names for b in (self.names if a in new else new) if a != b]
        if jobs:
            f = {ax: reach.frame(reach.AXES["+" + ax]) for ax in "xyz"}
            for ax in "xyz":
                self.shades.setdefault(ax, {})
            todo = [(ax, n) for ax in "xyz" for n in (self.names if len(new) > 40 else sorted({x for j in jobs for x in j[1:] if self.over("xyz".index(ax), *j[1:])}))]
            with ThreadPoolExecutor() as pool:
                list(pool.map(lambda j: self.shade(j[0], f[j[0]], j[1]), todo))
            for ax, a, b in jobs:
                k = "xyz".index(ax)
                if self.over(k, a, b):
                    for sign, up in (("+", True), ("-", False)):
                        wide = reach.catches(self.shade(ax, f[ax], a), self.shade(ax, f[ax], b), up)
                        if wide:
                            block.setdefault(sign + ax, {}).setdefault(a, {})[b] = wide
        self.data = {"kept": dict(list((old.get("kept") or {}).items())[-20000:]), "version": VERSION, "fp": self.fp, "tools": sig, "screws": screws, "reach": room, "holds": holds, "block": block, "tilted": {} if new or gone else old.get("tilted", {})}
        self.took = time.perf_counter() - t0
        return self.data

    @staticmethod
    def fit(which: Mapping[str, Any], s: Mapping[str, Any]) -> Dict[str, Any]:
        """Sockets are as wide as the nut they turn."""
        return {i: ({**t, "shape": [{**r, "dia": r["dia"] or s["head"] * 1.35} if r["dia"] == 0 else r for r in t["shape"]]} if t.get("fit") else t) for i, t in which.items()}

    def over(self, k: int, a: str, b: str) -> bool:
        i = [j for j in range(3) if j != k]
        (al, ah), (bl, bh) = self.box[a], self.box[b]
        return bool((al[i] < bh[i]).all() and (bl[i] < ah[i]).all())

    def touch(self, a: str, b: str, gap: float) -> bool:
        (al, ah), (bl, bh) = self.box[a], self.box[b]
        return bool((al - gap < bh).all() and (bl - gap < ah).all())

    def near(self, n: str, others: Iterable[str]) -> bool:
        return any(self.touch(n, b, 2.0) for b in others if b in self.box)

    def blockers(self, bodies: Sequence[str], d: Sequence[float]) -> Dict[str, float]:
        """Bodies that stop these ones from leaving in a direction, and how wide each catch is in mm, whatever is installed."""
        key = next((k for k, v in reach.AXES.items() if np.allclose(np.asarray(d, float) / np.linalg.norm(d), v, atol=1e-3)), None)
        inside = set(bodies)
        if key is None:
            key = "d" + ",".join(f"{x:.3f}" for x in np.asarray(d, float) / np.linalg.norm(d))
            m = self.data.setdefault("tilted", {}).setdefault(key, {})
            f = reach.frame(d)
            for a in bodies:
                if a not in m:
                    sa = self.shade(key, f, a)
                    m[a] = {b: w for b in self.names if b != a and (w := reach.catches(sa, self.shade(key, f, b), True))}
        m = (self.data["block"] if key in reach.AXES else self.data["tilted"]).get(key, {})
        out: Dict[str, float] = {}
        for a in bodies:
            for b, w in m.get(a, {}).items():
                if b not in inside and b not in self.soft:
                    out[b] = max(w, out.get(b, 0.0))
        return out

    def pick(self, names: Any, groups: Mapping[str, Sequence[str]]) -> Tuple[List[str], List[str]]:
        """Bodies for a list of units, bodies or groups, and the names that matched nothing."""
        out: Dict[str, None] = {}
        lost = []
        for p in names if isinstance(names, list) else [names] if names else []:
            p = str(p)
            hit = [b for u, bs in self.units.items() if fnmatch.fnmatchcase(u, p) for b in bs] or [b for b in self.names if fnmatch.fnmatchcase(b, p)] or [b for u in groups.get(p, ()) for b in self.units.get(u, [])] or [b for u in groups.get(p, ()) for b in self.names if b == u]
            if not hit:
                lost.append(p)
            out.update(dict.fromkeys(hit))
        return list(out), lost

    def unit_names(self, bodies: Iterable[str]) -> List[str]:
        return list(dict.fromkeys(self.unit[b] for b in bodies))


# --- The plan -------------------------------------------------------------------------------------------------------

def read(root: Path) -> Tuple[Dict[str, Any], List[str]]:
    p = Path(root) / FILE
    if not p.is_file():
        return {}, []
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
        return {}, [f"{FILE} can't be read: {str(e).splitlines()[0]}"]
    if not isinstance(d, dict) or not isinstance(d.get("steps", []), list):
        return {}, [f"{FILE} needs a list of steps"]
    return clean(d)


def _text(v: Any, n: int = 600) -> str:
    return str(v)[:n] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def _names(v: Any) -> List[str]:
    return [str(x) for x in (v if isinstance(v, list) else [v] if isinstance(v, str) else []) if isinstance(x, (str, int, float))]


def _vec(v: Any) -> Optional[List[float]]:
    if isinstance(v, str) and v in reach.AXES:
        return [float(x) for x in reach.AXES[v]]
    ok = isinstance(v, list) and len(v) == 3 and all(type(x) in (int, float) and math.isfinite(x) for x in v) and any(v)
    return [float(x) for x in v] if ok else None


def clean(d: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """The plan with only what is understood. The rest is named."""
    bad: List[str] = []
    seen: Set[str] = set()
    steps = []
    if d.get("steps") and not isinstance(d["steps"], list):
        bad.append("steps should be a list")
    for i, s in enumerate(d["steps"] if isinstance(d.get("steps"), list) else []):
        if not isinstance(s, dict):
            bad.append(f"Step {i + 1} should be a block with a title")
            continue
        sid = _text(s.get("id"), 60) or f"step-{i + 1}"
        while sid in seen:
            sid += "-2"
        seen.add(sid)
        v = _vec(s.get("from")) if s.get("from") is not None else None
        if s.get("from") is not None and v is None:
            bad.append(f"{sid}: from needs three numbers, or +x, -x, +y, -y, +z or -z")
        way = [_vec(q) for q in s.get("path")] if isinstance(s.get("path"), list) and s.get("path") else []
        if any(q is None for q in way):
            bad.append(f"{sid}: path needs moves of three numbers each")
            way = []
        do = []
        for a in s.get("do") if isinstance(s.get("do"), list) else []:
            if isinstance(a, dict) and a.get("what") in WHAT:
                do.append({"what": a["what"], "harness": _text(a.get("harness"), 60), "end": _text(a.get("end"), 1), "note": _text(a.get("note")), "at": _vec(a.get("at")), "parts": _names(a.get("parts"))})
            else:
                bad.append(f"{sid}: do needs a what from {', '.join(WHAT)}")
        thread = _text(s.get("thread"), 20)
        if thread and thread not in THREADS:
            bad.append(f"{sid}: thread is metal, insert or plastic")
        steps.append({"id": sid, "title": _text(s.get("title"), 140) or sid, "stage": _text(s.get("stage"), 60), "place": _names(s.get("place")), "screws": _names(s.get("screws")), "from": v, "path": way, "tool": _text(s.get("tool"), 60), "thread": thread if thread in THREADS else "", "after": _names(s.get("after")), "do": do, "wires": _names(s.get("wires")), "bench": _text(s.get("bench"), 40), "joins": _names(s.get("joins")), "note": _text(s.get("note"), 1200), "why": _text(s.get("why"))})
    style = _text(d.get("style"), 20) or "power"
    if style not in tools.STYLES:
        bad.append(f"style is one of {', '.join(tools.STYLES)}")
        style = "power"
    return {"model": _text(d.get("model"), 300), "title": _text(d.get("title"), 140), "style": style, "kinds": d.get("kinds") if isinstance(d.get("kinds"), dict) else {}, "steps": steps}, bad


# --- Checking a plan ------------------------------------------------------------------------------------------------

class Check:
    def __init__(self, model: Model, book: Mapping[str, Any], groups: Mapping[str, Sequence[str]], wires: Optional[Mapping[str, Any]] = None) -> None:
        self.m, self.book, self.groups, self.wires = model, book, groups, wires or {}
        self.memo: Dict[Any, Any] = {}

    def once(self, what: str, bodies: Iterable[str], rest: Any, work: Any) -> Any:
        """Work something out once and keep the answer on disk, until one of these bodies changes."""
        key = hashlib.sha256(json.dumps([what, sorted(self.m.fp[b] for b in bodies), rest]).encode()).hexdigest()[:20]
        with self.m._lock:
            kept = self.m.data.setdefault("kept", {})
            if key in kept:
                return kept[key]
        val = work()
        with self.m._lock:
            kept = self.m.data.setdefault("kept", {})
            kept[key] = val
            return val

    # one screw

    def candidates(self, body: str, style: str) -> List[str]:
        k = (self.m.kind[body], style)
        if k not in self.memo:
            nut = k[0] == "nut"
            drive = [i for i, t in self.book["tools"].items() if (t["kind"] == "nut") == nut and t["kind"] != "heat"]
            self.memo[k] = [] if k[0] in ("press", "insert") else tools.rank(self.book, style, drive)
        return self.memo[k]

    def fits(self, body: str, tool: str, there: Set[str], seated: bool = False) -> Optional[int]:
        t = self.book["tools"][tool]
        room = self.m.data["reach"].get(body, {}).get(tool, [{}, {}])[1 if seated else 0]
        return reach.way((v for b, v in room.items() if b in there and b not in self.m.aside), t["turns"], t["swing"])

    def to_move(self, body: str, tool: str, there: Set[str], seated: bool) -> List[str]:
        """Carriages that have to be slid along their rail before this tool fits."""
        k = self.fits(body, tool, there, seated)
        room = self.m.data["reach"].get(body, {}).get(tool, [{}, {}])[1 if seated else 0]
        hit = {self.m.unit[b] for b, v in room.items() if k is not None and v >> k & 1 and b in there and self.m.kind[b] == "slide"}
        return [b for b in self.m.names if self.m.unit[b] in hit and self.m.kind[b] == "slide"]

    def choose(self, body: str, style: str, there: Set[str], thread: str) -> Tuple[Optional[str], bool]:
        """The best tool, and whether it only fits once the screw is nearly in."""
        for seated in (False, True):
            for t in self.candidates(body, style):
                if self.enough(body, t, thread) and self.fits(body, t, there, seated) is not None:
                    return t, seated
        return None, False

    def in_way(self, body: str, tool: str, there: Set[str]) -> List[str]:
        """The fewest bodies that would have to be absent for this tool."""
        t = self.book["tools"][tool]
        room = {b: v for b, v in self.m.data["reach"].get(body, {}).get(tool, [{}, {}])[0].items() if b in there and b not in self.m.aside}
        n, w = t["turns"], max(1, math.ceil(t["swing"] * t["turns"] / 360))
        best: Optional[List[str]] = None
        for k in range(n):
            arc = sum(1 << ((k + j) % n) for j in range(w))
            hit = [b for b, v in room.items() if v & arc]
            if best is None or len(self.m.unit_names(hit)) < len(self.m.unit_names(best)):
                best = hit
        return best or []

    def torque(self, body: str, thread: str) -> Dict[str, Any]:
        s = self.m.data["screws"][body]
        return assembleability.recommend_fastener_torque(s["size"], THREADS.get(thread, "machine_metal"))

    def _lack(self, body: str, t: str, who: Sequence[str]) -> List[Any]:
        s = self.m.data["screws"][body]
        at, z = np.asarray(s["at"]), np.asarray(s["axis"])
        pts = [np.zeros((0, 3), np.float32)]
        for step, close in ((reach.FINE, True), (reach.COARSE, False)):
            for c in self.m.cloud(who, step):
                q = c - at
                h = q @ z
                d = np.linalg.norm(q - h[:, None] * z, axis=1)
                pts.append(c[(h > 0) & (h < 480) & ((d < 14) if close else (d >= 14) & (d < 340))])
        return list(reach.lack(at, z, s["length"], self.m.fit({t: self.book["tools"][t]}, s)[t], np.concatenate(pts)))

    # one part

    def axes_of(self, bodies: Sequence[str], screws: Sequence[str]) -> List[List[float]]:
        """Directions worth trying for these bodies: along this step's screws, then along every screw in them. Tilted parts move along their own axes."""
        own = set(bodies)
        out: List[List[float]] = []
        for n in [*screws, *(k for k, h in self.m.data["holds"].items() if k in own or own & set(h))]:
            a = self.m.data["screws"].get(n, {}).get("axis")
            if a and not any(abs(float(np.dot(a, w))) > 0.999 for w in out):
                out.append(a)
        return out[:6]

    def sides(self, bodies: Sequence[str], there: Set[str], screws: Sequence[str], want: Optional[Sequence[float]]) -> Dict[str, Any]:
        """The side these bodies come in from, and what is in the way."""
        if want:
            hit = {b: w for b, w in self.m.blockers(bodies, want).items() if b in there}
            return {"from": list(want), "by": sorted(hit), "wide": max(hit.values(), default=0.0), "given": True}
        ways: List[List[float]] = []
        for a in self.axes_of(bodies, screws):  # a part usually comes in from where its screws go in
            ways.append(a)
        flat = [a for a in ways if max(map(abs, a)) > 0.999]
        order = flat + [list(map(float, v)) for v in (reach.AXES["+z"], reach.AXES["+x"], reach.AXES["-x"], reach.AXES["+y"], reach.AXES["-y"], reach.AXES["-z"])] + [a for a in ways if a not in flat]
        order += [[-x for x in a] for a in ways if a not in flat]
        best: Optional[Tuple[List[float], Dict[str, float]]] = None
        for v in order:
            hit = {b: w for b, w in self.m.blockers(bodies, v).items() if b in there}
            if best is None or max(hit.values(), default=0) < max(best[1].values(), default=0):
                best = (v, hit)
            if not hit:
                break
        assert best is not None
        return {"from": best[0], "by": sorted(best[1]), "wide": max(best[1].values(), default=0.0), "given": False}

    def corner(self, bodies: Sequence[str], there: Set[str], screws: Sequence[str], given: Sequence[Sequence[float]]) -> Optional[List[List[float]]]:
        """Moves that take a part out round a corner: a short one, then all the way. None if there is no such pair, or the given ones hit something."""
        solid = {b for b in there if b not in self.m.soft}
        return self.once("corner3", solid | set(bodies), [sorted(self.m.fp[b] for b in bodies), list(given)], lambda: self._corner(bodies, solid, screws, given))

    def _corner(self, bodies: Sequence[str], there: Set[str], screws: Sequence[str], given: Sequence[Sequence[float]]) -> Optional[List[List[float]]]:
        a = np.concatenate([self.m.tri[b] for b in bodies])
        lo, hi = a.reshape(-1, 3).min(axis=0), a.reshape(-1, 3).max(axis=0)
        rest = {b: self.m.tri[b] for b in there if b not in bodies and b not in self.m.soft}
        if given:
            at = np.zeros(3)
            for i, v in enumerate(given):
                n = float(np.linalg.norm(v))
                hit, _ = reach.slide(a, rest, at, v, 1500.0 if i == len(given) - 1 else n)
                if hit:
                    return None
                at = at + np.asarray(v, float)
            return [list(v) for v in given]
        dirs = [np.asarray(v, float) for v in reach.AXES.values()]
        for v in self.axes_of(bodies, screws):
            for w in (np.asarray(v, float), -np.asarray(v, float)):
                if not any(np.allclose(w, q, atol=1e-2) for q in dirs):
                    dirs.append(w)
        near = {b: t for b, t in rest.items() if (self.m.box[b][0] < hi + 120).all() and (self.m.box[b][1] > lo - 120).all()}
        for d in dirs:
            for step in (3.0, 5.0, 8.0, 15.0, 25.0, 35.0, 50.0, 75.0, 110.0):  # a short move first, then out to the side
                if reach.slide(a, near, (0, 0, 0), d, step)[0]:
                    break
                for e in dirs:
                    if abs(float(d @ e)) < 0.9 and not reach.slide(a, near, d * step, e, 1500.0)[0] and not reach.slide(a, rest, d * step, e, 1500.0)[0]:
                        return [[round(float(x), 1) for x in d * step], [round(float(x), 3) for x in e]]
        return None

    def robot(self, bodies: Sequence[str], by: Sequence[str], d: Sequence[float]) -> str:
        """Why a robot can't place this, or nothing. An estimate from size and flat faces."""
        if any(b in self.m.soft for b in bodies):
            return "wires or belts hang from it"
        if by:
            return "it doesn't slide straight in"
        return self.once("grip", bodies, [round(float(x), 2) for x in d], lambda: self._grip(bodies, d))

    def _grip(self, bodies: Sequence[str], d: Sequence[float]) -> str:
        v = np.concatenate([self.m.tri[b] for b in bodies])
        f = reach.frame(d)
        p = v.reshape(-1, 3) @ f.T
        span = p.max(axis=0) - p.min(axis=0)
        q = v @ f.T
        n = np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0])
        a = np.linalg.norm(n, axis=1) / 2
        up = n[:, 2] / 2 > 0.99 * a
        h = np.round(q[:, 0, 2])
        area = max((float(a[up & (h == z)].sum()) for z in np.unique(h[up])), default=0.0)
        return "" if min(span[0], span[1]) <= GRIP or area >= SUCK else "nothing to grip and no flat spot for suction"

    def apart(self, bodies: Sequence[str], there: Set[str], screws: Sequence[str]) -> List[Dict[str, Any]]:
        """Several parts in one step: the order and side each goes in, if they don't all fit as one. Empty if together is fine or it doesn't help."""
        hard = [b for b in bodies if b not in self.m.soft]
        key = ("apart", tuple(bodies), frozenset(there))
        if key in self.memo:
            return self.memo[key]
        left = {u: [b for b in hard if self.m.unit[b] == u] for u in self.m.unit_names(hard)}
        out: List[Dict[str, Any]] = []
        while left:
            for u, bs, bend in [(u, bs, x) for x in (False, True) for u, bs in left.items()]:  # straight ways first: they are quick to check
                rest = there | {b for v, x in left.items() if v != u for b in x}
                own = [n for n in screws if set(self.m.data["holds"].get(n, [])) & set(bs)]
                mv = self.sides(bs, rest, own, None)
                way = self.corner(bs, rest, own, []) if mv["by"] and bend else None
                if not mv["by"] or way:
                    out.append({"unit": u, "bodies": bs, "from": way[-1] if way else mv["from"], "path": way or []})
                    del left[u]
                    break
            else:
                out = []
                break
        self.memo[key] = out[::-1]
        return self.memo[key]

    # the whole plan

    def run(self, plan: Mapping[str, Any], style: Optional[str] = None, detail: bool = True) -> Dict[str, Any]:
        t0 = time.perf_counter()
        style = style if style in tools.STYLES else plan.get("style") or "power"
        order = tools.STYLES[style]["order"]
        spots: Dict[str, Set[str]] = {"": set()}  # what stands on each bench. The empty name is the main build
        used_up: Set[str] = set()
        out, issues = [], []
        ids = {s["id"]: i for i, s in enumerate(plan.get("steps") or [])}

        def say(step: str, level: str, kind: str, text: str, bodies: Iterable[str] = (), **more: Any) -> None:
            issues.append({"step": step, "level": level, "kind": kind, "text": text, "bodies": list(bodies)[:60], **more})

        for i, s in enumerate(plan.get("steps") or []):
            put, lost = self.m.pick(s["place"], self.groups)
            there = spots.setdefault(s["bench"], set())
            if s["bench"] in used_up:
                say(s["id"], "fail", "bench", f"{s['bench']} was already joined in an earlier step")
            joined: List[str] = []
            for j in s["joins"]:
                if j == s["bench"] or not spots.get(j):
                    say(s["id"], "fail", "bench", f"There is no bench build called {j} yet")
                    continue
                joined += [b for b in self.m.names if b in spots[j]]
                spots[j] = set()
                used_up.add(j)
            scr, lost2 = self.m.pick(s["screws"], self.groups)
            told = lambda names, most=3: ", ".join(plain(n) for n in names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")  # noqa: E731
            for x in lost + lost2:
                say(s["id"], "fail", "name", f"Nothing in the model is called {x}")
            put = [b for b in put if b not in scr]
            again = [b for b in put + scr if any(b in x for x in spots.values())]
            if again:
                say(s["id"], "warn", "twice", f"Already in an earlier step: {told(self.m.unit_names(again))}", again)
            put = joined + [b for b in put if b not in again and b not in joined]
            scr = [b for b in scr if b not in again and b in self.m.data["screws"]]
            for a in s["after"]:
                if a not in ids:
                    say(s["id"], "warn", "after", f"There is no step called {a}")
                elif ids[a] > i:
                    say(s["id"], "fail", "after", f"Has to come after “{plan['steps'][ids[a]]['title']}”")
            row: Dict[str, Any] = {k: s[k] for k in ("id", "title", "stage", "note", "why", "do", "thread")}
            row["bodies"] = put
            row["units"] = [f"the {j} build" for j in s["joins"]] + self.m.unit_names([b for b in put if b not in joined])
            row.update(bench=s["bench"], joins=s["joins"])
            hard = [b for b in put if b not in self.m.soft]
            move = {"from": [0.0, 0.0, 1.0], "by": [], "wide": 0.0, "given": False}
            if len(row["units"]) > 1 and not s["joins"] and not s["from"] and not s["path"]:
                row["each"] = self.apart(put, there, scr)
            if hard and not row.get("each"):
                move = self.sides(hard, there, scr, s["from"])
                if s["path"] or (move["by"] and not move["given"] and detail):
                    # each piece may take its own way in, so a step that places several is tried piece by piece
                    way = self.corner(hard, there, scr, s["path"])
                    if way:
                        move = {"from": way[-1], "by": [], "wide": 0.0, "given": bool(s["path"])}
                        row["path"] = way
                    elif s["path"]:
                        say(s["id"], "fail", "stuck", f"{plain(row['units'][0])} hits something on the path given", hard)
                if move["by"]:
                    who = self.m.unit_names(move["by"])
                    lip = move["wide"] <= LIP
                    what = plain(row["units"][0])
                    what = what[:1].upper() + what[1:]
                    way = "from there" if move["given"] else "whichever straight way it goes in"
                    text = f"{what} catches on a lip about {move['wide']:g} mm wide {way}. It may go in tilted" if lip else f"{what} can’t go in {'from there' if move['given'] else 'straight from any side'}. The overlap is {move['wide']:g} mm wide"
                    say(s["id"], "warn" if lip else "fail", "tight" if lip else "stuck", f"{text}. In the way: {told(who)}", move["by"], units=who, wide=move["wide"])
            row.update(from_=move["from"], by=move["by"], wide=move["wide"])
            row["robot"] = next((w for w in ([self.robot(e["bodies"], [], e["from"]) for e in row["each"]] if row.get("each") else [self.robot(put, move["by"], move["from"])]) if w), "") if put else ""
            there |= set(put)
            # screws, once everything this step places is in
            best: Dict[str, Optional[str]] = {}
            late: Dict[str, bool] = {}
            for b in scr:
                best[b], late[b] = self.choose(b, style, there, s["thread"])
            turned = [b for b in scr if self.candidates(b, style)]
            one = None
            if s["tool"] in self.book["tools"]:
                one = s["tool"]
            elif s["tool"]:
                say(s["id"], "warn", "tool", f"There is no tool called {s['tool']}")
            elif turned and all(best[b] and not late[b] for b in turned) and len({best[b] for b in turned}) > 1:
                worst = max(self.level(best[b], order) for b in turned)  # one tool for the whole step, if it is no worse
                one = next((t for t in self.candidates(turned[0], style) if self.level(t, order) <= worst and all(t in self.candidates(b, style) and self.enough(b, t, s["thread"]) and self.fits(b, t, there) is not None for b in turned)), None)
            rows = []
            stuck, tight = [], []
            soon: Dict[Tuple[str, ...], List[str]] = {}
            for b in scr:
                g = self.m.data["screws"][b]
                holds = [h for h in self.m.data["holds"].get(b, []) if h not in self.m.soft and self.m.kind[h] not in ("nut", "insert")]
                early = [h for h in holds if h not in there and h not in scr and self.m.kind[h] != "slide"]
                kind = self.m.kind[b]
                pick = one if one and b in turned and self.fits(b, one, there) is not None else best[b]
                if one and s["tool"] and b in turned and pick != one:
                    say(s["id"], "warn", "tool", f"{self.book['tools'][one]['label']} doesn't reach {plain(b)}", [b])
                q = self.torque(b, s["thread"])
                r = {"body": b, "kind": kind, **{k: g.get(k) for k in ("at", "axis", "length", "head", "size", "tall", "style", "headless")}, "tool": pick, "turn": self.fits(b, pick, there, late[b] and pick == best[b]) if pick else None, "late": late[b] and pick == best[b], "move": self.to_move(b, pick, there, late[b] and pick == best[b]) if pick else [], "bit": q["drive_bit"] if kind == "screw" else "", "torque": q["torque_nm"] if kind == "screw" and not g["headless"] else None, "holds": self.m.unit_names(holds)}
                if detail:
                    r["ways"], r["no"] = {}, {}
                    for t, x in self.book["tools"].items():
                        if t in self.m.data["reach"].get(b, {}) and (x["kind"] == "nut") == (kind == "nut") and x["kind"] != "heat" and kind in ("screw", "nut"):
                            w = self.fits(b, t, there) if self.enough(b, t, s["thread"]) else None
                            if w is not None:
                                r["ways"][t] = w
                            else:
                                r["no"][t] = self.m.unit_names(self.in_way(b, t, there))[:2] if self.enough(b, t, s["thread"]) else ["torque"]
                if early:
                    soon.setdefault(tuple(self.m.unit_names(early)), []).append(b)
                if b in turned and not pick and kind == "nut" and set(self.in_way(b, "open_wrench", there)) & set(self.m.data["holds"].get(b, [])):
                    r["held"] = True  # it sits in a pocket that keeps it from turning
                elif b in turned and not pick:
                    stuck.append(b)
                elif r["late"]:
                    tight.append(b)
                rows.append(r)
            shut: Tuple[List[str], List[str]] = ([], [])
            for who, bs in self.by_blocker(stuck, there, style, detail and style != "robot").items():
                n = lambda q: f"{len(q)} {'screw' if len(q) == 1 else 'screws'}"  # noqa: E731
                short, solid, t = min(self.nearly(b, there, style) for b in bs) if detail and style != "robot" else (0.0, True, "")
                if solid or not t:
                    shut[0].extend(bs)
                    shut[1].extend(u for u in who if u not in shut[1])
                else:
                    say(s["id"], "fail", "reach", f"No tool reaches {n(bs)}. The closest is {self.book['tools'][t]['label']}, which needs {short:g} mm more room next to {told(who)}", bs, units=list(who), short=short, tool=t)
            if shut[0]:
                one1 = len(shut[0]) == 1
                say(s["id"], "note" if style == "robot" else "fail", "reach", f"{'A robot can’t reach' if style == 'robot' else 'No tool reaches'} {n(shut[0])}. {told(shut[1])} {'is' if len(shut[1]) == 1 else 'are'} right in front of {'it' if one1 else 'them'}" if shut[1] else f"No tool fits {n(shut[0])}", shut[0], units=shut[1])
            for who, bs in soon.items():
                say(s["id"], "warn", "early", f"{plain(bs[0]) if len(bs) == 1 else f'{len(bs)} screws'} {'goes' if len(bs) == 1 else 'go'} in before {told(who, 2)} is there", bs)
            if tight:
                say(s["id"], "warn", "start", f"{len(tight)} {'screw has' if len(tight) == 1 else 'screws have'} room for the tool to finish, but not to start", tight)
            there |= set(scr)
            row["screws"] = rows
            row["wires"] = [self.pull(w, there) for w in s["wires"]]
            for w in row["wires"]:
                for b in w.get("bodies", []):
                    there.add(b)
                for x in w.get("issues", []):
                    say(s["id"], x["level"], "wire", x["text"], w.get("bodies", []))
            row["robot_ok"] = not row["robot"] and not row["wires"] and not s["do"] and all(any(self.book["tools"][t]["kind"] == "robot" for t in r.get("ways", {})) or r["kind"] in ("press",) for r in rows) if detail else None
            out.append(row)
        for j, x in spots.items():
            if j and x:
                say("", "fail", "bench", f"{j} is built on the bench but never joins the rest", x)
        there = set().union(*spots.values())
        left = [b for b in self.m.names if b not in there]
        if left and out:
            by = self.m.unit_names(left)
            say("", "warn", "left", f"{len(by)} {'item is' if len(by) == 1 else 'items are'} not in any step: {', '.join(plain(n) for n in by[:4])}{' and more' if len(by) > 4 else ''}", left)
        used = [r["tool"] for x in out for r in x["screws"] if r["tool"]]
        swaps = sum(1 for a, b in zip(used, used[1:]) if a != b)
        need = [r for x in out for r in x["screws"] if r["kind"] in ("screw", "nut")]
        res = {
            "style": style, "steps": out, "issues": issues, "left": self.m.unit_names(left),
            "count": {"steps": len(out), "screws": len(need), "reached": sum(1 for r in need if r["tool"] or r.get("held")), "swaps": swaps, "tools": len(set(used)), "first": sum(1 for r in need if r["tool"] and self.level(r["tool"], order) == 0), "robot": sum(1 for x in out if x["robot_ok"]), "fail": sum(1 for x in issues if x["level"] == "fail")},
            "ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        return res

    def level(self, tool: Optional[str], order: Sequence[str]) -> int:
        if tool is None:
            return 99
        t = self.book["tools"][tool]
        k = "shop" if "shop" in order and t["level"] == "industrial" else t["kind"]
        n = order.index(k) if k in order else (0 if t["kind"] == "nut" else 9)
        return 1 if n == 1 and order[0] == "power" else n

    def enough(self, body: str, tool: str, thread: str) -> bool:
        s = self.m.data["screws"][body]
        return s["headless"] or self.torque(body, thread)["torque_nm"] <= self.book["tools"][tool]["torque"]

    def by_blocker(self, bodies: Sequence[str], there: Set[str], style: str, detail: bool = True) -> Dict[Tuple[str, ...], List[str]]:
        out: Dict[Tuple[str, ...], List[str]] = {}
        for b in bodies:
            t = self.nearly(b, there, style)[2] if detail else next(iter(self.candidates(b, style)), "")
            who = sorted((u for u in self.m.unit_names(self.in_way(b, t, there)) if u not in self.m.small), key=lambda u: -len(self.m.units[u])) if t else []
            out.setdefault(tuple(who[:1]), []).append(b)
        return out

    def nearly(self, body: str, there: Set[str], style: str) -> Tuple[float, bool, str]:
        """The room the closest tool still needs in mm, whether it runs straight into something, and which tool."""
        s = self.m.data["screws"][body]
        best = (math.inf, False, "")
        for t in self.candidates(body, style):
            if not self.enough(body, t, ""):
                continue
            room = self.m.data["reach"].get(body, {}).get(t, [{}, {}])[0]
            who = tuple(sorted(b for b in room if b in there and b not in self.m.aside))
            got = self.once("lack", [body, *who], [s["at"], self.book["tools"][t]["shape"]], lambda t=t, who=who: self._lack(body, t, who))
            if got[0] < best[0]:
                best = (got[0], got[1], t)
        return best

    # wires

    def pull(self, hid: str, there: Set[str]) -> Dict[str, Any]:
        """Can this harness be pulled along its route with its plugs on, or does one end get crimped afterwards?"""
        h = self.wires.get(hid)
        if not h:
            return {"id": hid, "bodies": [], "issues": [{"level": "warn", "text": f"There is no harness called {hid}"}]}
        bodies = [b for b in h.get("bodies", []) if b in self.m.tri]
        out: Dict[str, Any] = {"id": hid, "bodies": bodies, "path": [], "gates": [], "plugs": h.get("plugs", {}), "issues": [], "order": []}
        if not bodies:
            out["issues"].append({"level": "note", "text": f"{hid} isn't drawn in the model, so its route can't be checked"})
            return out
        near_all: List[str] = []
        for b in bodies:
            line = np.asarray(self.once("line", [b], 0, lambda b=b: np.round(reach.centerline(self.m.tri[b]), 2).tolist()))
            out["path"].append([[round(float(x), 1) for x in p] for p in line[:: max(1, len(line) // 60)]])
            for n in self.m.tri:  # what the route bends around, there yet or not
                if n not in self.m.soft and n not in near_all and (self.m.box[n][0] - ROUND_MM < line.max(axis=0)).all() and (line.min(axis=0) < self.m.box[n][1] + ROUND_MM).all():
                    if self.once("round", [b, n], 0, lambda b=b, n=n, line=line: self._beside(line, n)):
                        near_all.append(n)
            tight = None
            for k in range(1, len(line) - 1):
                p, d = line[k], line[k + 1] - line[k - 1]
                if np.linalg.norm(d) < 1e-6:
                    continue
                near = [n for n in there if n not in self.m.soft and (self.m.box[n][0] - 45 < p).all() and (p < self.m.box[n][1] + 45).all()]
                g = self.once("gate", [b, *near], k, lambda p=p, d=d, near=near: self._gate(p, d, near))
                g = None if g is None else np.asarray(g)
                if g is not None and (tight is None or np.median(g) < np.median(tight[1])):
                    tight = (p, g)
            if tight is not None:
                size = 2 * float(np.percentile(tight[1], 25))
                fits = {e: reach.passes(tight[1], *pl["size"]) for e, pl in out["plugs"].items() if pl.get("size")}
                out["gates"].append({"at": [round(float(x), 1) for x in tight[0]], "wide": round(size, 1), "body": b, "fits": fits})
        out["round"] = [n for n in near_all if float((self.m.box[n][1] - self.m.box[n][0]).max()) > 25]  # screws only add clutter
        plugs = out["plugs"]
        ok = {e: all(g["fits"].get(e, True) for g in out["gates"]) for e in ("a", "b")}
        name = lambda e: plugs.get(e, {}).get("label") or f"end {e}"  # noqa: E731
        if not out["gates"]:
            out["order"] = ["Crimp both ends on the bench", "Lay it along its route", "Plug in both ends"]
            out["bare"] = ""
        else:
            small = min(out["gates"], key=lambda g: g["wide"])["wide"]
            if not any(pl.get("size") for pl in plugs.values()):
                out["issues"].append({"level": "note", "text": f"{hid} runs through a {small:g} mm opening. Its plugs have no size yet, so say which connectors it uses"})
                out["bare"] = ""
            elif ok["a"] or ok["b"]:
                e = "b" if ok["b"] else "a"
                out["order"] = ["Crimp both ends on the bench", f"Pull it through, {name(e)} first", "Plug in both ends"]
                out["bare"] = ""
            else:
                e = "b" if (plugs.get("b", {}).get("size") or [0])[0] >= (plugs.get("a", {}).get("size") or [0])[0] else "a"
                o = "a" if e == "b" else "b"
                out["order"] = [f"Crimp {name(o)} on the bench", f"Pull the bare end through the {small:g} mm opening", f"Crimp {name(e)} in place", "Plug in both ends"]
                out["bare"] = e
                out["issues"].append({"level": "note", "text": f"{hid}: neither plug fits the {small:g} mm opening, so {name(e)} is crimped after pulling"})
        return out

    def _beside(self, line: np.ndarray, n: str) -> bool:
        c = self.m.cloud([n], reach.FINE)[0]
        c = c[(c > line.min(axis=0) - ROUND_MM).all(axis=1) & (c < line.max(axis=0) + ROUND_MM).all(axis=1)]
        return bool(len(c)) and any(((c - p) ** 2).sum(axis=1).min() < ROUND_MM**2 for p in line)

    def _gate(self, p: np.ndarray, d: np.ndarray, near: Sequence[str]) -> Optional[List[float]]:
        q = [c[(np.abs(c - p) < 46).all(axis=1)] for c in self.m.cloud(near, reach.FINE)]
        g = reach.gate(p, d, np.concatenate(q)) if q else None
        return None if g is None else np.round(g, 2).tolist()

    # what would be easier

    def ideas(self, plan: Mapping[str, Any], style: Optional[str] = None, most: int = 12) -> List[Dict[str, Any]]:
        """Order changes that let a better tool in or free a stuck part. Each one is tried before it is suggested."""
        now = self.run(plan, style, detail=False)
        style = now["style"]
        order = tools.STYLES[style]["order"]
        where: Dict[str, int] = {}
        spots: Dict[str, Set[str]] = {}
        want: Dict[Tuple[int, int], Set[str]] = {}
        for i, s in enumerate(now["steps"]):
            there = spots.setdefault(s["bench"], set())
            for j in s["joins"]:
                spots.pop(j, None)
            there |= set(s["bodies"])
            where.update({b: i for b in s["bodies"] + [r["body"] for r in s["screws"]] if b not in where or s["joins"]})
            for r in s["screws"]:
                if r["kind"] != "screw" or (r["tool"] and self.level(r["tool"], order) <= (1 if order[0] == "power" else 0)):
                    continue
                own = {self.m.unit[h] for h in self.m.data["holds"].get(r["body"], [])}
                for t in self.candidates(r["body"], style):
                    if self.level(t, order) >= self.level(r["tool"], order) or not self.enough(r["body"], t, ""):
                        continue
                    way = self.in_way(r["body"], t, there)
                    steps = {where[b] for b in way if b in where}
                    if way and len(steps) == 1 and not any(self.m.unit[b] in own for b in way):
                        j = steps.pop()
                        if j < i:
                            want.setdefault((j, i), set()).add(r["body"])  # step j could wait until after i
                        break
            for x in now["issues"]:
                if x["step"] == s["id"] and x["kind"] == "stuck":
                    js = {where[b] for b in x["bodies"] if b in where}
                    if len(js) == 1 and min(js) < i:
                        want.setdefault((min(js), i), set())
            there |= {r["body"] for r in s["screws"]}
        out = []
        for (j, i), bodies in sorted(want.items(), key=lambda kv: -len(kv[1]))[: most * 3]:
            steps = list(plan["steps"])
            a, b = steps[j], steps[i]
            for text, new in ((f"Do “{b['title']}” before “{a['title']}”", steps[:j] + [b] + steps[j:i] + steps[i + 1:]), (f"Do “{a['title']}” after “{b['title']}”", steps[:j] + steps[j + 1:i + 1] + [a] + steps[i + 1:])):
                then = self.run({**plan, "steps": new}, style, detail=False)
                gain = {k: then["count"][k] - now["count"][k] for k in ("fail", "reached", "first", "swaps")}
                early = sum(x["kind"] == "early" for x in then["issues"]) - sum(x["kind"] == "early" for x in now["issues"])
                if gain["fail"] <= 0 and early <= 0 and (gain["fail"] < 0 or gain["reached"] > 0 or gain["first"] > 0) and gain["reached"] >= 0:
                    out.append({"text": text, "order": [s["id"] for s in new], "gain": gain})
                    break
        out.sort(key=lambda o: (o["gain"]["fail"], -o["gain"]["reached"], -o["gain"]["first"], o["gain"]["swaps"]))
        return out[:most]

    # a first draft

    def draft(self, stages: Mapping[str, str], style: str = "power") -> Dict[str, Any]:
        """Take the model apart on paper, outermost first, and turn the order round."""
        m = self.m
        there = set(m.names)
        units = {u: [b for b in bs if m.kind[b] not in ("wire",)] for u, bs in m.units.items() if u not in m.small}
        units = {u: bs for u, bs in units.items() if bs}
        grip: Dict[str, List[str]] = {}  # screws by the parts they go through
        for s in m.small:
            for u in dict.fromkeys(m.unit[h] for h in m.data["holds"].get(s, []) if h not in m.soft):
                if u in units:
                    grip.setdefault(u, []).append(s)
        size = {u: float(np.prod(np.maximum(np.max([m.box[b][1] for b in bs], axis=0) - np.min([m.box[b][0] for b in bs], axis=0), 1.0))) for u, bs in units.items()}
        steps: List[Dict[str, Any]] = []
        last = ""
        base = max((u for u in units if not all(b in m.soft for b in units[u])), key=lambda u: size[u], default="")
        while len(units) > 1:
            best = None
            for u, bs in units.items():
                if u == base:
                    continue
                tight = [s for s in grip.get(u, []) if s in there]
                hard = [b for b in bs if b not in m.soft]
                rest = there - set(bs) - set(tight)
                free = not hard or not self.sides(hard, rest, tight, None)["by"]
                shut = sum(1 for s in tight if m.kind[s] == "screw" and not any(self.fits(s, t, there - {s}) is not None for t in self.candidates(s, style)))
                k = (not free, shut, stages.get(u, "") != last, size[u])
                if best is None or k < best[0]:
                    best = (k, u, tight)
            assert best is not None
            _, u, tight = best
            steps.append({"id": re.sub(r"[^a-z0-9]+", "-", u.lower()).strip("-")[:50], "title": f"Add {plain(u)}", "stage": stages.get(u, ""), "place": [u], "screws": tight})
            there -= set(units.pop(u)) | set(tight)
            last = stages.get(u, "")
        u = next(iter(units), None)
        if u:
            steps.append({"id": "start", "title": f"Start with {plain(u)}", "stage": stages.get(u, ""), "place": [u], "screws": [s for s in grip.get(u, []) if s in there]})
        steps.reverse()
        loose = [s for s in m.small if not any(s in x["screws"] for x in steps)]
        if loose:
            steps.append({"id": "loose-screws", "title": "Screws the checker couldn't place", "stage": "", "place": [], "screws": loose})
        return clean({"style": style, "steps": steps})[0]


def plain(n: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[_]+", " ", re.sub(r"^(Q\d|SCS|Ref|REF)_", "", n))).strip()


# --- Storing and serving --------------------------------------------------------------------------------------------

def _dump(plan: Mapping[str, Any]) -> str:
    keep = {k: v for k, v in plan.items() if k != "steps" and v}
    keep["steps"] = [{k: v for k, v in s.items() if v and not (k == "title" and v == s["id"])} for s in plan["steps"]]
    for s in keep["steps"]:
        if "do" in s:
            s["do"] = [{k: v for k, v in a.items() if v} for a in s["do"]]
    return yaml.safe_dump(keep, sort_keys=False, allow_unicode=True, width=140, default_flow_style=None)


def _patch(text: str, plan: Mapping[str, Any]) -> str:
    """The same file with only the changed steps rewritten, so comments and layout stay. Nothing if that can't be done safely."""
    try:
        top = yaml.compose(text)
        old = clean(yaml.safe_load(text))[0]
        node = next(v for k, v in top.value if k.value == "steps")
        if node.flow_style or len(node.value) != len(old["steps"]):
            return ""
        lines = text.splitlines(keepends=True)
        lines[-1] = lines[-1].rstrip("\n") + "\n"
        starts = []
        for q in node.value:
            i = q.start_mark.line
            while i and lines[i - 1].lstrip().startswith("#"):  # a comment belongs to the step under it
                i -= 1
            starts.append(i)
        last = node.value[-1].end_mark.line + (1 if node.value[-1].end_mark.column else 0)
        cut = {s["id"]: "".join(lines[a:b]) for s, a, b in zip(old["steps"], starts, starts[1:] + [last])}
        was = {s["id"]: s for s in old["steps"]}
        pad = " " * max(0, node.value[0].start_mark.column - 2)
        out = []
        for s in plan["steps"]:
            t = cut.get(s["id"], "")
            if was.get(s["id"]) != s:
                note = "".join(x for x in t.splitlines(keepends=True) if x.lstrip().startswith("#"))
                body = yaml.safe_load(_dump({"steps": [s]}))["steps"]
                t = note + "".join(pad + x + "\n" for x in yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=100000, default_flow_style=True).strip()[1:-1].splitlines() if x).replace(pad + "{", pad + "- {", 1)
            out.append(t)
        new = "".join(lines[: starts[0]]) + "".join(out) + "".join(lines[last:])
        if plan.get("style") != old["style"]:
            new = re.sub(r"(?m)^style:[^#\n]*?(\s*(#.*)?)$", f"style: {plan['style']}\\1", new, count=1) if re.search(r"(?m)^style:", new) else f"style: {plan['style']}\n" + new
        return new if clean(yaml.safe_load(new))[0] == {**old, **plan} else ""
    except (yaml.YAMLError, StopIteration, AttributeError, IndexError, KeyError, TypeError):
        return ""


def _replace_with_retry(src: Path, dst: Path) -> None:
    last_exc: Optional[OSError] = None
    for attempt in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.005 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def save(root: Path, plan: Mapping[str, Any]) -> None:
    p = Path(root) / FILE
    t = p.parent / f".{p.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    text = _patch(p.read_text(encoding="utf-8"), plan) if p.is_file() else ""
    try:
        t.write_text(text or "# The build plan. The format is at the top of env_core/assembly.py in Veriment.\n" + _dump(plan), encoding="utf-8")
        _replace_with_retry(t, p)
    except Exception:
        t.unlink(missing_ok=True)
        raise


_LOCK = threading.Lock()
_EDIT_LOCKS_META = threading.Lock()
_EDIT_LOCKS: Dict[str, threading.Lock] = {}
_MODELS: "OrderedDict[Tuple[str, str], Tuple[Any, Model]]" = OrderedDict()
_MAX_MODELS = 4
_MAX_JOBS = 32


def _edit_lock_for(root: Path) -> threading.Lock:
    key = os.path.normcase(str(Path(root).resolve()))
    with _EDIT_LOCKS_META:
        lk = _EDIT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _EDIT_LOCKS[key] = lk
        return lk


def open_model(scene: Any, stamp: Any, tree: Sequence[Mapping[str, Any]], plan: Mapping[str, Any], book: Mapping[str, Any], live_dir: Path, loose: Sequence[str] = ()) -> Model:
    """The measured model. Kept in memory (bounded LRU) and on disk, so only what changed is measured again."""
    model_tag = str(stamp[0]) if isinstance(stamp, (list, tuple)) and stamp else ""
    tree_sig = json.dumps([[str(p.get("name") or ""), sorted(str(b) for b in (p.get("bodies") or []))] for p in tree], sort_keys=True)
    loose_sig = tuple(sorted(str(x) for x in loose))
    with _LOCK:
        key = (str(live_dir), model_tag)
        sig = (stamp, json.dumps(plan.get("kinds") or {}, sort_keys=True), json.dumps({i: [t["shape"], t["turns"]] for i, t in book["tools"].items()}, sort_keys=True), loose_sig, tree_sig)
        if key in _MODELS and _MODELS[key][0] == sig:
            _MODELS.move_to_end(key)
            _MODELS[key][1].took = 0.0
            return _MODELS[key][1]
        m = Model(scene() if callable(scene) else scene, tree, plan.get("kinds"), loose)
        before = _MODELS.get(key)
        cache = Path(live_dir) / "assembly_room.json"
        old = before[1].data if before else None
        if before:  # points and outlines of bodies that didn't change are still good
            same = {n for n in m.fp if before[1].fp.get(n) == m.fp[n]}
            m.clouds = {k: v for k, v in before[1].clouds.items() if k[0] in same}
            m.shades = {d: {n: v for n, v in s.items() if n in same} for d, s in before[1].shades.items()}
        elif cache.is_file():
            try:
                old = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old = None
        m.measure(book, old if isinstance(old, dict) else None)
        keep(m, live_dir)
        _MODELS[key] = (sig, m)
        _MODELS.move_to_end(key)
        while len(_MODELS) > _MAX_MODELS:
            _MODELS.popitem(last=False)
        return m


def keep(m: Model, live_dir: Path) -> None:
    """Save the measurements atomically, so the next start doesn't repeat them."""
    tmp: Optional[Path] = None
    try:
        Path(live_dir).mkdir(parents=True, exist_ok=True)
        cache = Path(live_dir) / "assembly_room.json"
        with m._lock:
            payload = json.dumps(m.data, separators=(",", ":"))
        tmp = cache.parent / f".{cache.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(payload, encoding="utf-8")
        _replace_with_retry(tmp, cache)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def gear(book: Mapping[str, Any]) -> Dict[str, Any]:
    return {i: {k: t.get(k) for k in ("label", "kind", "torque", "level", "cost", "note", "turns", "swing", "shape", "own", "yours", "fit")} for i, t in book["tools"].items()}


def wires(found: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Harnesses from the project's views, with their wire bodies and the widest plug on each end."""
    out: Dict[str, Any] = {}
    for v in found:
        for h in v.get("links") or [] if v.get("kind") == "harness" else []:
            ends: Dict[str, Any] = {}
            for p in h.get("plugs") or []:
                was = ends.get(p["end"])
                if not was or (p["size"] or [0])[0] > (was["size"] or [0])[0]:
                    ends[p["end"]] = {"label": f"the {p['label']} plug at {p['on']}" if not p["bare"] else f"the {p['on']} end", "size": p["size"], "how": p["how"]}
            out[h["id"]] = {"id": h["id"], "bodies": h.get("parts") or [], "plugs": ends}
    return out


class Project:
    """A project's plan, model and tools, opened together."""

    def __init__(self, root: Path, live_dir: Path, model_id: str = "", plan: Optional[Mapping[str, Any]] = None) -> None:
        from env_core import cad_model, parts_info, user_profile, views, workbench_modes

        self.root, self.live = Path(root).resolve(), Path(live_dir)
        self.plan, self.bad = read(self.root)
        self.exists = bool(self.plan)
        if plan is not None:
            self.plan, self.bad = clean(plan)
        models = cad_model.find_models(self.root)
        want = self.plan.get("model", "").replace("\\", "/")
        own = next((x for x in models if want and x["path"].as_posix().endswith(want)), None)
        self.info = own or next((x for x in models if x["id"] == model_id), models[0] if models else None)
        file = cad_model.scene_path(self.live, self.info["id"]) if self.info else None
        if file is None:
            raise LookupError("The 3D model hasn't been drawn yet. Open the project in the workbench once.")
        st = file.stat()
        tree = workbench_modes.product_tree(self.root, self.info["path"])
        self.book = tools.load(self.root, user_profile.get_veriment_home())
        try:
            cfg = yaml.safe_load((self.root / "system.yaml").read_text(encoding="utf-8")) or {}
            loose = [str(q) for q in ((cfg.get("motion") or {}).get("flexible") or [])]
        except (OSError, yaml.YAMLError, AttributeError):
            loose = []
        self.model = open_model(lambda: json.loads(file.read_text(encoding="utf-8")), [str(file), st.st_mtime_ns, st.st_size], tree, self.plan, self.book, self.live, loose)
        parts_info.describe(self.root, tree, {})
        self.groups: Dict[str, List[str]] = {}
        for q in tree:
            if q.get("group"):
                self.groups.setdefault(q["group"], []).append(q["name"])
        self.stage = {n: q.get("group", "") for q in tree for n in [q["name"], *q["bodies"]]}
        self.check = Check(self.model, self.book, self.groups, wires(views.load(self.root)))

    def result(self, style: str = "") -> Dict[str, Any]:
        """What the Build tab shows. Without a plan it is a draft."""
        plan = self.plan if self.plan.get("steps") else {**self.plan, **self.check.draft(self.stage, self.plan.get("style", "power"))}
        out = self.check.run(plan, style or None)
        out.update(model=self.info["id"], title=plan.get("title", ""), draft=not self.exists, plan=plan, problems=self.bad + self.book["problems"], gear=gear(self.book), kinds=tools.KINDS, styles={k: {"label": v["label"], "note": v["note"]} for k, v in tools.STYLES.items()}, favor=self.book["favor"], avoid=self.book["avoid"], measured=round(self.model.took, 2))
        out["order"] = tools.rank({**self.book, "own": [], "favor": [], "tools": {i: {**t, "own": True} for i, t in self.book["tools"].items()}}, out["style"])  # every tool, best first, whoever owns it
        out["kit"] = {"own": self.book["own"], "favor": self.book["favor"], "usual": [i for i, t in self.book["tools"].items() if t["level"] != "industrial" or t.get("yours")]}
        keep(self.model, self.live)
        if self.exists and out["style"] == (self.plan.get("style") or "power"):
            whatchanged.remember(self.live, (self.root / FILE).read_bytes(), out["count"])
        return out


# Kept so the page can ask again without waiting. One worker per project: asking twice does not measure twice.
_JOBS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()


def ask(root: Path, live_dir: Path, model_id: str, style: str, stamp: Any) -> Dict[str, Any]:
    """The checked plan if it is ready, or that it is being worked out. `stamp` changes when any file it depends on does."""
    key = f"{live_dir}|{model_id}|{style}"
    with _LOCK:
        j = _JOBS.get(key)
        if j and j["stamp"] == stamp and (j["done"] or j["thread"].is_alive()):
            _JOBS.move_to_end(key)
            return j["out"] if j["done"] else {"working": True, "since": j["t"], "last": j.get("last")}
        job: Dict[str, Any] = {"stamp": stamp, "done": False, "out": None, "t": time.time(), "last": None}

        def work() -> None:
            try:
                with waits.on(live_dir, "plan", kind="plan" if (Path(live_dir) / "assembly_room.json").is_file() else "plan_first", size=len(cad_model.measures(live_dir, model_id)) or 100, what=f"{root}|{model_id}"):
                    p = Project(root, live_dir, model_id)
                    first = p.result(style)
                with _LOCK:
                    job["out"] = {**first, "thinking": True}
                    job["done"] = True  # show the check now. Suggestions follow
                try:
                    ideas_list = p.check.ideas(first["plan"], style or None)
                except Exception:  # noqa: BLE001 - never clobber an already-valid check result
                    ideas_list = []
                with _LOCK:
                    job["out"] = {**first, "ideas": ideas_list}
            except LookupError as e:
                with _LOCK:
                    job["out"] = {"error": str(e)}
                    job["done"] = True
            except Exception as e:  # noqa: BLE001 - the page shows the reason
                with _LOCK:
                    job["out"] = {"error": f"The build plan couldn't be checked: {str(e)[:200]}"}
                    job["done"] = True

        job["thread"] = threading.Thread(target=work, daemon=True)
        _JOBS[key] = job
        _JOBS.move_to_end(key)
        while len(_JOBS) > _MAX_JOBS:
            old_k = next((k for k, v in _JOBS.items() if k != key and v.get("done")), None)
            if old_k is None:
                break
            _JOBS.pop(old_k, None)
        job["thread"].start()
    job["thread"].join(0.4)  # when only the order changed the answer is there already
    with _LOCK:
        return job["out"] if job["done"] else {"working": True, "since": job["t"]}


def stamp(root: Path, live_dir: Path) -> List[Any]:
    from env_core import user_profile

    root_p = Path(root)
    live_p = Path(live_dir)
    models_dir = live_p / "models"
    files = [
        root_p / FILE,
        root_p / "system.yaml",
        root_p / "tools.yaml",
        root_p / "parts.yaml",
        user_profile.get_veriment_home() / "tools.yaml",
        *sorted((root_p / "views").glob("*.y*ml")),
        *(sorted(models_dir.glob("*.json")) if models_dir.is_dir() else ()),
        *sorted(live_p.glob("model*")),
        *sorted(live_p.glob("*scene*")),
    ]
    out = []
    for f in files:
        if f.is_file():
            try:
                st = f.stat()
                out.append([str(f), st.st_mtime_ns, st.st_size])
            except OSError:
                continue
    return out


def edit(root: Path, live_dir: Path, body: Mapping[str, Any]) -> Dict[str, Any]:
    """One change from the page: a new order, a step's tool or side, the worker, your tools, or a first plan."""
    what = str(body.get("what") or "")
    if what == "kit":
        from env_core import user_profile

        tools.keep_kit(user_profile.get_veriment_home(), body)
        return {"ok": True}
    with _edit_lock_for(root):
        plan, bad = read(root)
        if bad and what != "draft":
            raise ValueError(bad[0])
        if what == "draft":
            if plan.get("steps"):
                raise ValueError("There is a build plan already")
            p = Project(root, live_dir, str(body.get("model") or ""))
            save(root, {**p.check.draft(p.stage), "model": Path(p.info["path"]).resolve().relative_to(p.root).as_posix()})
            return {"ok": True}
        by = {s["id"]: s for s in plan.get("steps") or []}
        if what == "order":
            order = _names(body.get("order"))
            if sorted(order) != sorted(by):
                raise ValueError("The plan changed in the meantime. Try again")
            plan["steps"] = [by[i] for i in order]
        elif what == "step":
            s = by.get(str(body.get("id")))
            if s is None:
                raise ValueError("That step is not in the plan any more")
            for k, limit in (("tool", 60), ("note", 1200), ("title", 140)):
                if k in body:
                    s[k] = _text(body[k], limit)
            if "from" in body:
                raw_from = body["from"]
                if raw_from in (None, "", []):
                    s["from"], s["path"] = None, []
                else:
                    vec = _vec(raw_from)
                    if vec is None:
                        raise ValueError("Invalid direction vector for 'from'")
                    s["from"], s["path"] = vec, []
        elif what == "style" and body.get("style") in tools.STYLES:
            plan["style"] = body["style"]
        else:
            raise ValueError("That change isn't known")
        save(root, plan)
    return {"ok": True}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-build", description="Check how a design goes together. The plan is assembly.yaml; its format is at the top of env_core/assembly.py.")
    ap.add_argument("cmd", choices=["check", "draft", "ideas", "try", "improve"], help="check the plan, write a first one, list easier orders, test a change without saving it, or apply every order change that helps")
    ap.add_argument("--project", default=".", help="the project folder")
    ap.add_argument("--style", default="", choices=["", *tools.STYLES], help="who is building")
    ap.add_argument("--before", nargs=2, metavar=("STEP", "OTHER"), action="append", default=[], help="try: do STEP before OTHER")
    ap.add_argument("--tool", nargs=2, metavar=("STEP", "TOOL"), action="append", default=[], help="try: use TOOL in STEP")
    ap.add_argument("--write", action="store_true", help="improve: save the better order")
    ap.add_argument("--json", action="store_true", help="print everything as JSON")
    a = ap.parse_args(argv)
    from env_core.live_viewer import resolve_project_live_dir

    root = Path(a.project).resolve()
    try:
        p = Project(root, resolve_project_live_dir(root))
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2
    if a.cmd == "draft":
        if p.plan.get("steps"):
            print(f"{FILE} already has steps", file=sys.stderr)
            return 2
        save(root, {**p.check.draft(p.stage), "model": Path(p.info["path"]).resolve().relative_to(root).as_posix()})
        p = Project(root, resolve_project_live_dir(root))
    plan = p.plan if p.plan.get("steps") else {**p.plan, **p.check.draft(p.stage)}
    if a.cmd == "try":
        now = p.check.run(plan, a.style or None)
        steps = [dict(s) for s in plan["steps"]]
        ids = [s["id"] for s in steps]
        for x, y in [*a.before, *a.tool]:
            if x not in ids:
                print(f"There is no step called {x}", file=sys.stderr)
                return 2
        for x, y in a.before:
            if y not in ids:
                print(f"There is no step called {y}", file=sys.stderr)
                return 2
            s = steps.pop(next(i for i, q in enumerate(steps) if q["id"] == x))
            steps.insert(next(i for i, q in enumerate(steps) if q["id"] == y), s)
        for x, y in a.tool:
            next(q for q in steps if q["id"] == x)["tool"] = y
        r = p.check.run({**plan, "steps": steps}, a.style or None)
        old = {i["text"] for i in now["issues"]}
        fresh = [i for i in r["issues"] if i["text"] not in old]
        gone = old - {i["text"] for i in r["issues"]}
        if a.json:
            print(json.dumps({"before": now["count"], "after": r["count"], "new": fresh, "gone": sorted(gone)}))
            return 0
        print(f"Problems {now['count']['fail']} -> {r['count']['fail']}, screws reached {now['count']['reached']} -> {r['count']['reached']} of {r['count']['screws']}, tool changes {now['count']['swaps']} -> {r['count']['swaps']}")
        for t in sorted(gone):
            print(f"  fixed: {t}")
        for i in fresh:
            print(f"  new:   {i['text']}")
        return 0
    if a.cmd == "improve":
        for _ in range(20):
            best = next(iter(p.check.ideas(plan, a.style or None, 1)), None)
            if not best:
                break
            print(best["text"])
            by = {s["id"]: s for s in plan["steps"]}
            plan = {**plan, "steps": [by[i] for i in best["order"]]}
        if a.write:
            save(root, plan)
    r = p.check.run(plan, a.style or None)
    keep(p.model, p.live)
    if a.json:
        print(json.dumps({"count": r["count"], "issues": r["issues"], "ideas": p.check.ideas(plan, a.style or None), "ms": r["ms"]}))
        return 1 if r["count"]["fail"] else 0
    c = r["count"]
    print(f"{c['steps']} steps, {c['reached']} of {c['screws']} screws reached with {c['tools']} tools and {c['swaps']} tool changes. A robot could do {c['robot']} steps. Checked in {r['ms']:.0f} ms.")
    for t in p.bad + p.book["problems"]:
        print(f"  file: {t}")
    for i in r["issues"]:
        print(f"  {i['level']}: {i['step'] + ': ' if i['step'] else ''}{i['text']}")
    if a.cmd == "ideas":
        for i in p.check.ideas(plan, a.style or None):
            print(f"  idea: {i['text']} ({', '.join(f'{k} {v:+d}' for k, v in i['gain'].items() if v)})")
    return 1 if c["fail"] else 0


__all__ = ["Check", "FILE", "Model", "Project", "ask", "clean", "edit", "gear", "open_model", "plain", "read", "save", "stamp", "wires"]


if __name__ == "__main__":
    raise SystemExit(main())
