# Hardware Verification Environment Standard

Applies whenever working in a mechanical, electrical, robotics, CAD, PCB, ROV/drone, 3D printer, or propulsion workspace (e.g. under `C:\Users\RYAN-PERSONAL\Engineering\` or any project containing `system.yaml`).

## 1. Central Verification Library (`Environment/`)
All reusable multi-domain verification solvers, process tolerance models (Bambu Lab FDM, SendCutSend laser/bend, CNC ISO 2768-m), composable domain checklists (`domains/general.yaml` + modules), and interactive tools live in:
- **Repo**: `C:\Users\RYAN-PERSONAL\Engineering\Environment` (see `WORKFLOW.md` for the 1-page flow)
- **Requirements & Optimization Studio CLI**: `C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-reqs.exe <path/to/system.yaml>`
- **Grade + Readiness Dossier CLI**: `C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-grade.exe <path/to/system.yaml> [--discipline <mechanical|electronics|thermal|software|fluids>] [--force] [--live-cad] [--open]`
- **Tolerance-Perturbed Assembly CLI**: `C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-tolerance.exe <path/to/system.yaml> --samples 128`
- **Live 3D ROV Pilot / HITL CLI**: `C:\Users\RYAN-PERSONAL\Engineering\Environment\.venv\Scripts\env-pilot.exe <path/to/system.yaml> [--ardupilot-udp 9002]`

## 2. Conversational 4-Phase Hardware Workflow
Keep the current phase obvious to the user and minimize wait times during creative alignment:
1. **Discovery & Thorough Component Research:** Start from the user's rough or specific brief with short back-and-forths. Whenever the user supplies a rough BOM or core parts, **thoroughly research real datasheets/specs first** (dimensions, mass, mounting holes, voltage/current, thermal limits, bus/pinout) instead of estimating, and record verified specs in `PROJECT_STATE.md` (template in `Environment/templates/PROJECT_STATE.md`).
2. **Spec Capture & Human Sign-Off (`env-reqs`):** Once the direction is solid, draft a composable `system.yaml` starting from `domain: general` (subsystems activate organically as sections/modules are added; mature projects may be used as optional reference blueprints rather than forced upfront). Tag user-stated specs as `user_primary` and AI-derived ones as `ai_inferred`, then launch `env-reqs.exe system.yaml` so the user can edit, nest follow-ons, set Optimization Targets, and click **Save & Lock** (`requirements.lock.json`).
3. **Frequent Visual Blockouts (Low Wait):** Show quick packaging CAD blockouts, layout sketches, or system block diagrams frequently before spending heavy time on fillets, PCB routing, or long meshes so the user can steer the vision early.
4. **"Send It Off" to Scoped Iteration Loops:** Once the user approves a part or subsystem's direction, dispatch the matching verification/optimization loop (`env-grade --discipline <...>` or Tier-2 `env-cfd`/`env-fea`/`env-sitl`). Always re-run full `env-grade.exe system.yaml --force` and verify zero Gate-1 `FAIL` blockers remain before recommending hardware purchase. Read the `hardware-verification-loop` skill before closing full CDR blockers.

## 3. Clean Repo Split & Multi-Chat Coordination
- **Base Project Chats (`Squid/`, `AutoScope/`, future projects):**
  - Own design files (`cad/`, `eda/`, `firmware/`, `sim/`), `system.yaml`, `requirements.lock.json`, generated dossiers (`reports/env_dossier/`), and post-build bench logs.
  - **Parallel Subsystem Chats (Mechanical / Electrical / Software):** Maintain a concise 1-page `PROJECT_STATE.md` interface ledger in the project root (frozen envelopes, power rails, connector/pinout/I2C map, open handoffs). Read it at the start of each session, update it when cross-subsystem interfaces change, and use `env-grade.exe system.yaml --discipline <scope>` so parallel chats write scoped `subsystem_<scope>.html` reports without overwriting the main `readiness_dossier.html` or tripping on unfinished work in another subsystem.
  - **Do NOT edit `Environment/` solvers ad-hoc from inside a Base Project chat.** If a reusable solver is missing, buggy, or needs a new failure-mode check, append a concise entry to `C:\Users\RYAN-PERSONAL\Engineering\Environment\PROMOTION_QUEUE.md` (and use a project-local plugin in `<project>/sim/` if needed immediately).
- **Environment Chats (`Environment/`):**
  - Own all reusable solvers (`solvers/`), domain checklists (`domains/`), process/material/component libraries (`library/`), and calibration store (`calibration/`). Keep `Environment/` 100% free of project-specific files or run artifacts.

## 4. UI Visual Standard (Minimal Dark Engineering Style Guide)
All web UIs, HTML dashboards, simulators, and tools built in `Environment/` or base hardware projects MUST use a **clean, minimal neutral-dark engineering style with an orange accent** (inspired by MATLAB Dark as a *visual style guide* — NOT literal IDE chrome):
- **Surfaces:** Pure neutral carbon grays (`#121212` canvas, `#1a1a1a` flat sections, `#222222` headers, `#333333` crisp 1px borders) — avoid blue-tinted Tailwind slate (`#0f172a`/`#1e293b`) and avoid bubbly/large rounded SaaS cards or flashy gradients.
- **Accent:** Signal/burnt engineering orange (`#d95a11` / `#f26c1d`) used sparingly for the active tab underline, primary CTA button, focused input border, and key highlights.
- **Minimalism & Data First:** Keep chrome as minimal as possible so the relevant data is front and center — a single compact header bar, flat tables/cards with sharp `2px` geometry, `Segoe UI` 12–13px UI + `Consolas` monospace for numeric values/units, and conditional alerts only when issues exist. Do NOT add decorative ribbons, fake sidebars, icon rails, or empty command consoles.

## 5. Skim-First Communication Standard
Humans skim — avoid walls of prose in chat updates and reports:
- **Lead with the signal:** 1-line verdict + visual/blockout image (when relevant) → 3–5 short bullet deltas → a compact metric/status table.
- **Ask crisp decisions:** Surface open trade-offs or vision questions in 1–2 short lines.
- **Offload depth to artifacts/dossiers:** Keep raw logs, long tables, and exhaustive derivations in `readiness_dossier.html` or markdown artifacts rather than pasting them into chat.
