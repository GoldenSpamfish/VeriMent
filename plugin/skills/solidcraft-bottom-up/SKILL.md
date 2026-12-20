---
name: solidcraft-bottom-up
description: >-
  Bottom-up multi-file SolidCraft CAD workflow using Linked Designs
  (component.insert_design) and Modify > Remove (solid.remove) to reference
  upstream parts with static context without bloating feature trees or leaking
  duplicate reference bodies into assemblies.
---

# SolidCraft Bottom-Up Multi-File Workflow (Static Context via `Insert Design`)

Use this workflow when building or organizing multi-part SolidCraft (`0.49.1+`) CAD projects in a bottom-up style where downstream parts need static geometric context from upstream parts—similar to Onshape's `Derive`—without combining everything into one giant feature tree.

---

## Core Concept

SolidCraft `0.49.1+` achieves clean static-context referencing in a **bottom-up** architecture by pairing **`component.insert_design`** with **`solid.remove`**:

- Each physical part lives in its own `.sc` file with a small, isolated feature timeline.
- A linked design brings in **only the source file's resulting solid bodies**—none of its timeline, sketches, or parameters—keeping downstream feature trees tiny.
- To prevent inserted reference bodies from duplicating into higher-level assemblies, every part file strips out its inserted reference bodies with `solid.remove` as the **final feature** of its timeline. The link stays live and updatable on demand, while the part file's final exported state contains **only its own body**.

---

## 1. Directory & File Structure (SolidCraft Folder-Trust Rule)

SolidCraft stores link paths relative to the file's folder and **only auto-trusts links in the same folder or subfolders below it**. Links traversing upward (`../`) trigger external-folder prompts in the UI and do not auto-load in headless CLI/MCP.

Choose one of these layouts so **no link ever uses `../`**:

- **Flat `cad/` layout** (great for small-to-medium assemblies):
  ```text
  cad/
  ├── asm_main.sc          # Top-level assembly
  ├── base_part.sc         # Tier 0: standalone part / off-the-shelf reference
  ├── mating_part.sc       # Tier 1: links same-folder Tier 0 parts
  └── downstream_part.sc   # Tier 2: links same-folder Tier 0–1 parts
  ```
- **Root assemblies + flat `parts/` layout** (recommended for larger assemblies):
  ```text
  cad/
  ├── asm_main.sc                 # Top-level assembly (links downward into parts/ or sibling asm_*.sc)
  ├── asm_<subassembly>.sc        # Sub-assemblies stay in cad/, never in a sibling folder to parts/
  └── parts/
      ├── 00_<foundation_a>.sc    # Tier 0: standalone parts (no incoming links)
      ├── 00_<foundation_b>.sc    # Tier 0: standalone parts
      ├── 01_<mating_part>.sc     # Tier 1: links same-folder Tier 0 parts
      └── 02_<downstream_part>.sc # Tier 2: links same-folder Tier 0–1 parts
  ```

**Avoid per-part sibling subfolders** (e.g., `parts/a/a.sc` linking to `../b/b.sc`).

---

## 2. Planning Before Modeling

Before creating geometry, define the **Dependency DAG** and **Coordinate Convention**:

1. **Assign Dependency Tiers (Strict DAG — Zero Cycles):**
   - **Tier 0:** Independent, off-the-shelf, or datum-envelope parts with no incoming links.
   - **Tier 1:** Parts referencing only Tier 0 parts.
   - **Tier N:** Parts referencing only Tiers `< N`.
   - **Assemblies:** Reference parts and sub-assemblies only; never referenced by part files.
   - Circular dependencies (`A → B → A`) are forbidden. If two parts are mutually coupled, extract their shared interface geometry into a Tier 0 reference solid (or model them as two components in one Part Studio file).

2. **Choose a Coordinate Convention Upfront:**
   - **Recommended for static-context parts:** Model mating parts in a **shared assembly/sub-assembly coordinate frame** so `component.insert_design` at `[0, 0, 0]` places reference parts in exact alignment with zero manual transforms.
   - If a part must be modeled at its own local origin (e.g., reused hardware), document the explicit `translate` / `matrix` transform used when inserting references into downstream parts.

3. **Symmetry & Single-Instance Rule (Part vs. Assembly):**
   - **Within a symmetric single part:** Model half (or a quarter for 2-plane symmetry) and finish with `solid.mirror(bodies=[...], plane="XZ"|"XY", combine=True)` late in the part's timeline.
   - **Repeated identical parts (e.g., 4× drone arms, 4× motor nacelles):** Model **only 1× canonical instance** in the part/master file — **never** mirror or pattern whole duplicate component copies inside the master model. Place all `N` copies in `asm_*.sc` via `component.insert_design(..., reuse=True, axis=..., angle=...)` or `solid.pattern.circular/rectangular(components=[...])`.
4. **Unique Body & Reference Naming:**
   - **Never keep default body names (`Body1`)**—multiple inserted parts with identical body names cause ambiguity.
   - Name every part's output solid body distinctly after the part (e.g., `BasePlate`, `ClampCap`).
   - Name every inserted reference component with a `Ref_` prefix (e.g., `Ref_BaseFrame`) so reference links stand out clearly in the Browser and timeline.

---

## 3. Hard SolidCraft `0.49.1+` Constraints

1. **Every linked `.sc` file must export at least one solid body and have zero failing features.**
   - `component.insert_design` refuses sketch-only/empty designs and designs with feature errors.
   - If you need a master-layout/interface file, extrude simple reference solid blocks/envelopes so it exports real solid faces and edges.
