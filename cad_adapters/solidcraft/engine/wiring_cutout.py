"""CAD studio cutout extraction and sub-pixel connector pin detection for All-CAD Wiring Diagrams.

Supports VeriMent's Mode B ("Pin-Mapped All-CAD Real-Hardware Visual Style")
in the `wiring-diagram-workbench` skill:
  1. `strip_studio_gradient`: Removes SolidCraft's vertical gray-white-gray studio
     gradient via row-wise perimeter-median BFS floodfill while keeping interior
     white JST housings, silkscreen, and glass 100% opaque.
  2. `detect_dark_pin_centroids`: Extracts sub-pixel normalized (u, v) centroids of
     metal pin squares inside JST/header sockets or wire-entry cavities on Phoenix
     terminal blocks so wires land dead-center on every physical pin.
  3. `detect_2d_pin_grid`: Detects nx × ny multi-row connector grids (2×3 Molex
     Mini-Fit Jr., 2×2 / 3×2 Micro-Fit 3.0, 2×N headers) sorted row-by-row left→right.
  4. `detect_bright_pin_centroids`: Extracts sub-pixel (u, v) centroids of bright
     chrome screws, studs, or brass spades on dark barrier strips (Mean Well LRS,
     M5 PE star bars, IEC C14 rear spades).
  5. `render_pin_verification_grid`: Draws red bullseye crosshairs + optional 0.1
     UV grid over a cutout PNG for mandatory visual verification before wiring.
  6. `to_webp_data_uri`: Packages transparent RGBA cutouts as compact base64 WebP
     data URIs for 100% offline self-contained HTML wiring workbenches.
"""

from __future__ import annotations

import base64
import io
import json
import tempfile
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage


