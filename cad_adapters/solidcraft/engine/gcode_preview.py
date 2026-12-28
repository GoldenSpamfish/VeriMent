"""Pure-NumPy + PIL per-pixel Z-buffered 3D G-code slicer preview renderer.

Zero extra binary/geometry dependencies: parses sliced Bambu / Marlin / Klipper
G-code (`.gcode` or `Metadata/plate_<idx>.gcode` inside `.gcode.3mf`) directly,
classifies extruded paths (`Outer wall`, `Overhang/Bridge`, `Support base`,
`Support interface`, `Prime tower`), and rasterizes a Phong-lit depth-buffered
orthographic 3D preview PNG for automated or human pre-print verification.
"""

from __future__ import annotations

import math
import pathlib
import re
import time
import zipfile
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image, ImageDraw, ImageFont


CAT_OUTER_WALL = 0
CAT_OVERHANG_BRIDGE = 1
CAT_SUPPORT_BASE = 2
CAT_SUPPORT_INTERFACE = 3
CAT_PRIME_TOWER = 4

CATEGORY_META: Tuple[Tuple[int, str, str, Tuple[int, int, int]], ...] = (
    (CAT_OUTER_WALL, "outer_wall", "Outer Wall / Top", (203, 213, 225)),
    (CAT_OVERHANG_BRIDGE, "overhang_bridge", "Overhang / Bridge", (245, 158, 11)),
    (CAT_SUPPORT_BASE, "support_base", "Support Base", (34, 197, 94)),
    (CAT_SUPPORT_INTERFACE, "support_interface", "Support Interface", (6, 182, 212)),
    (CAT_PRIME_TOWER, "prime_tower", "Prime Tower", (100, 116, 139)),
)

_CAT_PALETTE = np.array([m[3] for m in CATEGORY_META], dtype=np.float32)

_COORD_RE = re.compile(r"([XYZEFIJR])([-+]?(?:\d+\.?\d*|\.\d+))")
_MOTION_RE = re.compile(r"^(G0|G1|G2|G3)\b")
_M620_RE = re.compile(r"^M620\s+S(\d+)")
_TOOL_RE = re.compile(r"^T(\d+)\b")


def _tessellate_xy_arc(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    cw: bool,
    i_off: Optional[float] = None,
    j_off: Optional[float] = None,
    r_val: Optional[float] = None,
) -> List[Tuple[float, float, float]]:
    """Tessellate a G2 (CW) or G3 (CCW) XY-plane arc into 3D polyline vertices (including start & end)."""
    cx: Optional[float] = None
    cy: Optional[float] = None
    radius = 0.0
    if i_off is not None or j_off is not None:
        cx = x0 + float(i_off or 0.0)
        cy = y0 + float(j_off or 0.0)
        radius = math.hypot(x0 - cx, y0 - cy)
    elif r_val is not None and abs(r_val) > 1e-9:
        dx = x1 - x0
        dy = y1 - y0
        chord = math.hypot(dx, dy)
        radius = abs(r_val)
        if chord > 1e-9 and 2.0 * radius >= chord - 1e-6:
            h = math.sqrt(max(0.0, radius * radius - 0.25 * chord * chord))
            mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            ux, uy = -dy / chord, dx / chord
            # Standard G-code R-arc rule: R > 0 chooses <= 180 deg, R < 0 chooses > 180 deg.
            # For CCW (G3), center is to the left (+u) for minor arc; for CW (G2), to the right (-u).
            sign = -1.0 if cw else 1.0
            if r_val < 0.0:
                sign = -sign
            cx = mx + sign * h * ux
            cy = my + sign * h * uy

    if cx is None or cy is None or radius < 1e-6:
        return [(x0, y0, z0), (x1, y1, z1)]

    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if math.hypot(x1 - x0, y1 - y0) < 1e-6:
        sweep = -2.0 * math.pi if cw else 2.0 * math.pi
    else:
        if cw:
            sweep = a1 - a0
            if sweep >= 0.0:
                sweep -= 2.0 * math.pi
        else:
            sweep = a1 - a0
            if sweep <= 0.0:
                sweep += 2.0 * math.pi

    arc_len = abs(sweep) * radius
    n_seg = max(2, int(math.ceil(max(abs(sweep) / math.radians(15.0), arc_len / 1.0))))
    n_seg = min(n_seg, 72)

    pts: List[Tuple[float, float, float]] = [(x0, y0, z0)]
    for k in range(1, n_seg):
        frac = k / n_seg
        ang = a0 + sweep * frac
        pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang), z0 + (z1 - z0) * frac))
    pts.append((x1, y1, z1))
    return pts


