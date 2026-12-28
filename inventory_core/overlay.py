"""Deterministic Visual Overlay & Locator Breadcrumb Renderer (`inventory_core.overlay`).

Uses a calm monochrome frame + single focal orange (#d95a11) target highlight box
so engineers instantly spot which shelf, drawer, bin, or part inside a photo is targeted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

from inventory_core.schema import BBox, slugify_id
from inventory_core.store import InventoryStore

FOCAL_ORANGE = (217, 90, 17, 255)
INK_DARK = (17, 17, 19, 255)
PAPER_WHITE = (255, 255, 255, 255)
BG_LIGHT = (246, 246, 247, 255)
BORDER_GRAY = (212, 212, 216, 255)
MUTED_GRAY = (92, 92, 102, 255)


def _load_font(size: int = 16) -> ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        p = Path(path)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _render_annotated_image(
    photo_path: str | Path,
    boxes: Sequence[Dict[str, Any]],
    *,
    title: str = "",
    subtitle: str = "",
    dim_background: bool = True,
) -> Image.Image:
    """Draw normalized highlight boxes (`bbox`, `label`, `focal`) onto a photo and return a PIL Image."""
    src = Path(photo_path)
    with Image.open(src) as im_raw:
        im = ImageOps.exif_transpose(im_raw).convert("RGBA")

    w, h = im.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    focal_boxes = [b for b in boxes if b.get("focal", True) and b.get("bbox") is not None]
    if dim_background and focal_boxes:
        scrim = Image.new("RGBA", (w, h), (17, 17, 19, 90))
        mask = Image.new("L", (w, h), 255)
        mdraw = ImageDraw.Draw(mask)
        for b in focal_boxes:
            bb = BBox.from_any(b["bbox"])
            if bb is not None:
                x0, y0, x1, y1 = bb.to_pixels(w, h)
                mdraw.rounded_rectangle([x0, y0, x1, y1], radius=8, fill=0)
        scrim.putalpha(mask.point(lambda p: int(p * 0.38)))
        im = Image.alpha_composite(im, scrim)

    font_lbl = _load_font(max(14, int(min(w, h) * 0.024)))
    stroke = max(3, int(round(min(w, h) * 0.005)))

    for b in boxes:
        bb = BBox.from_any(b.get("bbox"))
        if bb is None:
            continue
        x0, y0, x1, y1 = bb.to_pixels(w, h)
        is_focal = bool(b.get("focal", True))
        color = FOCAL_ORANGE if is_focal else (255, 255, 255, 210)
        if is_focal:
            draw.rounded_rectangle(
                [max(0, x0 - 2), max(0, y0 - 2), min(w - 1, x1 + 2), min(h - 1, y1 + 2)],
                radius=10,
                outline=(255, 255, 255, 235),
                width=stroke + 2,
            )
        draw.rounded_rectangle([x0, y0, x1, y1], radius=8, outline=color, width=stroke)

        lbl = str(b.get("label") or "").strip()
        if lbl:
            tb = draw.textbbox((0, 0), lbl, font=font_lbl)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            pad_x, pad_y = 10, 5
            lx0 = max(4, min(w - tw - 2 * pad_x - 4, x0))
            ly0 = y0 - th - 2 * pad_y - 6
            if ly0 < 4:
                ly0 = min(h - th - 2 * pad_y - 4, y0 + 6)
            pill_bg = FOCAL_ORANGE if is_focal else INK_DARK
            draw.rounded_rectangle(
                [lx0, ly0, lx0 + tw + 2 * pad_x, ly0 + th + 2 * pad_y],
                radius=6,
                fill=pill_bg,
            )
            draw.text((lx0 + pad_x, ly0 + pad_y - 1), lbl, font=font_lbl, fill=PAPER_WHITE)

    annotated = Image.alpha_composite(im, overlay).convert("RGB")

    if title or subtitle:
        header_h = 58 if subtitle else 40
        canvas = Image.new("RGB", (w, h + header_h), PAPER_WHITE)
        cdraw = ImageDraw.Draw(canvas)
        f_title = _load_font(17)
        f_sub = _load_font(13)
        if title:
            cdraw.text((16, 10), title, font=f_title, fill=INK_DARK)
        if subtitle:
            cdraw.text((16, 33), subtitle, font=f_sub, fill=MUTED_GRAY)
        cdraw.line([(0, header_h - 1), (w, header_h - 1)], fill=BORDER_GRAY, width=1)
        canvas.paste(annotated, (0, header_h))
        annotated = canvas

    return annotated


def render_annotated_photo(
    photo_path: str | Path,
    boxes: Sequence[Dict[str, Any]],
    *,
    title: str = "",
    subtitle: str = "",
    out_path: Optional[str | Path] = None,
    dim_background: bool = True,
) -> Path:
    """Draw normalized highlight boxes (`bbox`, `label`, `focal`) onto a photo and save PNG."""
    src = Path(photo_path)
    annotated = _render_annotated_image(
        src,
        boxes,
        title=title,
        subtitle=subtitle,
        dim_background=dim_background,
    )
    dest = Path(out_path) if out_path else src.with_name(f"{src.stem}_annotated.png")
    dest.parent.mkdir(parents=True, exist_ok=True)
    annotated.save(dest, format="PNG")
    return dest


def render_locator_breadcrumb(
    store: InventoryStore,
    item_id: str,
    *,
    out_path: Optional[str | Path] = None,
) -> Path:
    """Render a multi-step visual locator strip (Room/Shelf -> Drawer -> Item)."""
    item = store.items.get(item_id)
    if item is None:
        raise KeyError(f"Unknown inventory item '{item_id}'.")

    chain = store.get_location_chain(item.location_id)
    steps: List[Tuple[str, str, Path, Optional[BBox]]] = []

    # Each container step points inside its parent's photo via parent_bbox
    for idx, node in enumerate(chain):
        p_path = store.resolve_photo(node.parent_photo)
        if p_path is None and idx > 0:
            p_path = store.resolve_photo(chain[idx - 1].overview_photo)
        if p_path is not None and node.parent_bbox is not None:
            steps.append((f"Step {len(steps) + 1}: {node.name}", node.kind.replace("_", " "), p_path, node.parent_bbox))

    # Leaf item inside drawer/bin photo
    item_photo = store.resolve_photo(item.photo)
    if item_photo is None and chain:
        item_photo = store.resolve_photo(chain[-1].overview_photo)
    if item_photo is not None:
        steps.append((f"Step {len(steps) + 1}: {item.name}", store.format_location_path(item.location_id), item_photo, item.bbox))

    dest = Path(out_path) if out_path else (store.root / "overlays" / f"locate_{slugify_id(item.id, 'item')}.png")
    dest.parent.mkdir(parents=True, exist_ok=True)

    panel_w, panel_h = 520, 390
    if not steps:
        # Clean monochrome card fallback when no photo exists yet
        card = Image.new("RGB", (680, 180), PAPER_WHITE)
        d = ImageDraw.Draw(card)
        d.text((24, 24), f"Locator: {item.name}", font=_load_font(20), fill=INK_DARK)
        d.text((24, 64), f"Location: {store.format_location_path(item.location_id)}", font=_load_font(15), fill=MUTED_GRAY)
        d.text((24, 98), "No container or part photos linked yet.", font=_load_font(14), fill=MUTED_GRAY)
        card.save(dest, format="PNG")
        return dest

    rendered_panels: List[Image.Image] = []
    for step_title, step_sub, p_path, bbox in steps:
        boxes = [{"bbox": bbox.to_dict(), "label": step_title.split(": ", 1)[-1], "focal": True}] if bbox else []
        pim_copy = _render_annotated_image(p_path, boxes, title=step_title, subtitle=step_sub)
        pim_copy.thumbnail((panel_w, panel_h), Image.Resampling.LANCZOS)
        rendered_panels.append(pim_copy)

    gap = 18
    pad = 20
    top_banner = 62
    total_w = pad * 2 + sum(p.width for p in rendered_panels) + gap * (len(rendered_panels) - 1)
    max_h = max(p.height for p in rendered_panels)
    total_h = top_banner + max_h + pad

    sheet = Image.new("RGB", (total_w, total_h), BG_LIGHT)
    sdraw = ImageDraw.Draw(sheet)
    sdraw.rectangle([0, 0, total_w, top_banner], fill=PAPER_WHITE)
    sdraw.line([(0, top_banner - 1), (total_w, top_banner - 1)], fill=BORDER_GRAY, width=1)
    pn_suffix = f"  [{item.part_number}]" if item.part_number else ""
    sdraw.text((pad, 11), f"Locate: {item.name}{pn_suffix}", font=_load_font(18), fill=INK_DARK)
    sdraw.text(
        (pad, 35),
        f"Path: {store.format_location_path(item.location_id)}  |  Tier: {item.design_policy}",
        font=_load_font(13),
        fill=MUTED_GRAY,
    )

    x_cur = pad
    for idx, pnl in enumerate(rendered_panels):
        y_off = top_banner + 10
        sheet.paste(pnl, (x_cur, y_off))
        sdraw.rectangle([x_cur, y_off, x_cur + pnl.width - 1, y_off + pnl.height - 1], outline=BORDER_GRAY, width=1)
        x_cur += pnl.width + gap

    sheet.save(dest, format="PNG")
    return dest


def render_elevation_overlay(
    store: InventoryStore,
    item_id: str,
    prompt_text: str,
    *,
    out_path: Optional[str | Path] = None,
) -> Path:
    """Render highlighted drawer photo instructing the user which exact item to hold up and photograph."""
    item = store.items.get(item_id)
    if item is None:
        raise KeyError(f"Unknown inventory item '{item_id}'.")

    dest = Path(out_path) if out_path else (store.root / "overlays" / f"elevate_{slugify_id(item.id, 'item')}.png")
    dest.parent.mkdir(parents=True, exist_ok=True)
    photo_p = store.resolve_photo(item.photo)
    if photo_p is None and item.location_id and item.location_id in store.locations:
        photo_p = store.resolve_photo(store.locations[item.location_id].overview_photo)

    if photo_p is None:
        card = Image.new("RGB", (720, 180), PAPER_WHITE)
        d = ImageDraw.Draw(card)
        d.text((24, 24), f"Confirm Part Specs: {item.name}", font=_load_font(19), fill=INK_DARK)
        d.text((24, 62), f"Location: {store.format_location_path(item.location_id)}", font=_load_font(14), fill=MUTED_GRAY)
        d.text((24, 96), prompt_text[:95], font=_load_font(14), fill=INK_DARK)
        card.save(dest, format="PNG")
        return dest

    boxes = [{"bbox": item.bbox.to_dict(), "label": f"Hold up: {item.name}", "focal": True}] if item.bbox else []
    return render_annotated_photo(
        photo_p,
        boxes,
        title=f"Identify for Known COTS: {item.name}",
        subtitle=prompt_text,
        out_path=dest,
    )
