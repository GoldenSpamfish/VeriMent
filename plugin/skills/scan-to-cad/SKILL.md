---
name: scan-to-cad
description: >-
  End-to-end multi-agent reverse-engineering workflow from physical photos,
  cutting-mat orthographic shots, LiDAR scans, and caliper ground-truth
  measurements to high-fidelity, parametric, multi-part, realistically colored,
  kinematically mated native CAD assemblies (Onshape or SolidCraft) with visual
  critic verification and automated engineering verification via antigravity_cad.
---

# Scan-to-CAD Reverse Engineering Workflow

Use this workflow whenever reverse-engineering a physical product or mechanism into a clean, native, parametric, multi-part CAD assembly from photos, cutting-mat grids, LiDAR/3D scans, and/or caliper measurements — and when engineering verified 3D-printed or machined modifications against that host assembly.

---

## Pipeline Overview

```mermaid
flowchart LR
    S1["1. Calibrate & Reconcile\n(Homography + Calipers + LiDAR)"]
    S2["2. Master Spec & Wireframe\n(spec.json + Overlay Check)"]
    S3["3. Native Parametric CAD Build\n(Parameters + Part Studios)"]
    S4["4. Assembly & Kinematic Mates\n(Rigid Groups + Exact Mates)"]
    S5["5. Matched-View Critic Loop\n(Photo vs CAD Overlays -> Fixes)"]
    S6["6. Antigravity CAD Verification\n(Sketch + DFM + FEA + Planner)"]
    S1 --> S2 --> S3 --> S4 --> S5 --> S6
    S5 -- "Discrepancies found" --> S3
    S6 -- "Defects found" --> S3
```

---

## Stage 1: Photo Calibration & Multi-Modal Metrology Reconciliation

Never trust raw pixel measurements from close-up phone photos without compensating for perspective foreshortening, nor raw consumer LiDAR meshes without checking vertical scale drift.

1. **PREFERRED — 3D Photo-Metrology Kit (`cad_adapters/photo_metrology.py`, `±0.15–0.30 mm` blind accuracy):**
   - Whenever photos include the 3D-printed **Veriment 3D Photo-Metrology Kit** (`DICT_4X4_100`: 3-plane orthogonal `120 × 120 × 120 mm` ChArUco corner [IDs `0–35`, `48` non-coplanar saddle corners], magnetic/putty stick-on mini-tags [IDs `40–49`], 3-face Optical CMM touch stylus [IDs `60–62`], and iGaging OriginCal caliper clip [ID `70`]), run:
     ```bash
     python -m cad_adapters.photo_metrology photo1.jpg photo2.jpg ... --spec kit_spec.json --caliper-scale <measured_120mm/120.0> --out poses.json
     ```
   - Automatically recovers exact **per-photo focal length** (canceling smartphone autofocus zoom drift), **6-DOF camera pose `(R, t)`**, **3D world center & surface normal of every stick-on mini-tag**, **3D world `(X, Y, Z)` of the Optical CMM stylus touch tip**, and supports `triangulate_multiview(...)` for any clicked feature seen across `>= 2` photos (verified `0.044 mm` synthetic blind 3D accuracy!).
2. **Establish a canonical world coordinate frame** early and freeze it across every spec, script, and sub-assembly:
   - e.g., `Z = 0` tabletop, `X = 0` symmetry plane (`+X` right), `Y = 0` primary functional axis (`-Y` front, `+Y` rear).
3. **Fallback — Pinhole cutting-mat homography (orthographic side/front photos without 3D fiducials):**
   - Level each photo using the cutting-mat grid lines (`scipy.ndimage.rotate`).
   - Fit a planar homography `H` from mat grid intersections (`1 in = 25.4 mm` or `10 mm` squares) to pixel coordinates (target RMS `< 1.0 px`).
   - Recover camera height above the mat (`H_cam`) from known focal equivalent (`f_35mm`) + sensor geometry so features at height `h` above the mat scale accurately by `(H_cam - h) / H_cam` (eliminating close-range perspective inflation!).
4. **Reconcile against caliper ground truth & LiDAR:**
   - Lock hard ground-truth constraints from digital calipers and verify homography/triangulated dimensions agree within `±0.3–1.0 mm`.
   - Use 3/4 and close-up flash photos to capture hidden geometry (underside ribs, bevels, switch tilt, graduations, cable jacks, spring clips).

---

## Stage 2: Single-Source-of-Truth `spec.json` & Wireframe Overlay Gate

Before creating a single CAD feature, commit all reconciled 3D coordinates, angles, radii, and sub-assembly local origins into one structured JSON file (e.g., `analysis/<product>_spec.json`).