def strip_studio_gradient(
    src_png: str | Path,
    dst_png: str | Path,
    tol: float = 16.0,
    rotate_ccw: int = 0,
    pad: int = 4,
    edge_cols: int = 10,
) -> Tuple[int, int]:
    """Strip SolidCraft's vertical studio backdrop gradient to transparent RGBA.

    Uses a per-row median of the leftmost and rightmost border columns as the local
    background reference, then runs a 4-connected BFS floodfill from the entire
    image perimeter. Interior white housings (JST headers, relay tops, glass) stay
    completely intact because the floodfill stops at the dark B-Rep silhouette edge.
    """
    im = Image.open(src_png).convert("RGBA")
    arr = np.array(im, dtype=np.int16)
    h, w = arr.shape[:2]
    ec = max(2, min(edge_cols, w // 4))

    border_samples = np.concatenate([arr[:, :ec, :3], arr[:, -ec:, :3]], axis=1)
    row_bg = np.median(border_samples, axis=1)  # shape (H, 3)

    diff = np.linalg.norm(arr[:, :, :3] - row_bg[:, None, :], axis=2)
    is_bg_like = diff <= float(tol)

    visited = np.zeros((h, w), dtype=bool)
    q: deque[Tuple[int, int]] = deque()

    def _enqueue(y: int, x: int) -> None:
        if not visited[y, x] and is_bg_like[y, x]:
            visited[y, x] = True
            q.append((y, x))

    for x in range(w):
        _enqueue(0, x)
        _enqueue(h - 1, x)
    for y in range(h):
        _enqueue(y, 0)
        _enqueue(y, w - 1)

    while q:
        cy, cx = q.popleft()
        if cy > 0:
            _enqueue(cy - 1, cx)
        if cy + 1 < h:
            _enqueue(cy + 1, cx)
        if cx > 0:
            _enqueue(cy, cx - 1)
        if cx + 1 < w:
            _enqueue(cy, cx + 1)

    out = arr.astype(np.uint8)
    out[visited, 3] = 0

    ys, xs = np.where(out[:, :, 3] > 0)
    if len(xs) == 0:
        raise ValueError(f"strip_studio_gradient removed all pixels from {src_png} (try lowering tol)")

    y0 = max(0, int(ys.min()) - pad)
    y1 = min(h, int(ys.max()) + 1 + pad)
    x0 = max(0, int(xs.min()) - pad)
    x1 = min(w, int(xs.max()) + 1 + pad)

    cropped = Image.fromarray(out[y0:y1, x0:x1], mode="RGBA")
    if rotate_ccw % 360 != 0:
        cropped = cropped.rotate(rotate_ccw, expand=True)

    dst = Path(dst_png)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cropped.save(dst)
    return cropped.size


def crop_alpha_png(
    src_png: str | Path,
    dst_png: str | Path,
    *,
    rotate_ccw: int = 0,
    pad: int = 4,
    alpha_thresh: int = 8,
) -> Tuple[int, int]:
    """Tightly crop an already-transparent RGBA PNG (e.g. `solidcraft-cli snapshot --transparent`)."""
    im = Image.open(src_png).convert("RGBA")
    arr = np.array(im, dtype=np.uint8)
    h, w = arr.shape[:2]
    ys, xs = np.where(arr[:, :, 3] > int(alpha_thresh))
    if len(xs) == 0:
        raise ValueError(f"crop_alpha_png found no opaque pixels in {src_png} (alpha_thresh={alpha_thresh})")

    y0 = max(0, int(ys.min()) - int(pad))
    y1 = min(h, int(ys.max()) + 1 + int(pad))
    x0 = max(0, int(xs.min()) - int(pad))
    x1 = min(w, int(xs.max()) + 1 + int(pad))
    cropped = Image.fromarray(arr[y0:y1, x0:x1], mode="RGBA")
    if rotate_ccw % 360 != 0:
        cropped = cropped.rotate(rotate_ccw, expand=True)

    dst = Path(dst_png)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cropped.save(dst)
    return cropped.size


def render_transparent_cutout(
    sc_path: str | Path,
    dst_png: str | Path,
    *,
    view: Optional[str] = "top",
    camera: Optional[Dict[str, Any]] = None,
    width: int = 1600,
    height: int = 1200,
    quality: str = "ultra",
    bodies: Optional[Sequence[str]] = None,
    commands: Optional[Sequence[Dict[str, Any]]] = None,
    rotate_ccw: int = 0,
    pad: int = 4,
    fallback_tol: float = 16.0,
    sc_exe: Optional[str] = None,
) -> Tuple[int, int]:
    """Render and tightly crop a transparent CAD studio cutout for Mode-B wiring diagrams.

    Uses SolidCraft 0.68.0+ native `snapshot --transparent` when available (zero backdrop halos
    around white JST housings) and automatically falls back to `strip_studio_gradient` on older builds.
    """
    from . import sc_client as sc

    use_native_alpha = sc.supports_068(sc_exe)
    with tempfile.TemporaryDirectory(prefix="agcad_cutout_") as td:
        raw_png = Path(td) / "raw_cutout.png"
        sc.snapshot_cad(
            sc_path,
            raw_png,
            commands=commands,
            view=None if camera is not None else (view or "top"),
            camera=camera,
            width=width,
            height=height,
            quality=quality,
            bodies=bodies,
            no_grid=True,
            no_axes=True,
            transparent=use_native_alpha,
            sc_exe=sc_exe,
        )
        if use_native_alpha:
            return crop_alpha_png(raw_png, dst_png, rotate_ccw=rotate_ccw, pad=pad)
        return strip_studio_gradient(raw_png, dst_png, tol=fallback_tol, rotate_ccw=rotate_ccw, pad=pad)


def render_unlit_cad_cutout(
    sc_path: str | Path,
    dst_png: str | Path,
    *,
    view: str | Dict[str, Any] = "top",
    scale: Optional[str] = None,
    dpi: int = 300,
    hide_bodies: Optional[Sequence[str]] = None,
    color_groups: Optional[Sequence[Tuple[Sequence[str], str]]] = None,
    pad: int = 12,
    sc_exe: Optional[str] = None,
) -> Tuple[int, int]:
    """Render a crisp B-Rep unshaded-with-edges (`unlit_visible`) cutout via SolidCraft 0.68+.

    Ideal when a pure technical drafting cutout (flat assigned colors + exact black B-Rep edges)
    reads cleaner than a shaded studio render on a white schematic canvas.
    """
    from .manual_renderer import render_brep_step

    res = render_brep_step(
        sc_path,
        dst_png,
        view=view,
        scale=scale,
        dpi=dpi,
        hide_bodies=hide_bodies,
        color_groups=color_groups,
        pad=pad,
        export_svg=False,
        sc_exe=sc_exe,
    )
    return int(res["width"]), int(res["height"])


def detect_dark_pin_centroids(
    png_path: str | Path,
    roi_uv: Sequence[float],
    expected_pins: Optional[int] = None,
    axis: str = "x",
    dark_thresh: int = 95,
    min_area: int = 10,
    max_area: Optional[int] = None,
) -> List[Dict[str, float | int]]:
    """Detect sub-pixel normalized (u, v) centroids of dark pins/cavities inside an ROI.

    Args:
        png_path: Path to cropped transparent RGBA cutout PNG.
        roi_uv: Normalized (u0, v0, u1, v1) region tightly framing the pin row/column
            (excluding outer PCB borders or neighboring headers).
        expected_pins: If set, raises ValueError when detected count != expected_pins.
        axis: Sort direction — "x" (left->right) or "y" (top->bottom).
        dark_thresh: Max per-channel RGB value considered a dark pin square / cavity.
        min_area: Minimum pixel area for a valid pin blob.
        max_area: Optional maximum pixel area to reject large dark housing bands.
    """
    u0, v0, u1, v1 = [float(v) for v in roi_uv]
    arr = np.array(Image.open(png_path).convert("RGBA"))
    h, w = arr.shape[:2]

    x0, x1 = max(0, int(round(u0 * w))), min(w, int(round(u1 * w)))
    y0, y1 = max(0, int(round(v0 * h))), min(h, int(round(v1 * h)))
    roi = arr[y0:y1, x0:x1]

    mask = (
        (roi[:, :, 0] < dark_thresh)
        & (roi[:, :, 1] < dark_thresh)
        & (roi[:, :, 2] < dark_thresh)
        & (roi[:, :, 3] > 200)
    )
    labeled, count = ndimage.label(mask)

    blobs: List[Dict[str, float | int]] = []
    for idx in range(1, count + 1):
        ys, xs = np.where(labeled == idx)
        area = int(len(xs))
        if area < min_area:
            continue
        if max_area is not None and area > max_area:
            continue
        u = float(xs.mean() + x0) / float(w)
        v = float(ys.mean() + y0) / float(h)
        blobs.append({"u": round(u, 5), "v": round(v, 5), "area": area})

    sort_key = "u" if axis.lower() == "x" else "v"
    blobs.sort(key=lambda b: float(b[sort_key]))

    if expected_pins is not None and len(blobs) != expected_pins:
        raise ValueError(
            f"Expected {expected_pins} pins in ROI {roi_uv} of {png_path}, found {len(blobs)}: {blobs}"
        )

    for i, b in enumerate(blobs, start=1):
        b["pin"] = i
    return blobs


def detect_2d_pin_grid(
    png_path: str | Path,
    roi_uv: Sequence[float],
    nx: int,
    ny: int,
    dark_thresh: int = 95,
    min_area: int = 10,
    max_area: Optional[int] = None,
) -> List[Dict[str, float | int]]:
    """Detect an nx x ny multi-row grid of dark pin cavities (e.g. 2x3 Mini-Fit Jr., 2x2 Micro-Fit 3.0).

    Returns nx * ny blobs sorted row-by-row (top -> bottom), left -> right within each row,
    numbered pin=1..(nx*ny) with row/col indices included.
    """
    pts = detect_dark_pin_centroids(
        png_path,
        roi_uv,
        expected_pins=int(nx) * int(ny),
        axis="y",
        dark_thresh=dark_thresh,
        min_area=min_area,
        max_area=max_area,
    )
    ordered: List[Dict[str, float | int]] = []
    for r in range(int(ny)):
        row = sorted(pts[r * int(nx) : (r + 1) * int(nx)], key=lambda b: float(b["u"]))
        for c_idx, b in enumerate(row):
            item = dict(b)
            item["row"] = r + 1
            item["col"] = c_idx + 1
            ordered.append(item)
    for i, b in enumerate(ordered, start=1):
        b["pin"] = i
    return ordered


def detect_bright_pin_centroids(
    png_path: str | Path,
    roi_uv: Sequence[float],
    expected_pins: Optional[int] = None,
    axis: str = "y",
    bright_thresh: int = 185,
    min_area: int = 15,
    max_area: Optional[int] = None,
) -> List[Dict[str, float | int]]:
    """Detect sub-pixel normalized (u, v) centroids of bright chrome screws/studs/spades inside an ROI.

    Useful for Mean Well LRS 9-screw dark barrier strips, brass/chrome M5 PE star bars,
    and bright IEC C14 rear spade holes.
    """
    u0, v0, u1, v1 = [float(v) for v in roi_uv]
    arr = np.array(Image.open(png_path).convert("RGBA"))
    h, w = arr.shape[:2]

    x0, x1 = max(0, int(round(u0 * w))), min(w, int(round(u1 * w)))
    y0, y1 = max(0, int(round(v0 * h))), min(h, int(round(v1 * h)))
    roi = arr[y0:y1, x0:x1]

    mask = (
        (roi[:, :, 0] > bright_thresh)
        & (roi[:, :, 1] > bright_thresh)
        & (roi[:, :, 2] > bright_thresh)
        & (roi[:, :, 3] > 200)
    )
    labeled, count = ndimage.label(mask)

    blobs: List[Dict[str, float | int]] = []
    for idx in range(1, count + 1):
        ys, xs = np.where(labeled == idx)
        area = int(len(xs))
        if area < min_area:
            continue
        if max_area is not None and area > max_area:
            continue
        u = float(xs.mean() + x0) / float(w)
        v = float(ys.mean() + y0) / float(h)
        blobs.append({"u": round(u, 5), "v": round(v, 5), "area": area})

    sort_key = "u" if axis.lower() == "x" else "v"
    blobs.sort(key=lambda b: float(b[sort_key]))

    if expected_pins is not None and len(blobs) != expected_pins:
        raise ValueError(
            f"Expected {expected_pins} bright pins in ROI {roi_uv} of {png_path}, found {len(blobs)}: {blobs}"
        )

    for i, b in enumerate(blobs, start=1):
        b["pin"] = i
    return blobs


def render_pin_verification_grid(
    png_path: str | Path,
    pins_dict: Mapping[str, Tuple[float, float]],
    out_png: str | Path,
    show_uv_grid: bool = True,
) -> Path:
    """Composite cutout onto white and draw red crosshairs + labels for visual QA."""
    im = Image.open(png_path).convert("RGBA")
    w, h = im.size
    canvas = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    canvas.alpha_composite(im)
    draw = ImageDraw.Draw(canvas)

    if show_uv_grid:
        for k in range(1, 10):
            gx = int(w * k / 10)
            gy = int(h * k / 10)
            draw.line([(gx, 0), (gx, h)], fill=(203, 213, 225, 160), width=1)
            draw.line([(0, gy), (w, gy)], fill=(203, 213, 225, 160), width=1)
            draw.text((gx + 2, 2), f".{k}", fill=(100, 116, 139, 255))
            draw.text((2, gy + 2), f".{k}", fill=(100, 116, 139, 255))

    for label, (u, v) in pins_dict.items():
        px, py = float(u) * w, float(v) * h
        draw.ellipse([px - 5, py - 5, px + 5, py + 5], outline=(220, 38, 38, 255), width=2)
        draw.line([(px - 10, py), (px + 10, py)], fill=(220, 38, 38, 255), width=1)
        draw.line([(px, py - 10), (px, py + 10)], fill=(220, 38, 38, 255), width=1)
        draw.text((px + 7, py - 6), str(label), fill=(185, 28, 28, 255))

    dst = Path(out_png)
    dst.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dst)
    return dst


def to_webp_data_uri(
    png_path: str | Path,
    target_width: Optional[int] = 440,
    quality: int = 90,
) -> str:
    """Resize transparent cutout cleanly and encode as an offline WebP data URI."""
    im = Image.open(png_path).convert("RGBA")
    if target_width is not None and im.width > target_width:
        new_h = max(1, int(round(im.height * (target_width / float(im.width)))))
        im = im.resize((int(target_width), new_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    im.save(buf, format="WEBP", quality=int(quality), method=6)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/webp;base64,{b64}"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SolidCraft CAD cutout & sub-pixel pin detector")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_strip = sub.add_parser("strip", help="Strip vertical studio gradient to transparent RGBA")
    p_strip.add_argument("src", help="Input studio render PNG")
    p_strip.add_argument("dst", help="Output transparent RGBA PNG")
    p_strip.add_argument("--tol", type=float, default=16.0)
    p_strip.add_argument("--rotate-ccw", type=int, default=0)
    p_strip.add_argument("--pad", type=int, default=4)

    p_cut = sub.add_parser("cutout", help="Render & tightly crop transparent RGBA CAD cutout (native 0.68+ or fallback)")
    p_cut.add_argument("sc", help="Input SolidCraft .sc design path")
    p_cut.add_argument("dst", help="Output cropped transparent RGBA PNG")
    p_cut.add_argument("--view", default="top")
    p_cut.add_argument("--width", type=int, default=1600)
    p_cut.add_argument("--height", type=int, default=1200)
    p_cut.add_argument("--quality", default="ultra")
    p_cut.add_argument("--bodies", nargs="+", default=None)
    p_cut.add_argument("--rotate-ccw", type=int, default=0)
    p_cut.add_argument("--pad", type=int, default=4)

    p_pins = sub.add_parser("pins", help="Detect dark pin centroids inside normalized ROI")
    p_pins.add_argument("png", help="Transparent RGBA cutout PNG")
    p_pins.add_argument("--roi", nargs=4, type=float, required=True, metavar=("U0", "V0", "U1", "V1"))
    p_pins.add_argument("--expected", type=int, default=None)
    p_pins.add_argument("--axis", choices=["x", "y"], default="x")
    p_pins.add_argument("--thresh", type=int, default=95)
    p_pins.add_argument("--min-area", type=int, default=10)
    p_pins.add_argument("--max-area", type=int, default=None)

    p_grid = sub.add_parser("grid", help="Detect nx x ny multi-row dark pin grid inside normalized ROI")
    p_grid.add_argument("png", help="Transparent RGBA cutout PNG")
    p_grid.add_argument("--roi", nargs=4, type=float, required=True, metavar=("U0", "V0", "U1", "V1"))
    p_grid.add_argument("--nx", type=int, required=True)
    p_grid.add_argument("--ny", type=int, required=True)
    p_grid.add_argument("--thresh", type=int, default=95)
    p_grid.add_argument("--min-area", type=int, default=10)
    p_grid.add_argument("--max-area", type=int, default=None)

    p_bright = sub.add_parser("bright", help="Detect bright chrome screw/stud centroids inside normalized ROI")
    p_bright.add_argument("png", help="Transparent RGBA cutout PNG")
    p_bright.add_argument("--roi", nargs=4, type=float, required=True, metavar=("U0", "V0", "U1", "V1"))
    p_bright.add_argument("--expected", type=int, default=None)
    p_bright.add_argument("--axis", choices=["x", "y"], default="y")
    p_bright.add_argument("--thresh", type=int, default=185)
    p_bright.add_argument("--min-area", type=int, default=15)
    p_bright.add_argument("--max-area", type=int, default=None)

    args = parser.parse_args()
    if args.cmd == "strip":
        w, h = strip_studio_gradient(args.src, args.dst, tol=args.tol, rotate_ccw=args.rotate_ccw, pad=args.pad)
        print(json.dumps({"dst": args.dst, "width": w, "height": h}))
    elif args.cmd == "cutout":
        w, h = render_transparent_cutout(
            args.sc, args.dst,
            view=args.view, width=args.width, height=args.height,
            quality=args.quality, bodies=args.bodies, rotate_ccw=args.rotate_ccw, pad=args.pad,
        )
        print(json.dumps({"dst": args.dst, "width": w, "height": h}))
    elif args.cmd == "pins":
        pins = detect_dark_pin_centroids(
            args.png,
            args.roi,
            expected_pins=args.expected,
            axis=args.axis,
            dark_thresh=args.thresh,
            min_area=args.min_area,
            max_area=args.max_area,
        )
        print(json.dumps(pins, indent=2))
    elif args.cmd == "grid":
        pins = detect_2d_pin_grid(
            args.png,
            args.roi,
            nx=args.nx,
            ny=args.ny,
            dark_thresh=args.thresh,
            min_area=args.min_area,
            max_area=args.max_area,
        )
        print(json.dumps(pins, indent=2))
    elif args.cmd == "bright":
        pins = detect_bright_pin_centroids(
            args.png,
            args.roi,
            expected_pins=args.expected,
            axis=args.axis,
            bright_thresh=args.thresh,
            min_area=args.min_area,
            max_area=args.max_area,
        )
        print(json.dumps(pins, indent=2))
