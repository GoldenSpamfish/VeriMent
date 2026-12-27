# Contributing & Early Alpha Testing

Veriment is in **Early Alpha**. It has one sole author so far and **one complete physical hardware build validated end-to-end (an automated motorized fluidic microscope stage)** — which means real-world testing, fab-house DFM diffs, and hardware bring-up reports from external builders are the single fastest way to make Veriment trustworthy across more processes and domains.

**Found something weird?** Press ⋯ in the workbench and choose "Something's wrong?", or tell your AI "that looks like a Veriment bug, fix it". It fixes it in a separate copy, the fix works for you right away, and it asks before offering it to everybody as a pull request. The rules are in **[docs/FIXING_BUGS.md](docs/FIXING_BUGS.md)**.

**Quickest ways in:** [report a problem or idea](https://github.com/GoldenSpamfish/VeriMent/issues/new/choose), or fork the repository, make a branch, run `pytest`, and open a pull request to `main`. Pull requests are tested automatically.

## Where Help Matters Most Right Now

1. **PCB Design & Hardware Bring-Up**
   - Test multi-layer KiCad schematic/ERC/DRC checks and `ngspice` EMI/SI predictions against real bench oscilloscope, thermal camera, and LISN sweeps, plus **JLCPCB / PCBWay / OSH Park** DFM feedback.
2. **Multiphysics Simulation (FEA & CFD)**
   - Correlate CalculiX structural/modal FEA and OpenFOAM internal/external CFD against physical load-cell deflections, strain gauges, airflow anemometers, or flow-bench ΔP tests.
3. **Additional Manufacturing & DFM Processes**
   - Stress-test CNC machining, sheet metal, and **injection molding** rules (tool reach, undercuts, bend reliefs, draft angles, uniform wall thickness, parting lines, sink/ejector clearances).
   - **Fast zero-cost feedback loop:** Upload Veriment-checked STEP/Gerber packs for quoting at **Xometry, Protolabs, SendCutSend, or JLCPCB**, and submit any mismatch against their automated DFM analyzer as a Field Report.
4. **Broader Project Domains**
   - Contribute domain checklists, example manifests (`system.yaml`), firmware/stack definitions, or CAD adapters for RF, high-voltage power electronics, robotics, optics, acoustics, or industrial tooling.

---

## Easiest Way to Help: Distilled Session Field Report PRs

You don't need to submit raw transcripts or proprietary CAD to improve Veriment. At the end of any project session, ask your coding agent (**Claude Code**, **Antigravity**, **Codex**, **Cursor**, etc.) to distill what worked and what broke:

```text
Distill the key hardware, DFM, simulation, or workflow findings from this session into a sanitized Veriment Field Report PR. Use `templates/field_report.md` to create `community/field_reports/YYYY-MM-DD_<area>_<slug>.md` with zero proprietary CAD/Gerber files, company names, or raw chat logs—summarize only what Veriment caught, what it missed or false-flagged, any fab-house quote or bench measurements, and concrete rule/solver improvements.
```

Maintainers review incoming reports in [`community/field_reports/`](community/field_reports/README.md) and promote verified fixes + synthetic regression tests through [`PROMOTION_QUEUE.md`](PROMOTION_QUEUE.md).

## Other Ways to Contribute
- **CAD & EDA Platform Adapters:** Follow [`cad_adapters/CONTRIBUTING.md`](cad_adapters/CONTRIBUTING.md) to bridge Fusion 360, SolidWorks, Onshape, FreeCAD, Altium, or custom slicers.
- **Core Solvers & Regression Tests:** Add minimal procedural tests under `tests/` and verify with `pytest -v`.
