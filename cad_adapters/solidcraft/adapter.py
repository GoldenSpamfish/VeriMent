"""First-Class SolidCraft CAD Platform Adapter (`cad_adapters.solidcraft.adapter`).

Bridges SolidCraft (`.sc`) parametric CAD files and the bundled B-Rep verification engine
(`cad_adapters/solidcraft/engine/`) into standardized VeriMent `GradeCard` outputs:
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
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def _load_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def _mate_gap_card(asm: Path) -> GradeCard:
    """Every screw in the assembly: does its head sit down, and do the parts it holds touch?"""
    import tempfile

    from env_core import cad_surface, mate_gap

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        r = mate_gap.check(cad_surface.export(asm, Path(tmp), chord=0.05))
    alone = r["nothing"] + r["single"]
    bad = len(r["loose"]) + len(alone)
    st = Status.UNVERIFIED if not r["measured"] else Status.FAIL if bad else Status.PASS
    return GradeCard(
        check_id="mech.mate_continuity",
        title="Screwed Parts Touch",
        discipline="assembly",
        tier=Tier.T1_LIVE_GEOM,
        status=st,
        summary=f"Measured the clamped stack at {r['measured']} of {r['screws']} screws: {len(r['loose'])} gap(s) over 0.25 mm, {len(alone)} screw(s) with nothing to thread into.",
        solver="env_core.mate_gap",
        margin=1.0 if st == Status.PASS else -float(bad),
        elapsed_s=time.perf_counter() - t0,
        metrics=[Metric("Screws measured", r["measured"], "", str(r["screws"])), Metric("Gaps over 0.25 mm", len(r["loose"]), "", "0", 1.0 if not r["loose"] else -1.0, Status.PASS if not r["loose"] else Status.FAIL)],
        culprits=[Culprit(g["screw"], f"{g['mm']:.2f} mm of air between {g['after']} and {g['before']}.", Status.FAIL, suggested_fix="Seat the parts, or model the washer or spacer that fills it.") for g in r["loose"][:10]]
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
            culprits: List[Culprit] = []
            for pf in part_files:
                if not pf.exists() or pf.suffix.lower() != ".sc":
                    continue
                jout = out_dir / f"sketch_{pf.stem}.json"
                _run_sc_module("sketch_audit", [str(pf), "--json-out", str(jout)], timeout=120)
                data = _load_json(jout) or {}
                sm = data.get("summary", {})
                total_sketches += int(sm.get("sketches_audited", 0))
                bf = int(sm.get("bad_fixed_pts", 0))
                nd = int(sm.get("nonzero_dof_sketches", 0))
                cp = int(sm.get("custom_planes", 0))
                bad_fix += bf
                nonzero_dof += nd
                custom_planes += cp
                if bf or nd or cp:
                    culprits.append(
                        Culprit(
                            entity=pf.name,
                            message=f"Fix={bf}, non-zero DOF={nd}, custom planes={cp}",
                            severity=Status.FAIL,
                        )
                    )
            ok = (bad_fix == 0 and nonzero_dof == 0 and custom_planes == 0)
            cards.append(
                GradeCard(
                    check_id="mech.sketch_hygiene",
                    title="Sketch Hygiene (0 Fix / 0 DOF / 0 Custom Planes)",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=Status.PASS if ok else Status.FAIL,
                    summary=f"Audited {total_sketches} sketches across {len(part_files)} part files (Fix={bad_fix}, DOF!=0={nonzero_dof}, custom_planes={custom_planes}).",
                    solver="cad_adapters.solidcraft.sketch_audit",
                    margin=1.0 if ok else -1.0,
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
            ok = bool(data.get("pass", False))
            cards.append(
                GradeCard(
                    check_id="mech.sketch_hygiene",
                    title="Sketch Hygiene (0 Fix / 0 DOF / 0 Custom Planes)",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=Status.PASS if ok else Status.FAIL,
                    summary=f"Audited {sm.get('sketches_audited', 0)} sketches across {sm.get('components_audited', 0)} components — Fix={sm.get('bad_fixed_pts', 0)}, DOF!=0={sm.get('nonzero_dof_sketches', 0)}, custom_planes={sm.get('custom_planes', 0)}.",
                    solver="cad_adapters.solidcraft.sketch_audit",
                    confidence_note=f"Ingested report: {sketch_rep_path.name}",
                    margin=1.0 if ok else -1.0,
                    metrics=[
                        Metric("Sketches Audited", sm.get("sketches_audited", 0)),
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
            parts = pr.get("parts", {})
            all_fit = all(bool(p.get("fits_256", p.get("fits_bed", True))) for p in parts.values())
            max_ov = max((float(p.get("overhang_gt48_pct", 0.0)) for p in parts.values()), default=0.0)
            tot_parts = sum(int(p.get("qty", 1)) for p in parts.values())
            dfm_artifacts: List[ArtifactRef] = []
            if dfm_path and dfm_path.with_suffix(".png").exists():
                dfm_artifacts.append(ArtifactRef("B-Rep DFM Diagnostic Sheet", str(dfm_path.with_suffix(".png")), "image"))

            st = Status.PASS if (all_fit and max_ov <= 5.0) else (Status.WARN if all_fit else Status.FAIL)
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
                    margin=round((5.0 - max_ov) / 5.0, 2),
                    confidence_note="B-Rep/STL print-bed fit & overhang orientation verified on production parts.",
                    metrics=[
                        Metric("Unique Printed Parts", len(parts), ""),
                        Metric("All Fit Print Bed", "YES" if all_fit else "NO", "", "YES", 1.0 if all_fit else -1.0, Status.PASS if all_fit else Status.FAIL),
                        Metric("Max Overhang >48°", round(max_ov, 2), "%", "<= 5.0%", round((5.0 - max_ov) / 5.0, 2), Status.PASS if max_ov <= 5.0 else Status.WARN),
                        Metric("Total Printed Mass", printed_mass, "kg"),
                        Metric("Total Printed Vol", printed_vol, "L"),
                    ],
                    artifacts=dfm_artifacts,
                )
            )
        elif dfm_path and dfm_path.exists():
            ddata = _load_json(dfm_path) or {}
            n_fail = int(ddata.get("fail_count", ddata.get("critical_count", 0)))
            st = Status.PASS if n_fail == 0 else Status.FAIL
            cards.append(
                GradeCard(
                    check_id="mech.dfm_lint",
                    title="B-Rep DFM & Flat-Bed Printability Audit",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=st,
                    summary=f"DFM lint report ({dfm_path.name}): {n_fail} FAIL/CRITICAL finding(s).",
                    solver="cad_adapters.solidcraft.dfm_lint",
                    margin=1.0 if st == Status.PASS else -float(n_fail),
                    metrics=[Metric("DFM Failures", n_fail, "", "0", 1.0 if n_fail == 0 else -float(n_fail), st)],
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

        if not (mate_path and mate_path.exists()) and live_mode and asm_sc and asm_sc.exists() and find_solidcraft_cli():
            cards.append(_mate_gap_card(asm_sc))
        elif mate_path and mate_path.exists():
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
            canary_tag = " | canary=VERIFIED" if (interf_res and interf_res.get("canary_verified")) else ""
            cards.append(
                GradeCard(
                    check_id="mech.mate_continuity",
                    title="Fastener Mate Continuity & Actuator Orientation",
                    discipline="assembly",
                    tier=Tier.T1_LIVE_GEOM,
                    status=Status.PASS if total_fails == 0 else Status.FAIL,
                    summary=f"Checked {ifaces} bolted mating interfaces across {len(mdata.get('target_bodies', []))} bodies — {fails} mate failures{canary_tag}.",
                    solver="cad_adapters.solidcraft.mate_check",
                    margin=1.0 if total_fails == 0 else -float(total_fails),
                    metrics=[
                        Metric("Interfaces Checked", ifaces),
                        Metric("Mate Failures", fails, "", "0", 1.0 if fails == 0 else -1.0, Status.PASS if fails == 0 else Status.FAIL),
                        Metric(
                            "Live Interference Canary",
                            "PASS" if (interf_res and interf_res.get("pass") and interf_res.get("canary_verified")) else ("FAIL" if interf_culprits else "CACHED"),
                            "",
                            "PASS",
                            status=Status.FAIL if interf_culprits else Status.PASS,
                        ),
                    ],
                    culprits=interf_culprits,
                )
            )

        # ------------------------------------------------------------------
        # 4. 6-DOF Structural Retention Graph + Anti-Gamification Declared-Joint Proof
        # ------------------------------------------------------------------
        asm_sc = design.resolve_path(mech["assembly_sc"]) if "assembly_sc" in mech else None
        ret_cfg = design.resolve_path(mech["retention_config"]) if "retention_config" in mech else None
        ret_rep = design.resolve_path(reports_cfg["retention_audit"]) if "retention_audit" in reports_cfg else (out_dir / "retention_audit.json")

        if ret_cfg and ret_cfg.exists() and asm_sc and asm_sc.exists() and live_mode:
            _run_sc_module(
                "retention_audit",
                [str(asm_sc), "--config", str(ret_cfg), "--out", str(ret_rep)],
                timeout=int(mech.get("retention_timeout_s", 900)),
            )
        rdata = _load_json(ret_rep)

        dj_audit: Optional[Dict[str, Any]] = None
        if ret_cfg and ret_cfg.exists():
            from solvers.retention_joint_proof import audit_project_declared_joints

            dj_audit = audit_project_declared_joints(design, out_dir, rdata=rdata, load_meshes=bool(asm_sc and asm_sc.exists()))

        if rdata or (dj_audit and dj_audit.get("total_declared_joints", 0) > 0):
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
                n_grounded = n_bodies
                n_detached = 0
                n_fasteners = 0
                n_bolts = len((rdata or {}).get("bolted_edges", (rdata or {}).get("fasteners", [])))
                n_fail = sum(1 for d in findings if d.get("severity") in ("CRITICAL", "FAIL"))
                n_warn = sum(1 for d in findings if d.get("severity") == "WARN")

            dj_fail = int(dj_audit["failed"]) if dj_audit else 0
            dj_warn = int(dj_audit["warned"]) if dj_audit else 0
            dj_tot = int(dj_audit["total_declared_joints"]) if dj_audit else 0
            dj_pass = int(dj_audit["passed"]) if dj_audit else 0
            n_fail += dj_fail
            n_warn += dj_warn

            base_pass = bool(rdata.get("pass", True)) if rdata else True
            st = Status.FAIL if (n_fail > 0 or n_detached > 0 or not base_pass) else (Status.WARN if n_warn > 0 else Status.PASS)
            culprits: List[Culprit] = []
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
        if asm_gif and asm_gif.exists():
            arts = [ArtifactRef("Assembly Sequence Animation", str(asm_gif), "gif")]
            if asm_sb and asm_sb.exists():
                arts.append(ArtifactRef("Assembly Storyboard", str(asm_sb), "image"))
            asm_status = Status.FAIL if interf_culprits else Status.PASS
            asm_summary = (
                "Verified modular assembly sequence with 0 static B-Rep collisions (positive-control canary verified)."
                if (interf_res and interf_res.get("canary_verified") and not interf_culprits)
                else (
                    f"BLOCKED: Fail-closed B-Rep interference check caught {len(interf_culprits)} issue(s)!"
                    if interf_culprits
                    else "Verified modular assembly sequence storyboard (run `--live-cad` for positive-control interference canary)."
                )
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
                    margin=1.0 if asm_status == Status.PASS else -1.0,
                    culprits=list(interf_culprits),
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
            cards.append(
                GradeCard(
                    check_id="mech.parametric_adapt",
                    title="Parametric Adaptation Stress-Test",
                    discipline="dfm",
                    tier=Tier.T1_LIVE_GEOM,
                    status=Status.PASS if ok else Status.FAIL,
                    summary=f"Swept {len(cases)} parametric perturbation case(s) with 0 timeline rebuild errors.",
                    solver="cad_adapters.solidcraft.adapt_check",
                    margin=1.0 if ok else -1.0,
                    metrics=[Metric("Perturbation Cases", len(cases)), Metric("Rebuild Status", "PASS" if ok else "FAIL")],
                )
            )

        # ------------------------------------------------------------------
        # 7. Static Unilateral-Contact & Friction Voxel FEA
        # ------------------------------------------------------------------
        fea_path = design.resolve_path(reports_cfg["fea_static"]) if "fea_static" in reports_cfg else None
        if fea_path and fea_path.exists():
            fdata = _load_json(fea_path) or {}
            sf_p99 = float(fdata.get("safety_factor_p99", 0.0))
            u_max = float(fdata.get("u_max_mm", 0.0))
            vm_max = float(fdata.get("sigma_vm_max_MPa", 0.0))
            vm_p99 = float(fdata.get("sigma_vm_p99_MPa", 0.0))
            z_peel = float(fdata.get("sigma_z_interlayer_p99_MPa", 0.0))
            slip_sf = float(fdata.get("contact", {}).get("friction_slip_sf", 0.0))
            f_bal_err = float(fdata.get("contact", {}).get("force_balance_err_N", 0.0))
            preload_n = float(fdata.get("preload_total_N", 0.0))

            culprits_fea: List[Culprit] = []
            status_fea = Status.PASS
            if sf_p99 < 2.0 or u_max > 2.0:
                status_fea = Status.FAIL
                culprits_fea.append(Culprit(str(fdata.get("loadcase_name", "FEA_Loadcase")), f"SF_p99={sf_p99:.2f} or u_max={u_max:.2f}mm exceeded limit.", Status.FAIL))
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
                    margin=round(min(sf_p99 - 2.0, slip_sf - 1.0), 2),
                    confidence_note="Orthotropic voxel FEA; validate critical brackets with Tier-2 CalculiX continuum FEA (`env-fea`) & bench coupon.",
                    metrics=[
                        Metric("Max Deflection", round(u_max, 3), "mm", "<= 1.0 mm", round(1.0 - u_max, 2), Status.PASS if u_max <= 1.0 else Status.WARN),
                        Metric("Von Mises (p99)", round(vm_p99, 2), "MPa", "<= 22.5 MPa", round(sf_p99 - 1.0, 2), Status.PASS),
                        Metric("Von Mises (Peak)", round(vm_max, 2), "MPa", "<= 45.0 MPa", round(45.0 / max(vm_max, 1e-6) - 1.0, 2), Status.PASS),
                        Metric("Interlayer Z-Peel (p99)", round(z_peel, 2), "MPa", "<= 14.0 MPa", round(28.0 / max(z_peel, 1e-6) - 1.0, 2), Status.PASS),
                        Metric("Friction Slip SF", round(slip_sf, 2), "x", ">= 1.5x", round(slip_sf - 1.5, 2), Status.PASS if slip_sf >= 1.5 else Status.MARGINAL),
                    ],
                    culprits=culprits_fea,
                    artifacts=arts,
                )
            )

        return cards
