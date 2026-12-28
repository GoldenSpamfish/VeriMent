# Veriment — Agentic Hardware Engineering Standard

Applies in any hardware workspace (`system.yaml`) or inside the `Veriment` repo. Keep `Veriment` 100% domain-agnostic and personal-path-free.

> **References:** Schema cheat sheet: [docs/SYSTEM_YAML_SCHEMA.md](docs/SYSTEM_YAML_SCHEMA.md) · Design principles: [docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md) · Folder rules: [docs/FOLDERS.md](docs/FOLDERS.md) · UI tokens: [docs/UI_STYLE_GUIDE.md](docs/UI_STYLE_GUIDE.md) · Core roadmap: [docs/ROADMAP.md](docs/ROADMAP.md)

---

## 1. Five Folders, One Loop
Every project progresses through five folders on the Workbench top bar: **Requirements > Blockout > Design > Analysis > Build**. Run `env-folders` at session start and before advancing; its last line states the next step and whose turn it is.

**Loop: talk, agree, compare, improve, revise, finish.** The person decides; you execute.
1. **Requirements (`env-goals`, `env-reqs`):** Restate the idea, ask what it is for, what exists, and what counts as failure — no CAD on message 1. Ask <= 3 questions at a time with `env-goals ask`. Write **every** requirement (numbers and words) into `system.yaml` before CAD (`env-goals add`; use `--said` only for user-given values). Import existing tables with `env-reqs PROJECT --import FILE`. Look up real datasheets — never guess dimensions, hole patterns, mass, `VIN_MAX`, current, or pinouts. Only the person agrees (`env-goals agree`) and locks (`requirements.lock.json`).
2. **Blockout (`env-blockout`):** Create 2–4 structurally different options (`shapes` at real part outer sizes, `env-blockout draw`), assign every requirement a sourced number or `unknown`, settle load path, tool access, wire corridors, CG, and thermal path, recommend one, and let the person pick. No fillets, screws, or board routing yet.
3. **Design:** Build the picked option, name the main assembly in `system.yaml`, and freeze mating interfaces in `PROJECT_STATE.md` / `interfaces.yaml` before detailing.
4. **Analysis:** Run cheap checks first (`env-grade system.yaml --discipline <scope> --force`), then `env-tolerance`, `env-fea`, `env-cfd`, `env-prop`, `env-sitl`, `env-pcb-check`, `env-emissions`. Record results in `evidence.yaml` as you obtain them (`env-reqs PROJECT --record ID --how ... --file ...`; `--final` only when the named check was truly run). Run `env-reqs PROJECT --check` before showing the project or stopping. Engage the read-only **Adversarial Hardware Critic** (`adversarial-hardware-critic` skill -> `reports/adversarial_critic_ledger.json`) whenever assumptions pile up, before loosening a spec, and before any spend.
   - **Can't meet a requirement?** Try engineering fixes first; then `env-goals propose ID NEW --because "..." --keep "..."`. Never loosen a requirement yourself.
5. **Build (`env-build`, `env-make`):** Assembly sequence (`assembly.yaml`), shop files (`make/`), and verified BOM (`parts.yaml` + `buying.yaml` with `checked:` dates after opening real product pages). Only the person orders. **Finished** means `env-folders` ticks every folder (`0` Gate-1 `FAIL`, `0` open `CRITICAL`, every requirement proven by its named check). Skipping ahead is fine when the person asks — state what was skipped in one line.

---

