# Agentic Hardware Engineering Workflow

How to go from a rough concept to verified, build-ready hardware using **Antigravity** or **Claude Code** + **Veriment**.

> For deep engineering design principles, load-path rules, and hard-won mechanical/electrical/thermal/firmware failure-mode checklists, see **[docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)**.

```mermaid
flowchart LR
    P1["1. Brief & Datasheets<br/>Real part specs + Ref_* CAD"] --> P2["2. Spec Sign-Off<br/>system.yaml + env-reqs lock"]
    P2 --> P3["3. Fast Blockouts<br/>Load paths, packaging & cutaways"]
    P3 -->|"Human steers vision"| P3
    P3 -->|"Send it off"| P4["4. Scoped Verification Loops<br/>--discipline / Tier-2 / Emulation"]
    P4 -->|"0 Gate-1 FAILs"| G2["Gate-2 Bench HITL (10-20% $) → Build"]
```

---

## Phase 1 — Brief & Datasheet-First Component Research
1. Bootstrap a clean project folder:
   ```bash
   env-init ../MyProject --name "My Hardware Project"
   ```
   This starts Git too. A project made by hand gets it from the first `env-` command.
2. Describe the concept (rough or specific) and share any core components / rough BOM.
3. The agent **researches real datasheets first** (outer dimensions, mass, mounting holes, `VIN_MAX`, peak current, thermal limits, buses/pinouts) instead of estimating, models exact `Ref_*` reference envelopes, and logs verified specs in `PROJECT_STATE.md`.

## Phase 2 — Spec Capture & Human Sign-Off (`env-reqs`)
1. Start from `domain: general` (`examples/general_starter.yaml`) — mechanical, electrical, thermal, software, and emulation checks activate organically as sections or `modules:` are added. Projects with custom vehicle/machine physics can attach their own `project.domain_blueprint` + `project.solver_plugins`.
2. Write **every** requirement into `system.yaml`, words as well as numbers, each with the check that will settle it. From a document: `env-reqs . --import requirements.md`.
3. Tag user-stated specs **`★ PRIMARY`** (`user_primary`) and AI-proposed defaults **`AI-INFERRED`** (`ai_inferred`).
4. Open the Requirements & Declared-Joints Studio:
   ```bash
   env-reqs system.yaml
   ```
   Review/edit limits, nest follow-on requirements, add open-ended **Optimization Targets**, check domain **Control Modes**, review any non-bolted **Declared Joints**, and click **Save & Lock** (`requirements.lock.json`).

As results come in, record each one with `env-reqs . --record ID ...`. The Checks tab then shows what is met, what is only fine on paper and what nobody has checked. `env-reqs . --check` prints the same list.

## Phase 3 — Architecture & Frequent Visual Blockouts (Low Wait)
- Before spending heavy time on fillets, fine meshes, or PCB routing, settle the 6 architectural foundations (ground datum & 6-DOF capture, serviceability/tool clearance, wire corridors, CG placement, thermal path, COTS mounting reuse).
- Render quick packaging blockouts (hero 3/4, orthographic, and centerline cutaway views) so the human steers form factor and layout early with minimal wait.

## Phase 4 — "Send It Off" to Scoped Iteration Loops
Once a part or subsystem direction is approved, dispatch fast scoped verification loops:
```bash
# Fast subsystem-scoped loops (ideal for parallel Mechanical / Electrical / Software chats)
env-grade system.yaml --discipline mechanical --force
env-grade system.yaml --discipline electronics thermal --force
env-grade system.yaml --discipline software --force

# Targeted single-check / single-body CAD feedback
env-grade system.yaml --check mech.thin_wall_sharp_edges --body Mount_Plate --force

# Deep Tier-2 physics & firmware emulation loops
env-tolerance system.yaml --samples 128
env-fea system.yaml --modes 6
env-cfd system.yaml --mesh standard
env-sitl system.yaml

# Full Gate-1 Go/No-Go Readiness Dossier before ordering parts
env-grade system.yaml --force --live-cad --open
```

---

## Multi-Chat Parallel Subsystems
Run separate chats for **Mechanical**, **Electrical**, and **Software** inside the same project folder:
- Every chat reads `PROJECT_STATE.md` first and updates only its subsystem's frozen interfaces when something changes.
- Use `env-grade system.yaml --discipline <scope>` so each chat writes its own `subsystem_<scope>.html` without overwriting `readiness_dossier.html` or tripping on another subsystem's unfinished work.
- Never edit Veriment core solvers ad-hoc from a project chat — put project-specific physics in `<project>/sim/*.py` (`project.solver_plugins`) and append reusable solver needs to `PROMOTION_QUEUE.md`.

## Mandatory Visual Walkthrough (`.md` Artifact) & Skim-First Reporting
After **every** CAD/hardware design iteration, blockout, or verification/simulation pass, always create (or update) a user-facing Markdown walkthrough artifact containing:
- **Embedded views:** Hero 3/4, isolated part shots, and hatched cross-sections proving each changed joint, clearance, or mechanism.
- **Description of changes:** Clear plain-language summary of what changed, why, and remaining trade-offs/risks.
- **Simulations & verification (when applicable):** Embedded FEA, CFD, thermal, tolerance, kinematic, assembleability, retention, and critic plots/tables (with honest status of any stale or blocked runs).

Keep the direct chat reply skim-first and point to the artifact:
1. **1-line verdict + link to the visual `.md` walkthrough**
2. **3–5 short bullet deltas** (what changed, key risk or decision needed)
3. **Compact table** (metric | value | limit | status) — exhaustive logs stay in artifacts/dossiers.
