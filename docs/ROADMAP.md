# Roadmap and handoff

Written 2026-12-24 against `v0.12.0` (`6add403`). Read this before starting work on the web interface, collaboration, remote compute or parametric CAD. It is written for any agent or person, with no assumptions about which AI tool is in use.

**The owner is a hardware engineer, not a programmer.** Explain choices in terms of parts, assemblies and shop work. Show a picture or a result, and say what was not checked.

## What VeriMent is becoming

A lightweight engineering workbench that runs in a browser, beside a chat or on its own, with heavy work sent to whichever computer is available. The first users are the owner and up to about five editors plus viewers. The long-term target is factory automation.

### Decided by the owner
- **`.sc` files are the master for CAD.** Editing named parameters should be the normal way to change a part.
- **No permanent tie to one AI vendor.** Agents connect from outside.
- **The results view matters. Realistic rendering does not.** Don't spend time on materials, lighting or shading.
- **Real solver results come before pictures of hand calculations.**
- Application-specific viewers in full tabs stay.
- The tabs and the assembly view need rethinking, harnesses most of all.
- Joint preview is useful. Full MuJoCo runs only when needed, probably driven by the project's autonomy code.
- Live updates matter mainly for watching CAD take shape.
- Check-out with update notices, like SolidWorks PDM, is acceptable. Live co-editing is not required.
- Quadrinator is the stress test.

### Proposed, not yet approved
Everything under "Architecture", "Layout" and "Build order" below. Confirm a step with the owner before starting it.

## Architecture

| Layer | Job | Rule |
|---|---|---|
| Project repo | Plain files in Git: CAD, wiring, requirements, results | One master for each fact. Generated files say so |
| Core | Rules, checks, project index | No AI vendor code |
| Job runner | Runs a solver here, on another machine or in the cloud | Everything goes through `run_in_docker`, which hands over to `env_core/machines.py` |
| Web interface | One build, used as a side pane, a browser page or a static file | Reads the project index, never guesses from file names |
| Agents | Claude Code, Codex, Antigravity and others | Connect through MCP and the command line |

Four choices are cheap now and expensive later: permanent part IDs, published versions that never change, clear station boundaries, and a sharing hub that can be replaced. Git stays the record. The hub only handles locks, presence and notices.

Claude's 3D Builds is an optional extra view that takes STEP files and results. VeriMent must not depend on it.

## Layout

One product tree, one 3D view and one selection stay on screen. Five modes change what surrounds them:

| Mode | Answers |
|---|---|
| Design | What is this part, and which numbers drive it? |
| Wiring | Where does each harness run, and is it long enough? |
| Checks | What passed, what failed, and what has nobody checked? |
| Build | What do I do next, with which tool and fastener? |
| Changes | What is different, who has it checked out, and what needs updating? |

Inventory and the workshop profile move out of the main tabs. "Not checked" is its own state and never appears as GO or NO_GO.

## Build order

**Status, 2026-12-25:** steps 0 to 5 are merged, with the gaps named below. The owner's bar for calling the workbench done: it feels better to use than Claude's 3D Builds, with one style and a pleasant interface. Steps 0 and 1 are done. The owner also added comments on parts and dimension editing ahead of step 1's layout; both are done. Step 2 is built: Build mode shows a written guide by section, with steps to tick off, their parts lit up, and the length, ends and route of each harness a step names, and it fits a phone. Step 3 is built (`env_core/sync.py`): check-out, check-in and updates go through the project's own Git remote, with no server. It was tried with two copies of Quadrinator on one computer sharing a folder, not yet with two computers or GitHub. Quadrinator's guide still has to name its harnesses by ID, and its `system.yaml` needs `harness.routes` and `motion.axes`. Step 4 is built (`env_core/motion.py`), using SolidCraft's own `joint.sweep` instead of an export: on a copy of Quadrinator, Z stops 202.3 mm above and 13.8 mm below its drawn pose. X and Y were not tried, and the check leaves out cables, belts and tubes. Step 5's job runner is built (`env_core/machines.py`): a beam FEA gave the same answer to every printed digit here and over SSH, but the SSH machine was a container on the same computer. Trying it on a second real computer, and the multi-station test, are still to do.

| Step | Work | Done when |
|---|---|---|
| 0 | Stop GO appearing when nothing was checked | Both cases show "Not checked" or NO_GO, with tests |
| 1 | Project index and the new layout | Quadrinator opens with its 3D model, wiring, checks and build guide, with no hand-made review file |
| 2 | Build mode, harness steps included | Someone can follow one Quadrinator subassembly, wiring included, from a phone |
| 3 | Sync, check-out and update notices | Two computers edit different parts. Each sees the other's lock and is offered the update |
| 4 | Joint preview | One Quadrinator axis moves through its travel and stops at a collision |
| 5 | Job runner on other machines, then a multi-station test | The same FEA job gives the same answer locally and remotely |

