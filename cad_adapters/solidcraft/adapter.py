"""First-Class SolidCraft CAD Platform Adapter (`cad_adapters.solidcraft.adapter`).

Bridges SolidCraft (`.sc`) parametric CAD files and the bundled B-Rep verification engine
(`cad_adapters/solidcraft/engine/`) into standardized Veriment `GradeCard` outputs:
  - Sketch hygiene (`sketch_audit`: 0 hidden Fix, 0 non-zero DOF, 0 axis-aligned custom planes)
  - B-Rep printability & DFM lint (`dfm_lint`)
  - Fastener mate continuity (`mate_check`)
  - 6-DOF structural retention graph + anti-gamification `declared_joints` B-Rep proof
  - Modular assembly sequence & tool clearance (`assembly_planner`)
  - Parametric adaptation stress-test (`adapt_check`)
  - Static unilateral-contact voxel FEA (`fea_check`)
  - Generic sealed-cavity 3D voxel watertightness (`cavity_audit`, when `cavity_config` is declared)
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import trimesh

from cad_adapters.base import CADAdapter, register_cad_adapter
from env_core.schema import ArtifactRef, Culprit, DesignIR, GradeCard, Metric, Status, Tier
from env_core.stl_cache import discover_sc_bodies, find_solidcraft_cli, load_cached_sc_meshes


def _run_sc_module(module: str, args: List[str], timeout: int = 180) -> Tuple[int, str, str]:
    cmd = [sys.executable, "-m", f"cad_adapters.solidcraft.engine.{module}", *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _load_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def _mate_gap_card(
    asm: Path,
    *,
    interf_res: Optional[Dict[str, Any]] = None,
    interf_culprits: Optional[Sequence[Culprit]] = None,
) -> GradeCard:
    """Every screw in the assembly: does its head sit down, and do the parts it holds touch?"""
    import tempfile

    from env_core import cad_surface, mate_gap

    t0 = time.perf_counter()
    extra_culprits = list(interf_culprits or [])
    try:
        with tempfile.TemporaryDirectory() as tmp:
            r = mate_gap.check(cad_surface.export(asm, Path(tmp), chord=0.05))
    except Exception as exc:
        return GradeCard(
            check_id="mech.mate_continuity",
            title="Screwed Parts Touch",
            discipline="assembly",
            tier=Tier.T1_LIVE_GEOM,
            status=Status.FAIL,
            summary=f"Mate gap export/check failed for {asm.name}: {exc}",
            solver="env_core.mate_gap",
            margin=-1.0,
            elapsed_s=time.perf_counter() - t0,
            culprits=[Culprit(asm.name, f"Mate gap check failed: {exc}", Status.FAIL)] + extra_culprits,
        )
    alone = r["nothing"] + r["single"]
    bad = len(r["loose"]) + len(alone) + len(extra_culprits)
    if extra_culprits or (len(r["loose"]) + len(alone)) > 0:
        st = Status.FAIL
    elif not r["measured"]:
        st = Status.UNVERIFIED
    else:
        st = Status.PASS

    canary_metrics: List[Metric] = []
    if interf_res is not None or extra_culprits:
        canary_ok = bool(interf_res and interf_res.get("pass") and interf_res.get("canary_verified") and not extra_culprits)
        canary_metrics.append(
            Metric(
                "Live Interference Canary",
                "PASS" if canary_ok else "FAIL",
                "",
                "PASS",
                1.0 if canary_ok else -1.0,
                Status.PASS if canary_ok else Status.FAIL,
            )
        )

    return GradeCard(
        check_id="mech.mate_continuity",
        title="Screwed Parts Touch",
        discipline="assembly",
        tier=Tier.T1_LIVE_GEOM,
        status=st,
        summary=(
            f"Measured the clamped stack at {r['measured']} of {r['screws']} screws: "
            f"{len(r['loose'])} gap(s) over 0.25 mm, {len(alone)} screw(s) with nothing to thread into"
            + (f", {len(extra_culprits)} B-Rep interference/canary failure(s)." if extra_culprits else ".")
        ),
        solver="env_core.mate_gap",
        margin=1.0 if st == Status.PASS else -float(max(bad, 1)),
        elapsed_s=time.perf_counter() - t0,
        metrics=[
            Metric("Screws measured", r["measured"], "", str(r["screws"])),
            Metric("Gaps over 0.25 mm", len(r["loose"]), "", "0", 1.0 if not r["loose"] else -1.0, Status.PASS if not r["loose"] else Status.FAIL),
            *canary_metrics,
        ],
        culprits=extra_culprits
        + [Culprit(g["screw"], f"{g['mm']:.2f} mm of air between {g['after']} and {g['before']}.", Status.FAIL, suggested_fix="Seat the parts, or model the washer or spacer that fills it.") for g in r["loose"][:10]]
        + [Culprit(n, "This screw goes through one part at most, so nothing takes its thread.", Status.FAIL) for n in alone[:8]],
    )


def _build_plan_card(root: Path) -> Optional[GradeCard]:
    """The Build tab's result as a check: every step in order, with tool room for each screw and a clear way in for each part."""
    from env_core.assembly import Project
    from env_core.live_viewer import resolve_project_live_dir

    t0 = time.perf_counter()
    try:
        p = Project(root, resolve_project_live_dir(root))
    except LookupError:
        return None  # the 3D model has not been drawn yet, so there is nothing to check against
    if not p.plan.get("steps"):
        return None
    r = p.check.run(p.plan, None)
    c = r["count"]
    level = {"fail": Status.FAIL, "warn": Status.WARN}
    found = [i for i in r["issues"] if i["level"] in level]
    missed = c["reached"] < c["screws"]
    st = Status.FAIL if c["fail"] or missed else Status.WARN if found else Status.PASS
    return GradeCard(
        check_id="mech.assembly_sequence",
        title="Build Order, Tool Room & Clear Way In",
        discipline="assembly",
        tier=Tier.T1_LIVE_GEOM,
        status=st,
        summary=f"{c['steps']} steps: {c['reached']} of {c['screws']} screws can be reached with {c['tools']} tools. {c['fail']} problem(s).",
        solver="env_core.assembly",
        margin=1.0 if st == Status.PASS else -1.0 if st == Status.FAIL else 0.0,
        elapsed_s=time.perf_counter() - t0,
        metrics=[Metric("Screws reached", c["reached"], "", str(c["screws"]), -1.0 if missed else 1.0, Status.FAIL if missed else Status.PASS)],
        culprits=[Culprit(str(i.get("step") or "build"), str(i["text"]), level[i["level"]]) for i in found[:12]],
        confidence_note="Hands, bending parts and tilting a part in are not checked.",
    )


