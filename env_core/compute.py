"""Is this computer big enough for a simulation, how long will it take, and where else could it run?

    compute.advise("cfd", cells=2_000_000)   # {"fits", "time_s", "memory_gb", "say", ...}
    env-compute                              # what this computer can do, and the ways to get more

Every solver asks this before it starts. A run that needs clearly more memory than there is stops at once with what to do,
instead of dying an hour later. Times come from earlier runs on the same computer (`env_core.waits`), and before the first
one from measurements on a 2-core cloud session. The steps for each way to get more are in docs/COMPUTE.md.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence

from env_core import waits

# Memory in GB: start + factor x millions ^ power. Measured with CalculiX's own equation solver on quadratic tets
# (6,300 nodes 0.2 GB, 33,000 nodes 1.1 GB, 90,000 nodes 4.5 GB) and with OpenFOAM's k-omega SST runs
MEMORY = {"fea": (0.1, 121.0, 1.37), "cfd": (0.6, 1.6, 1.0)}
# Time grows with the square of the nodes for stress (3.7 s, 30 s and 227 s for those three), and with the cells for airflow
POWER = {"fea": 2.0, "cfd": 1.0}
WORD = {"fea": "nodes", "cfd": "cells"}
LONG_S = 20 * 60
STEPS = 280  # solver steps of a quick airflow run
GUIDE = "docs/COMPUTE.md"


def here() -> Dict[str, Any]:
    """Cores and memory this process may really use, which in a cloud session is less than the machine has."""
    try:
        cores = len(os.sched_getaffinity(0))
    except AttributeError:
        cores = os.cpu_count() or 1
    mem = 0.0
    try:
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ln.startswith("MemTotal"):
                mem = int(ln.split()[1]) / 1048576
        for f in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
            if Path(f).is_file():
                v = Path(f).read_text().strip()
                if v.isdigit() and int(v) < 1 << 50:
                    mem = min(mem or 1e9, int(v) / 1024**3)
    except (OSError, ValueError, IndexError):
        pass
    if not mem and os.name == "nt":
        import ctypes

        class S(ctypes.Structure):
            _fields_ = [("n", ctypes.c_ulong), ("load", ctypes.c_ulong), *[(k, ctypes.c_ulonglong) for k in ("total", "avail", "a", "b", "c", "d", "e")]]

        s = S(n=ctypes.sizeof(S))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))  # type: ignore[attr-defined]
        mem = s.total / 1024**3
    elif not mem and hasattr(os, "sysconf"):
        try:
            mem = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
        except (OSError, ValueError):
            pass
    return {"name": "this computer", "cores": cores, "memory_gb": round(mem, 1), "gpu": ""}


def where() -> Dict[str, Any]:
    """The computer that heavy runs go to now."""
    from env_core import machines

    m = machines.selected()
    if m is None:
        return here()
    d = machines.describe(m, max_age_s=300)
    return {"name": m["name"], "cores": d["cores"], "memory_gb": d["memory_gb"], "gpu": d["gpu"]}


def _work(kind: str, size: float, steps: int = STEPS) -> float:
    """The size that time is proportional to. Airflow also takes longer with more steps."""
    return size ** POWER[kind] / 1e6 * (steps / STEPS if kind == "cfd" else 1)


def _kind(kind: str, at: Dict[str, Any]) -> str:
    return kind if at["name"] == "this computer" else f"{kind}@{at['name']}"


def largest(kind: str, memory_gb: float) -> int:
    """How big a run fits in this much memory, in round numbers."""
    base, each, power = MEMORY[kind]
    n = (max(0.0, memory_gb * 0.8 - base) / each) ** (1 / power) * 1e6
    p = 10 ** max(0, len(str(int(n))) - 2)
    return int(n / p) * p


def advise(kind: str, size: float, at: Optional[Dict[str, Any]] = None, steps: int = STEPS) -> Dict[str, Any]:
    if kind not in MEMORY:
        raise ValueError(f"Unknown compute kind {kind!r}; expected one of {', '.join(sorted(MEMORY))}.")
    size = float(size)
    if size <= 0.0:
        raise ValueError(f"{WORD[kind]} size must be positive, got {size}.")
    at = at or where()
    base, each, power = MEMORY[kind]
    need = base + each * (size / 1e6) ** power
    g = waits.guess(_kind(kind, at), _work(kind, size, steps)) or waits.guess(kind, _work(kind, size, steps))
    t = g["s"] if g else 0.0
    if g and not g["sure"]:
        t *= 2 / min(max(at["cores"], 1), 16)  # the first guess is for 2 cores
    have = float(at["memory_gb"] or 0.0)
    fits = not have or need <= have * 0.85
    never = bool(have) and need > have * 1.3  # the estimate is rough, so only a clear miss stops the run
    n = f"{size / 1e6:.1f} million" if size >= 1e6 else f"{round(size, -3):,.0f}" if size >= 2000 else f"{size:,.0f}"
    mem_txt = f"{have:.0f} GB" if have > 0 else "unknown RAM"
    say = f"About {n} {WORD[kind]}: {waits.words(t)} and {need:.1f} GB on {at['name']} ({at['cores']} cores, {mem_txt})."
    if never:
        say += f" That doesn't fit. Use a coarser mesh (up to about {largest(kind, have):,} {WORD[kind]}), or a bigger computer: {GUIDE}"
    elif not fits:
        say += f" That is tight on memory. A bigger computer is safer: {GUIDE}"
    elif t > LONG_S:
        say += f" A computer with more cores is faster: {GUIDE}"
    return {"kind": kind, "size": size, "fits": fits, "never": never, "long": t > LONG_S, "time_s": round(t), "sure": bool(g and g["sure"]), "memory_gb": round(need, 1), "at": at, "say": say}


class TooBig(RuntimeError):
    """Shown to the user as is."""


def before(kind: str, size: float, say: Any = print, steps: int = STEPS) -> Dict[str, Any]:
    """Call before a run. Says what to expect, and stops a run that can't fit. VERIMENT_TOO_BIG=run tries anyway."""
    a = {**advise(kind, size, steps=steps), "steps": steps}
    say(f"[compute] {a['say']}", flush=True) if say is print else say(a["say"])
    if a["never"] and os.environ.get("VERIMENT_TOO_BIG") != "run":
        raise TooBig(a["say"])
    return a


