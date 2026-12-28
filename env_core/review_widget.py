"""Portable, mobile-first inline HTML Design Review Widget generator (`env_core.review_widget`).

Builds a compact (`<= 420px` tall), 100% self-contained single-file HTML widget for:
  - Inline `<agent-embed>` rendering inside Antigravity chat (desktop & mobile)
  - Cross-host MCP Apps (`ui://` resources in Claude, VS Code, Cursor, ChatGPT, Goose)
  - Offline standalone browser review

Key guarantees:
  1. ZERO external/relative image URLs — every image is encoded inline as `data:image/webp;base64,...`
     so mobile and sandboxed artifact viewers never fail to load media.
  2. Uses host semantic CSS variables (`--foreground`, `--muted-foreground`, `--card`,
     `--card-border`, `--primary`, `--background`) with `bg-transparent` flush inline layout.
  3. Tap/click-to-zoom (`1x / 2.2x / 3.8x`) + pointer pan AND Before/After comparison sliders
     use native `setPointerCapture` pointer events (never invisible `<input type="range">`,
     which fails dragging inside sandboxed iframes).
"""

from __future__ import annotations

import base64
import copy
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image


@dataclass
class ReviewSlide:
    """One tab inside an inline design-review widget.

    Set ``image_path`` for a zoomable single image, OR set both ``before_path`` and
    ``after_path`` for an interactive Before/After pointer-drag comparison slide.
    """

    label: str
    caption: str = ""
    image_path: Optional[str | Path] = None
    before_path: Optional[str | Path] = None
    after_path: Optional[str | Path] = None
    before_label: str = "Before"
    after_label: str = "After"
    crop_box: Optional[Tuple[int, int, int, int]] = None
    max_width: int = 1280
    quality: int = 86


