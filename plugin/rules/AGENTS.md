# VeriMent — Hardware Engineering & Verification Standard

Applies whenever working in a mechanical, electrical, robotics, CAD, PCB, UAV/ROV, 3D printer, CNC, or embedded hardware workspace (any project containing `system.yaml` or inside the `VeriMent` repo).

## 1. Central One-Repo Verification & CAD Suite (`VeriMent`)
All reusable multi-domain solvers, CAD platform adapters (`cad_adapters/solidcraft` + `cad_adapters/step_stl`), generic firmware/MCU emulation scaffolding (`emulation/`), process tolerance models (Bambu Lab FDM, SendCutSend laser/bend, CNC ISO 2768-m), composable domain checklists (`domains/general.yaml` + modules), and interactive tools live in **one repo (`VeriMent`)**.

Use the installed VeriMent CLIs (`env-init`, `env-reqs`, `env-lock`, `env-grade`, `env-tolerance`, `env-cfd`, `env-fea`, `env-sitl`, `env-pilot`, `env-backends`, and `agcad-*`).

## 2. Conversational 4-Phase Hardware Workflow (Priority Order!)
Load the `veriment-design-playbook` skill when starting a new project or major architecture revision:
1. **Discovery & Datasheet-First Research:** Never guess dimensions, mounting holes, mass, `VIN_MAX`, peak currents, thermal limits, or bus pinouts. Research real datasheets first, model exact `Ref_*` envelopes, and record verified specs in `PROJECT_STATE.md` (template: `templates/PROJECT_STATE.md`).
2. **Spec Capture & Human Sign-Off (`env-reqs`):** Draft a composable `system.yaml` starting from `domain: general` (activate modules organically or attach a project-local `project.domain_blueprint` + `project.solver_plugins`). Tag user-stated specs `user_primary` and agent defaults `ai_inferred`, separate hard limits from **Optimization Targets**, and launch `env-reqs system.yaml` so the user edits and clicks **Save & Lock** (`requirements.lock.json`).
3. **Architecture, Load Paths & Fast Visual Blockouts (Low Wait):** Settle structural ground datum, positive 6-DOF capture, tool access (`>= 40 mm`), wire corridors, CG placement, and thermal conduction paths *before* detailing fillets or PCB routing. Show quick visual blockouts (hero + ortho + centerline cutaways) early so the user steers the vision with minimal wait.
4. **"Send It Off" to Scoped Verification Loops + Default Independent Adversarial Critic:** Dispatch fast scoped loops (`env-grade system.yaml --discipline <mechanical|electronics|thermal|software|fluids> --force`), then Tier-2 (`env-tolerance`, `env-fea`, `env-cfd`, `env-prop`, `env-sitl`). Before Gate-2 bench spend (10–20% avionics HITL) or Gate-3 full build, ALWAYS run a fresh read-only **Independent Adversarial Hardware Critic** subagent (`adversarial-hardware-critic` skill -> `reports/adversarial_critic_ledger.json`) and verify **zero Gate-1 `FAIL` blockers, zero open `CRITICAL` critic findings**, and reviewed **Declared Joints** quarantine.

## 3. CAD Authoring & Multi-Chat Coordination
- **SolidCraft `.sc` CAD:** Load `solidcraft-cad-engineering` and `solidcraft-bottom-up` before authoring geometry. Always run `agcad-collab status <file.sc>` before touching an existing `.sc` file so human UI edits are never overwritten.
- **Other CAD Platforms (Fusion 360, FreeCAD, Onshape, SolidWorks, build123d):** Export `.stl`/`.step` and use the built-in `step_stl` adapter (or contribute a native adapter per `cad_adapters/CONTRIBUTING.md`).
- **Parallel Subsystem Chats:** Maintain a 1-page `PROJECT_STATE.md` interface ledger in the project root, read it at session start, and use `env-grade system.yaml --discipline <scope>` so parallel chats write scoped `subsystem_<scope>.html` reports without overwriting `readiness_dossier.html`.
- **Clean Repo Isolation:** Keep project-specific dynamics/checklists in `<project>/sim/` and `<project>/domains/` (loaded via `project.solver_plugins` & `project.domain_blueprint`). Do **not** hack VeriMent core solvers ad-hoc from inside a project chat — log reusable needs in `PROMOTION_QUEUE.md`.

## 4. Anti-Reward-Hacking Discipline
- Never loosen locked limits in `system.yaml` or edit `requirements.lock.json` to fake a PASS.
- Never add unbacked `declared_joints` strings (smooth slip-fits, blind caps, dead-flush `0 mm` seams, unbroken `360°` rigid "clamps", or `> 50 g` adhesive-only parts) to dodge 6-DOF retention.
- Never keep stale CAD/EDA reports after modifying source files or hide KiCad ERC/DRC violations behind unexplained waivers.

## 5. UI Visual Standard & Skim-First Communication
- **Minimal Dark Engineering UI:** Neutral carbon grays (`#121212` canvas, `#1a1a1a` flat sections, `#222222` headers, `#333333` crisp 1px borders), burnt/signal engineering orange accent (`#d95a11` / `#f26c1d`), sharp `2px` geometry, `Segoe UI` + `Consolas` monospace, zero fake IDE chrome or flashy gradients.
- **Skim-First Updates:** Lead with **1-line verdict + visual/blockout** → **3–5 short bullet deltas** → **compact metric/status table** → **1–2 crisp decisions**. Offload raw logs and deep tables to dossiers/artifacts.
