---
name: build-guide-and-review-ui
description: >-
  MANDATORY whenever authoring assembly manuals, build guides, design-review
  feedback check-ins, solver verification plots, simulators, or hardware
  dashboards in VeriMent. Enforces native B-Rep unshaded-with-edges
  (`unlit_visible`) renders with exploded screws (`manual_renderer.py`),
  mobile-first Voron + Flipper single-step web docs (`build_guide.template.html`),
  compact inline `<agent-embed>` design-review widgets (`env_core.review_widget`)
  with inline WebP data URIs and `setPointerCapture` drag sliders, single-chart
  proficiency-adaptive Matplotlib/MATLAB plots (`env_core.plot_style`), real
  satellite imagery for maps, and docked dark desktop tool layouts.
---

# VeriMent Build Guides, Visuals & Design-Review Feedback UI Standard

> **Core Ethos:** *"Do what's needed with the least."* Read `VeriMent/docs/UI_STYLE_GUIDE.md` for full design tokens.

---

## 1. Build Guides & Assembly Manuals (B-Rep `unlit_visible` + Voron Mobile Docs)

NEVER generate dark 4-up collage plates or post-process shaded meshes when native B-Rep CAD (`.sc` / `.step`) exists.

### Step 1 — Render True B-Rep Unshaded-with-Edges Views (`manual_renderer.py`)
Use `cad_adapters.solidcraft.engine.manual_renderer.render_brep_step` (SolidCraft `0.68.0+`, read-only in-memory execution—never modifies the source `.sc`!):

```python
from cad_adapters.solidcraft.engine.manual_renderer import (
    render_brep_step,
    VORON_BASE_LIGHT,
    VORON_ACTIVE_PRIMARY,
    VORON_ACTIVE_SECONDARY,
    VORON_FASTENER_STEEL,
)

render_brep_step(
    "cad/asm_toolhead_detail.sc",
    "docs/renders/step_12_fan.png",
    view={"direction": [-0.82, -0.42, -0.38], "up": [0.0, 0.0, 1.0]},  # z < 0 looks DOWN from above!
    scale="2.5:1",
    hide_bodies=["CHC_PTFE_Tube"],  # removed in-memory cleanly even inside child components
    explode_moves=[
        (["Fan_Housing", "Fan_Rotor"], [10, 10, -8]),
        (["Bolt_Fan2510_0", "Bolt_Fan2510_1", "Bolt_Fan2510_2", "Bolt_Fan2510_3"], [26, 26, -20]),
    ],
    color_groups=[
        (base_bodies, VORON_BASE_LIGHT),          # #F0F2F5
        (["TH_FanShroud"], VORON_ACTIVE_PRIMARY), # #7BA5DC
        (["Fan_Housing", "Fan_Rotor"], VORON_ACTIVE_SECONDARY),
        (fan_bolts, VORON_FASTENER_STEEL),        # #8C98A8 so black B-Rep hex-socket edges pop!
    ],
)
```

- **Camera Convention:** In SolidCraft `drawing.view.base`, `direction` is the camera look vector (`z < 0` looks downward from above; `z > 0` looks upward from below). Always visually verify the unobstructed render via `read_file` BEFORE placing SVG callout leaders.
- **Clear Screws & Part Labels:** Always explode installed fasteners cleanly along their true bolt axis, color them medium steel (`#8C98A8`, never pure black), connect screw heads to target holes with subtle dashed blue insertion lines, label key parts with crisp white bordered tags, and place fasteners in Voron steel-blue pills (`4× M2.5×14 SHCS` + screw icon).