2. **Hiding a reference component is NOT enough—you MUST `solid.remove` it.**
   - When an assembly inserts `part_b.sc`, SolidCraft imports **every surviving solid body** in `part_b.sc`'s evaluated `world.bodies`—**including hidden bodies**.
   - Always place `solid.remove` targeting all inserted reference body names as the **last feature** of the part file's timeline.
   - Because `solid.remove` executes at the end of the timeline, all earlier sketches, face projections, and booleans retain live references and still rebuild cleanly on `component.update_links`.
3. **Keep context static (on-demand updates only):**
   - In the GUI: disable `Preferences › Design › Update changed linked designs when a tab comes back` (`update_changed_links: false`).
   - In CLI/MCP: links never auto-update on open; updates occur only when `component.update_links` is explicitly run.
   - Lock individual sketch projections with `sketch.freeze_link` / `sketch.resume_link`, or permanently sever a link with `component.break_link`.

---

## 4. Per-Part Modeling Recipe (Tier N Part)

When building `part_b.sc` referencing `part_a.sc` (which exports body `PartA`):

1. **Insert static reference(s) at the start of the timeline:**
   - Run `component.insert_design` with `path` pointing to `part_a.sc` and `name: "Ref_PartA"` (plus `translate`/`matrix` if not using a shared origin).
2. **Build Part B's features against the reference (Visible Projected-Edge Dimensions — ZERO Hidden `Fix` Points!):**
   - Sketch directly on reference faces (`sketch.create` on a face), project the real edges/faces of the object the sketch sits on (`sketch.project(..., construction=True, projection_link=True)`), and constrain sketch geometry using **raw numeric initial coordinates + collinear/coincident constraints + explicit visible `sketch.dimension` callouts measured from those projected edges** (NOT from the world origin!).
   - **NEVER** pass coordinate expression strings (like `p1=["width / 2 + 13.5 mm", "-43 mm"]`) directly into `sketch.rectangle.two_point` or `sketch.line`, and **NEVER** use `sketch.constraint.fix` / `sketch.finish_auto_constrain` on editable structural sketches — SolidCraft turns coordinate expressions into hidden point-`Fix` constraints (green dots + padlock icon) with zero visible dimensions on the canvas.
   - Give Part B's resulting solid body an explicit, unique name (`body_name: "PartB"`).
3. **Strip all reference bodies as the final feature:**
   - Run `solid.remove` with `bodies: ["PartA"]` (listing every body brought in by `Ref_*` components).
4. **Verify before saving:**
   - Evaluate/inspect the saved `.sc` file and verify:
     - Zero feature errors.
     - Only `PartB` (this file's intended output bodies) remains in the final `bodies` list—zero `Ref_*` bodies remain.
     - Run `python -m antigravity_cad.sketch_audit part_b.sc` to verify `0` hidden `Fix` points, `0` DOF, and `0` floating `custom` planes.

---

## 5. Assembly & Update Propagation Protocol

1. **Assembly files (`asm_*.sc`) contain NO part modeling features:**
   - Only `component.insert_design` (using `reuse: true` or `solid.pattern.circular`/`rectangular(components=[...])` for repeated identical parts like 4× drone arms or 4× nacelles), placements, joints (`joint.as_built` / `joint.motion_link`), and verification (`inspect.interference`, `assembly.bom`).
   - Because each part file removed its own `Ref_*` bodies and models only 1× of any repeated part, regeneration stays fast, edits stay single-source-of-truth, and `assembly.bom` counts repeated instances cleanly (`count: 4`).
   - Keep moving linked groups **flat at root level (`parent=0`)** so grounded parents never pin moving child bodies!
2. **Propagating upstream edits (strict topological order):**
   - After editing and saving a Tier 0 part:
     1. Open each affected Tier 1 part → run `component.update_links` → verify zero errors and clean `bodies` list → save.
     2. Repeat for Tier 2, …, Tier N.
     3. Open affected sub-assemblies and `asm_main.sc` → run `component.update_links` → check joints and `inspect.interference` → save.
3. **Git-friendly saves (optional):**
   - By default, `.sc` files cache linked bodies so every file opens standalone. If storing designs as `.json` in git to keep diffs small, `file.save { linked_bodies: false }` omits cached linked bodies (requires all linked files to be present on disk when reopening).

---

## 6. Parallel Multi-Agent CAD Boundaries (`Ref_KeepOut_*.sc` & Pairwise Smoke-Tests)

When multiple agents author subsystems concurrently into one master assembly:
1. **Lock `interfaces.yaml` first:** Define each module's world origin, explicit owned `.sc` files, **single fastener owner** per bolted seam, and frozen `Ref_KeepOut_<zone>.sc` keep-out envelopes (`templates/interfaces.template.yaml`, validated by `env_core.multi_agent_icd.validate_icd`).
2. **Author against keep-outs, never sibling sources:** Sibling agents link only `Ref_KeepOut_*.sc` volumes and strip them via `solid.remove` before saving. Never edit a file owned by another agent.
3. **Run pairwise boundary smoke-tests before full master assembly:** Use `env_core.multi_agent_icd.run_pairwise_boundary_suite` on light boundary sub-assemblies (`<= 40` bodies per pair, `skip_within="occurrence"`, `run_canary=True`) so seam collisions surface in seconds.
4. **Escalate via ICR (`send_message`):** On any boundary collision, generate a structured Interface Change Request (`env_core.multi_agent_icd.build_icr_message`) and notify the coordinator rather than unilaterally resizing a sibling module.
