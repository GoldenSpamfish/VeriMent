"""Deterministic Photo Intake, Burst Clustering, Contact Sheets & Agent Proposal Applier (`inventory_core.ingest`)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import ExifTags, Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

try:
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
    _HEIF_AVAILABLE = True
except Exception:
    _HEIF_AVAILABLE = False

from inventory_core.elevation import approve_item_elevation, enforce_known_cots_guardrail, infer_missing_specs
from inventory_core.part_numbers import assign_part_number
from inventory_core.schema import (
    BBox,
    DesignPolicy,
    ELEVATION_WORTHY_CATEGORIES,
    ElevationStatus,
    FollowUpRequest,
    InventoryItem,
    LocationNode,
    slugify_id,
    utc_now_iso,
)
from inventory_core.store import InventoryStore

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".mkv", ".webm", ".avi"}


def _find_ffmpeg() -> Optional[str]:
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return str(exe)
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _hamming64(a_hex: str, b_hex: str) -> int:
    return (int(a_hex, 16) ^ int(b_hex, 16)).bit_count()


def _laplacian_sharpness(img: Image.Image) -> float:
    try:
        import cv2  # type: ignore
        import numpy as np

        gray = np.asarray(img.convert("L"), dtype=np.uint8)
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())
    except Exception:
        import numpy as np

        arr = np.asarray(img.convert("L"), dtype=np.float64)
        gy = np.diff(arr, axis=0)
        gx = np.diff(arr, axis=1)
        return float(np.var(gx) + np.var(gy))


def _dhash64(img: Image.Image) -> str:
    gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            if px[base + col] > px[base + col + 1]:
                bits |= 1 << (row * 8 + col)
    return f"{bits:016x}"


def _read_exif_timestamp(img: Image.Image, fallback_path: Path) -> datetime:
    try:
        exif = img.getexif()
        if exif:
            rev = {v: k for k, v in ExifTags.TAGS.items()}
            for tag_name in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
                tag_id = rev.get(tag_name)
                if tag_id and tag_id in exif:
                    raw = str(exif[tag_id]).strip()
                    return datetime.strptime(raw, "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except Exception:
        pass
    return datetime.fromtimestamp(fallback_path.stat().st_mtime, tz=timezone.utc)


def _load_font(size: int = 18) -> ImageFont.ImageFont:
    for p in ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _build_contact_sheets(
    store: InventoryStore,
    entries: List[Dict[str, Any]],
    run_dir: Path,
    *,
    cols: int = 3,
    rows: int = 2,
) -> List[str]:
    if not entries:
        return []
    per_sheet = cols * rows
    tile_w, tile_h = 460, 345
    pad = 16
    hdr_h = 34
    font = _load_font(16)
    sheet_paths: List[str] = []

    for s_idx in range(0, len(entries), per_sheet):
        batch = entries[s_idx : s_idx + per_sheet]
        n_rows = (len(batch) + cols - 1) // cols
        canvas_w = pad + cols * (tile_w + pad)
        canvas_h = pad + n_rows * (tile_h + hdr_h + pad)
        canvas = Image.new("RGB", (canvas_w, canvas_h), (246, 246, 247))
        draw = ImageDraw.Draw(canvas)

        for i, ent in enumerate(batch):
            r = i // cols
            c = i % cols
            x0 = pad + c * (tile_w + pad)
            y0 = pad + r * (tile_h + hdr_h + pad)
            photo_abs = store.root / ent["web_photo"]
            with Image.open(photo_abs) as pim:
                thumb = ImageOps.contain(pim.convert("RGB"), (tile_w, tile_h), Image.Resampling.LANCZOS)
            draw.rectangle([x0, y0, x0 + tile_w, y0 + hdr_h + tile_h], fill=(255, 255, 255), outline=(212, 212, 216), width=1)
            tx = x0 + (tile_w - thumb.width) // 2
            ty = y0 + hdr_h + (tile_h - thumb.height) // 2
            canvas.paste(thumb, (tx, ty))
            ts_tag = f" @ {ent['timestamp_label']}" if ent.get("timestamp_label") else ""
            label = f"{ent['code']}{ts_tag}  ({ent['burst_id']})"
            draw.text((x0 + 10, y0 + 7), label, font=font, fill=(17, 17, 19))

        out_p = run_dir / f"contact_sheet_{(s_idx // per_sheet) + 1:02d}.jpg"
        canvas.save(out_p, format="JPEG", quality=85)
        sheet_paths.append(out_p.relative_to(store.root).as_posix())
    return sheet_paths


def ingest_video(
    store: InventoryStore,
    video_path: str | Path,
    *,
    sample_fps: float = 1.0,
    max_keyframes: int = 36,
    attach_followup_id: Optional[str] = None,
    parent_location_id: Optional[str] = None,
    scene_hamming_thresh: int = 10,
    max_window_s: float = 8.0,
) -> Dict[str, Any]:
    """Ingest a narrated workshop walkthrough video: extract SDR sharp keyframes, audio, and contact sheets."""
    ff = _find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg is required for video walkthrough ingestion (install imageio-ffmpeg or ffmpeg on PATH).")

    src = Path(video_path).expanduser().resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Video file not found: {src}")

    probe = subprocess.run(
        [ff, "-i", str(src)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    probe_txt = probe.stderr or ""
    is_hdr = any(tok in probe_txt.lower() for tok in ("bt2020", "arib-std-b67", "smpte2084", "yuv420p10"))
    has_audio = "Audio:" in probe_txt

    ps_cfg = store.manifest.get("photo_storage") or {}
    max_px = int(ps_cfg.get("web_max_px") or 1600)
    jpeg_q = int(ps_cfg.get("web_jpeg_quality") or 82)
    hashes = store.manifest.setdefault("photo_hashes", {})

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    slug = slugify_id(src.stem, "video")
    run_id = f"run_{stamp}_{slug}"
    run_dir = store.root / "runs" / run_id
    tmp_dir = run_dir / "_frames_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    narration_rel: Optional[str] = None
    if has_audio:
        audio_dst = run_dir / "narration.mp3"
        aproc = subprocess.run(
            [ff, "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(audio_dst)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if aproc.returncode == 0 and audio_dst.exists() and audio_dst.stat().st_size > 0:
            narration_rel = audio_dst.relative_to(store.root).as_posix()

    vf_parts = [f"fps={max(0.25, float(sample_fps))}"]
    if is_hdr:
        vf_parts.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
    vf_parts.append(f"scale='min({max_px},iw)':'min({max_px},ih)':force_original_aspect_ratio=decrease")
    vf = ",".join(vf_parts)

    fproc = subprocess.run(
        [ff, "-y", "-i", str(src), "-vf", vf, "-q:v", "3", str(tmp_dir / "f_%05d.jpg")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    if fproc.returncode != 0:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise RuntimeError(f"ffmpeg frame extraction failed for {src.name}: {fproc.stderr[-500:]}")

    cand_files = sorted(tmp_dir.glob("f_*.jpg"))
    candidates: List[Dict[str, Any]] = []
    for idx, cf in enumerate(cand_files):
        t_s = idx / max(0.25, float(sample_fps))
        with Image.open(cf) as im:
            im_rgb = im.convert("RGB")
            candidates.append({
                "path": cf,
                "timestamp_s": round(t_s, 1),
                "dhash": _dhash64(im_rgb),
                "sharpness": _laplacian_sharpness(im_rgb),
                "width": im_rgb.width,
                "height": im_rgb.height,
            })

    # Cluster consecutive visually steady frames into windows, picking the sharpest frame per window
    windows: List[List[Dict[str, Any]]] = []
    for c in candidates:
        if not windows:
            windows.append([c])
            continue
        cur_win = windows[-1]
        anchor = cur_win[0]
        dist = _hamming64(c["dhash"], anchor["dhash"])
        span = c["timestamp_s"] - anchor["timestamp_s"]
        if dist <= scene_hamming_thresh and span < max_window_s:
            cur_win.append(c)
        else:
            windows.append([c])

    selected: List[Dict[str, Any]] = [max(w, key=lambda x: x["sharpness"]) for w in windows]
    if len(selected) > max_keyframes:
        step = len(selected) / float(max_keyframes)
        selected = [selected[int(i * step)] for i in range(max_keyframes)]

    ingested: List[Dict[str, Any]] = []
    web_dir = store.root / "photos" / "web"
    web_dir.mkdir(parents=True, exist_ok=True)

    for idx, sel in enumerate(selected):
        mm = int(sel["timestamp_s"] // 60)
        ss = int(round(sel["timestamp_s"] % 60))
        if ss == 60:
            mm += 1
            ss = 0
        ts_lbl = f"{mm:02d}:{ss:02d}"
        web_dst = web_dir / f"{stamp}_{slug}_{idx:02d}_{mm:02d}m{ss:02d}s.jpg"
        with Image.open(sel["path"]) as im_raw:
            im_rgb = im_raw.convert("RGB")
            im_rgb.save(web_dst, format="JPEG", quality=jpeg_q, optimize=True)
        web_rel = web_dst.relative_to(store.root).as_posix()
        hashes[sel["dhash"]] = web_rel
        ingested.append({
            "code": f"P{idx + 1:02d}",
            "original_name": f"{src.name} @ {ts_lbl}",
            "source_video": str(src),
            "timestamp_s": sel["timestamp_s"],
            "timestamp_label": ts_lbl,
            "sharpness": round(sel["sharpness"], 1),
            "web_photo": web_rel,
            "captured_at": datetime.fromtimestamp(src.stat().st_mtime, tz=timezone.utc).isoformat(),
            "dhash": sel["dhash"],
            "width": sel["width"],
            "height": sel["height"],
            "burst_id": f"vid_{mm:02d}m{ss:02d}s",
            "parent_location_id": parent_location_id,
            "followup_id": attach_followup_id,
        })

    shutil.rmtree(tmp_dir, ignore_errors=True)

    contact_sheets = _build_contact_sheets(store, ingested, run_dir) if ingested else []
    if ingested or narration_rel:
        run_dir.mkdir(parents=True, exist_ok=True)
        queue_doc = {
            "run_id": run_id,
            "kind": "video_walkthrough",
            "source_video": str(src),
            "narration_audio": narration_rel,
            "hdr_tonemapped": is_hdr,
            "candidate_frames_scanned": len(candidates),
            "created_at": utc_now_iso(),
            "status": "pending_classification",
            "photos": ingested,
            "contact_sheets": contact_sheets,
            "attach_followup_id": attach_followup_id,
            "parent_location_id": parent_location_id,
        }
        (run_dir / "intake_queue.json").write_text(json.dumps(queue_doc, indent=2), encoding="utf-8")

    store.save()
    # Defer inbox deletion until AFTER intake_queue.json and store.save() succeed
    if src.parent.resolve() == (store.root / "inbox").resolve():
        src.unlink(missing_ok=True)
    return {
        "run_id": run_id,
        "kind": "video_walkthrough",
        "source_video": str(src),
        "narration_audio": narration_rel,
        "hdr_tonemapped": is_hdr,
        "candidate_frames_scanned": len(candidates),
        "ingested_count": len(ingested),
        "photos": ingested,
        "contact_sheets": contact_sheets,
    }


def ingest_photos(
    store: InventoryStore,
    photo_paths: Optional[Sequence[str | Path]] = None,
    *,
    attach_followup_id: Optional[str] = None,
    parent_location_id: Optional[str] = None,
    burst_gap_s: float = 45.0,
) -> Dict[str, Any]:
    """Ingest raw photos (and/or walkthrough videos) from paths or `inbox/`, dedup, compress, cluster bursts, and queue."""
    sources: List[Path] = []
    video_sources: List[Path] = []
    if photo_paths:
        for p in photo_paths:
            pp = Path(p).expanduser().resolve()
            if pp.is_dir():
                for c in sorted(pp.iterdir()):
                    if c.is_file():
                        if c.suffix.lower() in IMAGE_EXTS:
                            sources.append(c)
                        elif c.suffix.lower() in VIDEO_EXTS:
                            video_sources.append(c)
            elif pp.is_file():
                if pp.suffix.lower() in IMAGE_EXTS:
                    sources.append(pp)
                elif pp.suffix.lower() in VIDEO_EXTS:
                    video_sources.append(pp)
    else:
        inbox = store.root / "inbox"
        if inbox.exists():
            for c in sorted(inbox.iterdir()):
                if c.is_file():
                    if c.suffix.lower() in IMAGE_EXTS:
                        sources.append(c)
                    elif c.suffix.lower() in VIDEO_EXTS:
                        video_sources.append(c)

    video_runs: List[Dict[str, Any]] = [
        ingest_video(
            store,
            vp,
            attach_followup_id=attach_followup_id,
            parent_location_id=parent_location_id,
        )
        for vp in video_sources
    ]

    if not sources and len(video_runs) == 1:
        vr = dict(video_runs[0])
        vr.setdefault("skipped_duplicates", [])
        vr["video_runs"] = video_runs
        return vr

    hashes = store.manifest.setdefault("photo_hashes", {})
    ps_cfg = store.manifest.get("photo_storage") or {}
    max_px = int(ps_cfg.get("web_max_px") or 1600)
    jpeg_q = int(ps_cfg.get("web_jpeg_quality") or 82)

    ingested: List[Dict[str, Any]] = []
    skipped_duplicates: List[str] = []
    skipped_corrupt: List[Dict[str, str]] = []
    inbox_to_unlink: List[Path] = []
    inbox_dir = (store.root / "inbox").resolve()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    def _is_near_duplicate(cand_hash: str) -> bool:
        if cand_hash in hashes:
            return True
        for existing_h in hashes:
            try:
                if len(existing_h) == 16 and _hamming64(cand_hash, existing_h) <= 2:
                    return True
            except ValueError:
                continue
        return False

    for idx, src in enumerate(sources):
        if src.suffix.lower() in (".heic", ".heif") and not _HEIF_AVAILABLE:
            skipped_corrupt.append({
                "file": src.name,
                "reason": "HEIC/HEIF image requires optional `pillow-heif` package (`pip install pillow-heif`) or JPEG conversion.",
            })
            continue
        try:
            with Image.open(src) as im_raw:
                ts = _read_exif_timestamp(im_raw, src)
                im_t = ImageOps.exif_transpose(im_raw).convert("RGB")
                dhash = _dhash64(im_t)

                if _is_near_duplicate(dhash) and not attach_followup_id:
                    skipped_duplicates.append(src.name)
                    continue

                slug = slugify_id(src.stem, "photo")
                orig_dst = store.root / "photos" / "originals" / f"{stamp}_{idx:02d}_{slug}{src.suffix.lower()}"
                web_dst = store.root / "photos" / "web" / f"{stamp}_{idx:02d}_{slug}.jpg"
                orig_dst.parent.mkdir(parents=True, exist_ok=True)
                web_dst.parent.mkdir(parents=True, exist_ok=True)
                if src.resolve() != orig_dst.resolve():
                    shutil.copy2(src, orig_dst)

                web_im = im_t.copy()
                web_im.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
                web_im.save(web_dst, format="JPEG", quality=jpeg_q, optimize=True)

                web_rel = web_dst.relative_to(store.root).as_posix()
                orig_rel = orig_dst.relative_to(store.root).as_posix()
                hashes[dhash] = web_rel

                ingested.append({
                    "code": f"P{len(ingested) + 1:02d}",
                    "original_name": src.name,
                    "original_photo": orig_rel,
                    "web_photo": web_rel,
                    "captured_at": ts.isoformat(),
                    "_ts_epoch": ts.timestamp(),
                    "dhash": dhash,
                    "width": web_im.width,
                    "height": web_im.height,
                    "parent_location_id": parent_location_id,
                    "followup_id": attach_followup_id,
                })

                if src.parent.resolve() == inbox_dir:
                    inbox_to_unlink.append(src)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            skipped_corrupt.append({"file": src.name, "reason": f"Unreadable image: {exc}"})
            continue

    # Sort by capture timestamp and group EXIF bursts
    ingested.sort(key=lambda e: e["_ts_epoch"])
    burst_idx = 0
    prev_ts: Optional[float] = None
    for i, ent in enumerate(ingested):
        ent["code"] = f"P{i + 1:02d}"
        if prev_ts is None or (ent["_ts_epoch"] - prev_ts) > burst_gap_s:
            burst_idx += 1
        ent["burst_id"] = f"burst_{burst_idx:02d}"
        prev_ts = ent["_ts_epoch"]
        ent.pop("_ts_epoch", None)

    run_id = f"run_{stamp}_{len(ingested)}"
    run_dir = store.root / "runs" / run_id
    contact_sheets: List[str] = []
    if ingested:
        run_dir.mkdir(parents=True, exist_ok=True)
        contact_sheets = _build_contact_sheets(store, ingested, run_dir)
        queue_doc = {
            "run_id": run_id,
            "created_at": utc_now_iso(),
            "status": "pending_classification",
            "photos": ingested,
            "contact_sheets": contact_sheets,
            "attach_followup_id": attach_followup_id,
            "parent_location_id": parent_location_id,
        }
        (run_dir / "intake_queue.json").write_text(json.dumps(queue_doc, indent=2), encoding="utf-8")

    # Auto-attach ALL ingested photos to follow-up / elevation target when requested
    if attach_followup_id and ingested:
        fu = store.followups.get(attach_followup_id)
        if fu is not None:
            for ent in ingested:
                new_rel = ent["web_photo"]
                if new_rel not in fu.attached_photos:
                    fu.attached_photos.append(new_rel)
                if fu.target_item_id and fu.target_item_id in store.items:
                    it = store.items[fu.target_item_id]
                    if new_rel not in it.verification_photos:
                        it.verification_photos.append(new_rel)
                    it.elevation_status = ElevationStatus.PHOTO_SUBMITTED.value
            fu.status = "photo_attached"

    store.save()
    # Defer inbox deletion until AFTER intake_queue.json and store.save() succeed
    for consumed in inbox_to_unlink:
        consumed.unlink(missing_ok=True)

    return {
        "run_id": run_id if ingested else (video_runs[0]["run_id"] if video_runs else None),
        "ingested_count": len(ingested) + sum(v["ingested_count"] for v in video_runs),
        "skipped_duplicates": skipped_duplicates,
        "skipped_corrupt": skipped_corrupt,
        "photos": ingested,
        "contact_sheets": contact_sheets,
        "video_runs": video_runs,
        "attach_followup_id": attach_followup_id,
    }


def list_pending_work(store: InventoryStore) -> Dict[str, Any]:
    """Summarize unprocessed photo intake runs, open follow-ups, and submitted elevation photos."""
    runs: List[Dict[str, Any]] = []
    runs_dir = store.root / "runs"
    if runs_dir.exists():
        for qf in sorted(runs_dir.glob("*/intake_queue.json")):
            try:
                q = json.loads(qf.read_text(encoding="utf-8"))
                if q.get("status") != "classified":
                    runs.append(q)
            except Exception:
                pass

    open_followups = [f.to_dict() for f in store.followups.values() if f.status in ("open", "photo_attached")]
    submitted_elevations = [
        it.to_dict() for it in store.items.values()
        if it.elevation_status == ElevationStatus.PHOTO_SUBMITTED.value
    ]
    return {
        "pending_runs": runs,
        "open_followups": open_followups,
        "submitted_elevations": submitted_elevations,
    }


def apply_classification_proposal(
    store: InventoryStore,
    proposal: Dict[str, Any] | str | Path,
) -> Dict[str, Any]:
    """Validate and apply an agent-generated JSON classification proposal."""
    if isinstance(proposal, (str, Path)):
        p = Path(proposal)
        data = json.loads(p.read_text(encoding="utf-8"))
    else:
        data = dict(proposal)

    locs_added = 0
    items_added = 0
    safety_downgrades: List[str] = []
    followups_added = 0
    elevations_applied = 0

    for raw_loc in data.get("locations") or []:
        loc = LocationNode.from_dict(raw_loc)
        store.locations[loc.id] = loc
        locs_added += 1

    for raw_item in data.get("items") or []:
        item = InventoryItem.from_dict(raw_item)
        # Hard anti-scrap guardrail: never allow unverified motors/bearings/electronics into known_cots
        if enforce_known_cots_guardrail(item):
            safety_downgrades.append(item.id)

        assign_part_number(store, item, overwrite=False)
        store.items[item.id] = item
        items_added += 1

    for raw_fu in data.get("followups") or []:
        fu = FollowUpRequest.from_dict(raw_fu)
        store.followups[fu.id] = fu
        followups_added += 1

    for raw_el in data.get("elevations") or []:
        iid = str(raw_el.get("item_id") or "")
        mpn = str(raw_el.get("mpn") or "")
        if iid in store.items and mpn:
            approve_item_elevation(
                store,
                iid,
                mpn=mpn,
                manufacturer=str(raw_el.get("manufacturer") or ""),
                datasheet_url=str(raw_el.get("datasheet_url") or ""),
                key_specs=raw_el.get("key_specs") or None,
                name=raw_el.get("name") or None,
            )
            elevations_applied += 1

    run_id = data.get("run_id")
    if run_id:
        qf = store.root / "runs" / str(run_id) / "intake_queue.json"
        if qf.exists():
            q = json.loads(qf.read_text(encoding="utf-8"))
            q["status"] = "classified"
            q["classified_at"] = utc_now_iso()
            qf.write_text(json.dumps(q, indent=2), encoding="utf-8")

    store.save()
    return {
        "locations_upserted": locs_added,
        "items_upserted": items_added,
        "safety_downgrades_to_prototype_only": safety_downgrades,
        "followups_upserted": followups_added,
        "elevations_applied": elevations_applied,
    }
