"""Unified CLI entrypoints for Antigravity Hardware Verification Environment."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any
import webbrowser

if TYPE_CHECKING:
    from env_core.schema import DesignIR


def _configure_stdio() -> None:
    """Prevent Windows cp1252 UnicodeEncodeError on non-ASCII terminal characters."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(errors="replace")
            except Exception:
                pass


def _safe_slug(raw: str, default: str = "targeted", max_len: int = 40) -> str:
    """Sanitize CLI scope/body strings into Windows-safe, traversal-free filename slugs."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw or "")).strip("_")
    return cleaned[:max_len].strip("_") or default


def _print_json(payload: Any) -> None:
    try:
        print(json.dumps(payload, indent=2, default=str))
    except UnicodeEncodeError:
        print(json.dumps(payload, indent=2, ensure_ascii=True, default=str))


def _default_out_dir(design: "DesignIR", cli_out: str | None) -> Path:
    if cli_out:
        return Path(cli_out).resolve()
    return (design.project_root / "reports" / "env_dossier").resolve()


def _add_on(ap: argparse.ArgumentParser) -> None:
    def choose(name: str) -> str:
        from env_core import machines

        try:
            if name != machines.HERE:
                machines.get(name)
        except machines.MachineError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from None
        os.environ["VERIMENT_RUN_ON"] = name
        return name

    ap.add_argument("--on", type=choose, metavar="MACHINE", help="Run heavy solvers on this machine (see `env-machines`), or `here`")


def _in_git(root: Path) -> None:
    from env_core import project_git

    said = project_git.started_text(project_git.start(root))
    if said:
        print(said, file=sys.stderr)


def cmd_backends(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(prog="env-backends", description="Inspect available Veriment execution backends and CAD adapters.")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    ap.add_argument("--refresh", action="store_true", help="Bypass cached backend probes")
    args = ap.parse_args(argv)

    from env_core.backends import probe_backends

    probes = probe_backends(force=args.refresh)
    adapters: list[dict[str, Any]] = []
    try:
        from cad_adapters import list_cad_adapters

        adapters = list(list_cad_adapters())
    except Exception:
        pass

    if args.json:
        _print_json({
            "backends": {k: v.to_dict() for k, v in probes.items()},
            "cad_adapters": adapters,
        })
        return 0

    print("\n=== Veriment Execution Backends ===")
    for _, b in probes.items():
        tag = "[READY]" if b.available else "[  -  ]"
        print(f"  {tag} {b.name:28s} | {b.detail}")
    if adapters:
        print("\n=== Registered CAD Platform Adapters ===")
        for ad in adapters:
            tag = "[READY]" if ad["available"] else "[  -  ]"
            exts = ", ".join(ad["file_extensions"])
            print(f"  {tag} {ad['adapter_id']:14s} ({exts:24s}) | {ad['detail']}")
    return 0


def cmd_grade(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Run verification solvers and generate Go/No-Go Readiness Dossier.")
    ap.add_argument("manifest", help="Path to project system.yaml (or project directory)")
    ap.add_argument("--out", help="Output directory for reports, plots, and readiness_dossier.html")
    ap.add_argument("--max-tier", type=int, default=2, help="Maximum solver tier to execute (0, 1, or 2)")
    ap.add_argument("--only", nargs="*", help="Optional subset of solver IDs to run")
    ap.add_argument("--check", nargs="*", help="Optional subset of check IDs to run (e.g. mech.thin_wall_sharp_edges)")
    ap.add_argument("--body", nargs="*", help="Optional subset of CAD body names/substrings to audit (fast targeted iteration)")
    ap.add_argument(
        "--discipline",
        nargs="*",
        help="Run subsystem-scoped loop for one or more disciplines (e.g. mechanical, electronics, thermal, software, fluids)",
    )
    ap.add_argument("--force", action="store_true", help="Bypass cache and recompute all solvers")
    ap.add_argument("--live-cad", action="store_true", help="Re-run live SolidCraft B-Rep checks (sketch/retention)")
    ap.add_argument("--no-plots", action="store_true", help="Skip generating matplotlib PNG plots for fast headless edit-grade loops")
    ap.add_argument("--open", action="store_true", help="Open readiness_dossier.html in browser when done")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON verdict, coverage, and grade cards")
    _add_on(ap)
    args = ap.parse_args(argv)

    from env_core.coverage import evaluate_coverage, expand_disciplines, load_design_blueprint
    from env_core.dossier import generate_dossier
    from env_core.registry import REGISTRY
    from env_core.schema import DesignIR
    from solvers import load_all_solvers

    load_all_solvers()
    design = DesignIR.load(args.manifest)
    _in_git(design.project_root)
    REGISTRY.load_project_plugins(design)
    if args.live_cad:
        design.mechanical["run_live_cad"] = True
    if args.body:
        design.mechanical["target_bodies"] = list(args.body)
    if args.no_plots or os.environ.get("VERIMENT_SKIP_PLOTS", "").strip().lower() in ("1", "true", "yes", "on"):
        design.raw["_skip_plots"] = True
    out_dir = _default_out_dir(design, args.out)

    known_solvers = {s.solver_id for s in REGISTRY.all_specs()}
    only_solvers: list[str] | None = None
    if args.only is not None:
        unknown_s = [s for s in args.only if s not in known_solvers]
        if unknown_s:
            print(
                f"error: unknown solver ID(s) in --only: {', '.join(unknown_s)}. "
                f"Known solvers: {', '.join(sorted(known_solvers))}",
                file=sys.stderr,
            )
            return 2
        if not args.only:
            print("error: --only requires at least one solver ID.", file=sys.stderr)
            return 2
        only_solvers = list(dict.fromkeys(args.only))

    if args.check is not None:
        if not args.check:
            print("error: --check requires at least one check ID.", file=sys.stderr)
            return 2
        unknown_c = [cid for cid in args.check if not REGISTRY.has_solver_for(cid)]
        if unknown_c:
            print(f"error: no registered solver for check ID(s): {', '.join(unknown_c)}", file=sys.stderr)
            return 2
        chk_solvers = REGISTRY.solvers_for_checks(args.check)
        only_solvers = list(dict.fromkeys((only_solvers or []) + chk_solvers))

    disc_set = expand_disciplines(args.discipline)
    cards_filename = "grade_cards.json"
    html_filename = "readiness_dossier.html"
    cov_filename = "coverage_report.json"
    scope_tag = ""

    if disc_set:
        bp = load_design_blueprint(design)
        bp_disciplines = {spec.get("discipline", "general") for spec in bp}
        target_checks = [
            spec["id"]
            for spec in bp
            if spec.get("discipline", "general") in disc_set or spec["id"] == "sys.requirements_integrity"
        ]
        if not any(spec.get("discipline", "general") in disc_set for spec in bp):
            print(
                f"error: no blueprint checks match --discipline {', '.join(args.discipline or [])}. "
                f"Available disciplines: {', '.join(sorted(bp_disciplines))}",
                file=sys.stderr,
            )
            return 2
        disc_solvers = REGISTRY.solvers_for_checks(target_checks)
        only_solvers = [s for s in disc_solvers if (only_solvers is None or s in only_solvers)]
        if not only_solvers:
            print(
                f"error: empty solver selection after intersecting --discipline with --only/--check.",
                file=sys.stderr,
            )
            return 2
        raw_slug = "_".join(str(x).strip().lower() for x in (args.discipline or []) if str(x).strip())
        slug = _safe_slug(raw_slug, default="subsystem")
        scope_tag = f" | scope={','.join(args.discipline or [])}"
        cards_filename = f"subsystem_{slug}_cards.json"
        html_filename = f"subsystem_{slug}.html"
        cov_filename = f"subsystem_{slug}_coverage.json"
    elif args.check or args.body:
        slug_bits = [str(x).replace(".", "_") for x in (args.check or [])] + [str(b) for b in (args.body or [])]
        slug = _safe_slug("_".join(slug_bits), default="targeted")
        scope_tag = f" | targeted={slug}"
        cards_filename = f"targeted_{slug}_cards.json"
        html_filename = f"targeted_{slug}.html"
        cov_filename = f"targeted_{slug}_coverage.json"

    if not args.json:
        print(f"\n=== Grading {design.name} ({design.project_id} | domain={design.domain}{scope_tag}) ===")
    cards = REGISTRY.run_all(
        design,
        out_dir,
        max_tier=args.max_tier,
        only_solvers=only_solvers,
        force=args.force,
        cards_filename=cards_filename,
    )
    cov = evaluate_coverage(design, cards, REGISTRY, disciplines=disc_set)
    html_path = generate_dossier(
        design,
        cards,
        cov,
        out_dir,
        filename=html_filename,
        coverage_filename=cov_filename,
        force=args.force,
    )

    if args.json:
        _print_json({
            "project_id": design.project_id,
            "name": design.name,
            "domain": design.domain,
            "verdict": cov.verdict,
            "verdict_reason": cov.verdict_reason,
            "coverage": cov.to_dict(),
            "cards": [c.to_dict() for c in cards],
            "dossier_html": str(html_path),
        })
    else:
        print(f"\nVERDICT: {cov.verdict}  (CDR coverage: {cov.coverage_pct:.1f}% | "
              f"PASS={cov.gate1_pass_count}, WARN/MARG={cov.gate1_marginal_count}, "
              f"FAIL={cov.gate1_fail_count}, UNVERIFIED={cov.gate1_unverified_count})")
        print(f"Reason : {cov.verdict_reason}")
        print("-" * 82)
        for item in cov.items:
            if item.gate != "gate1_cdr":
                continue
            c_sum = item.card.summary if item.card else f"[UNVERIFIED] {item.rationale}"
            print(f"  [{item.status.value:10s}] T{item.tier} {item.check_id:28s} | {c_sum[:96]}")
        print("-" * 82)
        print(f"Readiness Dossier -> {html_path}")

    if args.open:
        webbrowser.open(html_path.as_uri())
    return 1 if cov.verdict in ("NO_GO", "NOT_CHECKED") else 0


def cmd_dossier(argv: list[str] | None = None) -> int:
    return cmd_grade(argv)


def cmd_tolerance(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Run Monte Carlo feature-correlated tolerance-perturbed assembly simulator.")
    ap.add_argument("manifest", help="Path to project system.yaml")
    ap.add_argument("--out", help="Output directory")
    ap.add_argument("--samples", type=int, default=128, help="Number of LHS/Sobol Monte Carlo trials")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = ap.parse_args(argv)

    from env_core.schema import DesignIR
    from solvers.tolerance_sim import run_tolerance_sim

    design = DesignIR.load(args.manifest)
    design.tolerance["n_samples"] = args.samples
    out_dir = _default_out_dir(design, args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = run_tolerance_sim(design, out_dir)
    if args.json:
        _print_json({"cards": [c.to_dict() for c in cards]})
    else:
        for c in cards:
            print(f"[{c.status.value}] {c.title}: {c.summary}")
            for culp in c.culprits:
                print(f"   - ({culp.severity.value}) {culp.entity}: {culp.message}")
                if culp.suggested_fix:
                    print(f"     Fix: {culp.suggested_fix}")
    return 0 if all(c.status.value != "FAIL" for c in cards) else 1


def cmd_pilot(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Launch a project's live interactive 3D simulator / HITL cockpit plugin.")
    ap.add_argument("manifest", help="Path to project system.yaml")
    ap.add_argument("--port", type=int, default=8765, help="Local HTTP cockpit port (WebSocket uses port + 1)")
    ap.add_argument("--sitl", action="store_true", help="Enable lockstep SITL mode (UDP 9002 + MAVLink UDP 14550)")
    ap.add_argument("--ardupilot-udp", type=int, default=0, help="Optional ArduPilot JSON physics UDP port (e.g. 9002) for SITL/HITL")
    ap.add_argument("--mavlink", default="", help="Optional MAVLink v2 endpoint (e.g. udp:0.0.0.0:14550 or tcp:127.0.0.1:5760)")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser window")
    args = ap.parse_args(argv)

    from env_core.registry import REGISTRY
    from env_core.schema import DesignIR

    design = DesignIR.load(args.manifest)
    REGISTRY.load_project_plugins(design)
    out_dir = _default_out_dir(design, None)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Locate a project-provided `launch_live_pilot` entrypoint inside its loaded solver plugins
    launch_fn = None
    for mod in list(sys.modules.values()):
        if mod is not None and getattr(mod, "__name__", "").startswith("veriment_proj_plugin_") and hasattr(mod, "launch_live_pilot"):
            launch_fn = getattr(mod, "launch_live_pilot")
            break
    if launch_fn is None:
        print(
            "No live cockpit plugin found in `project.solver_plugins` for this project.\n"
            "Tip: Add a project-local cockpit module exposing `launch_live_pilot(design, out_dir, ...)` "
            "to `project.solver_plugins` in system.yaml, or run `env-sitl system.yaml` for automated emulation."
        )
        return 1

    launch_fn(
        design,
        out_dir,
        port=args.port,
        ardupilot_udp_port=args.ardupilot_udp,
        mavlink_endpoint=args.mavlink,
        sitl_primary=bool(args.sitl),
        open_browser=not args.no_browser,
    )
    return 0


def cmd_cfd(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Run OpenFOAM RANS external drag & wake diagnostics in Docker (Tier 2).")
    ap.add_argument("manifest", help="Path to project system.yaml (or standalone .stl file)")
    ap.add_argument("--out", help="Output directory")
    ap.add_argument("--speed", type=float, default=None, help="Freestream water speed (m/s)")
    ap.add_argument("--mesh", choices=["fast", "standard", "fine"], default="fast", help="Mesh resolution preset")
    ap.add_argument("--procs", type=int, default=None, help="MPI parallel cores inside Docker (default: auto physical cores)")
    ap.add_argument("--iters", type=int, default=None, help="Override max SIMPLE iterations")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    _add_on(ap)
    args = ap.parse_args(argv)

    import trimesh
    from env_core.schema import DesignIR
    from solvers.openfoam_drag import build_cfd_grade_card, run_openfoam_cfd, _load_design_cfd_components

    mp = Path(args.manifest).resolve()
    if mp.suffix.lower() == ".stl":
        m = trimesh.load(mp, force="mesh")
        if isinstance(m, trimesh.Scene):
            m = trimesh.util.concatenate(list(m.geometry.values()))
        out_dir = Path(args.out).resolve() if args.out else mp.parent / "cfd_out"
        res = run_openfoam_cfd(
            {mp.stem: m},
            out_dir,
            name=mp.stem,
            speed_mps=args.speed or 2.0,
            mesh_level=args.mesh,
            n_procs=args.procs,
            end_time=args.iters,
        )
        if args.json:
            _print_json(res)
        else:
            print(f"OpenFOAM CFD -> Fd={res['drag_total_N']:.2f} N | Cd={res['cd_stl']:.3f} | A={res['frontal_area_stl_m2']*1e4:.1f} cm2 | plot={res['plot_path']}")
        return 0 if res["converged"] else 1

    design = DesignIR.load(mp)
    out_dir = _default_out_dir(design, args.out)
    cfd_cfg = dict((design.fluids or {}).get("cfd", {}))
    components = _load_design_cfd_components(design, cfd_cfg, out_dir)
    if not components:
        err = "No hull_stl, component_stls, or body_groups configured under `fluids.cfd` in system.yaml."
        if args.json:
            _print_json({"error": err})
        else:
            print(f"Error: {err}")
        return 1
    dims = (design.fluids or {}).get("hull_dims_m", {})
    res = run_openfoam_cfd(
        components,
        out_dir,
        name=design.name,
        speed_mps=args.speed or float(cfd_cfg.get("speed_mps", design.requirements.get("min_cruise_speed_mps", 2.0))),
        rho=float((design.fluids or {}).get("water_density_kg_m3", 1025.0)),
        flow_sign_x=int(cfd_cfg.get("flow_sign_x", -1)),
        mesh_level=args.mesh,
        n_procs=args.procs if args.procs is not None else (int(cfd_cfg["n_procs"]) if "n_procs" in cfd_cfg else None),
        end_time=args.iters,
        analytical_cd=float(dims["cd_surge"]) if "cd_surge" in dims else None,
        analytical_frontal_area_m2=float(dims["frontal_area_m2"]) if "frontal_area_m2" in dims else None,
    )
    card = build_cfd_grade_card(design, res)
    if args.json:
        _print_json({"card": card.to_dict(), "result": res})
    else:
        print(f"[{card.status.value}] {card.title}\n  {card.summary}")
        for c in card.culprits:
            print(f"  - ({c.severity.value}) {c.entity}: {c.message}")
            if c.suggested_fix:
                print(f"    Fix: {c.suggested_fix}")
        print(f"  Plot      -> {res['plot_path']}")
        print(f"  JSON      -> {res['report_path']}")
        if res.get("dataflash_path"):
            print(f"  DataFlash -> {res['dataflash_path']} (valid={res.get('dataflash_valid')}, {res.get('dataflash_packets', 0)} pkts)")
    return 0 if card.status.value != "FAIL" else 1


def cmd_fea(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Run CalculiX heavy continuum static & modal FEA in Docker (Tier 2).")
    ap.add_argument("manifest", help="Path to project system.yaml")
    ap.add_argument("--out", help="Output directory")
    ap.add_argument("--mesh-mm", type=float, default=None, help="Target Gmsh tetrahedral edge length (mm)")
    ap.add_argument("--modes", type=int, default=6, help="Number of modal eigenfrequencies to extract")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    _add_on(ap)
    args = ap.parse_args(argv)

    from env_core.schema import DesignIR
    from solvers.calculix_fea import run_calculix_fea_solver

    design = DesignIR.load(args.manifest)
    design.mechanical.setdefault("calculix", {})["enabled"] = True
    if args.mesh_mm:
        design.mechanical["calculix"]["mesh_size_mm"] = args.mesh_mm
    design.mechanical["calculix"]["n_modes"] = args.modes
    out_dir = _default_out_dir(design, args.out)
    cards = run_calculix_fea_solver(design, out_dir)
    if args.json:
        _print_json({"cards": [c.to_dict() for c in cards]})
    else:
        for c in cards:
            print(f"[{c.status.value}] {c.title}\n  {c.summary}")
            for culp in c.culprits:
                print(f"  - ({culp.severity.value}) {culp.entity}: {culp.message}")
    return 0 if cards and all(c.status.value != "FAIL" for c in cards) else 1


def cmd_sitl(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Run Firmware-in-the-Loop (ArduPilot/PX4) or Virtual-MCU (Arduino/3D-Printer) emulation (Tier 2).")
    ap.add_argument("manifest", help="Path to project system.yaml")
    ap.add_argument("--out", help="Output directory")
    args = ap.parse_args(argv)

    from env_core.registry import REGISTRY
    from env_core.schema import DesignIR
    from solvers import load_all_solvers

    load_all_solvers()
    design = DesignIR.load(args.manifest)
    REGISTRY.load_project_plugins(design)
    out_dir = _default_out_dir(design, args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Check if a project-local solver plugin provides a dedicated `run_project_sitl(design, out_dir)` or `run_ardusub_sitl`
    for mod in list(sys.modules.values()):
        if mod is not None and getattr(mod, "__name__", "").startswith("veriment_proj_plugin_"):
            if hasattr(mod, "run_project_sitl") and hasattr(mod, "build_sitl_grade_card"):
                res = mod.run_project_sitl(design, out_dir)
                card = mod.build_sitl_grade_card(design, res)
                print(f"[{card.status.value}] {card.title}\n  {card.summary}")
                for culp in card.culprits:
                    print(f"  - ({culp.severity.value}) {culp.entity}: {culp.message}")
                if res.get("plot_path"):
                    print(f"  Plot      -> {res['plot_path']}")
                if res.get("report_path"):
                    print(f"  JSON      -> {res['report_path']}")
                return 0 if card.status.value != "FAIL" else 1

    from emulation.sitl_solver import run_generic_emulation

    card = run_generic_emulation(design, out_dir)
    print(f"[{card.status.value}] {card.title}\n  {card.summary}")
    for culp in card.culprits:
        print(f"  - ({culp.severity.value}) {culp.entity}: {culp.message}")
    for art in card.artifacts:
        print(f"  Artifact  -> {art.path}")
    return 0 if card.status.value != "FAIL" else 1


def cmd_lock(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Create or verify cryptographic `requirements.lock.json` to prevent silent spec loosening.")
    ap.add_argument("manifest", help="Path to project system.yaml")
    ap.add_argument("--verify", action="store_true", help="Verify existing requirements.lock.json without writing")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = ap.parse_args(argv)

    from env_core.requirements_lock import evaluate_requirements_integrity, write_requirements_lock
    from env_core.schema import DesignIR

    design = DesignIR.load(args.manifest)
    if args.verify:
        status, metrics, culprits, raw = evaluate_requirements_integrity(design)
        if args.json:
            _print_json({
                "status": status.value,
                "metrics": [m.to_dict() for m in metrics],
                "culprits": [c.to_dict() for c in culprits],
                **raw,
            })
        else:
            print(f"[{status.value}] Requirements lockfile check ({raw['lock_state']} | sha256={raw['current_sha256'][:12]})")
            for c in culprits:
                print(f"  - ({c.severity.value}) {c.entity}: {c.message}")
        return 0 if status.value != "FAIL" else 1

    lp = write_requirements_lock(design)
    status, metrics, culprits, raw = evaluate_requirements_integrity(design, lock_path=lp)
    if args.json:
        _print_json({
            "locked": True,
            "status": status.value,
            "metrics": [m.to_dict() for m in metrics],
            "culprits": [c.to_dict() for c in culprits],
            **raw,
        })
    else:
        print(f"Locked requirements -> {lp} (sha256={raw['current_sha256'][:12]} | status={status.value})")
        for c in culprits:
            print(f"  - ({c.severity.value}) {c.entity}: {c.message}")
    return 0 if status.value != "FAIL" else 1


def cmd_reqs(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Open the Requirements & Lock editor inside Unified env-workbench (or print CLI summary).")
    ap.add_argument("manifest", help="Path to project system.yaml (or project directory)")
    ap.add_argument("--port", type=int, default=8765, help="Local HTTP port for the Unified Workbench (default: 8765)")
    ap.add_argument("--strict-port", action="store_true", help="Fail immediately instead of picking the next free port if --port is occupied")
    ap.add_argument("--cli", action="store_true", help="Print a clean formatted summary table in the terminal instead of launching the web UI")
    ap.add_argument("--no-browser", action="store_true", help="Start the local web server without auto-opening a browser window")
    ap.add_argument("--remote", action="store_true", help="Enable bearer-token remote access for mobile/LAN")
    ap.add_argument("--check", action="store_true", help="List every requirement and where it stands. Exits 1 if one isn't met or the list has gaps")
    ap.add_argument("--json", action="store_true", help="With --check: print JSON")
    ap.add_argument("--import", dest="table", metavar="FILE", help="Read requirements from a Markdown or CSV table (ID, Requirement, Target, Status, Check) into system.yaml")
    ap.add_argument("--record", metavar="ID", help="Write down what shows that a requirement is met, in evidence.yaml")
    ap.add_argument("--how", help="With --record: calculation, cad, simulation, test, measurement, inspection, quote or user")
    ap.add_argument("--result", help="With --record: the number found, in the requirement's unit")
    ap.add_argument("--met", action=argparse.BooleanOptionalAction, default=None, help="With --record: for a target in words")
    ap.add_argument("--says", default="", help="With --record: what was seen, in a few words")
    ap.add_argument("--file", action="append", default=[], help="With --record: a file it came from. Repeat for more")
    ap.add_argument("--final", action="store_true", help="With --record: the check the requirement names was really done. Without it, the result is an estimate")
    args = ap.parse_args(argv)

    if args.check or args.table or args.record:
        from env_core import requirement_checks as rc

        root = Path(args.manifest).resolve()
        root = root if root.is_dir() else root.parent
        _in_git(root)
        try:
            if args.table:
                n = rc.write_table(root, rc.read_table(Path(args.table).read_text(encoding="utf-8")))
                print(f"Read {n['read']} requirements. system.yaml now has {n['total']}.")
            if args.record:
                rc.record(root, args.record, how=args.how or "", result=args.result, met=args.met, says=args.says, files=list(args.file), final=args.final)
                if not args.check:
                    print(f"{args.record}: {next(x['word'] for x in rc.load(root)['items'] if x['id'].lower() == args.record.lower())}")
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        return rc.print_state(root, args.json) if args.check else 0

    from env_core.reqs_studio import print_requirements_cli
    from env_core.live_viewer import register_project
    from env_core.workbench_server import start_workbench_server

    mp = Path(args.manifest).resolve()
    pdir = mp if mp.is_dir() else mp.parent
    if mp.is_dir():
        mp = mp / "system.yaml"
    if args.cli:
        return print_requirements_cli(mp)
    entry = register_project(pdir)
    handle = start_workbench_server(
        port=args.port,
        remote=args.remote,
        auto_port=not args.strict_port,
        background=False,
        write_lock=True,
    )
    sep = "&" if "?" in handle.url else "?"
    target_url = f"{handle.url}{sep}project={entry['id']}&tab=specs&sub=reqs"
    print(f"Veriment Workbench (Requirements & Lock) -> {target_url}")
    if not args.no_browser:
        webbrowser.open(target_url)
    try:
        handle.httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        handle.stop()
    return 0


def cmd_init(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Bootstrap a new hardware project (`system.yaml`, `PROJECT_STATE.md`, Git + hardware ignore/EOL templates).")
    ap.add_argument("directory", help="Target project directory to initialize")
    ap.add_argument("--name", help="Human-friendly project name (defaults to directory name)")
    ap.add_argument("--domain", default="general", help="Base domain blueprint (default: general)")
    ap.add_argument("--no-git", action="store_true", help="Keep this project out of Git. Remembered in system.yaml")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = ap.parse_args(argv)

    from env_core.project_git import bootstrap_new_project
    from env_core.live_viewer import register_project

    pdir = Path(args.directory).resolve()
    res = bootstrap_new_project(
        pdir,
        name=args.name or pdir.name,
        domain=args.domain,
        init_git=not args.no_git,
    )
    try:
        register_project(pdir, name=args.name or pdir.name, domain=args.domain)
    except Exception:
        pass
    if args.json:
        _print_json(res)
        return 0
    print(f"Bootstrapped hardware project -> {res['project_root']}")
    print(f"  Manifest      : {res['manifest_path']}")
    print(f"  State Ledger  : {res['project_state_path']}")
    print(f"  Git Repo      : initialized={res['git']['git_initialized']} (has_git={res['git']['has_git']})")
    from env_core import folders

    for line in folders.brief(pdir):
        print(line)
    return 0


def cmd_prop(argv: list[str] | None = None) -> int:
    _configure_stdio()
    ap = argparse.ArgumentParser(description="Run Ducted/Open Propeller & Rotor BEMT + Multi-Material Structural/Modal Lab.")
    ap.add_argument("manifest", nargs="?", default=None, help="Optional path to project system.yaml (omit for standalone quick sizing)")
    ap.add_argument("--out", help="Output directory for JSON + 4-panel dark-orange report")
    ap.add_argument("--medium", default=None, help="Fluid medium preset: seawater, freshwater, or air")
    ap.add_argument("--diameter-mm", type=float, default=None, help="Rotor outer diameter (mm)")
    ap.add_argument("--duct-id-mm", type=float, default=None, help="Optional shroud/duct inner diameter (mm) for ducted mode")
    ap.add_argument("--blades", type=int, default=None, help="Blade count Z")
    ap.add_argument("--pd", type=float, default=None, help="Pitch/Diameter ratio at 0.7R")
    ap.add_argument("--rpm", type=float, default=None, help="Continuous operating RPM")
    ap.add_argument("--rpm-peak", type=float, default=None, help="Peak/shock operating RPM")
    ap.add_argument("--speed", type=float, default=None, help="Cruise advance speed (m/s)")
    ap.add_argument("--depth-m", type=float, default=None, help="Operating water depth (m) for cavitation audit")
    ap.add_argument("--fea", action="store_true", help="Also run optional Tier-2 CalculiX C3D10 FEA if geom_path is configured")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    _add_on(ap)
    args = ap.parse_args(argv)

    from env_core.schema import DesignIR
    from solvers.propeller_lab import run_propeller_study

    prop_cfg: dict = {}
    project_root: Path | None = None
    if args.manifest:
        design = DesignIR.load(args.manifest)
        project_root = design.project_root
        prop_cfg = dict((design.fluids or {}).get("propeller") or design.raw.get("propeller") or {})
        out_dir = _default_out_dir(design, args.out)
    else:
        out_dir = Path(args.out).resolve() if args.out else (Path.cwd() / "prop_lab_out").resolve()

    if args.medium is not None:
        prop_cfg["medium"] = args.medium
    if args.diameter_mm is not None:
        prop_cfg["diameter_mm"] = args.diameter_mm
    if args.duct_id_mm is not None:
        prop_cfg["duct_id_mm"] = args.duct_id_mm
    if args.blades is not None:
        prop_cfg["n_blades"] = args.blades
    if args.pd is not None:
        prop_cfg["pd_07"] = args.pd
    if args.rpm is not None:
        prop_cfg["rpm_continuous"] = args.rpm
    if args.rpm_peak is not None:
        prop_cfg["rpm_peak"] = args.rpm_peak
    if args.speed is not None:
        prop_cfg["cruise_speed_mps"] = args.speed
    if args.depth_m is not None:
        prop_cfg["depth_m"] = args.depth_m
    if args.fea:
        prop_cfg["calculix_enabled"] = True

    res = run_propeller_study(prop_cfg, out_dir, project_root=project_root)
    mat = res["material_matrix"]
    if args.json:
        _print_json(res)
        return 0 if mat["n_pass"] > 0 else 1

    ops = res["operating_points"]
    print(f"\n=== Veriment Propeller / Rotor Lab ({res['medium']['name']} | D={res['rotor']['diameter_mm']:.0f}mm {res['rotor']['n_blades']}B) ===")
    print(f"  Continuous Bollard : T={ops['bollard_continuous']['T_total_N']:.1f} N | Q={ops['bollard_continuous']['Q_Nm']:.3f} Nm | P={ops['bollard_continuous']['P_shaft_W']:.0f} W | FM={ops['bollard_continuous']['FM']:.3f}")
    print(f"  Cruise ({ops['cruise_continuous']['v_inf_mps']:.1f} m/s)  : T={ops['cruise_continuous']['T_total_N']:.1f} N | eta0={100*ops['cruise_continuous']['eta_0']:.1f}% | J={ops['cruise_continuous']['J']:.3f}")
    print(f"  Peak ({ops['bollard_peak']['rpm']:.0f} RPM)    : T={ops['bollard_peak']['T_total_N']:.1f} N | Q={ops['bollard_peak']['Q_Nm']:.3f} Nm | CavMargin={ops['bollard_peak']['min_cav_margin']}")
    print(f"  Materials Passing  : {mat['n_pass']}/{len(mat['materials'])} (top: {mat['recommended']})")
    for r in mat["materials"][:5]:
        print(f"    [{r['verdict']:11s}] {r['material_id']:20s} | SF_shock={r['sf_blade_shock']:5.1f}x | f1_wet={r['f1_wet_hz']:5.0f}Hz | m={r['mass_est_g']:5.1f}g | Ra={r['ra_um']:.1f}um")
    print(f"  Plot -> {res['plot_path']}")
    print(f"  JSON -> {res['report_path']}")
    return 0 if mat["n_pass"] > 0 else 1


def cmd_transitions(argv: list[str] | None = None) -> int:
    from solvers.seam_protrusion_audit import main as transitions_main

    return int(transitions_main(argv))


def cmd_visual_qa(argv: list[str] | None = None) -> int:
    from solvers.visual_geometry_qa import main as visual_qa_main

    return int(visual_qa_main(argv))


def cmd_cad_gate(argv: list[str] | None = None) -> int:
    from solvers.unsupervised_cad_gate import main as cad_gate_main

    return int(cad_gate_main(argv))


def cmd_camera_fov(argv: list[str] | None = None) -> int:
    from solvers.camera_fov_audit import main as camera_fov_main

    return int(camera_fov_main(argv))


def cmd_setup(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Open the Veriment First-Launch Preference Configurator & Feature Tour.")
    ap.add_argument("--port", type=int, default=8778, help="Local HTTP port (auto-steps if occupied)")
    ap.add_argument("--strict-port", action="store_true", help="Fail if --port is occupied")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser window")
    ap.add_argument("--tab", default=None, help="Initial tab: tour, skills, software, shop, inventory")
    args = ap.parse_args(argv)

    from env_core.setup_studio import launch_setup_studio

    launch_setup_studio(
        port=args.port,
        open_browser=not args.no_browser,
        auto_port=not args.strict_port,
        initial_tab=args.tab,
    )
    return 0


def cmd_tour(argv: list[str] | None = None) -> int:
    cli_args = list(sys.argv[1:] if argv is None else argv)
    return cmd_setup(["--tab", "tour", *cli_args])


def cmd_profile(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Manage your Veriment personal workspace & progressive engineer profile.")
    ap.add_argument("--agent-brief", action="store_true", help="Print compact agent-agnostic profile + stock brief")
    ap.add_argument("--no-inventory", action="store_true", help="Omit inventory section from --agent-brief")
    ap.add_argument("--json", action="store_true", help="Emit JSON output where applicable")
    sub = ap.add_subparsers(dest="subcmd")

    p_init = sub.add_parser("init-workspace", help="Create standalone Git-managed personal workspace repo")
    p_init.add_argument("directory", nargs="?", default=None, help="Workspace folder (defaults to ~/.veriment/workspace)")
    p_init.add_argument("--no-git", action="store_true", help="Skip git init")

    p_set = sub.add_parser("set", help="Set a dotted profile field (respecting user_set provenance)")
    p_set.add_argument("field", help="Dotted profile path (e.g. conventions.units or vendors.preferred)")
    p_set.add_argument("value", help="Value (JSON/YAML scalar or list, or plain string)")
    p_set.add_argument("--source", choices=["user_set", "agent_inferred"], default="user_set")
    p_set.add_argument("--force", action="store_true", help="Overwrite user_set value even when source=agent_inferred")

    p_stack = sub.add_parser("add-stack", help="Install an optional personal firmware stack into your workspace repo")
    p_stack.add_argument("stack_id", help="Stack ID (e.g. ardupilot, px4, klipper, ros2)")

    sub.add_parser("show", help="Show current personal workspace and profile")

    args = ap.parse_args(argv)
    import json as _json
    from env_core import fast_yaml as _yaml
    from env_core.user_profile import (
        init_personal_workspace,
        install_personal_stack,
        load_profile,
        render_agent_brief,
        set_profile_field,
    )

    if args.agent_brief:
        print(render_agent_brief(load_profile(), include_inventory=not args.no_inventory))
        return 0

    if args.subcmd == "init-workspace":
        res = init_personal_workspace(args.directory, init_git=not args.no_git)
        print(_json.dumps(res, indent=2) if args.json else f"Personal workspace ready -> {res['workspace_dir']} (git={res['has_git']})")
        return 0

    if args.subcmd == "set":
        try:
            parsed_val = _yaml.safe_load(args.value)
        except Exception:
            parsed_val = args.value
        res = set_profile_field(args.field, parsed_val, source=args.source, force=args.force)
        if args.json:
            print(_json.dumps(res, indent=2))
        elif res["updated"]:
            print(f"Updated {args.field} = {parsed_val!r} ({args.source})")
        else:
            print(f"Skipped {args.field}: {res['reason']}")
        return 0 if res["updated"] else 2

    if args.subcmd == "add-stack":
        res = install_personal_stack(args.stack_id)
        print(_json.dumps(res, indent=2) if args.json else f"Installed personal stack '{res['stack_id']}' -> {res['installed_path']}")
        return 0

    prof = load_profile()
    if args.json:
        print(_json.dumps(prof, indent=2))
    else:
        print(render_agent_brief(prof, include_inventory=True))
    return 0


def cmd_inventory(argv: list[str] | None = None) -> int:
    _configure_stdio()
    from inventory_core.cli import main as inventory_main

    return int(inventory_main(argv))


def cmd_validate(argv: list[str] | None = None) -> int:
    """Validate a project's `system.yaml` manifest schema, paths, domain, and requirements."""
    _configure_stdio()
    ap = argparse.ArgumentParser(prog="env-validate", description="Validate a Veriment system.yaml manifest.")
    ap.add_argument("manifest", nargs="?", default="system.yaml", help="Path to system.yaml or project directory")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON validation report")
    ap.add_argument("--strict", action="store_true", help="Treat warnings as validation failures (exit 1)")
    args = ap.parse_args(argv)

    from env_core.schema import validate_manifest

    res = validate_manifest(args.manifest)
    ok = bool(res["valid"]) and (not args.strict or len(res["warnings"]) == 0)
    res["strict"] = bool(args.strict)
    res["passed"] = ok

    if args.json:
        _print_json(res)
        return 0 if ok else 1

    status_tag = "VALID" if ok else "INVALID"
    print(f"[{status_tag}] {res['manifest_path']} (project={res['project_id'] or '?'} | domain={res['domain'] or '?'})")
    for e in res["errors"]:
        print(f"  [ERROR] {e['path']} ({e['code']}): {e['message']}")
    for w in res["warnings"]:
        print(f"  [WARN ] {w['path']} ({w['code']}): {w['message']}")
    if not res["errors"] and not res["warnings"]:
        print("  0 errors, 0 warnings.")
    return 0 if ok else 1


