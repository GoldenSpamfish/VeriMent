# Agentic Hardware Engineering Workflow

How to go from a rough concept to verified, build-ready hardware using **Antigravity** or **Claude Code** + **Veriment**.

> For deep engineering design principles, load-path rules, and hard-won mechanical/electrical/thermal/firmware failure-mode checklists, see **[docs/DESIGN_PLAYBOOK.md](docs/DESIGN_PLAYBOOK.md)**.

```mermaid
flowchart LR
    T["Talk<br/>what is it for"] --> R["Requirements<br/>what it has to do"] --> B["Blockout<br/>rough options, you pick"]
    B --> D["Design<br/>CAD, boards, wiring"]
    D --> A["Analysis<br/>does it work"]
    A -->|"no, fix it"| D
    A -->|"can't be met: the AI proposes, you decide"| R
    A -->|"yes"| M["Build<br/>steps and shop files"]
    B -->|"none fits"| R
```

---

These are the five folders on the workbench's top bar. What goes in each, when it is done and who decides what: **[docs/FOLDERS.md](docs/FOLDERS.md)**.

## Requirements
Talk first. The AI says your idea back, asks what it's for and what would make it a failure, and says what looks hard. CAD comes later.

1. Start a project, then describe it in the chat, as roughly as you like:
   ```bash
   env-init ../MyProject --name "My Hardware Project"
   ```
   This starts Git too. A project made by hand gets it from the first `env-` command.
2. The workbench opens on Requirements. The AI adds numbers and questions there, and you answer, change or agree. Its guesses stay marked until you do. From a terminal: `env-goals list`.
3. Press **Lock requirements** when they're right. After that a check fails if anyone loosens one. For control modes, declared joints and nested requirements there is also `env-reqs system.yaml`.
4. Already written down somewhere else? `env-reqs . --import requirements.md` reads the table.

## Blockout
1. The AI makes two to four rough options in `blockouts/`, each with simple CAD and a number for every requirement: `env-blockout new`, then `env-blockout draw`.
2. You compare them side by side and pick one. Dropped options stay, with the reason.

## Design
The picked option becomes real CAD, boards and wiring. Freeze where parts meet in `PROJECT_STATE.md` before detailing them.

## Analysis
Record each result as it comes in with `env-reqs . --record ID ...`. The Analysis folder then shows what is met, what is only fine on paper and what nobody has checked. `env-reqs . --check` prints the same list.

When a requirement can't be met, the AI doesn't loosen it. It proposes a change (`env-goals propose`) with what it tried and what keeping it would take, and you choose **Change it** or **Keep it** in the Requirements tab. The project is finished when every folder is ticked.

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

## Unified Workbench Reviews & Skim-First Reporting
After **every** CAD/hardware design iteration, blockout, or verification/simulation pass, present results through the **Unified Workbench** (`env-workbench`), **MCP Review App** (`veriment_review:open_review_summary` / `html_out` standalone fallback via `env_core.review_widget.write_review_summary_spec()`), or a 4-line **Static Mobile Briefing** (`env_core.briefing.build_static_briefing()`) with cropped `<= 1000 px` WebP visuals:
- **Views & Evidence:** Keep CAD models live in the Design/3D tab, wiring in `views/wiring.yaml` (`kind: harness`), boards in `views/board.yaml` (`kind: board`), and solver plots/tables in Analysis views or the Review App (with honest status of any stale or blocked runs).
- **When to write a `.md` doc:** Only for Git-tracked milestone docs (`PROJECT_STATE.md`, repo READMEs) or when explicitly requested.

Keep direct chat replies to **1–4 dense lines** with the clickable Workbench/review link on the **very bottom** line:
1. **1-line verdict** (what changed, what is met now, what isn't)
2. **Compact deltas / metric table** (only changed or failing numbers)
3. **1–2 crisp decisions** needed from the user
4. **Clickable Workbench / review link**
