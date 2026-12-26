---
name: solidcraft-cad-engineering
description: >-
  MANDATORY before creating, modifying, or adding ANY SolidCraft CAD part, axis, bracket,
  clamp, enclosure, or gear. Enforces the Antigravity CAD (`antigravity_cad`) quality spec:
  human-edit collab guards, 2-minute visual blockout gate, zero-support flat-bed splits,
  0.4-0.6 mm 45-deg buildplate chamfers (zero buildplate fillets), 0-DOF associative sketches,
  interior-first rolling fillets, Onshape-Lighten truss pockets, fast herringbone gears,
  native Vulkan GPU renders, and automated sketch_audit + dfm_lint + fea_check + verify_design.
---

# SolidCraft CAD Engineering Standard (`antigravity_cad`)

Use whenever designing, editing, or verifying mechanical parts, enclosures, clamps, gears, or assemblies in **SolidCraft `0.68.0+` (or `0.49.1+` CLI)** via `antigravity_cad` / `cad_adapters.solidcraft`.
For exact CLI invocations, helper signatures, `0.68.0` warm MCP recipes, and herringbone gear math, see [references/solidcraft_recipes.md](references/solidcraft_recipes.md).

---

## 1. Collaborative `.sc` Single Source of Truth (MANDATORY FIRST)
- Once a `.sc` file exists, **the `.sc` file (not a Python script) is authoritative.**
- Always run `python -m antigravity_cad.collab status <file.sc>` before touching an existing `.sc` file. If `HUMAN_EDITS_DETECTED`, run `collab diff <file.sc> --eval` and treat human-touched components as preserved zones.
- **NEVER** pass `force_overwrite=True` to overwrite human edits. Patch incrementally (`in_file=target`) via `sketch.edit`, `timeline.roll_to`, `parameters.change`, or extract user-edited parts via `component.extract` + bottom-up `component.insert_design`.
- `.sc_history/` tracks lossless per-save JSON commits (`collab history / diff-rev / checkout`).

## 2. Architecture: Master Part Studio + Instanced Assembly + Hybrid `0.68.0`
- **Master Part Studio (`<project>_master.sc`) — Static & Single-Instance:** Model all unique parts grounded (`0` joints) in one shared world frame. For symmetric single bodies, model half/quarter and finish with `solid.mirror(..., combine=True)`. **NEVER** duplicate or circular-pattern whole repeated components (e.g., 4 identical arms/nacelles) inside the master — model ONE canonical instance.
- **Live-Linked Assembly (`asm_<project>.sc`) — Instancing & Motion:** Instance repeated parts here via `component.insert_design(..., reuse=True)` or `solid.pattern.*`. Insert moving kinematic groups flat at root (`parent=0`, never nested inside a grounded parent), strip non-group bodies with exact disambiguated names (`solid.remove`), ground only the stationary frame, and drive `joint.as_built` + one-way `joint.motion_link` (draggable linear slider as master).
- **Hybrid `0.68.0` Split:** Use `SC.warm_session` (`body_topology`, `probe_fillets`, `run_ts(..., dry_run=True)`, warm `screenshot()`) for rapid exploration/diagnosis, then bake verified features into deterministic Python/CLI (`run_script`, `fit="exact"`) for production builds, parallel subagents, and fail-closed VeriMent QA. Never replace `dfm_lint` / `sketch_audit` with native `inspect.*` alone.

## 3. Mandatory 2-Minute Visual Blockout Gate
- Build bare macro packaging/load-path geometry (`<project>_blockout.sc`) first — no dress-up fillets or truss pockets yet.
- Render native Vulkan GPU hero, ortho, and centerline cutaway (`section="y=0,flip"`) views, inspect every PNG via `read_file`, and **STOP for user sign-off** before building detailed production CAD.

## 4. Associative 0-DOF Sketch Hygiene (`sketch_audit` = 0 Offenders)
- **Named Components (`root_sketches == 0`):** Always create/activate a named component before planes or sketches.
- **ZERO Hidden `Fix` Points (`bad_fix == 0`):** Pass raw float initial coordinates to `sketch.rectangle`/`sketch.line`, then apply explicit constraints and visible `sketch.dimension` callouts. Never pass coordinate expressions directly into `p0`/`p1`, and never call `sketch.constraint.fix` or `sketch.finish_auto_constrain` on structural sketches.
- **Associative Projection (`--no-origin-dims` on add-on parts):** Attach to standard planes (`XY`/`YZ`/`XZ`), real faces (`sc_client.face_ref`), or named `construct.plane.offset` planes (`axis_aligned_custom_planes == 0`). Project upstream edges/circles (`projection_link=True`) and use `sc_client` 0-DOF helpers (`concentric_circle_cmds`, `hex_pocket_on_circle_cmds`, `slot_on_circle_cmds`, `rounded_polygon_cmds`).
- **Four SolidCraft Gotchas:** (1) Pick `face["point"]`, never `face["centroid"]`; (2) pre-anchor `construct.plane.offset` planes *before* cuts; (3) constrain adjacent coplanar extrudes `collinear` via `projection_link=True` so faces merge across parameter sweeps; (4) `horizontal`/`vertical` dims are unsigned (never pass negative values).

