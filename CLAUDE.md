# CLAUDE.md — Veriment Hardware Engineering, Inventory & Verification Suite

You are working with **Veriment**, an all-in-one, domain-agnostic hardware engineering, shop-inventory, and multi-physics verification suite (SolidCraft + STEP/STL CAD adapters, KiCad + ngspice EDA/EMI, standalone photo parts inventory, personal workspace config, B-Rep DFM/retention, Monte Carlo tolerances, thermal/power, build manuals, and anti-reward-hacking Readiness Dossiers).

## Mandatory Reading Before Designing or Grading
1. **Session start / user context & shop stock:** Run `env-profile --agent-brief` and read `.claude/skills/user-profile-and-onboarding/SKILL.md` (plus `.claude/skills/inventory-intake-and-locator/SKILL.md` whenever classifying workshop photos, checking shop fasteners/COTS, elevating prototype parts, or tidying bins).
2. **Every project session:** Run `env-folders`. It says which of the five folders the work is in (Requirements, Blockout, Design, Analysis, Build), what is left, and who decides. Rules: `docs/FOLDERS.md`.
2. **Start of any new hardware project or major redesign:** Read `docs/DESIGN_PLAYBOOK.md` and `.claude/skills/veriment-design-playbook/SKILL.md`.
2. **Grading designs or fixing Dossier blockers:** Read `.claude/skills/hardware-verification-loop/SKILL.md`.
3. **Ever-Present & Mandatory Gate-1 Adversarial Critic:** Engage a fresh read-only critic subagent (`.claude/skills/adversarial-hardware-critic/SKILL.md`) proactively mid-horizon when assumption depth justifies it (zero rigid round caps), in the background while the user weighs any spec-relaxation tradeoff, and before recommending hardware purchase (`reports/adversarial_critic_ledger.json`, `0` open `CRITICAL`).
4. **Editing SolidCraft `.sc` CAD files:** Read `.claude/skills/solidcraft-cad-engineering/SKILL.md` and `.claude/skills/solidcraft-bottom-up/SKILL.md` (and always check `agcad-collab status <file.sc>` before touching an existing `.sc` file!).
5. **Creating or updating system wiring diagrams:** Read `.claude/skills/wiring-diagram-workbench/SKILL.md` and `docs/UI_STYLE_GUIDE.md`. Use the **HyDraw CAD 3-Pane Industrial Wiring Workbench** (`templates/wiring_workbench.template.html` — dark `#232323`/`#1E1E1E` docked Harness Tree + Properties inspector with zoomed vector connector pinout & physical CAD routing ref, airy pure-white `#FFFFFF` schematic canvas, pin-exact SolidCraft CAD cutouts via `cad_adapters.solidcraft.engine.wiring_cutout`, clean 4-color solid orthogonal trunks, inline WebP data URIs), and pass **`agcad-wiring-lint <file.html>` (`0` errors across all 10 browser-exact `getBBox()` checks)** + headless Edge visual QA.
6. **Authoring build guides, plots, dashboards, or interactive design reviews:** Read `.claude/skills/build-guide-and-review-ui/SKILL.md` and `docs/UI_STYLE_GUIDE.md`. Render assembly manuals with native SolidCraft B-Rep `unlit_visible` + exploded screws (`cad_adapters.solidcraft.engine.manual_renderer` / `agcad-manual-render`) inside `templates/build_guide.template.html`; deliver design reviews & Gate-1 postmortems via **`veriment_review:open_review_summary`** (`ui://veriment/review-summary.html`) + `html_out` standalone HTML fallback (`env_core.review_widget.write_review_summary_spec()`) with in-page `Submit Decisions`, keeping chat to 1–3 concise lines and putting the access link at the bottom; style single-chart plots with `env_core.plot_style`; and use real satellite imagery for geographic maps.
7. **Parallel Multi-Agent CAD & FEA Runs:** Freeze an `interfaces.yaml` ICD (`templates/interfaces.template.yaml`) + `Ref_KeepOut_*.sc` boundary ghosts before spawning parallel workers, escalate boundary conflicts via ICR (`send_message`, never silent sibling edits), verify pairwise seams (`env_core.multi_agent_icd`) before master integration, and serialize heavy WSL2 Docker runs under named containers with `OMP_NUM_THREADS=4`.
8. **Universal engineering rules:** Follow `AGENTS.md` (five folders and one loop, anti-reward-hacking discipline, multi-chat `PROJECT_STATE.md` coordination, UI standards, and skim-first responses).

