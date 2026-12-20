# SolidCraft CAD Engineering — Detailed CLI, API & Recipe Reference

Companion reference for [../SKILL.md](../SKILL.md). Load when you need exact CLI arguments, `sc_client` helper calls, SolidCraft `0.68.0` warm MCP / Code Mode usage, or `arcuate_3sec` herringbone gear parameters.

---

## 1. Collaborative `.sc` Inspection & Version History CLIs

```bash
python -m antigravity_cad.collab status path/to/design.sc               # check for human GUI edits
python -m antigravity_cad.collab diff path/to/design.sc --eval         # exact param/feature/volume diff
python -m antigravity_cad.collab inspect path/to/design.sc --body <Body> --faces

# Onshape-style JSON-only version history (.sc_history/, ~1-5 KB Git delta per Ctrl+S)
python -m antigravity_cad.collab watch cad/
python -m antigravity_cad.collab history cad/design.sc
python -m antigravity_cad.collab diff-rev cad/design.sc HEAD~1
python -m antigravity_cad.collab checkout cad/design.sc <rev>
python -m antigravity_cad.collab checkout cad/design.sc <rev> --to old_copy.sc
```

Non-destructive SolidCraft timeline patch commands (`SC.run_script(patch_cmds, in_file=target, save_file=target)` or `SC.exec_live(...)`):
- `sketch.edit` — modifies an existing sketch in place with automatic timeline rollback/restore.
- `timeline.roll_to` / `timeline.roll_to_end` — inserts new features before downstream fillets/chamfers.
- `timeline.redefine` / `timeline.suppress` / `timeline.delete` / `parameters.change`.
- `sketch.create(plane={"face": ...})` + `sketch.project(refs=[...], construction=True, projection_link=True)`.

---

## 2. SolidCraft `0.68.0` Warm MCP & Code Mode Patterns

- **Open a persistent Streamable HTTP session:** `with sc_client.warm_session("part.sc") as sess:` (pass `connect="127.0.0.1:27878"` to edit live inside desktop SolidCraft). Amortizes cold boot (`~12–17 s` once) so `inspect_design` (`~21 ms`), `body_topology` (`~825 ms`), `measure` (`~1 s`), and warm GPU `screenshot()` (`79–1,328 ms`) run `9×–576×` faster.
- **Sliver & fillet probing:** Use `sess.body_topology(body)` / `sess.find_edges(body, ...)` to spot `< 0.25 mm` sliver edges before guessing why a fillet fails. Use `sess.probe_fillets(body, [...])` or `sess.run_ts(ts, dry_run=True)` for sub-second atomic rollback probes (**never** call `edit.checkpoint` inside `run_ts`).
- **Organic fillets & lean storage:** Use `fillet_edges(..., type="curvature")` (G2) on organic ducts/lofts and `turn="swept"` around bosses. Reserve `fit="reduce"` ONLY for interactive `probe_fillets()`, then bake clean exact radii (`fit="exact"`) into build scripts.
- **Assembly hygiene:** Pass `save_design_cmd(..., linked_bodies=False)` on linked assemblies to keep `.sc` size small, pass `skip_within="occurrence", budget_s=...` to `check_interference(...)` on large multi-quadrant assemblies, and enable readable Git diffs via:
  ```bash
  git config diff.solidcraft.textconv "solidcraft-cli textconv"
  ```
- **Why VeriMent QA cannot be replaced by native `inspect.*`:** SolidCraft `0.68.0` `inspect.thickness` self-throttles to `~96` sample points, `inspect.overhang.report` can stall (`~78 s`) on complex spline lofts, and SolidCraft silently accepts hole-fillet collisions, buildplate fillets, and partial-fillet breaks that `dfm_lint` catches.

---

## 3. Associative `sc_client` 0-DOF Sketch Helpers & Assembly Gotchas

- `sc_client.face_ref(face, body=..., include_index=True)` — safe face reference using `face["point"]` (never `centroid`), required on flush coplanar mating faces.
- `sc_client.project_refs(refs, construction=True, projection_link=True)` — projects live upstream edges/circles.
- `concentric_circle_cmds(...)` — 0-DOF counterbores, clearances, and coaxial cradles.
- `hex_pocket_on_circle_cmds(...)` — captive M3/M4/M5 hex nut pockets (`sketch.polygon.circumscribed` + concentric + flats + orientation).
- `slot_on_circle_cmds(...)` — adjustable mounting slots (`sketch.slot.center_to_center` + midpoint + parallel + length + radius).
- `rounded_polygon_cmds(pts, radii=..., start_line_idx=1 + n_proj_lines)` — always offset `start_line_idx` when `sketch.project` already created lines earlier in the same sketch.
- **Assembly sign & API gotchas:**
  - `joint.as_built(a, b, type="slider", at={"z": ...})` translates `a` along `-z` for positive values — negate `z` when positive slider values should move along `+X/+Y/+Z`.
  - `joint.rigid_group` does **not** accept a `name` parameter.
  - Consolidate multi-body imported STEP references via `solid.combine(operation="join", touching="one_body")` into one body per rigid kinematic group.

