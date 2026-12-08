# Agentic Hardware Engineering Workflow

How to go from a rough idea to verified hardware using **Antigravity / Claude Code** + `Environment/`.

```mermaid
flowchart LR
    P1["1. Brief & Part Research<br/>Rough idea + BOM datasheets"] --> P2["2. Spec Sign-Off<br/>system.yaml + env-reqs lock"]
    P2 --> P3["3. Fast Blockouts<br/>Packaging CAD & diagrams"]
    P3 -->|"User tweaks vision"| P3
    P3 -->|"Send it off"| P4["4. Scoped Iteration Loops<br/>--discipline / Tier-2 / /goal"]
    P4 -->|"All Gate-1 PASS"| G2["Gate-2 Bench HITL → Build"]
```

---

## Phase 1 — Brief & Thorough Component Research
- Start a new folder (e.g. `C:\Users\RYAN-PERSONAL\Engineering\MyProject\`) and open a chat there.
- Describe the concept roughly or specifically, and share any core components / rough BOM you have in mind.
- The agent **researches real datasheets/specs first** (dimensions, mass, mounting holes, voltage/current, thermal limits, buses) instead of guessing, and logs them in `PROJECT_STATE.md` (copied from [templates/PROJECT_STATE.md](templates/PROJECT_STATE.md)).

## Phase 2 — Spec Capture & Sign-Off (`env-reqs`)
- Once the direction is clear, the agent creates a composable `system.yaml` (`domain: general` + organic `modules:` — mature projects can also be copied as reference blueprints later).
- User-stated specs are tagged **`★ PRIMARY`**; AI-derived specs are tagged **`AI-INFERRED`**.
- Open the Requirements Studio:
  ```powershell
  C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-reqs.exe system.yaml
  ```
- Review, edit, nest follow-on requirements, add open-ended **Optimization Targets**, check domain **Control Modes**, and click **Save & Lock** (`requirements.lock.json`).

## Phase 3 — Frequent Visual Blockouts (Low Wait)
- Before spending time on fillets, routing, or heavy meshes, generate **fast visual blockouts** (packaging CAD renders, layout sketches, power/signal block diagrams).
- Keep check-ins fast and visual so you can verify the design matches your vision without long waits.

## Phase 4 — "Send It Off" to Scoped Iteration Loops
- Once you like the direction of a part or subsystem, send it off to run verification/optimization loops at whatever tier fits:
  ```powershell
  # Subsystem-only loops (fast, won't clobber the full Readiness Dossier)
  env-grade.exe system.yaml --discipline electronics thermal --force
  env-grade.exe system.yaml --discipline mechanical --force
  env-grade.exe system.yaml --discipline software --force

  # Deep Tier-2 physics / firmware loops (WSL2/Docker)
  env-cfd.exe system.yaml
  env-fea.exe system.yaml
  env-sitl.exe system.yaml

  # Full Gate-1 Readiness Dossier before ordering parts
  env-grade.exe system.yaml --force --live-cad --open
  ```
- Use `/goal` when sending off a longer unattended optimization sweep.

---

## Multi-Chat Parallel Subsystems
You can run separate chats for **Mechanical**, **Electrical**, and **Software** inside the same project folder:
- Every chat reads `PROJECT_STATE.md` first and updates only its subsystem's interfaces when something changes.
- Use `env-grade --discipline <...>` so each chat writes its own `subsystem_<scope>.html` without overwriting the full `readiness_dossier.html` or tripping on another chat's unfinished work.
- Never edit `Environment/` ad-hoc from a project chat — append reusable solver requests to `Environment/PROMOTION_QUEUE.md`.

## Skim-First Reporting
Agents keep written updates short and scannable:
1. **1-line verdict + visual/blockout**
2. **3–5 short bullet deltas** (what changed, key risk or decision needed)
3. **Compact table** (metric | value | limit | status) — full telemetry stays in artifacts/dossiers.
