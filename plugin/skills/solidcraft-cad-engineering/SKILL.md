---
name: solidcraft-cad-engineering
description: >-
  MANDATORY before creating, modifying, or adding ANY SolidCraft CAD part, axis, bracket,
  clamp, enclosure, or gear. Enforces the full Antigravity CAD (`antigravity_cad`) quality
  spec: flat-bed zero-support printability (modular orthogonal splits, never unprintable
  compound-angle monoliths), 2-minute visual blockout gate, visible projected-edge 0-DOF
  sketches (0 hidden Fix points, 0 floating custom planes), interior-first `corner="rolling"`
  fillets + `tangent_chain=True` chamfers + matched mating corners, `>= 2.0 mm` split-clamp
  seam gaps, CNC lightening pockets, fast `arcuate_3sec` herringbone gears, native Vulkan GPU
  `snapshot_cad` renders, and mandatory `sketch_audit` + `dfm_lint` + `fea_check` +
  `assembly_planner` + `verify_design` verification before delivering production CAD.
---

# SolidCraft AI CAD Engineering Playbook (`antigravity_cad`)

Use this skill whenever designing, collaborating on, refactoring, or verifying functional mechanical parts, enclosures, clamps, gear drives, or multi-body assemblies in **SolidCraft `0.68.0+` (or `0.49.1+` CLI fallback)** using VeriMent's `antigravity_cad` / `cad_adapters.solidcraft` hybrid engine.

---

## 0. Collaborative Human-in-the-Loop CAD Protocol (MANDATORY — READ FIRST!)

Once a `.sc` design exists and the user opens or edits it in SolidCraft GUI, **the `.sc` file itself — NEVER a Python generator script — is the Single Source of Truth.**

1. **Check for Human Edits BEFORE Touching Any Existing `.sc` File:**
   ```bash
   python -m antigravity_cad.collab status path/to/design.sc
   ```
   - If status is `HUMAN_EDITS_DETECTED`, immediately run:
     ```bash
     python -m antigravity_cad.collab diff path/to/design.sc --eval
     ```
     This compares the user's current `.sc` file against the last agent baseline snapshot in `.sc_backups/` and reports:
     - exact **parameters** added/changed,
     - exact **features** added/removed/suppressed/modified per component,
     - **Human-Touched Components** (treat as preserved zones!), and
     - exact **solid body volume & bounding-box shifts**.
2. **NEVER Regenerate a Collaborative `.sc` File From Scratch:**
   - `sc_client.run_script(..., save_file=target)` enforces a hard `HumanEditConflictError` guard whenever `in_file=None` would overwrite a human-edited `.sc` file, AND automatically snapshots the existing `.sc` file into `<dir>/.sc_backups/` before every write.
   - **Never** pass `force_overwrite=True` unless the user explicitly says to discard their manual UI edits!
3. **Ingest & Build Incrementally ON TOP of Human Changes:**
   - Query the user's live geometry directly from the `.sc` file before designing mating or downstream changes:
     ```bash
     python -m antigravity_cad.collab inspect path/to/design.sc --body <HumanEditedBody> --faces
     ```
   - Apply agent edits **incrementally on top of the existing `.sc` file** (`SC.run_script(patch_cmds, in_file=target, save_file=target)` or live `SC.exec_live(...)`), using SolidCraft's native non-destructive editing commands:
     - `sketch.edit` (modifies an existing sketch in place with automatic timeline rollback/restore),
     - `timeline.roll_to` / `timeline.roll_to_end` (inserts new features before downstream fillets/chamfers),
     - `timeline.redefine` / `timeline.suppress` / `timeline.delete` / `parameters.change` (edits existing features/parameters in place),
     - `sketch.create(plane={"face": ...})` + `sketch.project(refs=[...])` directly onto the user's new faces/edges!
   - If you also maintain a build script for reference, keep the `.sc` file authoritative (or inspect user changes via `timeline.export_script` if syncing back).
4. **Best Practice for Parallel Human + AI Iteration (`component.extract`):**
   - When the user is actively reshaping one part while the agent iterates on mating parts, extract the user's part into its own standalone `.sc` file (`component.extract`) and link it bottom-up (`component.insert_design`). That makes it physically impossible for the agent's edits on mating parts to touch the user's part timeline while still letting the agent project directly off the user's live faces!