1. Record **exact vertex polygons**, **extrude/revolve envelopes**, **draft/tilt angles**, **fillet/chamfer radii**, **multi-part colors**, and **sub-assembly local-to-world offsets**.
2. Generate a **multi-view wireframe projection overlay** directly from `spec.json` onto the leveled reference photos (`side`, `front`, `rear`, `3/4`).
3. Do **not** begin CAD building until the wireframe matches all reference silhouettes within `±1–2 mm` and `±1°`.

---

## Stage 3: Native Parametric CAD Build Rules

- **100% native features only** (`Sketch`, `Extrude`, `Revolve`, `Loft`, `Fillet`, `Chamfer`, `OffsetPlane`) — no opaque black-box mesh imports for designed parts.
- **Constraint-first, fully-defined editable sketches:**
  - Every structural sketch MUST solve to `0` DOF cleanly with **visible engineering dimensions** anchored to projected parent edges (zero hidden point-`Fix` locks, zero floating `custom` planes).
  - Reserve `Fix` or high-vertex procedural polygons strictly for multi-tooth involute gears or decorative knurling/flutes.
- **Disciplined parameterization:**
  - Create named parameters ONLY for dimensions that drive variants (gear tooth counts, module, center distances) or repeat across mating parts (print clearance, fastener hole diameters, wall thicknesses). Keep one-off dimensions as direct editable values on the sketch/feature.
- **Reference-geometry consolidation:**
  - When importing a host mechanism or COTS hardware STEP for downstream modification design, consolidate parts that move rigidly together into **ONE single solid body per kinematic group** (`solid.combine` with `operation: "join", touching: "one_body"`, stripping open sheet bodies).
- **Clean feature-tree & browser organization:**
  - Group timeline features by part/stage (`timeline.group`) and browser bodies by role (`browser.group`).

---

## Stage 4: Multi-Part Assembly & Kinematic Mates

- Keep static part modeling (`<project>_master.sc`) separate from interactive kinematic assemblies (`asm_<project>.sc`) so parametric references remain rock-solid while the assembly supports live viewport dragging.
- In SolidCraft kinematic assemblies, insert linked moving groups **flat at root level (`parent=0`)**, ground only the stationary frame, and drive coupled knobs/gears from draggable linear sliders (`joint.motion_link`).
- Verify zero static interference (`inspect.interference`), zero joint errors, and clean travel clearances across full range of motion.

---

## Stage 5: Matched-View Critic Loop

Never judge CAD accuracy from a single generic isometric view:

1. Compute camera-matched views (`Side`, `Front`, `Rear`, `3/4`, `Underside`, `Detail Close-Up`) matching every reference photo.
2. Generate 3-panel comparison strips (`[Real Photo | Matched CAD Render | Translucent Overlay]`) and visually inspect every panel directly.
3. Fix concrete millimeter/degree discrepancies (slants, tapers, fillets, colors, clearances) until all views match cleanly.

---

## Stage 6: Automated Engineering Verification (`antigravity_cad`)

Before prototyping or printing any functional mechanical part or modification in SolidCraft, run the `antigravity_cad` verification suite (see `plugin/skills/solidcraft-cad-engineering/SKILL.md` for full details):

```bash
python -m antigravity_cad.verify_design cad/asm_project.sc \
  --manifest analysis/verify_manifest.json \
  --context none --full-suite \
  --fea-loadcases analysis/fea_loadcase.json \
  --artifact-dir analysis/verify_suite \
  --out analysis/verify_report.json
```

This runs all 5 core B-Rep/kinematic/fastener/parametric gates plus:
1. **Sketch Hygiene (`antigravity_cad.sketch_audit`)** — 0 hidden `Fix` points, 0 DOF, 0 floating `custom` planes, visible projected-edge dimensions.
2. **5-Check B-Rep DFM Linter (`antigravity_cad.dfm_lint`)** — hole/slot radial walls, 3-axis/lobe thin necks, interior-first rolling fillets + chamfer-chain breaks + pinched junctions, auto FDM overhang orientation, and mating corner radius match.
3. **Unilateral-Contact Voxel FEA (`antigravity_cad.fea_check`)** — orthotropic FDM `Hex8` FEM with VDI-2230 bolt preload, compression-only contact, Coulomb friction, operating gear/bump loads, and 4-panel heatmap PNGs.
4. **Autonomous Assembly Planner (`antigravity_cad.assembly_planner`)** — 26-direction + 2-stage L-path backward disassembly search with `40 mm` hex-driver clearance checks, outputting a verified forward assembly sequence, animated `.gif`, and illustrated storyboard `.png`.