## Requirements come first
Every requirement goes in `system.yaml`, and every result in `evidence.yaml`. Follow "Requirements: one list, in the project" in `AGENTS.md`. If you also write a requirements document for the user, import it with `env-reqs PROJECT --import FILE`. Run `env-reqs PROJECT --check` before you publish a page or stop.

## In a Claude cloud session
- If Veriment's tools are missing, run `bash scripts/setup_cloud.sh` (`--cfd` adds airflow). It needs no display and tests each tool. Report what works in plain words.
- The user can't open a server that runs in the cloud. To show the workbench, run `env-snapshot PROJECT --few-files --out DIR` and publish that folder as a private page. Refresh it after changes.
- Veriment puts every project in its own Git repository at once. Commit each finished step there ("Git from the start" in `AGENTS.md`). A cloud session is temporary, so tell the user when a project has no GitHub remote yet. See `docs/WITH_FRIENDS.md`.
- Several projects that belong together go in one page: `env-snapshot Drone Cell --few-files --out DIR`. The menu switches between them.
- A page can only send the user's words to this chat if it may comment. After you publish it, declare `comments: {}` for it (`declare_capabilities`), then watch it. Without that, "Send to Claude" only copies.

## CAD files and Git
- Rename or move a part with `env-cad move OLD NEW`, never with `mv` or `git mv`: assemblies link parts by path. `env-cad status` lists broken links, `env-cad fix-links` repairs them.
- Released parts are locked. Before changing one, ask the user, then `env-cad revise PART`. Only release when the user says so.
- `env-cad find WORDS` and `env-cad used PART` search every body, material and assembly. Look before modeling something that may exist.
- A Git merge that stops at a `.sc` file: `env-cad combine FILE`. If it refuses, tell the user what clashes and let them choose.
- In Claude Code, `git status` may call `.sc` files changed when only their drawn shape is. `env-sync status` and `env-cad status` compare the designs themselves.