def _classify_feature(feat_name: str, *, include_prime_tower: bool) -> Optional[int]:
    f = feat_name.strip().lower()
    if not f:
        return None
    if "support interface" in f or "support transition" in f:
        return CAT_SUPPORT_INTERFACE
    if "support" in f:
        return CAT_SUPPORT_BASE
    if "bridge" in f or "overhang" in f:
        return CAT_OVERHANG_BRIDGE
    if "prime tower" in f or "wipe tower" in f:
        return CAT_PRIME_TOWER if include_prime_tower else None
    if (
        "outer wall" in f
        or "top surface" in f
        or "bottom surface" in f
        or "floating vertical shell" in f
    ):
        return CAT_OUTER_WALL
    return None


def _read_gcode_text(gcode_source: Union[str, pathlib.Path], plate_idx: int = 1) -> str:
    p = pathlib.Path(gcode_source)
    if p.exists() and p.is_file():
        if p.suffix.lower() in (".3mf", ".zip") or zipfile.is_zipfile(p):
            member = f"Metadata/plate_{int(plate_idx)}.gcode"
            with zipfile.ZipFile(p, "r") as zf:
                if member in zf.namelist():
                    return zf.read(member).decode("utf-8", errors="replace")
                gcode_members = sorted(n for n in zf.namelist() if n.lower().endswith(".gcode"))
                if not gcode_members:
                    raise FileNotFoundError(f"No .gcode found inside {p}")
                return zf.read(gcode_members[0]).decode("utf-8", errors="replace")
        return p.read_text(encoding="utf-8", errors="replace")
    raise FileNotFoundError(f"G-code source not found: {gcode_source}")