def encode_webp_data_uri(
    image_path: str | Path,
    *,
    max_width: int = 1280,
    quality: int = 86,
    crop_box: Optional[Tuple[int, int, int, int]] = None,
) -> str:
    """Load an image, optionally crop/resize, and encode as an inline WebP data URI."""
    im = Image.open(image_path).convert("RGB")
    if crop_box is not None:
        im = im.crop(crop_box)
    if max_width > 0 and im.width > max_width:
        new_h = max(1, int(round(im.height * (max_width / float(im.width)))))
        im = im.resize((max_width, new_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="WEBP", quality=int(quality), method=6)
    return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def build_inline_review_html(
    slides: Sequence[ReviewSlide],
    *,
    max_stage_height_px: int = 325,
    use_dropdown_above: int = 5,
) -> str:
    """Render a self-contained, theme-adaptive inline HTML review widget string."""
    if not slides:
        raise ValueError("build_inline_review_html requires at least one ReviewSlide")

    payload: List[dict] = []
    for s in slides:
        if s.before_path is not None and s.after_path is not None:
            payload.append(
                {
                    "type": "cmp",
                    "label": s.label,
                    "cap": s.caption,
                    "before": encode_webp_data_uri(s.before_path, max_width=s.max_width, quality=s.quality),
                    "after": encode_webp_data_uri(s.after_path, max_width=s.max_width, quality=s.quality),
                    "beforeLbl": s.before_label,
                    "afterLbl": s.after_label,
                }
            )
        elif s.image_path is not None:
            payload.append(
                {
                    "type": "img",
                    "label": s.label,
                    "cap": s.caption,
                    "src": encode_webp_data_uri(
                        s.image_path,
                        max_width=s.max_width,
                        quality=s.quality,
                        crop_box=s.crop_box,
                    ),
                }
            )
        else:
            raise ValueError(f"Slide {s.label!r} must set image_path or (before_path and after_path)")

    use_picker = len(payload) > use_dropdown_above
    if use_picker:
        opts = "\n".join(
            f'          <option value="{i}">{_esc(item["label"])}</option>'
            for i, item in enumerate(payload)
        )
        nav_html = f"""      <div class="rw-nav-pick">
        <button type="button" onclick="step(-1)" aria-label="Previous" class="rw-btn">←</button>
        <select id="picker" onchange="go(parseInt(this.value,10))" class="rw-sel">
{opts}
        </select>
        <button type="button" onclick="step(1)" aria-label="Next" class="rw-btn">→</button>
      </div>"""
    else:
        btns = "\n".join(
            f'        <button type="button" class="tab-btn{" active" if i == 0 else ""}" onclick="go({i})">{_esc(item["label"])}</button>'
            for i, item in enumerate(payload)
        )
        nav_html = f"""      <div class="rw-tabs">
{btns}
      </div>"""

    items_json = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>
    :root {{
      --foreground: #1c1f23;
      --muted-foreground: #5a626b;
      --card: #f8f9fa;
      --card-border: #d0d7de;
      --background: #ffffff;
      --primary: #2563eb;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --foreground: #e6e6e6;
        --muted-foreground: #9ca3af;
        --card: #1e1e1e;
        --card-border: #2f2f2f;
        --background: #141414;
        --primary: #3b82f6;
      }}
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background: transparent;
      color: var(--foreground);
      font: 13px/1.4 "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
      font-variant-numeric: tabular-nums;
      -webkit-font-smoothing: antialiased;
    }}
    .hidden, [hidden] {{ display: none !important; }}
    button, select {{ font: inherit; color: inherit; }}
    button:focus-visible, select:focus-visible {{ outline: 2px solid var(--primary); outline-offset: -2px; }}
    .rw-root {{ padding: 4px 0; min-width: 0; }}
    .rw-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding-bottom: 6px;
      margin-bottom: 8px;
      border-bottom: 1px solid var(--card-border);
    }}
    .rw-nav-pick {{ display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1; }}
    .rw-tabs {{
      display: flex;
      align-items: center;
      gap: 12px;
      overflow-x: auto;
      font-size: 12.5px;
      color: var(--muted-foreground);
      min-width: 0;
    }}
    .rw-tools {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; font-size: 12px; }}
    .rw-btn {{
      padding: 2px 8px;
      font-size: 12px;
      border: 1px solid var(--card-border);
      border-radius: 4px;
      background: var(--card);
      color: var(--foreground);
      cursor: pointer;
      flex-shrink: 0;
      font-variant-numeric: tabular-nums;
    }}
    .rw-btn.muted {{ background: transparent; color: var(--muted-foreground); }}
    .rw-sel {{
      font-size: 12px;
      border: 1px solid var(--card-border);
      border-radius: 4px;
      padding: 2px 8px;
      min-width: 0;
      flex: 1;
      background-color: var(--card);
      color: var(--foreground);
    }}
    .tab-btn {{
      background: transparent;
      border: 0;
      border-bottom: 2px solid transparent;
      padding: 0 0 4px;
      color: inherit;
      cursor: pointer;
      white-space: nowrap;
      transition: color 0.12s, border-color 0.12s;
    }}
    .tab-btn.active {{ color: var(--foreground); border-bottom-color: var(--primary); font-weight: 600; }}
    .stage {{
      position: relative;
      width: 100%;
      aspect-ratio: 16 / 10;
      max-height: {int(max_stage_height_px)}px;
      overflow: hidden;
      touch-action: none;
      user-select: none;
      -webkit-user-select: none;
      background: var(--card);
      border: 1px solid var(--card-border);
      border-radius: 4px;
      --split: 50%;
    }}
    #imgStage {{ cursor: zoom-in; }}
    .stage img.main-img,
    .stage img.cmp-img {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: contain;
      display: block;
      pointer-events: none;
    }}
    .stage img.main-img {{ transform-origin: 0 0; }}
    .stage img.cmp-before {{
      clip-path: inset(0 calc(100% - var(--split, 50%)) 0 0);
    }}
    .cmp-divider {{
      position: absolute;
      top: 0;
      bottom: 0;
      left: var(--split, 50%);
      width: 2px;
      margin-left: -1px;
      background: #ffffff;
      box-shadow: 0 0 4px rgba(0, 0, 0, 0.45);
      pointer-events: none;
    }}
    .cmp-knob {{
      position: absolute;
      top: 50%;
      left: var(--split, 50%);
      transform: translate(-50%, -50%);
      width: 28px;
      height: 28px;
      border-radius: 999px;
      background: rgba(20, 20, 20, 0.88);
      border: 1.5px solid #ffffff;
      color: #ffffff;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 11px;
      pointer-events: none;
    }}
    .cmp-lbl {{
      position: absolute;
      bottom: 8px;
      padding: 2px 6px;
      font-size: 12px;
      border-radius: 4px;
      background: rgba(20, 20, 20, 0.82);
      color: #ffffff;
      pointer-events: none;
    }}
    .cmp-lbl.left {{ left: 8px; }}
    .cmp-lbl.right {{ right: 8px; }}
    .rw-foot {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-top: 6px;
      font-size: 12px;
      color: var(--muted-foreground);
    }}
    .rw-cap {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }}
    .rw-hint {{ flex-shrink: 0; font-variant-numeric: tabular-nums; }}
  </style>