## Simulations and boards
- Solvers print how long a run takes and how much memory it needs. Tell the user before a run over 10 minutes. If one is too big for this computer, follow `docs/COMPUTE.md` with them. Don't coarsen the mesh without saying so.
- Without KiCad 10, `env-pcb-check BOARD.kicad_pcb` does DRC and ERC. It doesn't replace KiCad's own check before ordering.
- **Emissions for consumer products:** `env-emissions PROJECT VIEW` estimates radio noise from a board against FCC and CISPR limits. What to write in the view is at the top of `solvers/emissions.py`. List every assumed edge time under `assumed`, and what else in the product makes noise under `left_out`.
- **Files for making things:** `env-make PROJECT` writes them all into `make/`, and `--list` shows what there is first. Give each part a `process` in `parts.yaml`, with `tolerance`, `finish`, `fits` and `threads` where a shop needs them. Ask the user for those rather than guess, and read each drawing before it goes to a shop.
Bought parts: the project's BOM (`bom:` in parts.yaml) plus `buying.yaml` for links (`env_core/buying.py`). Open a product page and compare size, length, material and voltage before you give a link a `checked:` date. Part numbers from memory are often wrong: on Quadrinator 18 of 26 screw numbers pointed at another part or nothing.
- **What a BOM line pays for:** say with patterns which drawn parts belong to each line, in a `Covers` column of the BOM or in `covers.yaml` beside it (format at the top of `env_core/covers.py`). Mark what sits inside a bought unit (`inside`), isn't part of the machine (`product`), is only drawn (`drawn`) or waits on purpose (`later`). `env-price --covers` lists what is left over and where the BOM's quantity and the CAD differ. Never cover a part only to make the number go down: if no line buys it, add a line.
- **Making a board, with or without KiCad:** write a script like `examples/fan_switch_board.py` (`SchematicBuilder` for what connects to what, `PCBBuilder` for where parts sit). It routes, fills, checks and exports. The result is an ordinary KiCad project that KiCad 7 or newer opens. The first board on a computer fetches KiCad's parts library by itself (10 MB). For a board somebody edited in KiCad, `env-pcb-export BOARD.kicad_pcb` makes the Gerbers, placement list and pictures; add `--view PROJECT` to show it in the workbench (layers, nets, schematic, 3D, heat). Run `env-pcb-models BOARD` too: it fetches real 3D models. Look at the pictures before you call it done. Rerunning the script replaces the board, so ask first if a person has edited it. Before the user orders, ask them or a friend to open it in KiCad once and run its check. For CAD work around a board (enclosure, heatsink, cables), `env-pcb-cad BOARD.kicad_pcb` writes a STEP file with every part named; `--rooms` adds the space plugs and wires need, `--sc` a SolidCraft file. Put heat, currents and real plug sizes in the view (`power_w`, `amps`, `plugs`: `cad_adapters/kicad/board_model.py`). It names heights that are only typical: check those in the data sheet before you design to them. Each symbol's pin numbers and each part's footprint must match the data sheet: no check catches that.

