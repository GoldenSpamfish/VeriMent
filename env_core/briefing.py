"""Lightweight Static Mobile Briefing Generator (`env_core.briefing`).

Generates host-neutral, phone-friendly 4-line Markdown briefings + compact cropped
WebP/PNG images (`<= 1000 px` wide) inside `<live_dir>/briefs/` so Antigravity,
Claude Code Remote Control, and Codex all render identical zero-bloat decision briefs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import secrets
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

from PIL import Image

from env_core.live_viewer import _atomic_write_json, _sanitize_id, resolve_project_live_dir
from env_core.review_widget import compute_row_gradient_crop


BRIEFING_SCHEMA = "veriment.briefing.v1"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_line(text: Any, max_len: int = 240) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


def _normalize_options(options: Sequence[str | Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for idx, opt in enumerate(options or [], start=1):
        if isinstance(opt, dict):
            lbl = _clean_line(opt.get("label") or opt.get("title") or opt.get("id") or f"Option {idx}", 80)
            oid = str(opt.get("id") or f"opt_{idx}")
            rec = bool(opt.get("recommended", False))
            out.append({"index": idx, "id": oid, "label": lbl, "recommended": rec})
        else:
            lbl = _clean_line(opt, 80)
            if lbl:
                out.append({"index": idx, "id": f"opt_{idx}", "label": lbl, "recommended": False})
    return out


def _attach_scene_fragment(url: Optional[str], scene_id: Optional[str]) -> Optional[str]:
    if not url:
        return None
    u = str(url).strip()
    if not u:
        return None
    if not scene_id:
        return u
    parts = urlsplit(u)
    if parts.fragment:
        return u
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, f"scene={_sanitize_id(scene_id, 'scene')}"))


def _compress_brief_image(
    src_path: Path,
    out_stem: Path,
    *,
    max_width: int = 1000,
    quality: int = 84,
    auto_crop: bool = True,
) -> Optional[Dict[str, Any]]:
    """Crop & resize an image to `<= max_width` and write crisp WebP (with PNG fallback)."""
    if not src_path.is_file():
        return None
    with Image.open(src_path) as raw_im:
        im = raw_im.convert("RGB")
        orig_w, orig_h = im.size
        cropped = False
        if auto_crop and min(orig_w, orig_h) >= 64:
            try:
                box = compute_row_gradient_crop(src_path)
                bw = box[2] - box[0]
                bh = box[3] - box[1]
                if bw >= max(32, int(0.15 * orig_w)) and bh >= max(32, int(0.15 * orig_h)):
                    if box != (0, 0, orig_w, orig_h):
                        im = im.crop(box)
                        cropped = True
            except Exception:
                pass

        if max_width > 0 and im.width > max_width:
            new_h = max(1, int(round(im.height * (max_width / float(im.width)))))
            im = im.resize((max_width, new_h), Image.Resampling.LANCZOS)

        out_webp = out_stem.with_suffix(".webp")
        fmt = "WEBP"
        out_path = out_webp
        try:
            im.save(out_webp, format="WEBP", quality=int(quality), method=6)
        except Exception:
            out_path = out_stem.with_suffix(".png")
            fmt = "PNG"
            im.save(out_path, format="PNG", optimize=True)

        return {
            "path": str(out_path.resolve()),
            "filename": out_path.name,
            "source_path": str(src_path.resolve()),
            "width": int(im.width),
            "height": int(im.height),
            "orig_width": int(orig_w),
            "orig_height": int(orig_h),
            "cropped": cropped,
            "format": fmt,
            "size_bytes": int(out_path.stat().st_size),
        }


def format_briefing_markdown(
    *,
    title: str,
    delta_lines: Sequence[str],
    options: Sequence[Dict[str, Any]],
    scene_id: Optional[str] = None,
    workbench_url: Optional[str] = None,
    images: Sequence[Dict[str, Any]] = (),
    brief_id: str = "",
) -> str:
    """Emit a strict 4-line host-neutral Markdown briefing for desktop & mobile chat."""
    # Line 1: Title + optional active 3D scene tag
    clean_title = _clean_line(title or "VeriMent Update", 110)
    line1 = f"**{clean_title}**" + (f" · 3D: `{scene_id}`" if scene_id else "")

    # Line 2: Compact deltas
    clean_deltas = [_clean_line(d, 90) for d in (delta_lines or []) if _clean_line(d, 90)]
    if clean_deltas:
        line2 = "Δ: " + " · ".join(clean_deltas[:4])
    else:
        line2 = "Δ: Design update ready for review"

    # Line 3: Compact numbered decision options
    if options:
        opt_bits = [
            f"**{o['index']})** {o['label']}" + (" *(Rec)*" if o.get("recommended") else "")
            for o in options[:5]
        ]
        line3 = "Decide: " + " · ".join(opt_bits)
    else:
        line3 = "Decide: Reply with adjustments or approve to continue"

    # Line 4: Workbench URL and/or saved brief image summary
    parts4: List[str] = []
    if workbench_url:
        parts4.append(f"Workbench: {workbench_url}")
    if images:
        names = ", ".join(f"`{img['filename']}`" for img in images)
        parts4.append(f"Visuals ({len(images)}): {names}")
    if not parts4:
        parts4.append(f"Brief: `{brief_id or 'latest'}`")
    line4 = " · ".join(parts4)

    return "\n".join([line1, line2, line3, line4])


def build_static_briefing(
    project_root: str | Path,
    *,
    title: str,
    delta_lines: Sequence[str],
    options: Sequence[str | Dict[str, Any]],
    image_paths: Sequence[str | Path] = (),
    scene_id: Optional[str] = None,
    workbench_url: Optional[str] = None,
    max_width: int = 1000,
    quality: int = 84,
    max_images: int = 2,
    auto_crop: bool = True,
) -> Dict[str, Any]:
    """Build a lightweight 4-line mobile briefing + cropped WebP/PNG images in `<live_dir>/briefs/`.

    Returns the compact JSON manifest dict (including `"markdown"`, `"images"`, and `"manifest_path"`).
    """
    root = Path(project_root).expanduser().resolve()
    live_dir = resolve_project_live_dir(root)
    briefs_dir = live_dir / "briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(title or "brief").lower()).strip("_")[:28] or "brief"
    brief_id = f"{stamp}_{slug}_{secrets.token_hex(3)}"

    processed_images: List[Dict[str, Any]] = []
    limit = max(0, int(max_images))
    for raw_p in (image_paths or []):
        if len(processed_images) >= limit:
            break
        src_p = Path(raw_p).expanduser()
        if not src_p.is_absolute():
            cand = (root / src_p).resolve()
            src_p = cand if cand.is_file() else src_p.resolve()
        else:
            src_p = src_p.resolve()
        if not src_p.is_file():
            continue
        out_stem = briefs_dir / f"{brief_id}_img{len(processed_images) + 1}"
        info = _compress_brief_image(
            src_p,
            out_stem,
            max_width=int(max_width),
            quality=int(quality),
            auto_crop=auto_crop,
        )
        if info is not None:
            info["rel_to_live"] = f"briefs/{info['filename']}"
            processed_images.append(info)

    norm_opts = _normalize_options(options)
    norm_deltas = [_clean_line(d, 140) for d in (delta_lines or []) if _clean_line(d, 140)]
    clean_scene = _sanitize_id(scene_id, "") if scene_id else None
    eff_url = _attach_scene_fragment(workbench_url, clean_scene)

    markdown = format_briefing_markdown(
        title=title,
        delta_lines=norm_deltas,
        options=norm_opts,
        scene_id=clean_scene,
        workbench_url=eff_url,
        images=processed_images,
        brief_id=brief_id,
    )

    manifest_path = briefs_dir / f"{brief_id}.json"
    manifest: Dict[str, Any] = {
        "schema": BRIEFING_SCHEMA,
        "brief_id": brief_id,
        "created_at_utc": _utc_now_iso(),
        "project_root": str(root),
        "live_dir": str(live_dir),
        "title": _clean_line(title, 160),
        "delta_lines": norm_deltas,
        "options": norm_opts,
        "scene_id": clean_scene,
        "workbench_url": eff_url,
        "images": processed_images,
        "markdown": markdown,
        "manifest_path": str(manifest_path),
    }

    _atomic_write_json(manifest_path, manifest)
    _atomic_write_json(briefs_dir / "latest.json", manifest)
    return manifest