</head>
<body>
  <div class="rw-root">
    <div class="rw-bar">
{nav_html}
      <div class="rw-tools">
        <button type="button" id="zoomBtn" onclick="cycleZoom()" class="rw-btn">1×</button>
        <button type="button" id="resetBtn" onclick="resetZoom()" class="rw-btn muted hidden">Reset</button>
      </div>
    </div>

    <div id="imgStage" class="stage">
      <img id="mainImg" class="main-img" src="" alt="Review visual" />
    </div>

    <div id="cmpStage" class="stage hidden">
      <img id="cmpAfter" src="" alt="After" class="cmp-img" />
      <img id="cmpBefore" src="" alt="Before" class="cmp-img cmp-before" />
      <div id="cmpDivider" class="cmp-divider"></div>
      <span id="cmpLblL" class="cmp-lbl left">Before</span>
      <span id="cmpLblR" class="cmp-lbl right">After</span>
      <div id="cmpKnob" class="cmp-knob">◂▸</div>
    </div>

    <div class="rw-foot">
      <span id="cap" class="rw-cap"></span>
      <span id="hint" class="rw-hint"></span>
    </div>
  </div>

  <script>
    const ITEMS = {items_json};
    let idx = 0, zoom = 1, tx = 0, ty = 0;
    let dragging = false, moved = false, sx = 0, sy = 0, stx = 0, sty = 0;
    let cmpDrag = false;

    const imgStage = document.getElementById('imgStage');
    const cmpStage = document.getElementById('cmpStage');
    const mainImg  = document.getElementById('mainImg');
    const cmpBefore = document.getElementById('cmpBefore');
    const cmpAfter  = document.getElementById('cmpAfter');
    const cmpLblL   = document.getElementById('cmpLblL');
    const cmpLblR   = document.getElementById('cmpLblR');
    const zoomBtn   = document.getElementById('zoomBtn');
    const resetBtn  = document.getElementById('resetBtn');
    const picker    = document.getElementById('picker');
    const cap       = document.getElementById('cap');
    const hint      = document.getElementById('hint');

    function clamp() {{
      const w = imgStage.clientWidth || 360, h = imgStage.clientHeight || 225;
      tx = Math.min(0, Math.max(w - w * zoom, tx));
      ty = Math.min(0, Math.max(h - h * zoom, ty));
    }}
    function apply() {{
      clamp();
      mainImg.style.transform = `translate(${{tx}}px, ${{ty}}px) scale(${{zoom}})`;
      zoomBtn.textContent = zoom + '×';
      resetBtn.classList.toggle('hidden', zoom === 1);
      imgStage.style.cursor = zoom > 1 ? (dragging ? 'grabbing' : 'grab') : 'zoom-in';
    }}
    function zoomAt(nz, cx, cy) {{
      const w = imgStage.clientWidth || 360, h = imgStage.clientHeight || 225;
      const px = cx === undefined ? w / 2 : cx, py = cy === undefined ? h / 2 : cy;
      const ix = (px - tx) / zoom, iy = (py - ty) / zoom;
      zoom = nz; tx = px - ix * zoom; ty = py - iy * zoom;
      apply();
    }}
    function cycleZoom(cx, cy) {{
      if (ITEMS[idx].type !== 'img') return;
      zoomAt(zoom === 1 ? 2.2 : (zoom < 3 ? 3.8 : 1), cx, cy);
    }}
    function resetZoom() {{ zoom = 1; tx = 0; ty = 0; apply(); }}

    function setCmp(pct) {{
      const v = Math.max(4, Math.min(96, pct));
      cmpStage.style.setProperty('--split', v + '%');
    }}
    function cmpFromEvent(e) {{
      const r = cmpStage.getBoundingClientRect();
      if (r.width > 0) setCmp(((e.clientX - r.left) / r.width) * 100);
    }}

    function go(i) {{
      idx = (i + ITEMS.length) % ITEMS.length;
      if (picker) picker.value = String(idx);
      document.querySelectorAll('.tab-btn').forEach((b, k) => b.classList.toggle('active', k === idx));
      const item = ITEMS[idx];
      cap.textContent = item.cap || item.label;
      hint.textContent = `${{idx + 1}} / ${{ITEMS.length}}`;
      if (item.type === 'cmp') {{
        imgStage.classList.add('hidden');
        cmpStage.classList.remove('hidden');
        zoomBtn.classList.add('hidden');
        resetBtn.classList.add('hidden');
        cmpBefore.src = item.before;
        cmpAfter.src = item.after;
        cmpLblL.textContent = item.beforeLbl || 'Before';
        cmpLblR.textContent = item.afterLbl || 'After';
        setCmp(50);
      }} else {{
        cmpStage.classList.add('hidden');
        imgStage.classList.remove('hidden');
        zoomBtn.classList.remove('hidden');
        mainImg.src = item.src;
        resetZoom();
      }}
    }}
    function step(d) {{ go(idx + d); }}

    imgStage.addEventListener('pointerdown', (e) => {{
      dragging = true; moved = false; sx = e.clientX; sy = e.clientY; stx = tx; sty = ty;
      imgStage.setPointerCapture(e.pointerId);
      if (zoom > 1) imgStage.style.cursor = 'grabbing';
    }});
    imgStage.addEventListener('pointermove', (e) => {{
      if (!dragging) return;
      const dx = e.clientX - sx, dy = e.clientY - sy;
      if (Math.abs(dx) > 4 || Math.abs(dy) > 4) moved = true;
      if (zoom > 1) {{ tx = stx + dx; ty = sty + dy; apply(); }}
    }});
    imgStage.addEventListener('pointerup', (e) => {{
      if (!dragging) return;
      dragging = false;
      if (!moved) {{ const r = imgStage.getBoundingClientRect(); cycleZoom(e.clientX - r.left, e.clientY - r.top); }}
      else apply();
    }});
    imgStage.addEventListener('pointercancel', () => {{
      if (!dragging) return;
      dragging = false;
      apply();
    }});

    cmpStage.style.cursor = 'ew-resize';
    cmpStage.addEventListener('pointerdown', (e) => {{
      cmpDrag = true; cmpStage.setPointerCapture(e.pointerId); cmpFromEvent(e);
    }});
    cmpStage.addEventListener('pointermove', (e) => {{ if (cmpDrag) cmpFromEvent(e); }});
    cmpStage.addEventListener('pointerup', () => {{ cmpDrag = false; }});
    cmpStage.addEventListener('pointercancel', () => {{ cmpDrag = false; }});

    window.addEventListener('keydown', (e) => {{
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === 'ArrowLeft') step(-1);
      else if (e.key === 'ArrowRight') step(1);
    }});
    if (typeof ResizeObserver !== 'undefined') {{
      new ResizeObserver(() => apply()).observe(imgStage);
    }}
    window.addEventListener('resize', () => apply());

    go(0);
  </script>