5. **Onshape-Style Infinite Version History (`.sc_history/`) & Instant Rollback Anytime:**
   - Every save (by agent or by the background watcher `agcad-collab watch <cad_dir>`) commits JSON-only (`document.json` + `container.json` + deduplicated `blobs/*`, stripping 95–99% recomputable `cache/*`) into `<cad_dir>/.sc_history/` (~1–5 KB Git delta per `Ctrl+S`!).
   - Inspect full history, diff any two revisions, or losslessly restore any prior version (current state is auto-committed first so even a restore is 100% undoable!):
     ```bash
     python -m antigravity_cad.collab watch cad/                           # auto-capture every SolidCraft Ctrl+S
     python -m antigravity_cad.collab history cad/design.sc                # Onshape-style version list
     python -m antigravity_cad.collab diff-rev cad/design.sc HEAD~1        # diff any past commit vs live
     python -m antigravity_cad.collab checkout cad/design.sc <rev>         # lossless, undoable restore
     python -m antigravity_cad.collab checkout cad/design.sc <rev> --to old_copy.sc
     ```

---

## 1. Architecture: Static Master Part Studio + Separate Instanced Assembly

Separate **parametric part modeling** from **component instancing & interactive motion** cleanly (just like Onshape's Part Studio + Assembly tabs):

1. **Master Part Studio (`<project>_master.sc`) — Static, Single-Instance & 100% Grounded:**
   - All unique host reference parts, actuators, brackets, clamps, and gears are modeled in one shared world coordinate frame with **`grounded: true`** on every component and **`0` joints**.
   - **Symmetry Within a Single Body (Model Half / Quarter, Then Mirror-Join):** Whenever an individual solid body is symmetric about one plane (e.g., `XZ` port/starboard) or two planes (`XZ` + `XY`), **model only half (or one quarter)** of its sketches, extrudes, lofts, pockets, holes, and interior fillets, then finish with **`solid.mirror(bodies=[...], plane="XZ", combine=True)`** (and a second `solid.mirror` if quarter-symmetric). This cuts sketch entity count and constraints in half, prevents accidental asymmetry, and speeds up edits and regeneration.
   - **Single-Instance Rule for Repeated Components (NEVER Mirror/Pattern Whole Components in the Master):** Whenever an assembly uses multiple identical copies of the same part (for example, **4 identical drone arms / X-pylons**, **4 identical motor nacelles**, or **2 identical symmetric light pods**), model **ONLY ONE canonical instance** in the master model (or standalone part `.sc`). **Do NOT** mirror or circular-pattern entire repeated components inside the master model — duplicating whole components in the master bloats regeneration time and clutters editing.
   - Every downstream feature can project real faces/edges from upstream bodies cleanly (`sketch.create` on a face + `sketch.project(..., construction=True, projection_link=True)`) so parametric edits propagate cleanly across mating components.
   - Organize timeline features with `timeline.group` and browser bodies with `browser.group`.
   - Consolidate multi-body imported STEP references (`solid.combine` with `operation: "join", touching: "one_body"`) into **one body per rigid kinematic group** so downstream references stay clean.

2. **Live-Linked Assembly (`asm_<project>.sc`) — Component Instancing, Patterns & Motion Links:**
   - **Copy/Instance Repeated Parts Here (NOT in Master):** Place repeated occurrences in the assembly context using **`component.insert_design(..., reuse=True, translate=[...], axis=[...], angle=...)`** (free occurrences reusing a single linked definition) or insert one linked component and pattern it with **`solid.pattern.circular(components=[...], axis="X", count=4)`** / **`solid.pattern.rectangular(components=[...], ...)`**. This keeps master regeneration fast, guarantees single-source-of-truth edits across all copies, and yields accurate `assembly.bom` quantities (`count: 4`).
   - For kinematic mechanisms, insert `<project>_master.sc` via `component.insert_design(parent=0)` **once per rigid moving group** (flat at root level — **NEVER** nest a moving linked component inside a grounded parent component, or SolidCraft pins its visible body to world!).
   - In each inserted occurrence, strip out the non-group bodies using **exact per-instance disambiguated body names** (`solid.remove`, never bare base names that hit the first occurrence!).
   - Ground ONLY the stationary frame occurrence (`grounded: true`).
   - Add native joints (`joint.as_built` with `type: "slider"` / `"revolute"` / `"cylindrical"` and physical travel limits).
     - **SolidCraft sign gotcha:** `joint.as_built(a, b, type="slider", at={"z": ...})` translates `a` along `-z` for positive values — negate `z` when you want positive slider values to move along `+X/+Y/+Z`.
     - **SolidCraft API note:** `joint.rigid_group` does **not** accept a `name` parameter.
   - Wire `joint.motion_link(master, slave, ratio=...)` with **draggable linear sliders as the master** driving rotational knobs → meshing pinions, because `joint.motion_link` is one-way (dragging the master drives the slave, not vice versa!).

---

## 1.5. Hybrid SolidCraft `0.68.0` Warm MCP & Code Mode Workflow

Use the **hybrid split** (`SC.warm_session` for fast discovery/previews + deterministic CLI/Python generators for production builds & QA):

1. **Interactive Exploration, Topology Diagnosis & Rapid Previews (`SC.warm_session`):**
   - Open a persistent Streamable HTTP MCP session (`with sc_client.warm_session("part.sc") as sess:`) — amortizes cold `.sc` boot (`~12–17 s` once) so subsequent `inspect_design` (`~21 ms`), `body_topology` (`~825 ms`), `measure` (`~1 s`), and warm GPU `screenshot()` (`79–1,328 ms`) run `9×–576×` faster.
   - Use **`sess.body_topology(body)`** / **`sess.find_edges(body, ...)`** to diagnose tiny sliver edges (`< 0.25 mm`) or grazing tangency seams before guessing why a fillet failed.
   - Use **`sess.probe_fillets(body, [...])`** or **`sess.run_ts(ts, dry_run=True)`** (TypeScript Code Mode with automatic atomic rollback) for sub-second radius/feature probing — **never** call `edit.checkpoint` inside `run_ts` (it is refused because `dry_run=True` already rolls back atomically).
   - Pass `connect="127.0.0.1:27878"` to `warm_session(...)` when editing live inside the desktop app.
2. **Production Builds, Parallel Subagents & Fail-Closed QA (Cold CLI + VeriMent Gates):**
   - Once verified interactively, **bake features into deterministic Python generator scripts** (`sc_client.run_script`) and keep parallel subagents on cold `solidcraft-cli` (an MCP session shares a single live document!).
   - Always keep `agcad-collab` guards enabled (`save_design()` / `run_script()`), and NEVER replace `agcad-dfm`, `agcad-sketch-audit`, or `thin_wall_audit` with native `inspect.*` alone: SolidCraft `0.68.0` `inspect.thickness` self-throttles to `~96` sample points, `inspect.overhang.report` can stall (`~78 s`) on complex spline lofts, and SolidCraft accepts hole-fillet collisions and partial-fillet breaks silently that `agcad-dfm` catches.
3. **`0.68.0` Fillet, Interference & Lean Repo Storage Rules:**
   - Use `fillet_edges(..., type="curvature")` (G2) on organic ducts/lofts and `turn="swept"` around bosses; reserve `fit="reduce"` ONLY for `probe_fillets()` interactive discovery, then bake clean exact radii (`fit="exact"`) into build scripts so rebuilds avoid slow binary searches and micro-slivers.
   - Pass `save_design_cmd(..., linked_bodies=False)` on linked assemblies to keep `.sc` size small, pass `skip_within="occurrence", budget_s=...` to `check_interference(...)` on large multi-quadrant assemblies, and enable readable `.sc` diffs in Git via `git config diff.solidcraft.textconv "solidcraft-cli textconv"`.

---

## 2. Mandatory 2-Minute Visual Blockout Gate (STOP & Show User First!)

Never jump directly into fillets, chamfers, fastener details, and lightening pockets before proving macro geometry AND getting user sign-off:

1. Build the bare structural/packaging blockout first (`<project>_blockout.sc`): macro outer envelope, load paths between mounts and actuators, internal payload/battery/board placement, clamp jaws, and open insertion corridors.
2. Render clean native Vulkan GPU views (front/rear 3/4 hero, orthographic side/front/top, and a **centerline hatched cutaway `section="y=0,flip"`** whenever internal packaging matters) and visually inspect every PNG via `read_file`.
3. **STOP and present the blockout renders to the user for review & sign-off** (along with key sizing/mass/clearance trade-offs) **before** building the detailed production master CAD.
4. Once the user approves the blockout (or after iterating on layout feedback), proceed to production master CAD (`<project>_master.sc`) + separate assembly (`asm_<project>.sc`), running `dfm_lint` and `fea_check` before final edge dress-up.

---

## 3. Zero-Hardcoded Associative Sketch Standard (Enforced by `antigravity_cad.sketch_audit`)

Every editable structural sketch MUST pass `python -m antigravity_cad.sketch_audit <design.sc>` with **ZERO offenders**:

1. **Named Components First (`root_sketches == 0`):**
   - Always group new parts/subassemblies into named components (`component.create(..., parent="root", activate=True)`) before creating planes or sketches — never leave sketches loose in `ROOT`.
2. **ZERO Hidden `Fix` Points (`bad_fix == 0`):**
   - **NEVER** pass coordinate expression strings (e.g. `p1=["w/2 + 5 mm", "-10 mm"]`) directly into `sketch.rectangle.two_point` or `sketch.line`, and **NEVER** call `sketch.constraint.fix` or `sketch.finish_auto_constrain` on structural sketches! SolidCraft silently converts coordinate expressions into hidden `fixed: true` point locks (green dots + padlock icon) with zero visible dimensions.
   - Always pass **raw float initial coordinates**, then apply explicit geometric constraints (`collinear`, `coincident`, `horizontal`, `vertical`, `concentric`, `equal`, `midpoint`) and visible `sketch.dimension` callouts!
3. **Zero-Origin-Dim Associative Projection (`--no-origin-dims` on all add-on/motorized parts):**
   - Attach every sketch to a real solid face (`sc_client.face_ref(face)`), standard plane (`"XY"`, `"YZ"`, `"XZ"`), or explicit named `construct.plane.offset`.
   - Project live upstream edges/circles (`sc_client.project_refs(..., construction=True, projection_link=True)`) and build downstream features with the 1-call 0-DOF helpers in `antigravity_cad.sc_client`:
     - `concentric_circle_cmds(...)` for counterbores, clearances, and coaxial cradles;
     - `hex_pocket_on_circle_cmds(...)` for captive M3/M4/M5 hex nut pockets (`sketch.polygon.circumscribed` + concentric + flats + orientation);
     - `slot_on_circle_cmds(...)` for adjustable mounting slots (`sketch.slot.center_to_center` + midpoint on projected bolt circle + parallel to projected edge + length + radius);
     - `rounded_polygon_cmds(..., start_line_idx=1 + n_proj_lines)` whenever `sketch.project` already added lines earlier in the same sketch.
4. **ZERO Unnecessary `custom` Planes (`axis_aligned_custom_planes == 0`):**
   - Never use inline `plane={"origin": ..., "x_dir": ..., "y_dir": ...}` dicts when an orthogonal plane (`XY`/`YZ`/`XZ`), a real host planar face (even a tilted revolve face!), or a named `construct.plane.offset` exists. Only genuinely compound-angled host revolve axes with no simple planar face may use `custom` planes (`--allow-compound-custom-planes`).
5. **Four Critical SolidCraft Associative Gotchas:**
   - **Pick `face["point"]`, NEVER `face["centroid"]`**: On annular rings or faces with holes, `centroid` can fall in empty air and fail with `"face no longer exists"`. Use `sc_client.face_ref(f, body=..., include_index=True)` on flush mating faces.
   - **Pre-anchor named `construct.plane.offset` planes BEFORE cuts**: Creating your datum planes on live solid faces before bevel/ramp/hole cuts prevents face-index shifts mid-script.
   - **Make adjacent coplanar extrudes `collinear` via `projection_link=True`**: Two coplanar walls solved independently (e.g., clamp wall + clamp jaw) can split into two faces at one parameter value and merge at another, breaking downstream fillets on parameter sweeps. Projecting the first wall's edges and constraining the second wall `collinear` guarantees identical face merging across all parameter values.
   - **`horizontal`/`vertical` dims are UNSIGNED**: Never pass negative values like `"-20 mm"` (SolidCraft flips them to `+20 mm`). Use `coincident` for zero offsets and dimension from a clear reference edge on one side when spanning across an axis.
6. **Fully Constrained Black Sketches (`dof == 0`, `status == "solved"`):**
   - Procedural multi-tooth involute gear profiles (`>= 100` pts or `*_HB_*Sk`) are exempted automatically by `sketch_audit` (use `>= 10` pts/tooth on 10T pinions so they reach `>= 100` pts smoothly).

---

## 4. Mechanical & FDM Printability Rules (Enforced by `antigravity_cad.dfm_lint`)

0. **Zero-Support Flat-Bed Printability & Modular Orthogonal Splits (MANDATORY):**
   - **EVERY** 3D-printable part MUST have a 100% flat build-plate resting face with **zero unsupported overhangs > 45°** and **zero compound-angle monoliths**.
   - **NEVER** fuse a tilted deck/mechanism onto a differently-oriented vertical clamp into one unprintable compound-angle solid. Always split across a clean flat bolted mating face (e.g., an orthogonal `90°` L-bracket bolted to a flat vertical clamp wall with 3× M3 screws + captive hex nuts) so **each part lays flat on the print bed with zero supports**.
   - **NEVER** hang blocky bolt lugs below a flat gear or ring face (which prevents flat-bed printing). Recess split-clamp screws and captive hex nuts flush inside a uniform flat-faced gear thickness with clean side wrench pockets so both top and bottom gear faces stay 100% flat.
   - Always check printability by running `python -m antigravity_cad.dfm_lint` (which evaluates overhang area across all 6 candidate bed orientations) AND visually inspecting isolated part renders.
1. **Subtractive Envelope Bracing & Clean-Boolean Topology (ZERO Poke-Throughs or Sliver Strips):**
   - **NEVER** build L-bracket gussets by sticking separate blind rectangular extrusions onto skewed/angled planes or across rounded outer corners with guessed start/end offsets — that creates poking-through corner ears, micro-step slivers, and broken fillet chains.
   - **ALWAYS** build gusseted brackets **subtractively from ONE unified outer silhouette** (or strictly orthogonal coplanar walls locked via `sketch.project`):
     1. Extrude the clean outer footprint up to full flange height (or extrude the full-width L-envelope) so the exterior perimeter is ONE continuous, seamless wall from bed to top.
     2. Carve out the open bolt bay / servo bay with **ONE pocket cut** whose 2D sketch ALREADY has `R3.0–R5.0 mm` rounded inner vertical corners (`rounded_polygon_cmds`) — leaving uniform `>= 4.5 mm` side gusset walls flush with the outer skin!
     3. Trim the top gusset ramp with ONE single side-profile through-cut (orthogonal to the gusset walls) ending at a `>= R_fillet + 0.8 mm` toe landing (e.g. `2.8 mm` for an `R2.0 mm` floor fillet) so the chained floor fillet sweeps all the way to the toe without exceeding face height!
   - **Counterbore-to-Fillet Clearance Rule**: Every bolt hole or slot center MUST sit at least `R_cb + slot_half + R_fillet + 1.5 mm` away from EVERY adjacent rib, gusset, or vertical wall so counterbores sit on 100% flat uninterrupted faces and never clip or break an interior fillet (`HOLE_FILLET_COLLISION = 0`).
2. **Interior-First Continuous `corner="rolling"` Fillets (NEVER Incomplete Single-Edge Loops):**
   - Because the carved bay already has `R3.0–R5.0 mm` rounded vertical corners in its 2D sketch, apply **ONE single chained floor fillet** (`fillet_edges([seed], R, corner="rolling", tangent_chain=True)`) that sweeps seamlessly around the entire bay (front gusset → vertical flange → rear gusset) with ZERO dead ends!
   - When 3D concave edges meet at a vertex, pass **ALL meeting edges together in ONE `solid.fillet` call** (`corner="rolling"`) rather than filleting one edge per feature in a `try/except pass` loop. If a load-path fillet fails, treat it as a geometry defect (check hole proximity or sliver edges) — NEVER silently skip it!
   - Use rounded outer silhouettes (`rounded_polygon_cmds` with `R3.0–R6.0 mm` corners) instead of sharp rectangular bricks.
3. **Continuous Exterior Edge Breaks (`tangent_chain=True`):**
   - Never break a chamfer or fillet abruptly at a curved corner (`CHAMFER_CHAIN_BREAK` / `INCONSISTENT_PARTIAL_FILLET`). Use `chamfer_edges(..., distance=0.5, tangent_chain=True)` on continuous exterior loops (`0.5 mm` chamfer or uniform `R1.5–R3.0 mm` fillet) while leaving the flat print-bed bottom face sharp for bed adhesion.
4. **Matched Mating Outer Corners (`MATING_CORNER_MISMATCH`):**
   - Whenever two clamped or flush-mating parts share an aligned exterior wall, give BOTH mating parts the exact same exterior corner radius (e.g. `R3.0 mm` on both halves of a split clamp).
5. **Onshape `Lighten`-Style Truss & Isogrid Skeletonization (Standard Practice — Ignore Overhang Checker on Pockets!):**
   - For structural skeletonization / weight-reduction pockets (especially on multi-material / dual-nozzle printers like Bambu H2D where support is trivial and pocket overhangs do not affect functional tolerances), **IGNORE the 45° overhang print checker on skeletonization pockets** — never distort clean structural trusses into awkward floating 45° chevron/diamond cutouts!
   - **Exact `Lighten` Recipe:**
     1. **Offset the real outer boundary** of the part/surface inward by a constant border (`>= 4.0–6.0 mm`, preserving bolt/rail keep-outs) so the perimeter chord follows the real part silhouette cleanly.
     2. **Overlay an isogrid OR Warren-truss dividing bars** (`>= 3.0–4.0 mm` uniform rib width) spanning all the way from chord to chord across the full offset region.
     3. **Cut-extrude the pocket spaces outside the bars and inside the offset boundary** (blind with a solid back web or through-pocket where appropriate) so every triangular/trapezoidal pocket hugs the real offset perimeter cleanly like Onshape's `Lighten` feature with dividing lines.
     4. **Three-stage edge finish:** Fillet all **sharp inner pocket corners** (`R2.5–R4.0 mm`), fillet the **inner pocket floor-to-wall junction** (`R1.5 mm` on blind pockets), and add a crisp small **outer rim chamfer** (`0.5 mm`, `tangent_chain=True`) around every pocket opening!
   - Never pocket closer than `4.0 mm` to a bolt bore or through a primary load-bearing neck.
6. **Fastener Walls, Direct-Tapped Plastic & Split Clamp Seam Gaps:**
   - Clearance holes: `>= 1.5 mm` radial wall all around (`360°`).
   - **Direct-Tapped M3 into Plastic (Part-Count Reduction):** For **low-cycle, low-load** static mounts (electronics boards, cameras, side panels, static brackets, bearing retainer caps), skip brass heat-set inserts and tap M3 directly into printed ASA / PET-CF / PA-CF using a **`Ø2.70 mm` pilot bore** with **`>= 3–4× Ø` (`9.0–12.0 mm`) thread engagement** and `>= 2.2 mm` radial wall all around. Reserve brass heat-set inserts for high-G linear rails, belt clamps/tensioners, hotends, high-cycle service doors, and M4/M5 structural frame joints.
   - Split clamps: plastic-to-plastic split seam gap MUST be `>= 2.0 mm` (`> 2×` total radial print clearance) so bolt preload clamps the rigid host instead of bottoming out plastic-on-plastic!
7. **Open Actuator Insertion Corridor:**
   - Leave at least one full open side or split housing so COTS servos/motors slide in cleanly on the bench with zero "ship-in-a-bottle" assembly traps.

---

## 5. Fast Native Herringbone Gears (`sc_client.build_herringbone_gear_cmds`)

- Use `mode="arcuate_3sec"` (default): 3-section full-profile involute `solid.loft` (`bot -> mid -> top`, 1 single feature per gear, ~1.8s/gear — `8×` faster than swept/patterned teeth!) on named `construct.plane.offset` planes (`use_offset_planes=True`, zero `custom` planes!).
- Meshing pair contract: opposite `hand` (`+1` vs `-1`), equal pitch tangential shift `ds = (W/2) * tan(helix_angle)`, center distance `C = 0.5 * m * (Z1 + Z2)`, driven phase offset `180 + 180 / Z2` deg (plus radial line-of-centers angle), `backlash_mm = 0.18–0.22 mm`, `addendum_factor = 0.95`.
- Because herringbone teeth lock axially, design at least one gear in each pair to assemble **radially** or attach to its shaft after sliding into mesh!

---

## 6. The 6-Tool Automated Verification Loop

Run these standalone CLIs after every major geometry pass (or all at once via `antigravity_cad.verify_design --full-suite`):

```bash
# 1. Sketch Hygiene (0 hidden Fix pts, 0 DOF, 0 axis-aligned custom planes, 0 origin dims on new parts)
python -m antigravity_cad.sketch_audit design.sc --allow-compound-custom-planes --json-out reports/sketch_audit.json
python -m antigravity_cad.sketch_audit design.sc --components NewPartA NewPartB --no-origin-dims

# 2. 6-Check B-Rep DFM Linter (holes, necks, rolling fillets/chamfers, FDM overhangs, mating corners, sliver/hole-fillet hygiene)
python -m antigravity_cad.dfm_lint design.sc --exclude-bodies Host_Frame \
    --out-json reports/dfm.json --out-png reports/dfm.png --out-dir reports/dfm_sheets

# 3. Fastener Mate Continuity & Actuator Orientation Check (catches floating pinion/bracket air gaps > 0.25 mm & blind/flipped actuator faces)
python -m antigravity_cad.mate_check design.sc --bodies NewPinion NewClamp NewDeck --json-out reports/mates.json

# 4. Parametric Adaptation Stress-Test (sweep host dimension ±2 mm -> 0 rebuild errors, exact split/mate gaps, 0 gear drift)
python -m antigravity_cad.adapt_check design.sc --param "host_width=36 mm,32 mm" \
    --keep-components Host_Frame NewClamp NewDeck NewGears \
    --assert-fixed NewPinion --check-gap "NewClampR:x_min-NewClampL:x_max=2.0:0.05"

# 5. Unilateral-Contact & Coulomb-Friction Voxel FEA (VDI-2230 bolt preload + operating gear/bump loads)
python -m antigravity_cad.fea_check --sc design.sc --loadcase loadcase.json \
    --json-out reports/fea.json --plot reports/fea.png

# 6. Autonomous Assembleability Planner + Visual Assembly GIF & Storyboard PNG
python -m antigravity_cad.assembly_planner design.sc --manifest manifest.json \
    --out-json reports/plan.json --out-gif reports/assembly.gif --out-storyboard reports/storyboard.png

# 7. Unified 5-Gate B-Rep + Full-Suite Verifier (static/slew/gear-360/tool-access/param-swap + Tools 1-6)
python -m antigravity_cad.verify_design design.sc --manifest manifest.json --context none \
    --full-suite --fea-loadcases loadcase.json --artifact-dir reports/suite --out reports/verify.json
# 8. Visual Geometry QA & Two-Speed Non-Blocking Autonomous Gate (`env-visual-qa` & `env-cad-gate`)
env-visual-qa --project . --out-dir reports/visual_qa --aesthetic-sheet --waive-flat-ceilings
env-cad-gate check --project . --out-dir reports/unsupervised_qa --aesthetic-sheet --max-retries 3
env-cad-gate checkpoint --out-dir reports/unsupervised_qa --artifact-dir <ArtifactDir> --round 1 --grace-seconds 60
env-cad-gate steer --out-dir reports/unsupervised_qa --freeze <part> --note "<taste directive>"

# 9. 10-Gate Analytical B-Rep CNC Mill DFM Checker (`agcad-cnc` — MANDATORY for EVERY CNC-machined part!)
agcad-cnc --step manufacturing/cnc/part.step --material "6061-T6 Aluminum" --taps M3 M4 \
    --out reports/part_cnc_dfm.json --plot reports/part_cnc_dfm.png
```

### Mandatory CNC Milling DFM Rules (`agcad-cnc`, Gates C1–C10)
- Run `agcad-cnc` on **every** CNC-machined `.step` or `.sc` part (and list CNC `.step` files under `mechanical.cnc.step_files` in `system.yaml` so `env-grade` audits them automatically) until **`CNC ORDER-READY: YES` (`0 CRIT`, `0 FAIL`)**:
  - **Zero Unmachinable Sharp 3-Way Internal Pocket Corners (`C3`):** Rotating round endmills cannot cut a sharp `90°` internal corner where a floor meets two enclosed walls — either add vertical internal fillets `R >= max(1.5 mm, depth / 6)` or open the step cleanly all the way out through the exterior wall (`2.5D` flat-endmill open shoulder step).
  - **Safe Endmill Flute Reach (`C4`):** Keep internal corner flute aspect ratio `H / (2R) <= 4.0:1` rec. (`<= 6.0:1` hard max) so standard rigid endmills cut without chatter.
  - **Hole-to-Wall & Cross-Hole Bridges (`C8`):** Maintain `>= 1.0 mm` solid metal (`>= 1.5 mm` plastic) between every drilled/tapped hole and adjacent walls or perpendicular cross-holes; use exact ISO 75% cut-tap pilot drills (`M3=Ø2.50`, `M4=Ø3.30`, `M5=Ø4.20`).
  - **Prefer 2.5D Edge-Break Chamfers (`C9`):** Use `0.4–0.5 mm` 45° chamfers on top/bottom edges instead of convex outer fillets that force expensive 3D ball-nose surfacing.

### Mandatory FDM Craftsmanship Rules (Buildplate Chamfers & Onshape-`Lighten` Pockets)
- **ZERO Buildplate-Touching Fillets:** NEVER place fillets on edges bordering an FDM part's buildplate face (produces 70–85° first-layer overhang curling and elephant's foot). ALWAYS finish buildplate-touching edges with a crisp **`0.4–0.6 mm` 45° chamfer** (`tangent_chain=True`), reserving rolling fillets for non-buildplate exterior/interior edges.
- **Onshape-`Lighten` Warren-Truss Skeletonization:** Offset the outer perimeter of the structural face cleanly inward (`>= 4–6 mm`), divide the pocket area with full-chord Warren-truss struts (generous strut width & depth, low triangle density — never lonely small round holes in thick flat slabs), cut-extrude the spaces between struts, fillet all sharp interior triangle corners (`R2.5–4.5 mm`) and blind pocket floors (`R1.5 mm`), and finish outer pocket rims with a `0.5 mm` chamfer.
- **Two-Speed Non-Blocking Visual Check-Ins (`workflows/unsupervised_cad_loop.py`):** During multi-round autonomous CAD loops (`single_round_mode=True`), always publish fresh studio-clay/ortho/hero renders via `env-cad-gate checkpoint` so the user stays looped in via chat without opening SolidCraft. Use **`0 s` wait** (continue immediately!) on confident progress updates, and **`60 s` max** (`schedule(DurationSeconds=60, TimerCondition="any")`) ONLY when an open architectural trade-off (`pending_decisions > 0`) exists, auto-applying reversible `auto_default` choices if AFK.

