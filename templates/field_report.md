---
date: YYYY-MM-DD
area: pcb_testing | multiphysics_sim | dfm_cnc | dfm_sheet_metal | dfm_injection_molding | domain_pack | other
ground_truth_tier: cad_sim_only | fab_dfm_quote | physical_bench
tools_used: [SolidCraft | Fusion | Onshape | KiCad | CalculiX | OpenFOAM | Bambu | etc.]
veriment_version: "0.10"
---

# Session Field Report: <Short Title>

> **Privacy check:** Do NOT include proprietary STEP/Gerber files, customer names, internal credentials, or raw chat transcripts.

## Summary
- 2–4 sentences describing what you built/tested and the main outcome.

## What Veriment Caught
- Concise bullets of real mechanical, electrical, DFM, or verification bugs Veriment flagged correctly.

## What Veriment Missed or False-Flagged
- False negatives (real errors missed until fab quote or bench test) and false positives (valid geometry/layouts flagged).

## Sim / DFM vs. Fab Quote or Bench Measurements
| Check / Metric | Veriment Output | Fab Quote / Bench Measured | Notes |
| --- | --- | --- | --- |
| Example | Pass / Value | Fail / Value | Tolerance, fixture, or load condition |

## Minimal Synthetic Repro (No Proprietary Files)
- Optional 10-line YAML, schematic snippet, or parametric geometry steps so maintainers can add a permanent regression test under `tests/`.

## Suggested Rule, Solver, or Skill Change
- Specific threshold, geometry rule, documentation update, or bug fix to promote via `PROMOTION_QUEUE.md`.