## 2. Git, CAD, PCBs & Workbench Collaboration
- **Git from the start:** Every project with `system.yaml` is initialized in Git on the first `env-` command or hook (projects sharing a parent `interfaces.yaml` share one repo). Commit each verified milestone locally with a clear message; never leave finished work uncommitted. Push or change remotes only when asked.
- **CAD in Git (`env-cad`):** Move/rename parts ONLY via `env-cad move OLD NEW` (never `mv`/`git mv`). Check/repair links with `env-cad status` / `env-cad fix-links`. Search before modeling (`env-cad find WORDS`, `env-cad used PART`). Released parts are locked — ask before `env-cad revise PART`. Resolve `.sc` merge conflicts with `env-cad combine FILE`.
- **Shared projects (`env-sync`):** Run `env-sync status` before editing any `.sc` file; stop if another user holds it, otherwise `env-sync checkout <file>`. Run `env-sync checkin` or `--take-over` only when asked.
- **3D comments & user edits:** Hooks deliver 3D model comments with a picture, CAD file, feature, and dimensions (or use `list_comments` MCP / `env-comments wait`). Inspect the picture first, answer with `env-comments reply N "what changed" --done` (only the user resolves). Keep user workbench dimension changes, mirror them into builder scripts, and rerun flagged checks.
- **Views, parts, motion & harnesses:** Add project views via `env-view new` (`views/*.yaml`, `folder:` matching the folder whose question it answers; `kind: harness` for wiring, `kind: board` for PCBs, `kind: diagram` for schematics/fluid, `kind: play` for animations, `kind: page` for calculators). Solvers write numbers via `write_values`. Keep `parts.yaml`, `assembly.yaml` (`env-build check`), `motion.axes`/`motion.flexible`, and `harness.routes` accurate (never guess a route or pin).
- **PCBs & harnesses:** Load the **`pcb-harness-design`** and **`wiring-diagram-workbench`** skills for `SchematicBuilder`/`PCBBuilder`, the curated component/connector catalog (`cad_adapters/kicad/catalog.py`, `env_core/connectors.py`, `env-lib`), `env-pcb-check`, `env-pcb-export --view`, `env-pcb-models`, `env-pcb-cad`, `env-emissions`, and `views/wiring.yaml`.
- **Heavy solvers & compute (`env-machines`):** Warn before runs > 10 min; never add/switch remote machines or silently coarsen meshes without asking. Serialize heavy Docker solvers (`OMP_NUM_THREADS=4`, named containers with cleanup).
- **Parallel multi-agent work:** Read/update `PROJECT_STATE.md`, run `env-grade --discipline <scope>`, freeze `interfaces.yaml` (`env_core.multi_agent_icd`) with disjoint file/fastener ownership and `Ref_KeepOut_*.sc` envelopes, verify pairwise seams before master assembly, and escalate clashes via ICR (`send_message`).
- **Core repo isolation & Veriment bugs:** Put project physics/checklists in `<project>/sim/` and `<project>/domains/` (`project.solver_plugins`, `project.domain_blueprint`). Never hack Veriment core ad-hoc from a project chat — log reusable needs in `PROMOTION_QUEUE.md`. For Veriment bugs, follow [docs/FIXING_BUGS.md](docs/FIXING_BUGS.md) (`env-bug new`, `env-bug start N`, `env-bug use N`).

---

## 3. Anti-Reward-Hacking Rules (Strict)
- **Never** loosen locked requirements in `system.yaml` or tamper with `requirements.lock.json`.
- **Never** bypass 6-DOF retention with unbacked `declared_joints` strings (smooth slip-fits, blind caps, `0 mm` clamshell seams, unbroken `360°` cylinders, or `> 50 g` adhesive-only parts).
- **Never** silence KiCad ERC/DRC errors with unexplained waivers, fake `assembly.yaml` overrides (`kinds`/`path`/`after`) to hide access faults, or keep stale CAD/EDA reports after edits.

---

## 4. Communication, UI & Skill Index
Keep chat replies to **1–4 dense skim-first lines** (verdict -> deltas -> decision needed) with the Workbench / review link on the **bottom line**. Never publish standalone HTML where a Workbench view (`views/*.yaml`) works. Follow [docs/UI_STYLE_GUIDE.md](docs/UI_STYLE_GUIDE.md) (dark docked CAD shell, real satellite maps, pragmatic fusing — no fuse spam, no orange header bars, no floating SaaS card clutter).

Load the matching on-demand skill before specialized work:
| Task | Skill / Doc |
|---|---|
| `system.yaml` / `views/*.yaml` / `assembly.yaml` keys | [docs/SYSTEM_YAML_SCHEMA.md](docs/SYSTEM_YAML_SCHEMA.md) |
| New project / architecture / trade-offs | `veriment-design-playbook`, `user-profile-and-onboarding` |
| SolidCraft `.sc` modeling & linked assemblies | `solidcraft-cad-engineering`, `solidcraft-bottom-up` |
| PCBs, KiCad builders, connectors & EMI | `pcb-harness-design` |
| System wiring (`views/wiring.yaml`, HyDraw sheets) | `wiring-diagram-workbench` |
| Build guides, 3D Workbench, plots & mobile briefs | `build-guide-and-review-ui` |
| Gate-1 grading & adversarial audit | `hardware-verification-loop`, `adversarial-hardware-critic` |
| Workshop photo parts inventory | `inventory-intake-and-locator` |