def parse_bambu_gcode_text(
    gcode_text: str,
    *,
    skip_internal: bool = True,
    include_prime_tower: bool = False,
) -> Dict[str, Any]:
    """Parse G-code lines into classified 3D extrusion segments (`p0`, `p1`, `cat_id`, `tool_id`)."""
    p0_list: List[Tuple[float, float, float]] = []
    p1_list: List[Tuple[float, float, float]] = []
    cat_list: List[int] = []
    tool_list: List[int] = []
    feature_counts: Dict[str, int] = {}
    layer_zs: set[float] = set()
    tools_seen: set[int] = {0}

    abs_xyz = True
    rel_e = True
    x = y = z = e = 0.0
    cur_tool = 0
    cur_feat = "Outer wall"
    cur_cat: Optional[int] = CAT_OUTER_WALL

    for raw in gcode_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            if line.startswith("; FEATURE:"):
                cur_feat = line.split(":", 1)[1].strip()
                cat = _classify_feature(cur_feat, include_prime_tower=include_prime_tower)
                if cat is None and not skip_internal:
                    low = cur_feat.lower()
                    if "prime tower" not in low and "wipe tower" not in low:
                        cat = CAT_OUTER_WALL
                cur_cat = cat
            elif line.startswith("; Z_LAYER:"):
                try:
                    layer_zs.add(round(float(line.split(":", 1)[1].strip()), 3))
                except ValueError:
                    pass
            continue

        semi = line.find(";")
        if semi >= 0:
            line = line[:semi].strip()
        if not line:
            continue

        if line.startswith("G90"):
            abs_xyz = True
            continue
        if line.startswith("G91"):
            abs_xyz = False
            continue
        if line.startswith("M82"):
            rel_e = False
            continue
        if line.startswith("M83"):
            rel_e = True
            continue
        if line.startswith("G92"):
            for axis, val_s in _COORD_RE.findall(line):
                val = float(val_s)
                if axis == "X":
                    x = val
                elif axis == "Y":
                    y = val
                elif axis == "Z":
                    z = val
                elif axis == "E":
                    e = val
            continue

        m620 = _M620_RE.match(line)
        if m620:
            idx = int(m620.group(1))
            if idx < 16:
                cur_tool = idx
                tools_seen.add(idx)
            continue

        tmatch = _TOOL_RE.match(line)
        if tmatch:
            idx = int(tmatch.group(1))
            if idx < 16:
                cur_tool = idx
                tools_seen.add(idx)
            continue

        m_mot = _MOTION_RE.match(line)
        if not m_mot:
            continue
        opcode = m_mot.group(1)

        nx, ny, nz = x, y, z
        de = 0.0
        i_off: Optional[float] = None
        j_off: Optional[float] = None
        r_val: Optional[float] = None
        for axis, val_s in _COORD_RE.findall(line):
            val = float(val_s)
            if axis == "X":
                nx = val if abs_xyz else x + val
            elif axis == "Y":
                ny = val if abs_xyz else y + val
            elif axis == "Z":
                nz = val if abs_xyz else z + val
            elif axis == "I":
                i_off = val
            elif axis == "J":
                j_off = val
            elif axis == "R":
                r_val = val
            elif axis == "E":
                if rel_e:
                    de = val
                else:
                    de = val - e
                    e = val

        dx = nx - x
        dy = ny - y
        dz = nz - z
        if opcode in ("G2", "G3"):
            if de > 1e-6 and cur_cat is not None and (i_off is not None or j_off is not None or r_val is not None or (dx * dx + dy * dy + dz * dz) > 1e-8):
                arc_pts = _tessellate_xy_arc(
                    x, y, z, nx, ny, nz,
                    cw=(opcode == "G2"),
                    i_off=i_off,
                    j_off=j_off,
                    r_val=r_val,
                )
                layer_zs.add(round(nz, 3))
                feature_counts[cur_feat] = feature_counts.get(cur_feat, 0) + 1
                for k in range(len(arc_pts) - 1):
                    p0_list.append(arc_pts[k])
                    p1_list.append(arc_pts[k + 1])
                    cat_list.append(cur_cat)
                    tool_list.append(cur_tool)
        elif de > 1e-6 and (dx * dx + dy * dy + dz * dz) > 1e-8 and cur_cat is not None:
            layer_zs.add(round(nz, 3))
            feature_counts[cur_feat] = feature_counts.get(cur_feat, 0) + 1
            p0_list.append((x, y, z))
            p1_list.append((nx, ny, nz))
            cat_list.append(cur_cat)
            tool_list.append(cur_tool)

        x, y, z = nx, ny, nz

    if not p0_list:
        empty_f = np.zeros((0, 3), dtype=np.float32)
        empty_i = np.zeros((0,), dtype=np.int32)
        return {
            "p0": empty_f,
            "p1": empty_f,
            "cat_id": empty_i,
            "tool_id": empty_i,
            "feature_counts": {},
            "layer_count": 0,
            "tool_ids": sorted(tools_seen),
            "bounds_mm": {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]},
        }

    p0 = np.asarray(p0_list, dtype=np.float32)
    p1 = np.asarray(p1_list, dtype=np.float32)
    pts = np.concatenate([p0, p1], axis=0)
    bmin = np.min(pts, axis=0).tolist()
    bmax = np.max(pts, axis=0).tolist()
    return {
        "p0": p0,
        "p1": p1,
        "cat_id": np.asarray(cat_list, dtype=np.int32),
        "tool_id": np.asarray(tool_list, dtype=np.int32),
        "feature_counts": feature_counts,
        "layer_count": len(layer_zs),
        "tool_ids": sorted(tools_seen),
        "bounds_mm": {
            "min": [round(float(v), 3) for v in bmin],
            "max": [round(float(v), 3) for v in bmax],
        },
    }


def parse_bambu_gcode(
    gcode_source: Union[str, pathlib.Path],
    *,
    plate_idx: int = 1,
    skip_internal: bool = True,
    include_prime_tower: bool = False,
) -> Dict[str, Any]:
    """Read `.gcode` or `.gcode.3mf` and return classified 3D extrusion segments."""
    text = _read_gcode_text(gcode_source, plate_idx=plate_idx)
    return parse_bambu_gcode_text(
        text,
        skip_internal=skip_internal,
        include_prime_tower=include_prime_tower,
    )


def _sample_segments(
    p0: np.ndarray,
    p1: np.ndarray,
    cat_id: np.ndarray,
    step_mm: float,
    max_samples: int = 550_000,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    if len(p0) == 0:
        return np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.float32), np.zeros((0,), dtype=np.int32)

    seg_vec = p1 - p0
    lengths = np.linalg.norm(seg_vec, axis=1)
    safe_step = max(float(step_mm), 0.1)
    counts = np.maximum(1, np.ceil(lengths / safe_step).astype(np.int32))
    total = int(np.sum(counts))
    if total > max_samples:
        scale = float(total) / float(max_samples)
        counts = np.maximum(1, np.ceil(counts / scale).astype(np.int32))

    idx = np.repeat(np.arange(len(p0), dtype=np.int32), counts)
    offsets = np.cumsum(counts, dtype=np.int32) - counts
    local_k = np.arange(len(idx), dtype=np.int32) - np.repeat(offsets, counts)
    denom = np.maximum(np.repeat(counts, counts).astype(np.float32) - 1.0, 1.0)
    t = np.where(np.repeat(counts, counts) > 1, local_k.astype(np.float32) / denom, 0.5)[:, None]

    pts = p0[idx] + t * seg_vec[idx]
    safe_len = np.where(lengths > 1e-6, lengths, 1.0)[:, None]
    tangents = seg_vec / safe_len
    return pts, tangents[idx], cat_id[idx]


