"""Unit tests for VeriMent Mode B Pin-Mapped All-CAD studio cutout & pin-detection utilities."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from cad_adapters.solidcraft.engine.wiring_cutout import (
    detect_2d_pin_grid,
    detect_bright_pin_centroids,
    detect_dark_pin_centroids,
    render_pin_verification_grid,
    strip_studio_gradient,
    to_webp_data_uri,
)


def _make_synthetic_studio_board(path: Path) -> None:
    """Create a synthetic SolidCraft-style vertical-gradient studio render with:
      - vertical gray->white->gray studio gradient backdrop
      - dark PCB body + white interior 1x4 JST-XH housing (4 dark pin squares)
      - white interior 2x3 Molex Mini-Fit Jr. housing (6 dark pin squares)
      - dark PSU barrier strip with 5 bright chrome screws
    """
    w, h = 400, 300
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    for y in range(h):
        # Vertical linear studio gradient: 205 -> 252 -> 215
        t = abs(y - h * 0.5) / (h * 0.5)
        g = int(round(252 - 42 * t))
        arr[y, :, :] = (g, g, g)

    im = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(im)

    # Dark PCB silhouette (x=40..360, y=30..270)
    draw.rectangle([40, 30, 360, 270], fill=(32, 38, 48), outline=(18, 22, 28), width=2)

    # Interior white 1x4 JST-XH housing (must stay 100% opaque after studio gradient strip!)
    draw.rectangle([60, 50, 180, 90], fill=(248, 246, 240), outline=(40, 44, 52), width=1)
    for i in range(4):
        cx = 75 + i * 30
        draw.rectangle([cx - 5, 64, cx + 5, 76], fill=(16, 18, 22))

    # Interior white 2x3 Mini-Fit Jr. housing (nx=2 cols, ny=3 rows = 6 dark pins)
    draw.rectangle([210, 50, 280, 150], fill=(248, 246, 240), outline=(40, 44, 52), width=1)
    for r in range(3):
        for c in range(2):
            cx = 230 + c * 30
            cy = 70 + r * 30
            draw.rectangle([cx - 5, cy - 5, cx + 5, cy + 5], fill=(16, 18, 22))

    # Dark barrier strip on right with 5 bright chrome screws (x=310..345, y=50..250)
    draw.rectangle([310, 50, 345, 250], fill=(24, 26, 30))
    for k in range(5):
        cy = 70 + k * 40
        draw.ellipse([320, cy - 7, 334, cy + 7], fill=(228, 232, 238))

    im.save(path)


def test_strip_studio_gradient_preserves_interior_white(tmp_path: Path) -> None:
    raw = tmp_path / "raw_board.png"
    clean = tmp_path / "clean_board.png"
    _make_synthetic_studio_board(raw)

    cw, ch = strip_studio_gradient(raw, clean, tol=14.0, pad=4)
    # Cropped tightly around PCB (321 + 8 = 329, 241 + 8 = 249)
    assert 320 <= cw <= 340
    assert 240 <= ch <= 260

    arr = np.array(Image.open(clean).convert("RGBA"))
    # Outer corner pixels must be transparent
    assert arr[0, 0, 3] == 0
    assert arr[-1, -1, 3] == 0
    # Interior white JST housing center must remain 100% opaque
    assert arr[38, 45, 3] == 255


def test_1d_2d_and_bright_pin_detection_and_webp(tmp_path: Path) -> None:
    raw = tmp_path / "raw_board.png"
    clean = tmp_path / "clean_board.png"
    verify = tmp_path / "verify_grid.png"
    _make_synthetic_studio_board(raw)
    strip_studio_gradient(raw, clean, tol=14.0, pad=4)

    # 1. 1D 1x4 JST-XH pins
    pins_1x4 = detect_dark_pin_centroids(
        clean, roi_uv=(0.08, 0.11, 0.42, 0.25), expected_pins=4, axis="x", dark_thresh=80, min_area=40
    )
    assert len(pins_1x4) == 4
    us = [p["u"] for p in pins_1x4]
    assert us == sorted(us)
    assert [p["pin"] for p in pins_1x4] == [1, 2, 3, 4]

    # 2. 2D 2x3 Molex Mini-Fit Jr. grid (both tight ROI and loose ROI filtered via max_area)
    pins_2x3 = detect_2d_pin_grid(
        clean, roi_uv=(0.54, 0.11, 0.73, 0.48), nx=2, ny=3, dark_thresh=80, min_area=40
    )
    assert len(pins_2x3) == 6
    assert [(p["row"], p["col"], p["pin"]) for p in pins_2x3] == [
        (1, 1, 1), (1, 2, 2),
        (2, 1, 3), (2, 2, 4),
        (3, 1, 5), (3, 2, 6),
    ]
    assert pins_2x3[0]["u"] < pins_2x3[1]["u"]
    assert pins_2x3[0]["v"] < pins_2x3[2]["v"] < pins_2x3[4]["v"]
    # Verify max_area rejects outer dark PCB edge strips inside a slightly wider ROI
    pins_2x3_wide = detect_2d_pin_grid(
        clean, roi_uv=(0.52, 0.11, 0.75, 0.50), nx=2, ny=3, dark_thresh=80, min_area=40, max_area=220
    )
    assert [(p["u"], p["v"]) for p in pins_2x3_wide] == [(p["u"], p["v"]) for p in pins_2x3]

    # 3. Bright chrome barrier screws (5 vertical screws)
    screws = detect_bright_pin_centroids(
        clean, roi_uv=(0.82, 0.10, 0.96, 0.92), expected_pins=5, axis="y", bright_thresh=190, min_area=50
    )
    assert len(screws) == 5
    vs = [s["v"] for s in screws]
    assert vs == sorted(vs)

    # 4. Verification grid & offline WebP data URI
    pin_map = {f"J{p['pin']}": (p["u"], p["v"]) for p in pins_1x4}
    out_p = render_pin_verification_grid(clean, pin_map, verify)
    assert out_p.is_file()
    assert Image.open(out_p).size == Image.open(clean).size

    uri = to_webp_data_uri(clean, target_width=200, quality=88)
    assert uri.startswith("data:image/webp;base64,")
    assert len(uri) < 20000
