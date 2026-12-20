# Veriment — Agentic Hardware Engineering Standard

Applies whenever working in a mechanical, electrical, robotics, CAD, PCB, UAV/ROV, 3D printer, CNC, or embedded hardware project powered by **Veriment** (any project containing `system.yaml`, or inside the `VeriMent` repo itself).

> **Quickstart & Deep Playbook:** New users can run `env-setup` (or read **[docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)**). Read **[docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)** before starting a new hardware project or major redesign.

---

## 1. Core CLI & Verification Platform (`VeriMent`)
All reusable multi-domain solvers, CAD platform adapters (`cad_adapters/`), generic firmware/MCU emulation scaffolding (`emulation/`), process tolerance models (Bambu Lab FDM, SendCutSend laser/bend, CNC ISO 2768-m), composable domain checklists (`domains/general.yaml` + modules), and interactive tools live in **one repo (`VeriMent`)**.

Run CLIs from VeriMent's virtual environment (or PATH once activated via `scripts/setup.ps1` / `scripts/setup.sh`):
- **Personal Profile, Tour & Shop Inventory:** `env-setup`, `env-tour`, `env-profile --agent-brief`, `env-inventory` (standalone Git photo inventory + locator)
- **Bootstrap New Project:** `env-init <project_dir> [--name "..."] [--domain general]`
- **Requirements & Declared-Joints Studio:** `env-reqs <path/to/system.yaml> [--cli]`
- **Lock Requirements Snapshot:** `env-lock <path/to/system.yaml> [--verify]`
- **Grade + Readiness Dossier:** `env-grade <path/to/system.yaml> [--discipline mechanical|electronics|thermal|software|fluids] [--check <id>] [--body <name>] [--force] [--live-cad] [--open]`
- **Monte Carlo Tolerance Stackup:** `env-tolerance <path/to/system.yaml> --samples 128`
- **Tier-2 CFD / FEA / Emulation:** `env-cfd`, `env-fea`, `env-sitl`, `env-pilot`, `env-backends`

---

## 2. Conversational 4-Phase Hardware Workflow (Priority Order!)
Keep the current phase obvious and minimize wait times during creative alignment:
1. **Phase 1 — Discovery & Datasheet-First Research:** Never guess dimensions, mounting patterns, masses, `VIN_MAX`, current draws, thermal caps, or bus pinouts. Research real datasheets first, model exact `Ref_*` reference envelopes, and record verified interfaces in `PROJECT_STATE.md` (template: `templates/PROJECT_STATE.md`).
2. **Phase 2 — Spec Capture & Human Sign-Off (`env-reqs`):** Start with `domain: general` (`examples/general_starter.yaml`) so verification modules activate organically as subsystems appear. Tag user-stated specs `user_primary` and agent-derived defaults `ai_inferred`, separate hard limits from open-ended **Optimization Targets**, and launch `env-reqs system.yaml` so the user edits and clicks **Save & Lock** (`requirements.lock.json`).
3. **Phase 3 — Architecture, Load Paths & Fast Visual Blockouts (Low Wait):** Settle structural ground datum, positive 6-DOF capture, serviceability/tool access (`>= 40 mm`), wire corridors, CG placement, and thermal conduction paths *before* detailing fillets or PCB routing. Show quick visual blockouts (hero + ortho + centerline cutaways) early and often so the user steers the vision.
4. **Phase 4 — "Send It Off" to Scoped Verification Loops + Independent Adversarial Critic Gate:** Once a subsystem direction is approved, run cheap fast gates first (`env-grade --discipline <scope> --force`), then Tier-2 (`env-tolerance`, `env-fea`, `env-cfd`, `env-prop`, `env-sitl`). Before Gate-2 bench spend (10–20% avionics/PCB HITL) or Gate-3 full build, ALWAYS run a fresh, read-only **Independent Adversarial Hardware Critic** subagent (load `adversarial-hardware-critic` skill -> `reports/adversarial_critic_ledger.json`) and verify **zero Gate-1 `FAIL` blockers, zero open `CRITICAL` critic findings**, and reviewed **Declared Joints** sign-off.

---