def cmd_lib(argv: list[str] | None = None) -> int:
    """Query Veriment's datasheet-grounded connector, component, PCB, material & process libraries."""
    _configure_stdio()
    ap = argparse.ArgumentParser(
        prog="env-lib",
        description="Query Veriment electronics, connector, PCB, material, and process libraries.",
    )
    ap.add_argument(
        "topic",
        choices=["connectors", "components", "pcb", "materials", "processes", "recommend"],
        help="Library catalog or recommendation tool to query",
    )
    ap.add_argument("--search", "-q", default="", help="Free-text keyword search filter")
    ap.add_argument("--category", default=None, help="Filter by category")
    ap.add_argument("--current", type=float, default=None, help="Required/minimum current rating (A)")
    ap.add_argument("--voltage", type=float, default=None, help="Required/minimum voltage rating (V)")
    ap.add_argument("--pins", type=int, default=None, help="Required/minimum pin count")
    ap.add_argument("--awg", type=int, default=None, help="Wire gauge (AWG)")
    ap.add_argument("--waterproof", action="store_true", help="Require sealed IP67+ connectors")
    ap.add_argument("--locked", action="store_true", help="Require positive locking connectors")
    ap.add_argument("--profile", default=None, help="PCB fab profile ID (for `pcb` topic)")
    ap.add_argument("--trace-width", type=float, default=None, help="Trace width in mm for IPC-2152 ampacity (`pcb`)")
    ap.add_argument("--copper-oz", type=float, default=1.0, help="Copper weight in oz/ft^2 (default: 1.0)")
    ap.add_argument("--temp-rise", type=float, default=10.0, help="Allowed temperature rise in C (default: 10.0)")
    ap.add_argument("--limit", type=int, default=25, help="Maximum rows returned (default: 25)")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = ap.parse_args(argv)

    from env_core import electronics_lib as elib

    topic = args.topic
    if topic == "connectors":
        rows = elib.search_connectors(
            args.search,
            category=args.category,
            min_current_a=args.current,
            min_voltage_v=args.voltage,
            min_pins=args.pins,
            ip_rating="IP67" if args.waterproof else None,
            awg=args.awg,
            locking="positive_latch" if args.locked else None,
            limit=args.limit,
        )
        if args.json:
            _print_json({"topic": topic, "count": len(rows), "items": rows})
            return 0
        print(f"Connectors ({len(rows)} match(es)):")
        for c in rows:
            pins = c.get("pin_counts") or []
            p_str = f"{min(pins)}-{max(pins)}p" if len(pins) > 1 else (f"{pins[0]}p" if pins else "-")
            print(
                f"  {c['id']:22s} | {str(c.get('label') or '')[:30]:30s} | "
                f"{float(c.get('rated_current_a') or 0):5.1f}A {float(c.get('rated_voltage_v') or 0):5.0f}V | "
                f"{p_str:7s} | {str(c.get('ip_rating') or 'IP20'):5s}"
            )
        return 0

    if topic == "recommend":
        curr = args.current if args.current is not None else 5.0
        volt = args.voltage if args.voltage is not None else 24.0
        pins = args.pins if args.pins is not None else 2
        rows = elib.recommend_connectors(
            current_a=curr,
            voltage_v=volt,
            pins=pins,
            awg=args.awg,
            sealed=bool(args.waterproof),
            category=args.category,
            locked=bool(args.locked),
            limit=args.limit,
        )
        if args.search:
            toks = [t for t in re.split(r"[\s,;/]+", args.search.strip().lower()) if t]
            rows = [
                r
                for r in rows
                if all(t in f"{r.get('id','')} {r.get('label','')} {r.get('category','')}".lower() for t in toks)
            ]
        if args.json:
            _print_json({
                "topic": topic,
                "query": {"current_a": curr, "voltage_v": volt, "pins": pins, "waterproof": bool(args.waterproof)},
                "count": len(rows),
                "recommendations": rows,
            })
            return 0
        print(f"Recommended Connectors for {curr:g}A / {volt:g}V / {pins}p" + (" (IP67+)" if args.waterproof else "") + f" ({len(rows)}):")
        for c in rows:
            print(
                f"  {c['id']:22s} | {str(c.get('label') or '')[:30]:30s} | "
                f"{float(c.get('rated_current_a') or 0):5.1f}A ({c.get('current_margin', 0):.1f}x) | "
                f"{float(c.get('rated_voltage_v') or 0):5.0f}V | {str(c.get('ip_rating') or 'IP20'):5s} | {c.get('locking', '')}"
            )
        return 0

    if topic == "components":
        rows = elib.search_components(
            args.search,
            category=args.category,
            min_voltage_v=args.voltage,
            min_current_a=args.current,
            limit=args.limit,
        )
        if args.json:
            _print_json({"topic": topic, "count": len(rows), "items": rows})
            return 0
        print(f"Components ({len(rows)} match(es)):")
        for c in rows:
            print(
                f"  {c['id']:24s} | {str(c.get('name') or '')[:34]:34s} | "
                f"{str(c.get('category') or ''):14s} | {str(c.get('package') or '')}"
            )
        return 0

    if topic == "pcb":
        payload: dict[str, Any] = {"topic": "pcb", "fab_profiles": elib.list_fab_profiles()}
        if args.profile:
            prof = elib.load_fab_profile(args.profile)
            if prof is None:
                msg = f"Unknown PCB fab profile {args.profile!r}. Available: {', '.join(payload['fab_profiles'])}"
                if args.json:
                    _print_json({"error": msg, "fab_profiles": payload["fab_profiles"]})
                else:
                    print(f"error: {msg}", file=sys.stderr)
                return 2
            payload["profile"] = prof
        calcs: dict[str, Any] = {}
        if args.voltage is not None:
            calcs["ipc2221_clearance_mm"] = {
                "voltage_v": args.voltage,
                "soldermask_mm": elib.ipc2221_clearance_mm(args.voltage, coating="soldermask"),
                "uncoated_mm": elib.ipc2221_clearance_mm(args.voltage, coating="uncoated"),
                "internal_mm": elib.ipc2221_clearance_mm(args.voltage, internal=True),
            }
        if args.current is not None:
            calcs["ipc2152_trace_width_mm"] = {
                "current_a": args.current,
                "copper_oz": args.copper_oz,
                "temp_rise_c": args.temp_rise,
                "external_mm": elib.ipc2152_trace_width_mm(args.current, copper_oz=args.copper_oz, temp_rise_c=args.temp_rise),
                "internal_mm": elib.ipc2152_trace_width_mm(args.current, copper_oz=args.copper_oz, temp_rise_c=args.temp_rise, internal=True),
            }
        if args.trace_width is not None:
            calcs["ipc2152_trace_ampacity_a"] = {
                "width_mm": args.trace_width,
                "copper_oz": args.copper_oz,
                "temp_rise_c": args.temp_rise,
                "external_a": elib.ipc2152_trace_ampacity_a(args.trace_width, copper_oz=args.copper_oz, temp_rise_c=args.temp_rise),
                "internal_a": elib.ipc2152_trace_ampacity_a(args.trace_width, copper_oz=args.copper_oz, temp_rise_c=args.temp_rise, internal=True),
            }
        if calcs:
            payload["calculations"] = calcs
        if args.json:
            _print_json(payload)
            return 0
        print(f"PCB Fab Profiles ({len(payload['fab_profiles'])}): {', '.join(payload['fab_profiles'])}")
        if "profile" in payload:
            print(f"  Profile {payload['profile']['id']}: {json.dumps(payload['profile'], default=str)[:200]}")
        for ck, cv in calcs.items():
            print(f"  {ck}: {cv}")
        return 0

    if topic in ("materials", "processes"):
        catalog = elib.load_materials() if topic == "materials" else elib.load_processes()
        toks = [t for t in re.split(r"[\s,;/]+", str(args.search or "").strip().lower()) if t]
        items = []
        for cid, entry in sorted(catalog.items()):
            if toks:
                hay = json.dumps(entry, default=str).lower()
                if not all(t in hay for t in toks):
                    continue
            items.append(entry)
        items = items[: max(1, int(args.limit))]
        if args.json:
            _print_json({"topic": topic, "count": len(items), "items": items})
            return 0
        print(f"{topic.title()} ({len(items)} match(es)):")
        for entry in items:
            lbl = entry.get("name") or entry.get("label") or entry.get("process_name") or entry["id"]
            print(f"  {entry['id']:26s} | {lbl}")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(cmd_grade())