</body>
</html>
"""


def write_inline_review_widget(
    out_html: str | Path,
    slides: Sequence[ReviewSlide],
    **kwargs,
) -> Path:
    """Build and write a self-contained inline review widget HTML file."""
    out = Path(out_html)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_inline_review_html(slides, **kwargs), encoding="utf-8")
    return out


def _esc(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def compute_row_gradient_crop(
    image_path: str | Path,
    *,
    pad_frac: float = 0.08,
    min_pad_px: int = 24,
    target_ar: float = 2.10,
) -> Tuple[int, int, int, int]:
    """Compute a tight row-gradient-aware crop box expanded cleanly toward ``target_ar``."""
    im = Image.open(image_path).convert("RGB")
    w_img, h_img = im.size
    arr = np.asarray(im, dtype=np.int16)

    sample_cols = [
        min(4, max(0, w_img - 1)),
        min(10, max(0, w_img - 1)),
        max(0, w_img - 11),
        max(0, w_img - 5),
    ]
    row_bg = np.median(arr[:, sample_cols, :], axis=1, keepdims=True)
    diff = np.abs(arr - row_bg).max(axis=2)
    ys, xs = np.where(diff > 14)
    if len(xs) == 0:
        return (0, 0, w_img, h_img)

    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    obj_w = x1 - x0
    obj_h = y1 - y0

    pad_x = max(min_pad_px, int(round(obj_w * pad_frac)))
    pad_y = max(min_pad_px, int(round(obj_h * pad_frac)))

    req_w = min(w_img, obj_w + 2 * pad_x)
    req_h = min(h_img, obj_h + 2 * pad_y)

    crop_h = req_h
    crop_w = max(req_w, int(round(crop_h * target_ar)))
    if crop_w > w_img:
        crop_w = w_img
        crop_h = max(req_h, min(h_img, int(round(crop_w / target_ar))))

    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)

    cx0 = int(round(cx - 0.5 * crop_w))
    cy0 = int(round(cy - 0.5 * crop_h))

    cx0 = min(cx0, max(0, x0 - pad_x))
    cx0 = max(cx0, min(w_img - crop_w, x1 + pad_x - crop_w))
    cx0 = max(0, min(w_img - crop_w, cx0))

    cy0 = min(cy0, max(0, y0 - pad_y))
    cy0 = max(cy0, min(h_img - crop_h, y1 + pad_y - crop_h))
    cy0 = max(0, min(h_img - crop_h, cy0))
    return (cx0, cy0, cx0 + crop_w, cy0 + crop_h)


def _resolve_media_path(raw: str | Path, base_dir: Optional[Path]) -> Path:
    p = Path(raw)
    if p.is_absolute() or base_dir is None:
        return p
    return (base_dir / p).resolve()


def prepare_review_payload(
    spec: Dict[str, Any],
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Resolve image paths on a Veriment review summary spec into inline WebP data URIs."""
    payload: Dict[str, Any] = copy.deepcopy(spec)
    base = Path(base_dir).resolve() if base_dir is not None else None
    slides_in = payload.get("slides") or []
    slides_out: List[Dict[str, Any]] = []

    for idx_s, s in enumerate(slides_in):
        if not isinstance(s, dict):
            continue
        item = dict(s)
        max_w = int(item.get("max_width", 1440))
        qual = int(item.get("quality", 86))
        auto_crop = bool(item.get("auto_crop", False))
        explicit_crop = item.get("crop_box")
        crop_tuple: Optional[Tuple[int, int, int, int]] = (
            tuple(int(v) for v in explicit_crop) if explicit_crop is not None else None  # type: ignore[assignment]
        )

        if item.get("type") == "scene3d" or item.get("scene_path") or item.get("scene") or item.get("scene_data"):
            item["type"] = "scene3d"
            if item.get("scene_data") and not item.get("scene"):
                item["scene"] = item.pop("scene_data")
            if item.get("scene_path"):
                sp3 = _resolve_media_path(item["scene_path"], base)
                item["scene"] = json.loads(sp3.read_text(encoding="utf-8"))
            if isinstance(item.get("scene"), dict):
                item.setdefault("caption", item["scene"].get("caption", ""))
                item.setdefault("scene_id", item["scene"].get("scene_id", f"scene_{idx_s}"))
            elif not item.get("scene_id"):
                raise ValueError(f"Review 3D slide {idx_s} ({item.get('label')!r}) missing scene, scene_path, or scene_id")
            item.pop("scene_path", None)
        elif item.get("before_path") and item.get("after_path"):
            bp = _resolve_media_path(item["before_path"], base)
            ap = _resolve_media_path(item["after_path"], base)
            item["type"] = "cmp"
            item["before"] = encode_webp_data_uri(bp, max_width=max_w, quality=qual)
            item["after"] = encode_webp_data_uri(ap, max_width=max_w, quality=qual)
        elif item.get("image_path"):
            ip = _resolve_media_path(item["image_path"], base)
            if crop_tuple is None and auto_crop:
                crop_tuple = compute_row_gradient_crop(ip)
            item["type"] = "img"
            item["src"] = encode_webp_data_uri(ip, max_width=max_w, quality=qual, crop_box=crop_tuple)
        elif item.get("src") or (item.get("before") and item.get("after")):
            item.setdefault("type", "cmp" if (item.get("before") and item.get("after")) else "img")
        elif isinstance(item.get("layers"), list) and item["layers"]:
            item["type"] = "img"
        else:
            raise ValueError(f"Review slide {idx_s} ({item.get('label')!r}) missing image_path, scene_path, layers, or data URI")

        # Resolve optional 2D multi-layer stack (e.g. PCB F.Cu / In1 / B.Cu)
        if isinstance(item.get("layers"), list) and item["layers"]:
            resolved_layers: List[Dict[str, Any]] = []
            for ly in item["layers"]:
                if not isinstance(ly, dict):
                    continue
                ly_out: Dict[str, Any] = {"label": str(ly.get("label", "Layer"))}
                if ly.get("image_path"):
                    lp = _resolve_media_path(ly["image_path"], base)
                    ly_out["src"] = encode_webp_data_uri(lp, max_width=max_w, quality=qual)
                elif ly.get("src"):
                    ly_out["src"] = str(ly["src"])
                else:
                    continue
                resolved_layers.append(ly_out)
            if resolved_layers:
                item["layers"] = resolved_layers
                if not item.get("src"):
                    item["src"] = resolved_layers[0]["src"]

        for k_drop in ("image_path", "before_path", "after_path", "crop_box", "auto_crop", "max_width", "quality"):
            item.pop(k_drop, None)
        slides_out.append(item)

    payload["slides"] = slides_out
    return payload