## 3. Clean Separation: Core Repo vs. Project Repos
- **Project Repos (`<MyProject>/`):**
  - Own design files (`cad/`, `eda/`, `firmware/`, `sim/`), `system.yaml`, `requirements.lock.json`, `PROJECT_STATE.md`, generated dossiers (`reports/env_dossier/`), and bench logs.
  - Plug in domain-specific physics, vehicle dynamics, custom domain checklists, or custom SITL/cockpits via `project.domain_blueprint` and `project.solver_plugins` in `system.yaml` — keep `VeriMent` domain-agnostic!
  - **Parallel Subsystem Chats & Multi-Agent CAD/FEA Orchestration:**
    - Read `PROJECT_STATE.md` at session start, update it on interface changes, and run `env-grade system.yaml --discipline <scope>` so parallel chats write scoped `subsystem_<scope>.html` reports without clobbering `readiness_dossier.html`.
    - Before fanning out parallel mechanical/CAD agents, lock a shared **`interfaces.yaml`** (`templates/interfaces.template.yaml`, validated via `env_core.multi_agent_icd.validate_icd`) defining world datum, per-agent file/body ownership (single fastener owner per bolted seam), bolt patterns, and `Ref_KeepOut_*.sc` boundary envelopes.
    - Sibling CAD agents run **concurrently** in isolated owned `.sc`/script files, export/link only frozen `Ref_KeepOut_*.sc` volumes, and run **pairwise boundary interference smoke-tests** (`env_core.multi_agent_icd.run_pairwise_boundary_suite`, <= 40 bodies per pair, `skip_within="occurrence"`) before assembling. Never allow sibling subagents to mutate another agent's owned files; escalate boundary clashes to the coordinator via **`send_message` Interface Change Requests (ICRs)**.
    - **Continuum Solver Hygiene:** Serialize heavyweight Docker continuum solvers (`calculix_fea`, `openfoam_drag`, `analysis_situs_cnc`) cleanly rather than storming threads (`OMP_NUM_THREADS=4` default; named containers with pre-launch `docker rm -f` cleanup).
  - **Do NOT hack `VeriMent` solvers ad-hoc from inside a project chat.** Append reusable solver needs or newly discovered failure modes to `PROMOTION_QUEUE.md` tagged `[DRAFT / UNTESTED]` (or `[BLOCKED / AWAITING HARDWARE]`); once verified in the project or on hardware, upgrade the entry to `[READY / TESTED]` with **Source** and **Test Evidence** so the automated promotion evaluator can review and implement it.
- **CAD Platform Adapters (`cad_adapters/`):**
  - Default bundled platforms: `solidcraft` (`.sc` full B-Rep suite + skills) and `step_stl` (universal Fusion 360 / FreeCAD / Onshape / SolidWorks / build123d exports). See `cad_adapters/CONTRIBUTING.md` to add new CAD platforms.
  - When authoring SolidCraft `.sc` CAD, load the `solidcraft-cad-engineering` and `solidcraft-bottom-up` skills first (check `agcad-collab status` before editing human-touched `.sc` files!).
- **Firmware & Hardware Emulation (`emulation/` + Personal Stacks):**
  - Core scaffolding (`ArduPilot`, `PX4`, `VirtualMCUBus`) stays domain-agnostic; users install specialized autopilot/printer stacks into their personal workspace via `env-profile add-stack <ardupilot|px4|klipper|ros2>` rather than forcing them on every user.
- **Standalone Personal Workspace & Parts Inventory (`inventory_core/`, `inventory_adapters/`):**
  - User profile (`profile.yaml`), personal `software_stacks/`, and workshop photo inventory (`inventory/`) live outside `VeriMent`. Load `user-profile-and-onboarding` and `inventory-intake-and-locator` skills whenever consulting user preferences or shop stock.

---

## 4. Anti-Reward-Hacking Rules (Strict!)
- **Never** loosen locked requirements in `system.yaml` or tamper with `requirements.lock.json` to turn a failing check green — fix the real engineering root cause or ask the user.
- **Never** bypass 6-DOF retention with unbacked `declared_joints` strings (smooth slip-fits, blind caps, dead-flush `0 mm` clamshell seams, rigid unbroken `360°` cylinders, or `> 50 g` adhesive-only parts).
- **Never** silence KiCad ERC/DRC errors with unexplained waivers or keep stale CAD/EDA JSON reports after editing source files.

---