### Step 2 — Package as Mobile-First Single-Step Web Docs (`build_guide.template.html`)
- Start from `VeriMent/templates/build_guide.template.html` (pure `#FFFFFF` paper, clean left step sidebar on desktop, sticky `Prev / Next` bar on `390px` mobile, one step per screen, concise 2-sentence bench instruction, zero duplicate hardware cards below the drawing).
- Inline every step image as a `data:image/webp;base64,...` URI so the manual works 100% offline and on mobile phones.
- **Verify Mobile (`390×844`) Properly on Windows:** Windows clamps headless Edge to ~500px minimum window width—capture mobile views inside a temporary `390×844` `<iframe>` opened at `--window-size=560,920` and crop `(0, 0, 390, 844)` with PIL, then inspect both desktop and mobile PNGs via `read_file`.

---

## 2. Design-Review Feedback Check-Ins (Inline Widgets Instead of `.md` Walls)

Whenever finishing a CAD, PCB, wiring, or simulation iteration and waiting for user input:
1. **Chat message (<= 3 lines):** State what changed in 1 sentence + ask the **1–2 explicit decisions needed**. Zero raw JSON, zero internal CAD body IDs (`ForeBlend_Aft_Lower_v9_6`), zero re-explaining unchanged parts of the design.
2. **Inline HTML Review Widget (`env_core.review_widget`):** Build a single self-contained HTML artifact (`<= 420px` tall) with **inline WebP data URIs** (NEVER relative `src="..."` paths, which fail on mobile!) and embed it directly in chat via `<agent-embed>`:

```python
from env_core.review_widget import ReviewSlide, write_inline_review_widget

write_inline_review_widget(
    artifact_dir / "review_step.html",
    [
        ReviewSlide("Overview", "Updated aft shroud wall (1.26 → 1.80 mm)", image_path="hero.png"),
        ReviewSlide("Seam Detail", "Pre-zoomed 1:1 section cut at flange", image_path="detail_crop.png"),
        ReviewSlide("Before / After", "Wall thickness comparison", before_path="old.png", after_path="new.png"),
        ReviewSlide("FEA Proof", "Peak stress 19 MPa vs 42 MPa ASA yield", image_path="fea_plot.png"),
    ],
)
```

- Register the artifact via native `write_file` (`ArtifactMetadata: { UserFacing: true, RequestFeedback: false }`) or write skeleton via `write_file` and pack WebPs inline, then embed `<agent-embed src="file:///.../review_step.html"></agent-embed>`.
- Uses direct `setPointerCapture` pointer-drag for BOTH zoom/pan (`1× / 2.2× / 3.8×`) and Before/After divider dragging (`◂▸`) — NEVER invisible `<input type="range">` overlays.
- **When to still write `.md`:** Only for Git-tracked milestone docs (`PROJECT_STATE.md`, Gate-1 CDR summaries, repo READMEs) or when running in a terminal-only CLI agent that cannot render inline HTML.

---

## 3. Plots, GIFs, Tools & Maps Checklist

- **Verification Plots (`env_core.plot_style`):**
  - Strictly **1 plot per image** (`4:3` or `1:1`). Ban multi-panel `2×2`/`3×2` grids in reviews.
  - Check user profile skills (`env-profile --agent-brief`): use `render_trust_bar_chart` (comparison + *"this shows X, therefore Y"*) when proficiency is `unset`/`none`/`learning`, and `apply_veriment_plot_style(theme="light"|"dark")` for `comfortable`/`expert`.
- **Animated GIFs:** Zero UI chrome, headers, or text overlays unless explicitly requested (`>= 960×640`).
- **Dark Desktop Tools, Simulators & Dashboards:** Full-bleed `100vw × 100vh` edge-to-edge docked splitters (`#141414` viewport, `#1E1E1E` side panes, `#232323` `36px` top bar, `1px solid #2F2F2F`, `0px` panel corners, `#2A3441` selected row). Zero floating SaaS cards, zero static colored status dots (`●`), zero rainbow pills, zero monospace on UI prose/labels.
- **Geographic Maps:** Always use **real satellite/aerial orthophoto imagery** (Esri World Imagery / cached tiles) with crisp under-cased vector mission tracks and haloed labels—never abstract fake contour blobs.