def _unwrap_ext_apps_sdk(js_txt: str) -> str:
    """Convert ESM trailing `export{...};` into `const __EXT_APPS__ = {...};` for inline `<script type=\"module\">`."""
    m = re.search(r"export\s*\{([^}]+)\}\s*;?\s*$", js_txt)
    if not m:
        raise ValueError("ext_apps_with_deps.js missing trailing export block")
    pairs: List[str] = []
    for raw_part in m.group(1).split(","):
        part = raw_part.strip()
        if not part:
            continue
        if " as " in part:
            local, exported = [x.strip() for x in part.split(" as ", 1)]
            pairs.append(f"{exported}: {local}")
        else:
            pairs.append(f"{part}: {part}")
    body = re.sub(r"</script", "<\\/script", js_txt[: m.start()], flags=re.IGNORECASE)
    return f"{body}\nconst __EXT_APPS__ = {{{', '.join(pairs)}}};\n"


def build_review_app_html(
    standalone_payload: Optional[Dict[str, Any]] = None,
    *,
    embed_mcp_sdk: Optional[bool] = None,
) -> str:
    """Build self-contained Unified 100dvh 4-Tab Workbench HTML (for `ui://` MCP App or offline HTML fallback).

    Omits the unused 278 KB MCP Apps iframe SDK on offline standalone exports by default
    (`embed_mcp_sdk=False` when `standalone_payload is not None`) while keeping it full in `ui://` MCP Apps.
    """
    here = Path(__file__).resolve().parent
    wb_path = here / "workbench.html"
    tpl = wb_path.read_text(encoding="utf-8")
    use_sdk = (standalone_payload is None) if embed_mcp_sdk is None else bool(embed_mcp_sdk)
    if use_sdk:
        sdk_js = (here / "assets" / "ext_apps_with_deps.js").read_text(encoding="utf-8")
        wrapped_sdk = _unwrap_ext_apps_sdk(sdk_js)
    else:
        wrapped_sdk = "const __EXT_APPS__ = {};\n"

    three_path = here / "assets" / "three_viewer.min.js"
    three_js = (
        re.sub(r"</script", "<\\/script", three_path.read_text(encoding="utf-8"), flags=re.IGNORECASE)
        if three_path.is_file()
        else "var __VERIMENT_3D__ = null;"
    )
    guide_md_path = here / "assets" / "guide_markdown.js"
    if guide_md_path.is_file():
        guide_md_js = re.sub(r"</script", "<\\/script", guide_md_path.read_text(encoding="utf-8"), flags=re.IGNORECASE)
        three_js = three_js + "\n" + guide_md_js

    if standalone_payload is not None:
        safe_json = json.dumps(standalone_payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        data_js = f"window.__STANDALONE_PAYLOAD__ = {safe_json};"
    else:
        data_js = "window.__STANDALONE_PAYLOAD__ = null;"

    html_out = tpl.replace("<!--__VERIMENT_EXT_APPS_SDK__-->", wrapped_sdk, 1)
    html_out = html_out.replace("<!--__VERIMENT_3D_VIEWER__-->", three_js, 1)
    html_out = html_out.replace("<!--__VERIMENT_STANDALONE_DATA__-->", data_js, 1)
    return html_out


def write_review_summary_spec(
    spec_path: str | Path,
    payload: Dict[str, Any],
    *,
    html_out: Optional[str | Path] = None,
) -> Path:
    """Persist a portable Veriment review spec JSON and optionally emit a self-contained HTML fallback."""
    sp = Path(spec_path).resolve()
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if html_out is not None:
        prepared = prepare_review_payload(payload, base_dir=sp.parent)
        out_p = Path(html_out).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(build_review_app_html(standalone_payload=prepared), encoding="utf-8")
    return sp