## 5. Mechanical, FDM & CNC Craftsmanship (`dfm_lint` & `agcad-cnc`)
- **Zero-Support Flat-Bed Printability & Orthogonal Splits:** Every printable part must have a 100% flat buildplate face with `<= 45°` overhangs. Never fuse a tilted mechanism onto a vertical clamp into one unprintable monolith — split cleanly at a flat orthogonal bolted face. Recess split-gear clamp bolts flush inside flat gear faces.
- **Buildplate-Touching Edges (Mandatory FDM Rule — Enforced by `dfm_lint`):**
  - **ZERO Buildplate-Touching Fillets (`BUILDPLATE_FILLET` = FAIL):** NEVER place rolling fillets on edges bordering an FDM part's buildplate face (causes 70–85° first-layer overhang curling and elephant's foot).
  - **ALWAYS Chamfer Buildplate Edges (`MISSING_BED_CHAMFER` = WARN):** Finish every buildplate-touching exterior perimeter with a crisp **`0.4–0.6 mm` 45° chamfer (`tangent_chain=True`)**. *(Only omit with explicit `--allow-sharp-bed` on face-down optical targets such as ChArUco boards where a bevel would eat the fiducial border.)*
- **Subtractive Envelope Bracing (Zero Stick-On Slivers):** Build gusseted brackets subtractively from ONE unified outer silhouette: extrude full outer envelope → carve bolt/servo bay with pre-rounded `R3–R5 mm` 2D corners → trim gusset ramp with ONE orthogonal side-cut ending at a `>= R_fillet + 0.8 mm` toe landing. Never stick blind ribs onto skewed planes or rounded corners.
- **Interior-First Fillets & Continuous Exterior Edge Breaks:**
  - Run `mech.fillets` after every shape change. No round may stop short (`stops`), and a corner must share the outline it stands on or flare into it (`near`). If the fillet command fails on a finished shape, round the sketch corner instead. Fillet after any cut that crosses the corner, or a thin fin is left. Compare FEA before and after on loaded corners.
  - Keep bolt/slot centers `>= R_cb + slot_half + R_fillet + 1.5 mm` from adjacent walls/ribs (`HOLE_FILLET_COLLISION = 0`).
  - Apply ONE chained `fillet_edges(..., corner="rolling", tangent_chain=True)` around carved bay floors FIRST; pass all meeting 3D concave edges in ONE call (never `try/except pass` a failing load-path fillet).
  - Use rounded outer profiles (`R3–R6 mm`), matched outer corner radii on mating parts (`MATING_CORNER_MISMATCH = 0`), and continuous `tangent_chain=True` exterior chamfers/fillets (`CHAMFER_CHAIN_BREAK = 0`).
- **Onshape `Lighten` Skeletonization:** Offset the real outer perimeter inward `>= 4–6 mm` (keeping `>= 4 mm` around bolt bores/necks), divide with uniform `>= 3–4 mm` Warren-truss or isogrid bars, cut-extrude pocket spaces, and apply 3-stage edge dress-up (`R2.5–4.5 mm` pocket corners, `R1.5 mm` blind floors, `0.5 mm` outer rim chamfers). On dual-nozzle/supported printers (e.g., Bambu H2D), ignore the overhang checker on non-functional skeletonization pockets.
- **Fasteners, Clamps & Assembly Access:** Clearance walls `>= 1.5 mm`; direct-tapped M3 into plastic (`Ø2.70 mm` bore, `9–12 mm` engagement, `>= 2.2 mm` wall) for low-cycle static mounts (reserve heat-set inserts for high-G/high-cycle joints & M4/M5 frames); split-clamp seam gaps `>= 2.0 mm`; open actuator insertion corridor (`>= 40 mm` hex-driver clearance).
- **CNC Milling (`agcad-cnc`, Gates C1–C10):** Required on every CNC `.step`/`.sc` part until `CNC ORDER-READY: YES` — zero sharp 3-way internal pocket corners (`R >= max(1.5 mm, depth/6)` or open 2.5D step), flute reach `H/(2R) <= 4:1` (`<= 6:1` max), `>= 1.0 mm` metal hole bridges, ISO 75% tap drills (`M3=Ø2.50`, `M4=Ø3.30`, `M5=Ø4.20`), and `0.4–0.5 mm` 2.5D edge chamfers over ball-nose outer fillets.

## 6. Verification Gates & Native GPU Visual Walkthrough
Do **not** declare production CAD print/order-ready until all applicable gates pass:
1. `sketch_audit` → `PASS` (`bad_fix=0`, `dof!=0=0`, `axis_aligned_custom_planes=0`, `root_sketches=0`, `origin_dims=0` on new parts).
2. `dfm_lint` → `PASS` (`CRITICAL=0`, `FAIL=0`, zero `BUILDPLATE_FILLET`, clean bed chamfers).
3. `mate_check` → `PASS` (`0` floating fastener gaps `> 0.25 mm`, `0` blind mating faces).
4. `adapt_check` → `PASS` (`0` rebuild errors across ±2 mm host sweeps).
5. `fea_check` → `OK` (zero clamp slip, safe deflection, stress & Z-layer margins).
6. `assembly_planner` + `verify_design` (+ `agcad-cnc` for CNC parts) → `PASS` (`0` interferences, `assembleable=true`).

**Visuals & Interactive Review (Mandatory):**
- Always render CAD visuals via SolidCraft's native Vulkan GPU `sc_client.snapshot_cad(..., quality="ultra", no_grid=True, no_axes=True)` — **NEVER** matplotlib 3D meshes.
- Visually inspect every PNG via `read_file`, then present hero/cutaway/plot evidence and any open choices via the **VeriMent Review MCP App** (`veriment_review:open_review_summary` / `env_core.review_widget.write_review_summary_spec(..., html_out=...)`), keeping chat replies to 1–3 concise lines with the access link at the bottom.