## 5. UI Visual Standard & Skim-First Communication (`docs/UI_STYLE_GUIDE.md`)
- **Minimal Hardware-Engineering Ethos ("Do what's needed with the least"):**
  - **Dark Desktop Tools, Dashboards & Simulators:** Full-bleed `100vw × 100vh` docked split panes (`SolidCraft` / `MATLAB R2025a` / `HyDraw CAD 2026` style: `#141414` viewport, `#1E1E1E` side panes, `#232323` `36px` topbar, `1px solid #2F2F2F` splitters, `0px` corners, `#2A3441` selected row + `#3B82F6` accent). Use crisp humanist sans-serif (`Segoe UI` / `Inter` + `tabular-nums`, monospace strictly for literal CLI commands, paths, or part numbers). **Hard bans:** zero static colored status dots (`●`), zero floating dark SaaS card grids, zero rainbow pill walls, zero unsolicited project spec dumps (`REV`/`DEPTH`/`BUS`/`Cd`) in headers, zero `//` kickers, and zero micro-instructions (`"Click to inspect"`).
  - **Geographic Maps — Real Satellite Imagery Default:** Whenever any viewer or ground station shows a map, default to real aerial/satellite orthophotos (e.g., Esri World Imagery / cached tiles) with crisp under-cased mission/drift vectors and haloed labels—never abstract dark contour blobs.
  - **Public Websites & Docs (Light Mode):** Pure `#FFFFFF` editorial canvas with `#EAECEF` hairlines, real transparent CAD renders & field photos (optional single `#141414` dark solver-proof band on product homepages; zero dark-mode toggles or SaaS gradient fluff).
- **Industrial Wire Harness Workbenches (HyDraw CAD 3-Pane Standard):** Load `wiring-diagram-workbench` whenever creating or updating electrical wiring diagrams. Use the calm dark docked 3-pane CAD shell (`templates/wiring_workbench.template.html`: `#232323` `36px` topbar, `#1E1E1E` left `HARNESS TREE` + `WIRE KEY`, `#1E1E1E` right `PROPERTIES` inspector, `28px` status strip — **no bright orange header bar, no zebra-striped trunks, no colored banners pasted on PCBs**) framing an airy pure-white (`#FFFFFF`) CAD-backed schematic with dashed subsystem enclosures, pin-exact SolidCraft cutouts (`wiring_cutout.py` transparent or `render_unlit_cad_cutout`), clean 4-color solid orthogonal trunks (`#B91C1C`, `#2563EB`, `#334155`, `#64748B` dashed), and an active `#3B82F6` CAD selection frame. Tuck zoomed vector connector pinout diagrams, specs, physical 3D CAD routing thumbnails, and 3-line pre-power checks cleanly inside the right `PROPERTIES` pane. Inline all images as `data:image/webp;base64,...`, pass **`python -m cad_adapters.solidcraft.engine.wiring_lint <file.html>` with `0` errors**, and complete headless Edge visual QA.
- **Pragmatic Fusing (No Fuse Spam):** Only add fuses where real fault energy justifies them — (1) **one** main fuse/breaker on high-energy batteries (LiPo/Li-Ion/Lead-Acid), (2) a single mains AC inlet fuse/breaker, or (3) a branch fuse *only* when tapping thin wire (`ampacity < PSU/upstream trip`) off a high-current (`>= 15–20 A`) bus. **Do NOT spam inline fuses** on low/medium-current bench SMPS rails (`<= 5–10 A` with built-in hiccup OCP) or downstream of boards/modules that already have onboard fuses/PTCs; prefer stepping branch wire up 1 gauge (`16–18 AWG`) so upstream OCP protects the wire cleanly.
- **B-Rep Unshaded-with-Edges Build Guides & Plots (`build-guide-and-review-ui`):** Load `build-guide-and-review-ui` whenever authoring assembly manuals, verification plots, or review briefs. For manuals, render native SolidCraft B-Rep `unlit_visible` views (`cad_adapters.solidcraft.engine.manual_renderer`) with clearly exploded medium-steel screws (`#8C98A8`), dashed insertion axes, crisp white part tags, and Voron steel-blue fastener pills inside `templates/build_guide.template.html` (pure `#FFFFFF`, mobile-first `390px`, zero dark 4-up plates). For plots (`env_core.plot_style`), output strictly **1 chart per image** (`4:3` or `1:1`), unadorned Matplotlib light or MATLAB dark, adapted to user skill proficiency (`unset`/`none`/`learning` -> simple comparison + *"this shows X, therefore Y"*). GIFs must have zero UI chrome/overlays unless asked.
- **Decision-First Inline Design Reviews (No Per-Turn `.md` Walls):** After CAD/PCB/sim iterations awaiting user input, keep chat to **3 lines** (1-sentence delta + **1–2 explicit decisions**) and attach a compact self-contained inline HTML review widget (`env_core.review_widget` -> `<agent-embed>`, `<= 420px` tall, **all images inlined as WebP data URIs**, `setPointerCapture` zoom/pan & before/after slider — never relative image paths or `<input type="range">`). Reserve `.md` artifacts for Git-tracked milestones (`PROJECT_STATE.md`, Gate-1 CDR summaries) or terminal-only CLI agents.
