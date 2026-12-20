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
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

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
        nav_html = f"""      <div class="flex items-center gap-1.5 min-w-0 flex-1">
        <button onclick="step(-1)" aria-label="Previous" class="px-2 py-0.5 text-xs border border-[var(--card-border)] rounded bg-[var(--card)] text-[var(--foreground)] shrink-0">←</button>
        <select id="picker" onchange="go(parseInt(this.value,10))" class="clean-sel text-xs border rounded px-2 py-0.5 min-w-0 flex-1 truncate">
{opts}
        </select>
        <button onclick="step(1)" aria-label="Next" class="px-2 py-0.5 text-xs border border-[var(--card-border)] rounded bg-[var(--card)] text-[var(--foreground)] shrink-0">→</button>
      </div>"""
    else:
        btns = "\n".join(
            f'        <button class="tab-btn{" active" if i == 0 else ""} pb-1" onclick="go({i})">{_esc(item["label"])}</button>'
            for i, item in enumerate(payload)
        )
        nav_html = f"""      <div class="flex items-center gap-3 overflow-x-auto text-xs text-[var(--muted-foreground)] min-w-0">
{btns}
      </div>"""

    items_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    .tab-btn {{ white-space: nowrap; border-bottom: 2px solid transparent; transition: color 0.12s, border-color 0.12s; }}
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
    }}
    .stage img.main-img {{
      width: 100%;
      height: 100%;
      object-fit: contain;
      transform-origin: 0 0;
      display: block;
      pointer-events: none;
    }}
    .cmp-after-wrap {{
      position: absolute;
      inset: 0;
      width: 50%;
      overflow: hidden;
      border-right: 2px solid #ffffff;
      pointer-events: none;
    }}
    .cmp-knob {{
      position: absolute;
      top: 50%;
      left: 50%;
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
    select.clean-sel {{
      background-color: var(--card);
      color: var(--foreground);
      border-color: var(--card-border);
    }}
  </style>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0">
  <div class="py-1 min-w-0">
    <div class="flex items-center justify-between gap-2 pb-1.5 mb-2 border-b border-[var(--card-border)]">
{nav_html}
      <div class="flex items-center gap-1.5 shrink-0 text-xs">
        <button id="zoomBtn" onclick="cycleZoom()" class="px-2 py-0.5 border border-[var(--card-border)] rounded bg-[var(--card)] text-[var(--foreground)] tabular-nums">1×</button>
        <button id="resetBtn" onclick="resetZoom()" class="hidden px-2 py-0.5 border border-[var(--card-border)] rounded text-[var(--muted-foreground)]">Reset</button>
      </div>
    </div>

    <div id="imgStage" class="stage bg-[var(--card)] border border-[var(--card-border)] rounded cursor-zoom-in">
      <img id="mainImg" class="main-img" src="" alt="Review visual" />
    </div>

    <div id="cmpStage" class="stage hidden bg-[var(--card)] border border-[var(--card-border)] rounded">
      <img id="cmpAfter" src="" alt="After" class="absolute inset-0 w-full h-full object-cover pointer-events-none" />
      <div id="cmpWrap" class="cmp-after-wrap">
        <img id="cmpBefore" src="" alt="Before" class="absolute top-0 left-0 h-full object-cover max-w-none pointer-events-none" />
      </div>
      <span id="cmpLblL" class="absolute bottom-2 left-2 px-1.5 py-0.5 text-xs rounded bg-[var(--background)]/85 text-[var(--foreground)] pointer-events-none">Before</span>
      <span id="cmpLblR" class="absolute bottom-2 right-2 px-1.5 py-0.5 text-xs rounded bg-[var(--background)]/85 text-[var(--foreground)] pointer-events-none">After</span>
      <div id="cmpKnob" class="cmp-knob">◂▸</div>
    </div>

    <div class="flex items-center justify-between gap-2 mt-1.5 text-xs text-[var(--muted-foreground)]">
      <span id="cap" class="truncate"></span>
      <span id="hint" class="shrink-0 tabular-nums"></span>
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
    const cmpWrap   = document.getElementById('cmpWrap');
    const cmpKnob   = document.getElementById('cmpKnob');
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

    function syncCmp() {{
      if (cmpStage.clientWidth > 0) cmpBefore.style.width = cmpStage.clientWidth + 'px';
    }}
    function setCmp(pct) {{
      const v = Math.max(4, Math.min(96, pct));
      cmpWrap.style.width = v + '%';
      cmpKnob.style.left = v + '%';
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
      if (item.type === 'cmp') {{
        imgStage.classList.add('hidden');
        cmpStage.classList.remove('hidden');
        zoomBtn.classList.add('hidden');
        resetBtn.classList.add('hidden');
        cmpBefore.src = item.before;
        cmpAfter.src = item.after;
        cmpLblL.textContent = item.beforeLbl || 'Before';
        cmpLblR.textContent = item.afterLbl || 'After';
        hint.textContent = `${{idx + 1}} / ${{ITEMS.length}} · drag divider`;
        setCmp(50);
        requestAnimationFrame(syncCmp);
      }} else {{
        cmpStage.classList.add('hidden');
        imgStage.classList.remove('hidden');
        zoomBtn.classList.remove('hidden');
        mainImg.src = item.src;
        hint.textContent = `${{idx + 1}} / ${{ITEMS.length}} · tap to zoom`;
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

    cmpStage.style.cursor = 'ew-resize';
    cmpStage.addEventListener('pointerdown', (e) => {{
      cmpDrag = true; cmpStage.setPointerCapture(e.pointerId); cmpFromEvent(e);
    }});
    cmpStage.addEventListener('pointermove', (e) => {{ if (cmpDrag) cmpFromEvent(e); }});
    cmpStage.addEventListener('pointerup', () => {{ cmpDrag = false; }});
    cmpStage.addEventListener('pointercancel', () => {{ cmpDrag = false; }});

    window.addEventListener('keydown', (e) => {{
      if (e.key === 'ArrowLeft') step(-1);
      else if (e.key === 'ArrowRight') step(1);
    }});
    window.addEventListener('resize', () => {{ syncCmp(); apply(); }});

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
