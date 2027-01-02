---
name: adversarial-hardware-critic
description: Mandatory default Gate-1 CDR read-only independent adversarial design review. Dispatches a fresh read-only critic subagent with zero authoring bias to hunt fail-open test harnesses, hidden collisions, thermal clearances, missing real mechanisms, understated FEA mass BCs, skewed CFD meshes, and unsupported flat FDM ceilings before recommending hardware spend.
---

# Independent Adversarial Hardware Critic (Ever-Present + Gate-1 CDR)

Deterministic verification scripts catch known mathematical bugs, but they **cannot** catch:
- Silent fail-open verification scripts (e.g., an interference check script that reads an empty key and prints `0 collisions`),
- Missing real physical mechanisms (e.g., a gearless drive mount, a leadscrew with no thrust bearing resting on a rubber spider, an uncooled electronics cavity),
- Real-world clearance & thermal traps (e.g., an FDM cooling duct sitting below the nozzle tip or `0.5 mm` from a `300 °C` heater block),
- Stale/partial FEA or CFD setups (e.g., `2×` understated moving mass in FEA BCs, loosened local deflection limits, or failed `checkMesh` skewness `>= 4.0`),
- Giant unsupported horizontal FDM ceilings (`n_z < -0.95`) that pass thin-wall thickness checks.

**Therefore, running a fresh, read-only Independent Adversarial Hardware Critic subagent is BOTH an ever-present architectural guardrail and a MANDATORY DEFAULT Gate-1 CDR step (`sys.independent_adversarial_critic`) before recommending ANY hardware purchase.**

---

## When to Engage (Ever-Present & Situation-Dependent — Zero Rigid Caps)

1. **Aggressive Mid-Horizon Premise Guard:** During long-horizon CAD, PCB, FEA/CFD, or harness tasks that lack natural user check-in points, invoke a quick read-only critic **early and whenever risk or assumption depth warrants it** — no rigid round cap or hard trigger count! Catching a flawed mounting datum, clearance assumption, or mis-read datasheet after 10 minutes prevents 4 hours of compounding bad geometry.
2. **Non-Blocking Background Exploration on Requirement Tension:** Whenever a design appears blocked or seems to require relaxing user requirements, **ping the user concisely** with the tradeoff briefing (`env_core.briefing.build_static_briefing` + live Workbench 3D/Specs view) AND **keep the critic / alternative solver exploring in the background** while the user weighs the choice — if a non-relaxation fix exists, surface it cleanly instead of idling!
3. **First-Ready Handoff Critic:** When a task first appears ready to hand off to the user, ping them AND run the independent critic in case they are away so the design keeps hardening automatically without blocking on human input.
4. **Mandatory Gate-1 CDR Lock:** Full source-level teardown written to `reports/adversarial_critic_ledger.json` before any Gate-2/Gate-3 hardware spend.

---

## Step 1 — Dispatch a Fresh Read-Only Critic Subagent

Check AS568 O-ring glands against `env_core.cots_standards`, connector mated-plug keepouts (`Ref_KeepOut_Plug_*`), mid-span panel stiffening ribs, deflected flexure `+u/-u` sweeps, builder-script CAD mtime freshness (`StaleCADFromBuilder`), and harness route lengths + OCP/sequential-homing limits.

Invoke a **read-only** subagent (`research` or read-only `self` with no edit tools) that has **zero shared conversation history** with the authoring session. Give it this exact mission brief:

> You are an adversarial, skeptical Principal Hardware Design Critic performing a Gate-1 CDR teardown of `<project_root>`.
> **Assume every green PASS report could be stale, partial, or fail-open until proven from raw source files.**
> Do NOT modify any design files. Audit the real source files directly (`cad/*.sc`, `manufacturing/`, `fea/`, `cfd/`, `eda/`, `firmware/`, `system.yaml`, `requirements.lock.json`, and custom `sim/` verification scripts):
> 1. **Verification Harness Integrity:** Inspect custom verification/interference/FEA/CFD scripts for fail-open traps (`eval_design(..., commands=...)`, missing positive-control canaries, `budget_exceeded`, single-module retention hiding cross-seam collisions, loosened local limits vs `system.yaml`).
> 2. **Physical Mechanism Completeness:** Confirm every load-bearing and kinematic subsystem has real modeled hardware (thrust bearings/shoulders, drive gears/belts/pins, fastener preload paths, real tool access `>= 40 mm` in the full shared assembly).
> 3. **Clearance & Thermal Reality:** Measure exact Z/radial clearances between hot parts (`>= 150 °C` hotends, motors, ESCs) and polymers, nozzle-to-duct/probe clearances, wire bend radii, and moving-envelope clashes.
>    **Cables that move:** for each thing that moves, also when a person moves it or a tool is picked up, ask: what wires go there, where is the loop, where is it tied before each plug, what does it touch or get caught in, and what happens after a thousand moves? Run `env-cables missing` and `env-cables check`. An entry without a data sheet, or a reason under `stays:` or `nothing:` that isn't true, is a finding.
> 4. **Manufacturability & Printability:** Check flat horizontal FDM ceilings (`n_z < -0.95` on FDM parts only; exempt bent sheet-metal/CNC), buildplate-touching fillets (must be `0.4–0.6 mm` chamfers), bore-to-fillet sidewall blowthroughs, SendCutSend bend radii/flange lengths against fresh `.step` files, and CNC accessibility.
> 5. **FEA, CFD & Sensor/Camera Physics Sanity:** Verify FEA applied loads/moving mass match full CAD mass budgets, inspect raw `log.checkMesh` (`0` failed checks, `Max skewness < 4.0`), and verify any mounted camera/optical sensor via `env-camera-fov` raycasting (zero gantry/arm/hose blind spots).
> 6. **1:1 Vendor-Datasheet BOM-to-CAD Parity:** Spot-check COTS references (`00_ref_*.sc` + BOM SKUs) against real manufacturer datasheets — hunt placeholder PSU case dimensions, non-standard dowel pin lengths, wrong shaft collar widths, wrong POM-nut PCDs, oversized fan screw bores (e.g., M3 in `2510` `Ø2.8 mm` holes), and fictional custom heatsinks before recommending spend!
>
> Return a structured `CRITICAL` / `MAJOR` / `MINOR` defect ledger with **exact `file`, `location` (line number or 3D `XYZ` mm coordinates), and quantitative `evidence`** for every finding.

---

## Step 2 — Record the Structured Ledger (`reports/adversarial_critic_ledger.json`)

Write the critic's unmodified findings to `<project_root>/reports/adversarial_critic_ledger.json` using this exact schema (ingested automatically by `sys.independent_adversarial_critic` in `env-grade`):

```json
{
  "reviewer_mode": "independent_read_only_subagent",
  "reviewed_at_utc": "2026-12-13T18:00:00Z",
  "scope": ["cad", "fea", "cfd", "eda", "firmware", "system.yaml"],
  "findings": [
    {
      "id": "CRIT-01",
      "severity": "CRITICAL",
      "category": "interference",
      "summary": "Part cooling duct sits -0.09 mm below nozzle tip and 0.49 mm from 300 C heater block",
      "file": "cad/toolhead.sc",
      "location": "XYZ=(12.4, -8.1, -0.09) mm",
      "evidence": "inspect.measure Duct_Outlet z_min=-0.09 mm vs Nozzle_Tip z_min=0.00 mm",
      "suggested_fix": "Raise duct outlet >= 1.5 mm above nozzle tip and maintain >= 3.0 mm radial clearance to hotend.",
      "status": "OPEN"
    }
  ]
}
```

---

## Step 3 — Gate-1 GO Criteria (Strict)

- **`0` open `CRITICAL` findings** required for Gate-1 GO (`env-grade` automatically marks `sys.independent_adversarial_critic` as `FAIL` if any `CRITICAL` is `OPEN`, if `reviewer_mode != "independent_read_only_subagent"`, or if the ledger predates newer CAD/EDA/`system.yaml` edits!).
- **Interactive Findings Presentation:** Deliver Gate-1 critic findings and resolution choices via `veriment_review:open_review_summary` (`env_core.review_widget.write_review_summary_spec(..., html_out=...)`) rather than walls of chat prose, placing the clickable link on the last line of a 1–3 line reply.
- After fixing `CRITICAL` defects in CAD/EDA/FEA/CFD, **re-run the independent read-only critic** on the updated files to mark fixed findings `RESOLVED` (never silently edit `OPEN` -> `RESOLVED` without re-verification!).
- Any `WAIVED_BY_HUMAN` entry requires explicit user approval in chat.