def after(a: Dict[str, Any], size: float, took: float) -> None:
    """Teach the estimate what this run really was."""
    if size > 0:
        waits.learn(_kind(a["kind"], a["at"]), _work(a["kind"], size, a.get("steps", STEPS)), f"{a['kind']}{size:.0f}", took)


def fea_nodes(volume_mm3: float, mesh_mm: float, order: int = 2) -> float:
    """Nodes in a tetrahedral mesh of this volume. Thin walls and small holes add more."""
    if float(mesh_mm) <= 0.0:
        raise ValueError(f"mesh_mm must be positive, got {mesh_mm}.")
    if float(volume_mm3) < 0.0:
        raise ValueError(f"volume_mm3 must be non-negative, got {volume_mm3}.")
    return volume_mm3 / mesh_mm**3 * (NODES2 if order == 2 else NODES2 / 7.5)


NODES2 = 18.0  # nodes per (mesh size)^3 with quadratic tets, measured
CFD_CELLS = {"fast": 450_000, "standard": 1_600_000, "fine": 5_000_000}  # around a blunt body. A slim one takes a third to a half of this


def state() -> Dict[str, Any]:
    """For the workbench: where runs go, what fits there, and the other computers."""
    from env_core import machines

    out: Dict[str, Any] = {"use": machines.HERE, "machines": [], "error": ""}
    me = here()
    try:
        cfg = machines.load()
        out["use"] = cfg["use"]
        for m in cfg["machines"].values():
            ok, why = machines.ready(m)
            row: Dict[str, Any] = {"name": m["name"], "ready": ok, "why": "" if ok else why}
            if ok:
                d = machines.describe(m, max_age_s=300)
                row.update(cores=d["cores"], memory_gb=d["memory_gb"], gpu=d["gpu"], fits={k: largest(k, d["memory_gb"]) for k in MEMORY})
            out["machines"].append(row)
    except machines.MachineError as exc:
        out["error"] = str(exc)
    out["here"] = {**me, "fits": {k: largest(k, me["memory_gb"]) for k in MEMORY}, "cloud": bool(os.environ.get("CLAUDE_CODE_REMOTE"))}
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    from env_core import machines

    ap = argparse.ArgumentParser(prog="env-compute", description="What this computer can simulate, and how to use a bigger one.")
    ap.add_argument("--nodes", type=float, help="Ask about a stress run of this many nodes")
    ap.add_argument("--cells", type=float, help="Ask about an airflow run of this many cells")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    a = ap.parse_args(argv)
    try:
        asked = [(k, v) for k, v in (("fea", a.nodes), ("cfd", a.cells)) if v is not None]
        if asked:
            advices = [advise(k, v) for k, v in asked]
            if a.json:
                print(json.dumps(advices[0] if len(advices) == 1 else {"estimates": advices}, indent=2))
            else:
                for adv in advices:
                    print(adv["say"])
            return 0
        s = state()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except machines.MachineError as exc:
        if a.json:
            print(json.dumps({"error": str(exc)}, indent=2))
        else:
            print(exc)
        return 1
    if a.json:
        print(json.dumps(s, indent=2))
        return 0
    rows: List[Dict[str, Any]] = [{**s["here"], "ready": True, "why": ""}, *s["machines"]]
    for r in rows:
        mark = "*" if s["use"] == (machines.HERE if r["name"] == "this computer" else r["name"]) else " "
        if r["ready"]:
            mem_txt = f"{r['memory_gb']:.0f} GB" if r.get("memory_gb") else "unknown RAM"
            print(f"{mark} {r['name']:16} {r['cores']} cores, {mem_txt}{', ' + r['gpu'] if r.get('gpu') else ''}. Stress up to about {r['fits']['fea']:,} nodes, airflow up to about {r['fits']['cfd']:,} cells")
        else:
            print(f"{mark} {r['name']:16} NOT READY: {r['why']}")
    print(f"\n* is where heavy runs go. To use a bigger computer:\n  env-machines add big --ssh you@address\n  env-machines setup big\n  env-machines use big\nThe steps, and what to do from a chat in the browser: {GUIDE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