SolidCraft 0.72 already has linked components with a "changed" flag, `component.update_links`, `file.locks`, `inspect.parameter_sweep`, and URDF, SDF and MJCF export. Use these rather than rebuilding them.

### Still short of 3D Builds
1. **Changing a size should feel live.** 3D Builds redraws while a slider moves. Here, a change waits for SolidCraft to rebuild. Give parts a few named sliders and show the last good shape until the new one is ready.
2. **Opening a project should be instant.** Quadrinator sends about 9 MB before anything appears. Show the large parts first and the fasteners after.
3. **Projects need their views written.** The Wiring tab draws `views/wiring.yaml`. Quadrinator needs one in its own repo, along with `parts.yaml` and `assembly.yaml`.
4. **Build knows nothing about hands.** It checks tools and straight or two-move paths. Hand room, bending parts and tilting a part in are not checked, and robot results are estimates.
5. **Nobody has used it on a real phone yet.**
6. **Loads and holds can't be edited in 3D.** 3D Builds lets you drag a force onto a part and solve again.
7. **A view can't start its own solver.** An agent has to run it. Send the job through the job runner when someone moves an input.

## What exists already

### Results view: `env-results`
Writes one web page holding every solved 3D result. Checked with real CalculiX, OpenFOAM and board-heating runs.

**Not checked:** the OpenFOAM export has not run in the `ag-env-tier2` Docker image. It was tested with OpenFOAM 2412 run serially outside Docker. Run one flow case in the image before relying on it.

### Parametric converter: `agcad-parametrize`
Gives script-built `.sc` parts named parameters. It writes a new file, and refuses if volume, face count or body count changes.

```bash
agcad-parametrize link part.sc --script cad/build_x.py --function build_part --constants my_constants -o named.sc --report link.json
agcad-parametrize flex named.sc
```

`link` runs the build script, so use it only on trusted scripts. `--report` lists the plain numbers that sit close to a named size, because those are often relationships that nobody wrote down.

Tried on two Quadrinator parts with SolidCraft 0.72. Nothing in Quadrinator was changed.

| | `01_frame_base_q1` | `01_frame_tower_q1` |
|---|---|---|
| Dimensions now following a name | 252 of 822 | 231 of 875 |
| Named parameters | 18 | 10 |
| Plain numbers needing a decision | 303 | 343 |
| Flex runs that rebuilt | 34 of 36 | 20 of 20 |
| Rebuilt but changed shape in a new way | 5 | 2 |

- **Growing `FRAME_OUT` by 2 mm seals the base's north-east cable channel.** Six dimensions in `Base_NECornerChase_Sk` are plain numbers, so the channel stays put while the wall moves. They must follow `FRAME_OUT` before anyone changes it.
- `BASE_Z_TOP` and `BAY_Z0` cannot reach -106 mm. The chamfer `Base_BayInCh` runs out of room.
- The tower's two shape changes, at `FRAME_OUT` 264 and 268 mm, have not been looked at.
- A clean flex run means the part rebuilt. It does not mean the part still fits, prints or carries its load.

**Before switching a project to converted files:**
- SolidCraft saves them in its current file format, so every computer needs a version at least that new.
- Once `.sc` is the master, re-running the build script overwrites edits. Retire the script for that part in the same change.

## Problems found, not yet fixed

1. **Harness lengths are kept in at least four files.** Quadrinator's `PROJECT_STATE.md` still flags `H-ESTOP-SSR` as short at 650 mm, while the order sheet has 820 mm. Pick one master and generate the rest.
2. **CAD files are mostly cache.** Quadrinator's 106 `.sc` files total 252 MB, of which about 2.2 MB is design data. This matters for syncing.
3. **Parts carry no design intent.** 71 Quadrinator part files hold about 11,500 dimensions, with no meaningful names and no formulas.

## Not known yet
- Whether two people's edits to the same part can be merged. Two different parameter changes merged correctly as text. Two people each adding features was not tried and will probably clash. Use check-out.
- How the 3D view behaves in a browser with a full factory cell loaded.

## Working rules
- One task per branch, with a pull request. Never push straight to `main`.
- Push before changing computers.
- Ask before changing or deleting anything in a project folder outside this repo.
- Keep project-specific code in the project's own repo.

## Starter prompt

> Read `AGENTS.md`, `docs/ROADMAP.md` and `PROMOTION_QUEUE.md`. Run the tests and tell me what this computer is missing. Then take the first open item under "Still short of 3D Builds" on its own branch, and show me before and after pictures. Tell me in plain language what you did not check.