## Working in the Workbench
- **User comments on the 3D model:** the user clicks a part and writes what they want. Hooks deliver each comment with a picture, the CAD file, the feature and its dimensions. Without hooks, run `env-comments wait` in the background, or use the `list_comments` MCP tool. Open the picture before changing anything. Answer with `env-comments reply N "what changed" --done`. Only the user resolves a comment. A comment can be about a check, build or wiring finding instead of a part; it then carries the finding's text.
- **Dimension changes by the user:** the user can change a part's dimensions in the workbench. A note tells you which file and values changed. Keep them. If a script also builds that part, put the same values in the script. Then rerun the checks listed under "Run these checks again" in Specs.
- **Views and tabs:** when a project needs to see something the workbench doesn't show, add a view with `env-view new` (format: `env_core/views.py`). Prefer `kind: diagram`, which is data the workbench draws. Use `kind: play` to show a machine doing its job (`env_core/play.py`). Use `kind: page` for calculators and charts, with the ready-made colors and controls. Solvers write numbers with `write_values`, so old ones get flagged. Set `area` to your line of work and `folder` to the folder whose question it answers (`env-folders guide`). Never publish a standalone HTML page where a view would do.
- **Simulation results:** a 3D simulation is shown in 3D, as a model the user can turn and cut, never as pictures of one. Ready methods for stress, vibration, flow, heat, antennas, contacts and before/after: `docs/DATAVIS.md`.
- **Materials and subassemblies:** keep `parts.yaml` up to date (format: `env_core/parts_info.py`) when you add or change a part.
- **Shared projects:** before changing a `.sc` file, run `env-sync status`. If someone else has it checked out, stop and tell the user. Otherwise run `env-sync checkout <file>`. Check in (`env-sync checkin`, which commits and pushes) and take over (`--take-over`) only when the user asks.
- **Motion:** if a mechanism moves and the assembly has no SolidCraft joint for it, describe the axis under `motion.axes` in `system.yaml` (format at the top of `env_core/motion.py`), so the user can move it in the workbench and SolidCraft can find what it hits. List cables, belts and tubes under `motion.flexible`, so that the axis check leaves them out. Cables are checked on their own (next point).
- **Cables that move (`cables.yaml`, [docs/CABLES.md](docs/CABLES.md)):** every cable, hose or ribbon that crosses something that moves gets an entry before the CAD of that joint is called done. `env-cables draft` writes a first one, `env-cables check` solves its shape in every pose, `env-cables missing` lists what nobody wrote down, `env-cables view` shows it in 3D. Draw the room of each loop as a stand-in body from the first blockout on (`env-cables rooms`). Bend, twist and life come from a data sheet, or they count as assumed. Never write `nothing:`, `stays:` or `touches:` just to make a finding go away.
- **Heavy solvers on another computer:** the user can send FEA and flow jobs to another machine (`env-machines`, or `--on NAME` for one run). If that machine can't be reached the check is skipped; say so, and ask before switching back with `--on here`. Never add a machine or change which one is used without being asked.
- **Build plan (`assembly.yaml`):** write one for each assembly (format at the top of `env_core/assembly.py`; `env-build draft` makes a first one from CAD). While you design, run `env-build check` after each CAD change, `env-build try --before A B` or `--tool STEP TOOL` for a what-if, and `env-build improve` for order changes that help. It is fast, so use it in a loop. Fix access problems in the part when no order helps. Ask the user before a change that costs them something else, such as stiffness, looks or a part they chose. Say what it doesn't check: hands, bending parts and tilting. Never set `kinds`, `path` or `after` just to make a problem go away. Steps use the tools the user says they own (`tools.yaml` in their Veriment home, set in the Build tab); don't change that file. Before you call an access problem a design fault, check that the order and the tool list aren't the cause.
- **Connectors:** in `views/wiring.yaml`, give every port its connector type and the signal on each pin, and every wire both ends as `device.PORT.pin` (format at the top of `env_core/connectors.py`). Take pins from a data sheet or the project's own list. Leave an unknown pin out: the drawing then says so. Give each harness its `wire` type too, because insulation that is too thick won't go in the plug. When a plug has no picture, describe its shape with `art` (same place).
- **Harness lengths:** the workbench compares each harness's cut length with its route in CAD. The cut lengths come from a CSV with a harness ID column and a length column in mm. Add `harness.routes` to `system.yaml` to say which wire bodies each harness runs through (format at the top of `env_core/harnesses.py`). Never guess a route: leave it out and say so. In a build guide, name each harness by its ID in the step that plugs it in; Build mode then shows its length, both ends and its route in that step.

## Quick CLI Commands (from Veriment `.venv`)
```bash
# The workbench (Design | Wiring | Checks | Build | Changes) and lifecycle hooks
env-workbench                                      # Open it at 127.0.0.1:8765
env-workbench --remote                             # Tokenized remote mode (Tailscale/LAN/phone)
env-hooks install --global                         # Install Antigravity + Claude Code + Codex hooks
env-bench                                          # Run core speed/size regression suite
env-build check --project <dir>                     # Can it be assembled? Tool room, order, harness pull-through
env-hygiene                                        # Audit repo for leaks, bloat, and skill parity

# Optional personal workspace tour/preferences & standalone shop parts inventory
env-setup                                          # First-launch configurator & feature tour
env-profile --agent-brief                          # Compact profile + Level-1 stock brief
env-inventory init ../MyShopInventory              # Create standalone Git photo inventory repo
env-inventory --lan                                # Desktop review + QR phone camera upload

# Bootstrap a new project directory (system.yaml, PROJECT_STATE.md, Git hygiene)
env-init <project_dir> --name "My Machine"

# Where the project is, what is left, and the folders on the top bar
env-folders --project <dir>
env-goals --project <dir> add "Travel" ">=" 600 mm    # a guess until the person agrees. --said if they gave it
env-goals --project <dir> ask "Does it work vertically?" --option "No" --option "Yes"
env-blockout --project <dir> new belt --title "Belt on two rails"   # then list shapes in the file, and: draw belt

# Open interactive Requirements, Optimization Targets & Declared-Joints Quarantine UI
env-reqs <project>/system.yaml
env-reqs <project> --check                         # Every requirement and what shows it is met
env-reqs <project> --import requirements.md        # Read them from a document's tables
env-reqs <project> --record D4 --how quote --result 250 --says "Three shops" --final

# Run fast subsystem-scoped verification (ideal for parallel Mechanical/Electrical/Software sessions)
env-grade <project>/system.yaml --discipline mechanical --force
env-grade <project>/system.yaml --discipline electronics thermal --force
env-grade <project>/system.yaml --discipline software --force

# Full multi-domain Gate-1 Readiness Dossier (with optional live CAD re-audit)
env-grade <project>/system.yaml --force --live-cad --open

# Standalone verification tools
env-tolerance <project>/system.yaml --samples 128   # Monte Carlo + MuJoCo bind check
env-fea <project>/system.yaml --modes 6             # Tier-2 CalculiX static & modal FEA
env-cfd <project>/system.yaml --mesh fast           # Tier-2 OpenFOAM RANS external drag
env-sitl <project>/system.yaml                      # Tier-2 Firmware / Virtual-MCU emulation
env-backends                                        # Inspect local backends & CAD adapters
```