Do **not** declare a CAD design ready for printing or machining until:
- `sketch_audit` reports `PASS` (`bad_fix=0`, `dof!=0=0`, `axis_aligned_custom_planes=0`, `root_sketches=0`, `origin_dims=0` on new parts),
- `dfm_lint` reports `PASS` (`CRITICAL=0`, `FAIL=0` across all 6 checks),
- `mate_check` reports `PASS` (`0` floating fastener gaps `> 0.25 mm`, `0` blind/unholed mating faces on bolted joints & servo horns),
- `adapt_check` reports `PASS` (`0` rebuild errors across ±2 mm host parameter sweeps),
- `fea_check` reports `OK` (zero clamp slip/lift-off, gear deflection `< 0.25 mm`, safe stress & Z-peel margins),
- `assembly_planner` reports `assembleable=true` (`0` trapped parts, `40 mm` hex-driver clearance verified), and
- `verify_design` passes all B-Rep interference, slew, gear-rotation, and parametric propagation checks!

---

## 7. Native GPU High-Res CAD Visuals (NEVER Matplotlib 3D Meshes!)

For ALL user-facing CAD screenshots, visual guides, exploded views, and cross-sections:
- **ALWAYS use SolidCraft's native hardware GPU renderer** via `antigravity_cad.sc_client.snapshot_cad(...)` (`solidcraft-cli snapshot --quality ultra --width 1600 --height 1050 --no-grid --no-axes`).
- **NEVER use matplotlib `Poly3DCollection` 3D mesh renders** for user-facing CAD visuals — matplotlib lacks a real Z-buffer, renders coarse broken-STL triangles, and produces depth-sorting artifacts!
- Use in-memory command scripts passed to `snapshot_cad(..., commands=[...])` (which never touch the saved `.sc` file!) for:
  - Isolated part views (`browser.visibility(visible=True, items=[...], isolate=True)`),
  - Exploded stack views (`solid.move(bodies=[...], translate=[dx, dy, dz])`),
  - Translucent glass/enclosure overlays (`bodies=["Glass:opacity=0.45,color=#9ed2f5"]`), and
  - True hatched CAD cross-sections (`section="y=15,flip"`).
- Always visually inspect every rendered PNG via `read_file` before presenting it to the user, and keep user summaries visual and in plain 3D natural language rather than code/coordinate/verification dumps.
- **Mandatory Visual Review Walkthrough (`.md` Artifact):** After every blockout, CAD iteration, or verification/simulation run, ALWAYS generate (or update) a user-facing Markdown walkthrough artifact embedding the rendered views (hero, isolated changed parts, and hatched cross-sections — copied into the artifact directory before embedding), a clear plain-language description of what changed and why, and applicable simulation/verification plots and metric tables (FEA, CFD, stroke/interference, assembleability, retention, DFM, critic status).