def render_gcode_3d_preview(
    gcode_source: Union[str, pathlib.Path],
    out_png: Union[str, pathlib.Path],
    *,
    width: int = 1280,
    height: int = 860,
    azim_deg: float = 35.0,
    elev_deg: float = 28.0,
    plate_idx: int = 1,
    include_prime_tower: bool = False,
    step_mm: float = 0.55,
    bead_radius_px: int = 1,
) -> Dict[str, Any]:
    """Render a per-pixel Z-buffered Phong-shaded 3D G-code preview PNG."""
    t0 = time.perf_counter()
    parsed = parse_bambu_gcode(
        gcode_source,
        plate_idx=plate_idx,
        skip_internal=True,
        include_prime_tower=include_prime_tower,
    )
    out_path = pathlib.Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    w = max(320, int(width))
    legend_h = 38
    view_h = max(240, int(height) - legend_h)
    img_rgb = np.full((view_h, w, 3), np.array([20, 20, 20], dtype=np.uint8), dtype=np.uint8)

    p0 = parsed["p0"]
    p1 = parsed["p1"]
    cat_id = parsed["cat_id"]
    samples_rendered = 0

    if len(p0) > 0:
        pts, tangents, scats = _sample_segments(p0, p1, cat_id, step_mm=step_mm)
        samples_rendered = int(len(pts))

        center = 0.5 * (np.asarray(parsed["bounds_mm"]["min"], dtype=np.float32) + np.asarray(parsed["bounds_mm"]["max"], dtype=np.float32))
        pts_c = pts - center[None, :]

        az = np.deg2rad(float(azim_deg))
        el = np.deg2rad(float(elev_deg))
        ca, sa = np.cos(az), np.sin(az)
        ce, se = np.cos(el), np.sin(el)

        # Camera coordinates: right = Rz(az)_x, up = vertical screen axis, depth = into viewer (+closer)
        cam_x = ca * pts_c[:, 0] - sa * pts_c[:, 1]
        cam_y_flat = sa * pts_c[:, 0] + ca * pts_c[:, 1]
        cam_y = se * cam_y_flat + ce * pts_c[:, 2]
        cam_z = ce * cam_y_flat - se * pts_c[:, 2]

        min_x, max_x = float(np.min(cam_x)), float(np.max(cam_x))
        min_y, max_y = float(np.min(cam_y)), float(np.max(cam_y))
        span_x = max(max_x - min_x, 1e-3)
        span_y = max(max_y - min_y, 1e-3)
        pad = 36.0
        scale = min((w - 2.0 * pad) / span_x, (view_h - 2.0 * pad) / span_y)

        cx = 0.5 * (min_x + max_x)
        cy = 0.5 * (min_y + max_y)
        px_base = np.round((cam_x - cx) * scale + 0.5 * w).astype(np.int32)
        py_base = np.round(0.5 * view_h - (cam_y - cy) * scale).astype(np.int32)

        # Approximate tube normal facing upward+viewer using tangent cross product + camera bias
        t_cam_x = ca * tangents[:, 0] - sa * tangents[:, 1]
        t_cam_y_flat = sa * tangents[:, 0] + ca * tangents[:, 1]
        t_cam_y = se * t_cam_y_flat + ce * tangents[:, 2]
        t_cam_z = ce * t_cam_y_flat - se * tangents[:, 2]
        t_cam = np.stack([t_cam_x, t_cam_y, t_cam_z], axis=1)

        view_vec = np.array([0.15, 0.35, 0.92], dtype=np.float32)
        # Project view_vec orthogonal to bead tangent for smooth cylindrical Phong shading
        proj = view_vec[None, :] - np.sum(view_vec[None, :] * t_cam, axis=1, keepdims=True) * t_cam
        nrm_len = np.linalg.norm(proj, axis=1, keepdims=True)
        nrm = np.where(nrm_len > 1e-4, proj / np.maximum(nrm_len, 1e-4), view_vec[None, :])

        light_dir = np.array([0.38, 0.62, 0.68], dtype=np.float32)
        lambert = np.clip(np.sum(nrm * light_dir[None, :], axis=1), 0.0, 1.0)
        z_norm = (pts[:, 2] - float(parsed["bounds_mm"]["min"][2])) / max(
            float(parsed["bounds_mm"]["max"][2]) - float(parsed["bounds_mm"]["min"][2]), 1e-3
        )
        shade = 0.42 + 0.48 * lambert + 0.10 * np.clip(z_norm, 0.0, 1.0)
        colors = np.clip(_CAT_PALETTE[scats] * shade[:, None], 0, 255).astype(np.uint8)

        # Sort back-to-front by cam_z so vectorized per-pixel painter/Z-buffer gives exact occlusion
        order = np.argsort(cam_z, kind="mergesort")
        px_s = px_base[order]
        py_s = py_base[order]
        z_s = cam_z[order]
        col_s = colors[order]

        zbuf = np.full((view_h, w), -np.inf, dtype=np.float32)
        r = max(0, int(bead_radius_px))
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if r > 1 and (dx * dx + dy * dy) > r * r + 1:
                    continue
                ux = px_s + dx
                uy = py_s + dy
                valid = (ux >= 0) & (ux < w) & (uy >= 0) & (uy < view_h)
                if not np.any(valid):
                    continue
                vx = ux[valid]
                vy = uy[valid]
                vz = z_s[valid]
                vc = col_s[valid]
                # Since z_s is sorted ascending, later writes at identical (vy, vx) are always nearer
                img_rgb[vy, vx] = np.where((vz >= zbuf[vy, vx])[:, None], vc, img_rgb[vy, vx])
                zbuf[vy, vx] = np.maximum(zbuf[vy, vx], vz)

    canvas = Image.new("RGB", (w, view_h + legend_h), (30, 30, 30))
    canvas.paste(Image.fromarray(img_rgb, mode="RGB"), (0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.line([(0, view_h), (w, view_h)], fill=(47, 47, 47), width=1)
    font = ImageFont.load_default()

    # Legend swatches & summary stats
    x_cur = 16
    y_mid = view_h + 11
    for cid, _, label, rgb in CATEGORY_META:
        if cid == CAT_PRIME_TOWER and not include_prime_tower:
            continue
        draw.rectangle([x_cur, y_mid + 2, x_cur + 12, y_mid + 14], fill=rgb, outline=(200, 200, 200))
        draw.text((x_cur + 18, y_mid), label, fill=(229, 231, 235), font=font)
        x_cur += 26 + len(label) * 6 + 18

    summary_txt = f"Layers: {parsed['layer_count']}  |  Segments: {len(p0)}  |  Tools: {parsed['tool_ids']}"
    tx_w = len(summary_txt) * 6
    if w - x_cur > tx_w + 20:
        draw.text((w - tx_w - 16, y_mid), summary_txt, fill=(148, 163, 184), font=font)

    canvas.save(out_path, format="PNG")
    return {
        "out_png": str(out_path),
        "width": w,
        "height": view_h + legend_h,
        "segments_rendered": int(len(p0)),
        "samples_rendered": samples_rendered,
        "feature_counts": parsed["feature_counts"],
        "layer_count": parsed["layer_count"],
        "tool_ids": parsed["tool_ids"],
        "bounds_mm": parsed["bounds_mm"],
        "render_s": round(time.perf_counter() - t0, 3),
    }


def _build_cli() -> Any:
    import argparse

    ap = argparse.ArgumentParser(description="Render per-pixel Z-buffered 3D preview PNG from .gcode or .gcode.3mf")
    ap.add_argument("input", type=pathlib.Path, help="Input .gcode or .gcode.3mf path")
    ap.add_argument("--out", required=True, type=pathlib.Path, help="Output PNG path")
    ap.add_argument("--plate", type=int, default=1, help="Plate index inside .gcode.3mf (default: 1)")
    ap.add_argument("--azim", type=float, default=35.0, help="Camera azimuth degrees (default: 35)")
    ap.add_argument("--elev", type=float, default=28.0, help="Camera elevation degrees (default: 28)")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=860)
    ap.add_argument("--include-prime-tower", action="store_true")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    import json

    args = _build_cli().parse_args(argv)
    res = render_gcode_3d_preview(
        args.input,
        args.out,
        width=args.width,
        height=args.height,
        azim_deg=args.azim,
        elev_deg=args.elev,
        plate_idx=args.plate,
        include_prime_tower=args.include_prime_tower,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