## Architecture Map (Keep Core Domain-Agnostic!)
- `env_core/` — `DesignIR` (`system.yaml`), `GradeCard`, unified 100dvh Workbench (`workbench.html`, `workbench_server.py`, `viewer_3d_src.js`), `live_viewer.py`, `briefing.py`, `agent_hooks.py`, `perf.py`, `hygiene.py`, `assembleability.py`, `coverage.py`, `requirements_lock.py`, `reqs_studio.py`, `dossier.py`, `stl_cache.py`.
- `cad_adapters/` — Pluggable CAD layer: `solidcraft/` (bundled first-class B-Rep suite + `antigravity_cad` compat shim) and `step_stl.py` (universal Fusion/FreeCAD/Onshape/SolidWorks/build123d exports). See `cad_adapters/CONTRIBUTING.md`.
- `emulation/` — Domain-agnostic emulation scaffolding: `ardupilot_lockstep.py`, `px4_bridge.py`, `mavlink_bridge.py`, `dataflash_log.py`, and `mcu_harness.py` (Arduino/STM32/3D-printer virtual MCU bus).
- `solvers/` — Reusable physics & anti-gamification solvers (`thin_wall_audit`, `retention_joint_proof`, `analysis_situs_cnc`, `tolerance_sim`, `eda_kicad`, `harness_power`, `thermal_enclosure`, `pressure_hull`, `software_stack_audit`, `integrity_audit`, `stress_holdout`, `calculix_fea`, `openfoam_drag`).
- **Project-specific domains & dynamics belong inside each project** (`<project>/domains/*.yaml` + `<project>/sim/*.py`, wired via `project.domain_blueprint` and `project.solver_plugins` in `system.yaml`) — NEVER hardcode vehicle-specific code into `Veriment` core. Log reusable needs in `PROMOTION_QUEUE.md` as `[DRAFT / UNTESTED]` and promote to `[READY / TESTED]` with **Source** & **Test Evidence** once tested.

## Veriment itself is wrong
When you or the person notice a bug in Veriment, follow `docs/FIXING_BUGS.md`: `env-bug new`, `env-bug start N`, a test that shows it, the fix, then `env-bug use N` after the person says yes, so it works for them right away. Ask separately before a pull request. Never edit the copy the project is using by hand, never merge a pull request, and update with `env-bug update`.

## Testing Changes Inside Veriment
```bash
pytest -v tests/test_environment_suite.py tests/test_anti_reward_hacking.py tests/test_thin_wall_audit.py tests/test_emi_and_cnc.py tests/test_retention_joint_proof.py tests/test_emulation_and_cad_adapters.py
```
