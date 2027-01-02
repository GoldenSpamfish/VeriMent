"""Cables, hoses and ribbons that cross something that moves, as a check (`mech.moving_cables`).

What is checked and how it is written down: `env_core/cables.py`. No entry is never a pass: a machine that moves and says
nothing about its cables comes out as not known, and one that left some out fails.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from env_core import cables as cb
from env_core.registry import REGISTRY
from env_core.schema import Culprit, DesignIR, GradeCard, Metric, Status, Tier

CHECK = "mech.moving_cables"
TITLE = "Cables that move: long enough, not bent, twisted, pulled or pinched, and none forgotten"
STATE = {"ok": Status.PASS, "assumed": Status.MARGINAL, "unknown": Status.UNVERIFIED, "fail": Status.FAIL}


def _card(status: Status, summary: str, **k) -> GradeCard:
    return GradeCard(check_id=CHECK, title=TITLE, discipline="assembly", tier=Tier.T1_LIVE_GEOM, status=status, summary=summary, solver="moving_cables", **k)


@REGISTRY.register(solver_id="moving_cables", check_ids=[CHECK], tier=Tier.T1_LIVE_GEOM, description="Shape, bend, twist, pull, room and life of every cable that crosses a moving joint, and which ones nobody wrote down.")
def run_moving_cables(design: DesignIR, out_dir: Path) -> List[GradeCard]:
    root = design.project_root
    if not cb.moves_anything(root):
        return []
    if not (root / cb.FILE).is_file():
        d: dict = {}
        miss = cb.forgotten(root, d, cb.groups(root, d))
        return [_card(Status.UNVERIFIED, "Something moves here, and nobody has said how its cables do. Start with env-cables draft", culprits=[Culprit(m["what"], m["says"], Status.UNVERIFIED, suggested_fix=m["fix"]) for m in miss[:60]])]
    try:
        res = cb.run(root)
    except cb.CableError as e:
        return [_card(Status.ERROR, str(e))]
    cb.save(res, root)
    D = res.data()
    n = D["counts"]
    bad: List[Culprit] = []
    for q in sorted(D["cables"], key=lambda q: -cb.ORDER.index(q["status"])):
        for p in q["pieces"]:
            for c in p["checks"]:
                if c["status"] in ("fail", "unknown"):
                    bad.append(Culprit(f"{q['id']}, {p['from']} to {p['to']}", f"{cb.NAMES[c['id']]}: {c['says']}" + (f" ({c['when']})" if c["when"] else ""), STATE[c["status"]], c["at"], c["fix"] or None))
    bad += [Culprit(m["what"], m["says"], Status.FAIL, suggested_fix=m["fix"]) for m in D["missing"]]
    bad += [Culprit(cb.FILE, p, Status.FAIL) for p in D["problems"]]
    status = Status.FAIL if n["fail"] or n["forgotten"] or D["problems"] else Status.UNVERIFIED if n["unknown"] or not n["cables"] and not res.machine.G else Status.MARGINAL if n["assumed"] else Status.PASS
    worst = [(c, q, p) for q in D["cables"] for p in q["pieces"] for c in p["checks"] if c["id"] == "bend" and c["value"]]
    rows = [Metric("Cables that move", n["cables"]), Metric("Forgotten", n["forgotten"], limit="0", status=Status.FAIL if n["forgotten"] else Status.PASS), Metric("Fail", n["fail"], limit="0", status=Status.FAIL if n["fail"] else Status.PASS),
            Metric("Not known", n["unknown"], limit="0", status=Status.UNVERIFIED if n["unknown"] else Status.PASS), Metric("Poses looked at", D["looked_at"]["poses"])]
    margin = None
    if worst:
        c, q, p = min(worst, key=lambda x: x[0]["value"] / x[0]["limit"])
        margin = c["value"] / c["limit"] - 1
        rows.append(Metric(f"Tightest bend for its kind: {q['id']}, {p['from']} to {p['to']}", c["value"], "mm", f">= {c['limit']:g}", round(margin, 3), STATE[c["status"]]))
    says = f"{n['cables']} cables move: {n['ok']} good, {n['assumed']} good if what is assumed holds, {n['unknown']} not known, {n['fail']} fail. {n['forgotten']} things move and nobody has said how their cable does"
    return [_card(status, says, margin=margin, confidence_note=f"Solved: {cb.HOW['solved']}. By formula: {cb.HOW['formula']}. Not checked: {cb.HOW['not_checked']}.", metrics=rows, culprits=bad, raw={"cables": [{k: q[k] for k in ("id", "what", "status")} for q in D["cables"]]})]