---

## 4. Fast Native Herringbone Gears (`sc_client.build_herringbone_gear_cmds`)

- Use `mode="arcuate_3sec"` (default): 3-section full-profile involute `solid.loft` (`bot -> mid -> top`, 1 feature/gear, `~1.8 s`/gear — `8×` faster than swept/patterned teeth) on named `construct.plane.offset` planes (`use_offset_planes=True`, zero `custom` planes).
- Procedural multi-tooth involute profiles (`>= 100` pts or `*_HB_*Sk`) are auto-exempted by `sketch_audit` (use `>= 10` pts/tooth on 10T pinions).
- **Meshing pair contract:** opposite `hand` (`+1` vs `-1`), equal pitch tangential shift `ds = (W/2) * tan(helix_angle)`, center distance `C = 0.5 * m * (Z1 + Z2)`, driven phase offset `180 + 180 / Z2` deg (plus radial line-of-centers angle), `backlash_mm = 0.18–0.22 mm`, `addendum_factor = 0.95`.
- Because herringbone teeth lock axially, design at least one gear in each meshing pair to assemble radially or attach to its shaft after sliding into mesh.

---

## 5. Full Automated Verification & Visual QA Command Suite

```bash
# 1. Sketch Hygiene (0 hidden Fix pts, 0 DOF, 0 axis-aligned custom planes, 0 origin dims on new parts)
python -m antigravity_cad.sketch_audit design.sc --allow-compound-custom-planes --json-out reports/sketch_audit.json
python -m antigravity_cad.sketch_audit design.sc --components NewPartA NewPartB --no-origin-dims

# 2. B-Rep DFM Linter (holes, necks, rolling fillets/chamfers, buildplate edges, FDM overhangs, mating corners, slivers)
python -m antigravity_cad.dfm_lint design.sc --exclude-bodies Host_Frame \
    --out-json reports/dfm.json --out-png reports/dfm.png --out-dir reports/dfm_sheets
# (Add --allow-sharp-bed ONLY for face-down optical targets like ChArUco fiducials!)

# 3. Fastener Mate Continuity & Actuator Orientation Check
python -m antigravity_cad.mate_check design.sc --bodies NewPinion NewClamp NewDeck --json-out reports/mates.json

# 4. Parametric Adaptation Stress-Test
python -m antigravity_cad.adapt_check design.sc --param "host_width=36 mm,32 mm" \
    --keep-components Host_Frame NewClamp NewDeck NewGears \
    --assert-fixed NewPinion --check-gap "NewClampR:x_min-NewClampL:x_max=2.0:0.05"

# 5. Unilateral-Contact & Coulomb-Friction Voxel FEA
python -m antigravity_cad.fea_check --sc design.sc --loadcase loadcase.json \
    --json-out reports/fea.json --plot reports/fea.png

# 6. Autonomous Assembleability Planner + Visual Storyboard/GIF
python -m antigravity_cad.assembly_planner design.sc --manifest manifest.json \
    --out-json reports/plan.json --out-gif reports/assembly.gif --out-storyboard reports/storyboard.png

# 7. Unified 5-Gate B-Rep + Full-Suite Verifier
python -m antigravity_cad.verify_design design.sc --manifest manifest.json --context none \
    --full-suite --fea-loadcases loadcase.json --artifact-dir reports/suite --out reports/verify.json

# 8. Visual Geometry QA & Two-Speed Non-Blocking Autonomous Gate (0 s wait on progress; 60 s max on open decisions)
env-visual-qa --project . --out-dir reports/visual_qa --aesthetic-sheet --waive-flat-ceilings
env-cad-gate check --project . --out-dir reports/unsupervised_qa --aesthetic-sheet --max-retries 3
env-cad-gate checkpoint --out-dir reports/unsupervised_qa --artifact-dir <ArtifactDir> --round 1 --grace-seconds 60
env-cad-gate steer --out-dir reports/unsupervised_qa --freeze <part> --note "<taste directive>"

# 9. 10-Gate Analytical B-Rep CNC Mill DFM Checker
agcad-cnc --step manufacturing/cnc/part.step --material "6061-T6 Aluminum" --taps M3 M4 \
    --out reports/part_cnc_dfm.json --plot reports/part_cnc_dfm.png
```

## 6. In-Memory `snapshot_cad` Visual Tricks (Never Mutates Saved `.sc`)

Pass `commands=[...]` to `sc_client.snapshot_cad(...)`:
- Isolated part view: `browser.visibility(visible=True, items=[...], isolate=True)`
- Exploded stack view: `solid.move(bodies=[...], translate=[dx, dy, dz])`
- Translucent enclosure overlay: `bodies=["Glass:opacity=0.45,color=#9ed2f5"]`
- Hatched CAD cross-section: `section="y=15,flip"`