@register_cad_adapter
class SolidCraftAdapter(CADAdapter):
    """First-class bundled CAD adapter for SolidCraft (`.sc`) parametric assemblies & parts."""

    adapter_id = "solidcraft"
    display_name = "SolidCraft Parametric CAD (.sc)"
    file_extensions = (".sc",)

    def is_available(self) -> Tuple[bool, str]:
        exe = find_solidcraft_cli()
        if exe:
            return True, f"solidcraft-cli at {exe} + bundled B-Rep verification engine"
        return False, "solidcraft-cli not found on PATH (cached JSON reports & STEP/STL fallback still work)"

    def discover_bodies(self, source_path: Path, cache_root: Path) -> List[str]:
        return discover_sc_bodies(Path(source_path), cache_root=cache_root)

    def export_meshes(
        self,
        source_path: Path,
        body_names: Sequence[str],
        cache_root: Path,
        *,
        quality: str = "standard",
    ) -> Dict[str, trimesh.Trimesh]:
        return load_cached_sc_meshes(Path(source_path), list(body_names), cache_root, quality=quality)

    def run_cad_checks(self, design: DesignIR, out_dir: Path) -> List[GradeCard]:
        cards: List[GradeCard] = []
        mech = design.mechanical or {}
        reports_cfg = mech.get("reports", {})
        live_mode = bool(mech.get("run_live_cad", False))

        # ------------------------------------------------------------------
        # 1. Sketch Hygiene Audit
        # ------------------------------------------------------------------
        part_files = [design.resolve_path(p) for p in mech.get("part_files", [])]
        sketch_rep_path = design.resolve_path(reports_cfg["sketch_audit"]) if "sketch_audit" in reports_cfg else None

        if live_mode and part_files:
            t0 = time.perf_counter()
            total_sketches = 0
            bad_fix = 0
            nonzero_dof = 0
            custom_planes = 0
            audit_crashes = 0
            culprits: List[Culprit] = []
            for pf in part_files:
                if not pf.exists() or pf.suffix.lower() != ".sc":
                    continue
                jout = out_dir / f"sketch_{pf.stem}.json"
                if jout.exists():
                    try:
                        jout.unlink()
                    except OSError:
                        pass
                try:
                    rc, out_txt, err_txt = _run_sc_module("sketch_audit", [str(pf), "--json-out", str(jout)], timeout=120)
                except Exception as exc:
                    audit_crashes += 1
                    culprits.append(
                        Culprit(
                            entity=pf.name,
                            message=f"Live sketch_audit execution failed: {exc}",
                            severity=Status.FAIL,
                        )
                    )
                    continue
                data = _load_json(jout)
                if rc not in (0, 1) or data is None or "pass" not in data:
                    audit_crashes += 1
                    snippet = (err_txt or out_txt or "").strip()[:300]
                    culprits.append(
                        Culprit(
                            entity=pf.name,
                            message=f"Live sketch_audit crashed or returned invalid JSON (rc={rc}): {snippet}",
                            severity=Status.FAIL,
                        )
                    )
                    continue
                sm = data.get("summary", {})
                total_sketches += int(sm.get("sketches_audited", 0))
                bf = int(sm.get("bad_fixed_pts", 0))
                nd = int(sm.get("nonzero_dof_sketches", 0))
                cp = int(sm.get("custom_planes", 0))
                bad_fix += bf
                nonzero_dof += nd
                custom_planes += cp
                if bf or nd or cp or not bool(data.get("pass", False)):
                    culprits.append(
                        Culprit(
                            entity=pf.name,
                            message=f"Fix={bf}, non-zero DOF={nd}, custom planes={cp}",
                            severity=Status.FAIL,
                        )
                    )
            if audit_crashes > 0 or bad_fix > 0 or nonzero_dof > 0 or custom_planes > 0 or culprits:
                sk_status = Status.FAIL
            elif total_sketches == 0:
                sk_status = Status.UNVERIFIED
            else:
                sk_status = Status.PASS
            cards.append(
                GradeCard(
                    check_id="mech.sketch_hygiene",
                    title="Sketch Hygiene (0 Fix / 0 DOF / 0 Custom Planes)",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=sk_status,
                    summary=(
                        f"Audited {total_sketches} sketches across {len(part_files)} part files "
                        f"(Fix={bad_fix}, DOF!=0={nonzero_dof}, custom_planes={custom_planes}"
                        + (f", crashes={audit_crashes}" if audit_crashes else "")
                        + ")."
                    ),
                    solver="cad_adapters.solidcraft.sketch_audit",
                    margin=1.0 if sk_status == Status.PASS else (0.0 if sk_status == Status.UNVERIFIED else -1.0),
                    elapsed_s=time.perf_counter() - t0,
                    metrics=[
                        Metric("Sketches Audited", total_sketches, ""),
                        Metric("Hidden Fix Points", bad_fix, "", "0", 1.0 if bad_fix == 0 else -1.0, Status.PASS if bad_fix == 0 else Status.FAIL),
                        Metric("Non-Zero DOF Sketches", nonzero_dof, "", "0", 1.0 if nonzero_dof == 0 else -1.0, Status.PASS if nonzero_dof == 0 else Status.FAIL),
                        Metric("Floating Custom Planes", custom_planes, "", "0", 1.0 if custom_planes == 0 else -1.0, Status.PASS if custom_planes == 0 else Status.FAIL),
                    ],
                    culprits=culprits,
                )
            )
        elif sketch_rep_path and sketch_rep_path.exists():
            data = _load_json(sketch_rep_path) or {}
            sm = data.get("summary", {})
            n_sk = int(sm.get("sketches_audited", 0))
            ok = bool(data.get("pass", False))
            if not ok:
                sk_st = Status.FAIL
            elif n_sk == 0:
                sk_st = Status.UNVERIFIED
            else:
                sk_st = Status.PASS
            cards.append(
                GradeCard(
                    check_id="mech.sketch_hygiene",
                    title="Sketch Hygiene (0 Fix / 0 DOF / 0 Custom Planes)",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=sk_st,
                    summary=f"Audited {n_sk} sketches across {sm.get('components_audited', 0)} components — Fix={sm.get('bad_fixed_pts', 0)}, DOF!=0={sm.get('nonzero_dof_sketches', 0)}, custom_planes={sm.get('custom_planes', 0)}.",
                    solver="cad_adapters.solidcraft.sketch_audit",
                    confidence_note=f"Ingested report: {sketch_rep_path.name}",
                    margin=1.0 if sk_st == Status.PASS else (0.0 if sk_st == Status.UNVERIFIED else -1.0),
                    metrics=[
                        Metric("Sketches Audited", n_sk),
                        Metric("Bad Fix Points", sm.get("bad_fixed_pts", 0), "", "0"),
                        Metric("Non-Zero DOF", sm.get("nonzero_dof_sketches", 0), "", "0"),
                        Metric("Custom Planes", sm.get("custom_planes", 0), "", "0"),
                    ],
                )
            )

        # ------------------------------------------------------------------
        # 2. Printability & B-Rep DFM Audit
        # ------------------------------------------------------------------
        vsum_path = design.resolve_path(reports_cfg["verification_summary"]) if "verification_summary" in reports_cfg else None
        dfm_path = design.resolve_path(reports_cfg["dfm_lint"]) if "dfm_lint" in reports_cfg else None
        vsum = _load_json(vsum_path) if vsum_path else None

        if vsum and "printability" in vsum:
            pr = vsum["printability"]
            parts = pr.get("parts", {}) or {}
            if not parts:
                all_fit = False
                max_ov = 0.0
                tot_parts = 0
                st = Status.UNVERIFIED
            else:
                all_fit = all(bool(p.get("fits_256", p.get("fits_bed", True))) for p in parts.values())
                max_ov = max((float(p.get("overhang_gt48_pct", 0.0)) for p in parts.values()), default=0.0)
                tot_parts = sum(int(p.get("qty", 1)) for p in parts.values())
                st = Status.PASS if (all_fit and max_ov <= 5.0) else (Status.WARN if all_fit else Status.FAIL)
            dfm_artifacts: List[ArtifactRef] = []
            if dfm_path and dfm_path.with_suffix(".png").exists():
                dfm_artifacts.append(ArtifactRef("B-Rep DFM Diagnostic Sheet", str(dfm_path.with_suffix(".png")), "image"))

            printed_mass = pr.get("total_printed_mass_kg", pr.get("total_asa_mass_kg", 0.0))
            printed_vol = pr.get("total_printed_vol_L", pr.get("total_asa_vol_L", 0.0))
            cards.append(
                GradeCard(
                    check_id="mech.dfm_lint",
                    title="B-Rep DFM & Flat-Bed Printability Audit",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=st,
                    summary=(
                        f"{len(parts)} unique ({tot_parts} total) printed parts; bed fit={'YES' if all_fit else 'NO'}; "
                        f"max overhang >48° = {max_ov:.2f}%; total printed mass = {printed_mass:.2f} kg."
                    ),
                    solver="cad_adapters.solidcraft.dfm_lint",
                    margin=round((5.0 - max_ov) / 5.0, 2) if parts else 0.0,
                    confidence_note="B-Rep/STL print-bed fit & overhang orientation verified on production parts.",
                    metrics=[
                        Metric("Unique Printed Parts", len(parts), ""),
                        Metric("All Fit Print Bed", "YES" if all_fit else "NO", "", "YES", 1.0 if all_fit else -1.0, Status.PASS if all_fit else (Status.UNVERIFIED if not parts else Status.FAIL)),
                        Metric("Max Overhang >48°", round(max_ov, 2), "%", "<= 5.0%", round((5.0 - max_ov) / 5.0, 2), Status.PASS if max_ov <= 5.0 else Status.WARN),
                        Metric("Total Printed Mass", printed_mass, "kg"),
                        Metric("Total Printed Vol", printed_vol, "L"),
                    ],
                    artifacts=dfm_artifacts,
                )
            )
        elif dfm_path and dfm_path.exists():
            ddata = _load_json(dfm_path) or {}
            overall = str(ddata.get("overall_status", "")).upper()
            parts_list = ddata.get("parts")
            if isinstance(parts_list, list):
                if len(parts_list) == 0:
                    n_fail = 0
                    st = Status.FAIL if overall in ("FAIL", "CRITICAL", "ERROR") else Status.UNVERIFIED
                else:
                    n_fail = sum(
                        int((p.get("counts") or {}).get("CRITICAL", 0))
                        + int((p.get("counts") or {}).get("FAIL", 0))
                        for p in parts_list
                        if isinstance(p, dict)
                    )
                    if overall in ("FAIL", "CRITICAL", "ERROR") and n_fail == 0:
                        n_fail = 1
                    if n_fail > 0 or overall in ("FAIL", "CRITICAL", "ERROR"):
                        st = Status.FAIL
                    elif overall == "PASS":
                        st = Status.PASS
                    elif overall == "WARN":
                        st = Status.WARN
                    else:
                        st = Status.UNVERIFIED
            elif "fail_count" in ddata or "critical_count" in ddata:
                n_fail = int(ddata.get("fail_count", 0)) + int(ddata.get("critical_count", 0))
                if overall in ("FAIL", "CRITICAL", "ERROR") and n_fail == 0:
                    n_fail = 1
                st = Status.FAIL if (n_fail > 0 or overall in ("FAIL", "CRITICAL", "ERROR")) else Status.PASS
            else:
                n_fail = 1 if overall in ("FAIL", "CRITICAL", "ERROR") else 0
                st = Status.FAIL if n_fail > 0 else Status.UNVERIFIED
            cards.append(
                GradeCard(
                    check_id="mech.dfm_lint",
                    title="B-Rep DFM & Flat-Bed Printability Audit",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=st,
                    summary=f"DFM lint report ({dfm_path.name}): {n_fail} FAIL/CRITICAL finding(s) (overall={overall or 'UNKNOWN'}).",
                    solver="cad_adapters.solidcraft.dfm_lint",
                    margin=1.0 if st == Status.PASS else (0.0 if st == Status.UNVERIFIED else -float(max(n_fail, 1))),
                    metrics=[Metric("DFM Failures", n_fail, "", "0", 1.0 if st == Status.PASS else -float(max(n_fail, 1)), st)],
                )
            )

        # ------------------------------------------------------------------
        # 3. Fastener Mate Continuity & Fail-Closed Interference Canary
        # ------------------------------------------------------------------
        mate_path = design.resolve_path(reports_cfg["mate_check"]) if "mate_check" in reports_cfg else None
        asm_sc = design.resolve_path(mech["assembly_sc"]) if "assembly_sc" in mech else None
        interf_res: Optional[Dict[str, Any]] = None
        interf_culprits: List[Culprit] = []
        if live_mode and asm_sc and asm_sc.exists() and find_solidcraft_cli():
            try:
                from cad_adapters.solidcraft.engine import sc_client as SC

                interf_res = SC.check_interference(
                    asm_sc,
                    thresh_mm3=float(mech.get("interference_thresh_mm3", 0.05)),
                    run_canary=True,
                )
                if not interf_res["pass"]:
                    interf_culprits.append(
                        Culprit(
                            entity=asm_sc.name,
                            message=f"Live fail-closed B-Rep interference check found {interf_res['filtered_hits']} collision(s) >= {interf_res['thresh_mm3']} mm³ (canary verified)!",
                            severity=Status.FAIL,
                            suggested_fix="Resolve solid B-Rep overlaps in CAD before Gate-1 sign-off.",
                        )
                    )
            except Exception as exc:
                interf_culprits.append(
                    Culprit(
                        entity="BRep_Interference_Canary",
                        message=f"Fail-closed interference / positive-control canary check failed: {exc}",
                        severity=Status.FAIL,
                        suggested_fix="Verify solidcraft-cli `inspect.interference` completes without `budget_exceeded`.",
                    )
                )

        interf_attached = False
        if not (mate_path and mate_path.exists()) and live_mode and asm_sc and asm_sc.exists() and find_solidcraft_cli():
            cards.append(_mate_gap_card(asm_sc, interf_res=interf_res, interf_culprits=interf_culprits))
            interf_attached = True
        elif mate_path and mate_path.exists():
            interf_attached = True
            mdata = _load_json(mate_path) or {}
            fails = int(mdata.get("failures_count", 0))
            ifaces = int(mdata.get("interfaces_checked", 0))
            if bool(mdata.get("budget_exceeded", False)):
                fails += 1
                interf_culprits.append(
                    Culprit(
                        entity=mate_path.name,
                        message="Mate/interference report flagged `budget_exceeded=True` (partial sweep rejected fail-closed!).",
                        severity=Status.FAIL,
                    )
                )
            total_fails = fails + len(interf_culprits)
            canary_passed = bool(interf_res and interf_res.get("pass") and interf_res.get("canary_verified"))
            canary_tag = " | canary=VERIFIED" if (interf_res and interf_res.get("canary_verified")) else ""
            canary_label = "PASS" if canary_passed else ("FAIL" if interf_culprits else "CACHED")
            canary_status = Status.PASS if canary_passed else (Status.FAIL if interf_culprits else Status.UNVERIFIED)
            mate_status = Status.FAIL if total_fails > 0 else (Status.UNVERIFIED if ifaces == 0 else Status.PASS)
            cards.append(
                GradeCard(
                    check_id="mech.mate_continuity",
                    title="Fastener Mate Continuity & Actuator Orientation",
                    discipline="assembly",
                    tier=Tier.T1_LIVE_GEOM,
                    status=mate_status,
                    summary=f"Checked {ifaces} bolted mating interfaces across {len(mdata.get('target_bodies', []))} bodies — {fails} mate failures{canary_tag}.",
                    solver="cad_adapters.solidcraft.mate_check",
                    margin=1.0 if mate_status == Status.PASS else (0.0 if mate_status == Status.UNVERIFIED else -float(max(total_fails, 1))),
                    metrics=[
                        Metric("Interfaces Checked", ifaces),
                        Metric("Mate Failures", fails, "", "0", 1.0 if fails == 0 else -1.0, Status.PASS if fails == 0 else Status.FAIL),
                        Metric(
                            "Live Interference Canary",
                            canary_label,
                            "",
                            "PASS",
                            status=canary_status,
                        ),
                    ],
                    culprits=interf_culprits,
                )
            )
        if not interf_attached and (interf_res is not None or interf_culprits):
            canary_ok = bool(interf_res and interf_res.get("pass") and interf_res.get("canary_verified") and not interf_culprits)
            cards.append(
                GradeCard(
                    check_id="mech.interference_canary",
                    title="Live Fail-Closed B-Rep Interference & Canary Check",
                    discipline="assembly",
                    tier=Tier.T1_LIVE_GEOM,
                    status=Status.PASS if canary_ok else Status.FAIL,
                    summary=(
                        "Live B-Rep interference check passed with 0 collisions (positive-control canary verified)."
                        if canary_ok
                        else f"Live B-Rep interference / canary check failed ({len(interf_culprits)} issue(s))."
                    ),
                    solver="cad_adapters.solidcraft.sc_client.check_interference",
                    margin=1.0 if canary_ok else -float(max(len(interf_culprits), 1)),
                    metrics=[
                        Metric(
                            "Live Interference Canary",
                            "PASS" if canary_ok else "FAIL",
                            "",
                            "PASS",
                            1.0 if canary_ok else -1.0,
                            Status.PASS if canary_ok else Status.FAIL,
                        )
                    ],
                    culprits=list(interf_culprits),
                )
            )

        # ------------------------------------------------------------------
        # 4. 6-DOF Structural Retention Graph + Anti-Gamification Declared-Joint Proof
        # ------------------------------------------------------------------
        asm_sc = design.resolve_path(mech["assembly_sc"]) if "assembly_sc" in mech else None
        ret_cfg = design.resolve_path(mech["retention_config"]) if "retention_config" in mech else None
        ret_rep = design.resolve_path(reports_cfg["retention_audit"]) if "retention_audit" in reports_cfg else (out_dir / "retention_audit.json")

        ret_crash_err: Optional[str] = None
        if ret_cfg and ret_cfg.exists() and asm_sc and asm_sc.exists() and live_mode:
            if ret_rep.exists():
                try:
                    ret_rep.unlink()
                except OSError:
                    pass
            try:
                rc_ret, out_ret, err_ret = _run_sc_module(
                    "retention_audit",
                    [str(asm_sc), "--config", str(ret_cfg), "--out", str(ret_rep)],
                    timeout=int(mech.get("retention_timeout_s", 900)),
                )
                if rc_ret not in (0, 1) or not ret_rep.exists():
                    ret_crash_err = f"retention_audit exited rc={rc_ret}: {(err_ret or out_ret or '').strip()[:300]}"
            except Exception as exc:
                ret_crash_err = f"retention_audit execution failed: {exc}"
        rdata = None if ret_crash_err else _load_json(ret_rep)

        dj_audit: Optional[Dict[str, Any]] = None
        if ret_cfg and ret_cfg.exists():
            from solvers.retention_joint_proof import audit_project_declared_joints

            dj_audit = audit_project_declared_joints(design, out_dir, rdata=rdata, load_meshes=bool(asm_sc and asm_sc.exists()))

        if ret_crash_err or rdata or (dj_audit and dj_audit.get("total_declared_joints", 0) > 0):
            counts = (rdata or {}).get("counts", {})
            findings = (rdata or {}).get("findings", (rdata or {}).get("defects", []))
            if counts:
                n_bodies = int(counts.get("structural_bodies", 0))
                n_grounded = int(counts.get("grounded_structural", 0))
                n_detached = int(counts.get("detached_structural", 0))
                n_fasteners = int(counts.get("fasteners_audited", 0))
                n_bolts = int(counts.get("bolted_edges", 0)) + int(counts.get("declared_edges", 0))
                n_fail = int(counts.get("critical", 0)) + int(counts.get("fail", 0))
                n_warn = int(counts.get("warn", 0))
            else:
                n_bodies = len((rdata or {}).get("structural_bodies", (rdata or {}).get("bodies", [])))
                n_grounded = len((rdata or {}).get("grounded_bodies", []))
                n_detached = len((rdata or {}).get("detached_bodies", []))
                n_fasteners = 0
                n_bolts = len((rdata or {}).get("bolted_edges", (rdata or {}).get("fasteners", [])))
                n_fail = sum(1 for d in findings if d.get("severity") in ("CRITICAL", "FAIL"))
                n_warn = sum(1 for d in findings if d.get("severity") == "WARN")

            dj_fail = int(dj_audit["failed"]) if dj_audit else 0
            dj_warn = int(dj_audit["warned"]) if dj_audit else 0
            dj_tot = int(dj_audit["total_declared_joints"]) if dj_audit else 0
            dj_pass = int(dj_audit["passed"]) if dj_audit else 0
            n_fail += dj_fail + (1 if ret_crash_err else 0)
            n_warn += dj_warn

            base_pass = bool(rdata.get("pass", False)) if rdata is not None else (not bool(ret_crash_err))
            st = Status.FAIL if (ret_crash_err or n_fail > 0 or n_detached > 0 or not base_pass) else (Status.WARN if n_warn > 0 else Status.PASS)
            culprits: List[Culprit] = []
            if ret_crash_err:
                culprits.append(Culprit(str(asm_sc.name if asm_sc else "retention_audit"), ret_crash_err, Status.FAIL))
            if n_bodies == 0 and st == Status.PASS:
                # Nothing was looked at, so nothing passed.
                st = Status.UNVERIFIED
                culprits.append(Culprit(str(asm_sc.name if asm_sc else "assembly"), "The retention audit has not looked at any part yet.", Status.UNVERIFIED, suggested_fix="Set mechanical.run_live_cad: true, or run the grade with --live-cad."))
            if dj_audit:
                culprits.extend(c for c in dj_audit.get("culprits", []) if c.severity == Status.FAIL)
            culprits.extend(
                Culprit(
                    entity=str(d.get("body", d.get("fastener", "assembly"))),
                    message=str(d.get("message", d.get("code", "retention defect"))),
                    severity=Status.FAIL if d.get("severity") in ("CRITICAL", "FAIL") else Status.WARN,
                )
                for d in findings[:10]
            )
            if dj_audit:
                culprits.extend(c for c in dj_audit.get("culprits", []) if c.severity != Status.FAIL)

            ret_metrics = [
                Metric("Structural Bodies Grounded", f"{n_grounded}/{n_bodies}", "", f"{n_bodies}/{n_bodies}", 1.0 if n_detached == 0 else -1.0, Status.PASS if n_detached == 0 else Status.FAIL),
                Metric("Fasteners Audited", n_fasteners),
                Metric("Verified Joint Links", n_bolts),
                Metric("CRITICAL/FAIL Defects", n_fail, "", "0", 1.0 if n_fail == 0 else -1.0, Status.PASS if n_fail == 0 else Status.FAIL),
                Metric("Warnings", n_warn, "", "0", 0.5 if n_warn == 0 else 0.0, Status.PASS if n_warn == 0 else Status.WARN),
            ]
            if dj_audit and dj_tot > 0:
                ret_metrics.append(
                    Metric(
                        "Declared Joints B-Rep Proof",
                        f"{dj_pass}/{dj_tot} OK",
                        "",
                        f"{dj_tot}/{dj_tot} backed",
                        1.0 if dj_fail == 0 else -float(dj_fail),
                        Status.PASS if (dj_fail == 0 and dj_warn == 0) else (Status.WARN if dj_fail == 0 else Status.FAIL),
                    )
                )

            dj_note = f"; declared joints proof: {dj_pass}/{dj_tot} PASS ({dj_fail} FAIL)" if dj_audit and dj_tot > 0 else ""
            cards.append(
                GradeCard(
                    check_id="mech.retention_graph",
                    title="6-DOF Structural Retention, Load-Path & Declared-Joint B-Rep Proof",
                    discipline="assembly",
                    tier=Tier.T1_LIVE_GEOM,
                    status=st,
                    summary=(
                        f"Audited {n_bodies} structural bodies ({n_grounded}/{n_bodies} grounded, {n_detached} detached), "
                        f"{n_fasteners} fasteners & {n_bolts} joint links: {n_fail} FAIL, {n_warn} WARN{dj_note}."
                    ),
                    solver="cad_adapters.solidcraft.retention_audit + retention_joint_proof",
                    margin=1.0 if st == Status.PASS else -1.0,
                    metrics=ret_metrics,
                    culprits=culprits[:18],
                    raw={"declared_joint_audit": {k: v for k, v in dj_audit.items() if k != "culprits"}} if dj_audit else {},
                )
            )

        # ------------------------------------------------------------------
        # 5. Assembly Sequence & Visual Storyboard (with Fail-Closed Interference Check)
        # ------------------------------------------------------------------
        asm_gif = design.resolve_path(reports_cfg["assembly_gif"]) if "assembly_gif" in reports_cfg else None
        asm_sb = design.resolve_path(reports_cfg["assembly_storyboard"]) if "assembly_storyboard" in reports_cfg else None
        asm_plan_path = design.resolve_path(reports_cfg["assembly_plan"]) if "assembly_plan" in reports_cfg else None
        if asm_plan_path is None and asm_gif is not None:
            for cand in (asm_gif.with_name("assembly_plan.json"), asm_gif.with_suffix(".json")):
                if cand.exists():
                    asm_plan_path = cand
                    break
        if (asm_plan_path and asm_plan_path.exists()) or (asm_gif and asm_gif.exists()):
            arts: List[ArtifactRef] = []
            if asm_gif and asm_gif.exists():
                arts.append(ArtifactRef("Assembly Sequence Animation", str(asm_gif), "gif"))
            if asm_sb and asm_sb.exists():
                arts.append(ArtifactRef("Assembly Storyboard", str(asm_sb), "image"))
            asm_culprits = list(interf_culprits)
            pdata = _load_json(asm_plan_path) if (asm_plan_path and asm_plan_path.exists()) else None
            if pdata is not None:
                trapped = list(pdata.get("trapped", []) or [])
                assembleable = bool(pdata.get("assembleable", False))
                if not assembleable or trapped:
                    asm_culprits.append(
                        Culprit(
                            entity=asm_plan_path.name if asm_plan_path else "assembly_plan",
                            message=f"Assembly plan reported assembleable={assembleable}, trapped={len(trapped)} ({', '.join(str(t) for t in trapped[:6])}).",
                            severity=Status.FAIL,
                        )
                    )
                asm_status = Status.FAIL if asm_culprits else Status.PASS
                asm_summary = (
                    "Verified modular assembly sequence with 0 trapped parts and 0 static B-Rep collisions (positive-control canary verified)."
                    if (asm_status == Status.PASS and interf_res and interf_res.get("canary_verified"))
                    else (
                        f"BLOCKED: Assembly sequence check caught {len(asm_culprits)} issue(s)!"
                        if asm_culprits
                        else "Verified modular assembly sequence plan (assembleable=True, 0 trapped parts; run `--live-cad` for interference canary)."
                    )
                )
            else:
                # Never award PASS purely because a GIF file exists without an assembly_plan.json verdict.
                asm_status = Status.FAIL if asm_culprits else Status.UNVERIFIED
                asm_summary = (
                    f"BLOCKED: Fail-closed B-Rep interference check caught {len(asm_culprits)} issue(s)!"
                    if asm_culprits
                    else "Assembly GIF exists, but no `assembly_plan.json` assembleable/trapped verdict was found (UNVERIFIED)."
                )
            cards.append(
                GradeCard(
                    check_id="mech.assembly_sequence",
                    title="Autonomous Disassembly & Tool-Clearance Plan",
                    discipline="assembly",
                    tier=Tier.T1_LIVE_GEOM,
                    status=asm_status,
                    summary=asm_summary,
                    solver="cad_adapters.solidcraft.assembly_planner",
                    margin=1.0 if asm_status == Status.PASS else (0.0 if asm_status == Status.UNVERIFIED else -1.0),
                    culprits=asm_culprits,
                    artifacts=arts,
                )
            )

        elif (design.project_root / "assembly.yaml").is_file():
            card = _build_plan_card(design.project_root)
            if card:
                cards.append(card)

        # ------------------------------------------------------------------
        # 6. Parametric Adaptation Stress-Test
        # ------------------------------------------------------------------
        adapt_path = design.resolve_path(reports_cfg["adapt_check"]) if "adapt_check" in reports_cfg else None
        if adapt_path and adapt_path.exists():
            adata = _load_json(adapt_path) or {}
            ok = bool(adata.get("pass", False))
            cases = adata.get("cases", [])
            n_failed = sum(1 for c in cases if not c.get("pass", False))
            n_errs = sum(len(c.get("errors", [])) for c in cases)
            if not ok or n_failed > 0:
                adapt_st = Status.FAIL
                adapt_sum = f"Swept {len(cases)} parametric perturbation case(s): {n_failed} failed ({n_errs} timeline rebuild error(s))."
            elif len(cases) == 0:
                adapt_st = Status.UNVERIFIED
                adapt_sum = "Parametric adaptation report has 0 sweep cases (UNVERIFIED)."
            else:
                adapt_st = Status.PASS
                adapt_sum = f"Swept {len(cases)} parametric perturbation case(s) with 0 timeline rebuild errors."
            cards.append(
                GradeCard(
                    check_id="mech.parametric_adapt",
                    title="Parametric Adaptation Stress-Test",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=adapt_st,
                    summary=adapt_sum,
                    solver="cad_adapters.solidcraft.adapt_check",
                    margin=1.0 if adapt_st == Status.PASS else (0.0 if adapt_st == Status.UNVERIFIED else -float(max(n_failed, 1))),
                    metrics=[
                        Metric("Perturbation Cases", len(cases)),
                        Metric("Failed Cases", n_failed, "", "0", 1.0 if n_failed == 0 else -float(n_failed), Status.PASS if n_failed == 0 else Status.FAIL),
                        Metric("Rebuild Status", "PASS" if adapt_st == Status.PASS else ("UNVERIFIED" if adapt_st == Status.UNVERIFIED else "FAIL"), "", "PASS", status=adapt_st),
                    ],
                )
            )

        # ------------------------------------------------------------------
        # 7. Static Unilateral-Contact & Friction Voxel FEA
        # ------------------------------------------------------------------
        fea_path = design.resolve_path(reports_cfg["fea_static"]) if "fea_static" in reports_cfg else None
        if fea_path and fea_path.exists():
            fdata = _load_json(fea_path) or {}
            mat = fdata.get("material") if isinstance(fdata.get("material"), dict) else {}
            yield_mpa = float(mat.get("yield_MPa", 45.0))
            interlayer_mpa = float(mat.get("interlayer_yield_MPa", 28.0))
            vm_p99_lim = yield_mpa / 2.0
            z_peel_lim = interlayer_mpa / 2.0

            sf_p99 = float(fdata.get("safety_factor_p99", 0.0))
            u_max = float(fdata.get("u_max_mm", 0.0))
            vm_max = float(fdata.get("sigma_vm_max_MPa", 0.0))
            vm_p99 = float(fdata.get("sigma_vm_p99_MPa", 0.0))
            z_peel = float(fdata.get("sigma_z_interlayer_p99_MPa", 0.0))
            contact = fdata.get("contact") if isinstance(fdata.get("contact"), dict) else {}
            slip_sf = float(contact.get("friction_slip_sf", 0.0))
            f_bal_err = float(contact.get("force_balance_err_N", 0.0))
            clamp_slip = bool(contact.get("clamp_slip_or_liftoff", False))
            preload_n = float(fdata.get("preload_total_N", 0.0))

            vm_p99_st = Status.PASS if vm_p99 <= vm_p99_lim else Status.FAIL
            vm_max_st = Status.PASS if vm_max <= yield_mpa else (Status.WARN if vm_max <= 1.25 * yield_mpa else Status.FAIL)
            z_peel_st = Status.PASS if z_peel <= z_peel_lim else Status.FAIL
            u_st = Status.PASS if u_max <= 1.0 else (Status.WARN if u_max <= 2.0 else Status.FAIL)
            slip_st = Status.FAIL if clamp_slip else (Status.PASS if slip_sf >= 1.5 else Status.MARGINAL)

            culprits_fea: List[Culprit] = []
            status_fea = Status.PASS
            if sf_p99 < 2.0 or u_max > 2.0 or z_peel > z_peel_lim or clamp_slip:
                status_fea = Status.FAIL
                reasons_fea: List[str] = []
                if sf_p99 < 2.0:
                    reasons_fea.append(f"SF_p99={sf_p99:.2f} < 2.0")
                if u_max > 2.0:
                    reasons_fea.append(f"u_max={u_max:.2f} mm > 2.0 mm")
                if z_peel > z_peel_lim:
                    reasons_fea.append(f"Z-peel={z_peel:.2f} MPa > {z_peel_lim:.1f} MPa")
                if clamp_slip:
                    reasons_fea.append(f"CLAMP_SLIP_OR_LIFTOFF (friction_slip_sf={slip_sf:.2f})")
                culprits_fea.append(Culprit(str(fdata.get("loadcase_name", "FEA_Loadcase")), "; ".join(reasons_fea), Status.FAIL))
            elif slip_sf < 1.5 or preload_n == 0.0:
                status_fea = Status.MARGINAL
                culprits_fea.append(
                    Culprit(
                        fea_path.name,
                        f"Stress margin passes (SF_p99={sf_p99:.1f}x, u_max={u_max:.2f}mm), but preload={preload_n:.0f} N yielded low friction_slip_sf={slip_sf:.2f} (force_balance_err={f_bal_err:.1f} N).",
                        Status.MARGINAL,
                        suggested_fix="Add explicit bolt preloads into the FEA loadcase and re-verify with CalculiX nonlinear contact.",
                    )
                )
            plot_file = fdata.get("plot_file")
            arts = [ArtifactRef("Voxel FEA Stress & Deflection Heatmap", plot_file, "image")] if plot_file and Path(plot_file).exists() else []
            cards.append(
                GradeCard(
                    check_id="mech.fea_static_contact",
                    title="Static Contact & Bolted-Joint Voxel FEA",
                    discipline="structure",
                    tier=Tier.T1_LIVE_GEOM,
                    status=status_fea,
                    summary=(
                        f"{fdata.get('loadcase_name', 'Peak Static Load')}: u_max={u_max:.2f} mm, "
                        f"VM_p99={vm_p99:.2f} MPa (SF={sf_p99:.1f}x), Z-peel={z_peel:.2f} MPa, friction_slip_sf={slip_sf:.2f}."
                    ),
                    solver="cad_adapters.solidcraft.fea_check",
                    margin=round(min(sf_p99 - 2.0, interlayer_mpa / max(z_peel, 1e-6) - 2.0, slip_sf - 1.0), 2),
                    confidence_note="Orthotropic voxel FEA; validate critical brackets with Tier-2 CalculiX continuum FEA (`env-fea`) & bench coupon.",
                    metrics=[
                        Metric("Max Deflection", round(u_max, 3), "mm", "<= 1.0 mm", round(1.0 - u_max, 2), u_st),
                        Metric("Von Mises (p99)", round(vm_p99, 2), "MPa", f"<= {vm_p99_lim:.1f} MPa", round(sf_p99 - 1.0, 2), vm_p99_st),
                        Metric("Von Mises (Peak)", round(vm_max, 2), "MPa", f"<= {yield_mpa:.1f} MPa", round(yield_mpa / max(vm_max, 1e-6) - 1.0, 2), vm_max_st),
                        Metric("Interlayer Z-Peel (p99)", round(z_peel, 2), "MPa", f"<= {z_peel_lim:.1f} MPa", round(interlayer_mpa / max(z_peel, 1e-6) - 1.0, 2), z_peel_st),
                        Metric("Friction Slip SF", round(slip_sf, 2), "x", ">= 1.5x", round(slip_sf - 1.5, 2), slip_st),
                    ],
                    culprits=culprits_fea,
                    artifacts=arts,
                )
            )

        return cards
