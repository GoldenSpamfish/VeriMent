"""Native B-Rep Unshaded-with-Edges (`unlit_visible`) Assembly Manual Renderer.

Renders crisp Voron-grade technical assembly illustrations directly from SolidCraft 0.68+
B-Rep `.sc` or `.step` designs—NEVER post-processed raster meshes:
  - Uses `drawing.view.base(visual_style="unlit_visible", tangent_edges="hide")` for flat
    assigned part colors + exact mathematical black B-Rep hidden-line-removed edges.
  - Supports in-memory body removal (`solid.remove`, works on child-component bodies without
    mutating the source `.sc` file!), in-memory screw/part explosions (`solid.move`), and
    Voron-standard matte palettes:
      * Base assembled parts: `#F0F2F5` (or `#E3E7ED` metallic)
      * Active step parts:    `#7BA5DC` (primary steel-blue), `#5582C0` (secondary)
      * Exploded screws:      `#8C98A8` (medium steel so black B-Rep edges on hex sockets pop!)
  - Camera direction convention in SolidCraft `drawing.view.base`:
      `direction` is the vector the camera looks ALONG, so `z < 0` looks DOWN from above
      and `z > 0` looks UP from below. Always set `up: [0, 0, 1]` for standard Z-up CAD.

CLI usage:
    python -m cad_adapters.solidcraft.engine.manual_renderer assembly.sc step12.png \\
        --active TH_FanShroud --explode Fan_Housing:12,12,-10 --explode Bolt_Fan2510_0:28,28,-24
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

from . import sc_client


# Voron V0.2r1-inspired unlit B-Rep flat color defaults (keep screws medium steel so B-Rep edges pop!)
VORON_BASE_LIGHT = "#F0F2F5"
VORON_BASE_METAL = "#E3E7ED"
VORON_ACTIVE_PRIMARY = "#7BA5DC"
VORON_ACTIVE_SECONDARY = "#5582C0"
VORON_FASTENER_STEEL = "#8C98A8"


def crop_drawing_sheet_to_model(
    raw_png: str | Path,
    out_png: str | Path,
    *,
    border_margin_x: Optional[float] = None,
    border_margin_y: Optional[float] = None,
    white_thresh: int = 248,
    pad: int = 28,
) -> Tuple[int, int]:
    """Strip any outer ISO drawing border line dynamically and crop tight to the model."""
    im = Image.open(raw_png).convert("RGB")
    arr = np.array(im)
    h, w, _ = arr.shape
    dark = np.any(arr < int(white_thresh), axis=2)

    if border_margin_x is not None and border_margin_y is not None:
        mx_l = mx_r = int(round(w * border_margin_x))
        my_t = my_b = int(round(h * border_margin_y))
    else:
        # Dynamically detect continuous ISO border frame lines inside outer 8% strip so large
        # models filling the sheet are NEVER clipped by an arbitrary fixed percentage!
        row_frac = dark.mean(axis=1)
        col_frac = dark.mean(axis=0)
        band_y = max(4, int(round(h * 0.08)))
        band_x = max(4, int(round(w * 0.08)))
        top_lines = np.where(row_frac[:band_y] > 0.60)[0]
        bot_lines = np.where(row_frac[h - band_y :] > 0.60)[0]
        left_lines = np.where(col_frac[:band_x] > 0.60)[0]
        right_lines = np.where(col_frac[w - band_x :] > 0.60)[0]

        my_t = (int(top_lines[-1]) + 4) if len(top_lines) else 0
        my_b = (band_y - int(bot_lines[0]) + 4) if len(bot_lines) else 0
        mx_l = (int(left_lines[-1]) + 4) if len(left_lines) else 0
        mx_r = (band_x - int(right_lines[0]) + 4) if len(right_lines) else 0

    sub = arr[my_t : max(my_t + 1, h - my_b), mx_l : max(mx_l + 1, w - mx_r)]
    mask = np.any(sub < int(white_thresh), axis=2)
    ys, xs = np.where(mask)
    if len(ys) == 0:
        out = Path(out_png)
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out)
        return im.size

    y0 = max(0, int(ys.min()) - int(pad))
    y1 = min(sub.shape[0], int(ys.max()) + 1 + int(pad))
    x0 = max(0, int(xs.min()) - int(pad))
    x1 = min(sub.shape[1], int(xs.max()) + 1 + int(pad))
    cropped = Image.fromarray(sub[y0:y1, x0:x1], mode="RGB")

    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)
    cropped.save(out)
    return cropped.size


def build_brep_step_commands(
    *,
    view: str | Dict[str, Any] = "iso_front_right",
    scale: Optional[str] = None,
    dpi: int = 300,
    hide_bodies: Optional[Sequence[str]] = None,
    explode_moves: Optional[Sequence[Tuple[Sequence[str], Sequence[float]]]] = None,
    color_groups: Optional[Sequence[Tuple[Sequence[str], str]]] = None,
    tangent_edges: str = "hide",
    png_path: str | Path,
    svg_path: Optional[str | Path] = None,
    sheet_name: str = "Sheet 1",
    drawing_name: str = "ManualStep",
) -> List[Dict[str, Any]]:
    """Build the deterministic SolidCraft 0.68+ command list for an `unlit_visible` B-Rep step."""
    cmds: List[Dict[str, Any]] = []

    if hide_bodies:
        clean_hide = [str(b) for b in hide_bodies if str(b).strip()]
        if clean_hide:
            cmds.append({"command": "solid.remove", "params": {"bodies": clean_hide}})

    for bodies, vec in (explode_moves or []):
        blist = [str(b) for b in bodies if str(b).strip()]
        if blist and len(vec) == 3:
            cmds.append(
                {
                    "command": "solid.move",
                    "params": {"bodies": blist, "translate": [float(vec[0]), float(vec[1]), float(vec[2])]},
                }
            )

    for bodies, color in (color_groups or []):
        blist = [str(b) for b in bodies if str(b).strip()]
        if blist and color:
            cmds.append({"command": "appearance.assign", "params": {"bodies": blist, "color": str(color)}})

    view_params: Dict[str, Any] = {
        "sheet": sheet_name,
        "view": view,
        "visual_style": "unlit_visible",
        "tangent_edges": tangent_edges,
    }
    if scale:
        view_params["scale"] = str(scale)

    cmds.extend(
        [
            {"command": "drawing.create", "params": {"name": drawing_name}},
            {"command": "drawing.sheet.set", "params": {"sheet": sheet_name, "title_block": None}},
            {"command": "drawing.view.base", "params": view_params},
        ]
    )

    if svg_path is not None:
        cmds.append(
            {
                "command": "drawing.export",
                "params": {"sheet": sheet_name, "format": "svg", "path": str(Path(svg_path).resolve())},
            }
        )

    cmds.append(
        {
            "command": "drawing.export",
            "params": {
                "sheet": sheet_name,
                "format": "png",
                "colour": "rgb",
                "dpi": int(dpi),
                "path": str(Path(png_path).resolve()),
            },
        }
    )
    return cmds


def render_brep_step(
    sc_path: str | Path,
    out_png: str | Path,
    *,
    view: str | Dict[str, Any] = "iso_front_right",
    scale: Optional[str] = None,
    dpi: int = 300,
    hide_bodies: Optional[Sequence[str]] = None,
    explode_moves: Optional[Sequence[Tuple[Sequence[str], Sequence[float]]]] = None,
    color_groups: Optional[Sequence[Tuple[Sequence[str], str]]] = None,
    tangent_edges: str = "hide",
    pad: int = 28,
    export_svg: bool = True,
    svg_out: Optional[str | Path] = None,
    timeout: int = 180,
    sc_exe: Optional[str] = None,
) -> Dict[str, Any]:
    """Render a read-only B-Rep `unlit_visible` technical illustration from a `.sc` or `.step` file.

    Never writes or mutates `sc_path` (runs strictly in memory via `solidcraft-cli run --in`).
    Returns a dict with cropped `png`, optional `svg`, `width`, and `height`.
    """
    exe = sc_exe or sc_client.resolve_solidcraft_exe()
    src = Path(sc_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"CAD design not found: {src}")

    dst_png = Path(out_png).resolve()
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    dst_svg = Path(svg_out).resolve() if svg_out else (dst_png.with_suffix(".svg") if export_svg else None)

    with tempfile.TemporaryDirectory(prefix="agcad_manual_") as td:
        td_p = Path(td)
        raw_png = td_p / "sheet_raw.png"
        script_path = td_p / "manual_step.json"
        cmds = build_brep_step_commands(
            view=view,
            scale=scale,
            dpi=dpi,
            hide_bodies=hide_bodies,
            explode_moves=explode_moves,
            color_groups=color_groups,
            tangent_edges=tangent_edges,
            png_path=raw_png,
            svg_path=dst_svg,
        )
        script_path.write_text(json.dumps({"commands": cmds}, indent=2), encoding="utf-8")
        proc = subprocess.run(
            [exe, "run", str(script_path), "--in", str(src)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode != 0 or not raw_png.exists():
            raise RuntimeError(
                f"SolidCraft B-Rep manual render failed (rc={proc.returncode}):\n"
                f"STDERR: {proc.stderr.strip()[:600]}\nSTDOUT: {proc.stdout.strip()[:600]}"
            )
        w, h = crop_drawing_sheet_to_model(raw_png, dst_png, pad=pad)

    return {
        "png": str(dst_png),
        "svg": str(dst_svg) if (dst_svg and dst_svg.exists()) else None,
        "width": w,
        "height": h,
    }


def _parse_explode_arg(spec: str) -> Tuple[List[str], List[float]]:
    if ":" not in spec:
        raise ValueError(f"Expected BODY[,BODY...]:dx,dy,dz, got {spec!r}")
    bpart, vpart = spec.split(":", 1)
    bodies = [b.strip() for b in bpart.split(",") if b.strip()]
    vec = [float(x.strip()) for x in vpart.split(",")]
    if len(vec) != 3:
        raise ValueError(f"Explode vector must have 3 floats dx,dy,dz, got {vpart!r}")
    return bodies, vec


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Render SolidCraft B-Rep unlit_visible assembly manual view")
    ap.add_argument("sc", help="Input .sc or .step design path (read-only)")
    ap.add_argument("out_png", help="Destination cropped PNG path")
    ap.add_argument("--view", default="iso_front_right", help="Named view or dx,dy,dz look direction")
    ap.add_argument("--scale", default=None, help="Drawing scale, e.g. 2.5:1")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--hide", nargs="*", default=None, help="Body names to remove in memory")
    ap.add_argument("--explode", action="append", default=[], help="BODY[,BODY]:dx,dy,dz")
    ap.add_argument("--color", action="append", default=[], help="BODY[,BODY]:#rrggbb")
    ap.add_argument("--no-svg", action="store_true")
    args = ap.parse_args(argv)

    view_spec: str | Dict[str, Any] = args.view
    if "," in args.view:
        parts = [float(x.strip()) for x in args.view.split(",")]
        if len(parts) == 3:
            norm = float(np.linalg.norm(parts))
            dz_abs = abs(parts[2]) / norm if norm > 1e-9 else 0.0
            up_vec = [0.0, 1.0, 0.0] if dz_abs > 0.95 else [0.0, 0.0, 1.0]
            view_spec = {"direction": parts, "up": up_vec}

    explodes = [_parse_explode_arg(s) for s in args.explode]
    colors: List[Tuple[List[str], str]] = []
    for cspec in args.color:
        if ":" not in cspec:
            ap.error(f"Invalid --color spec {cspec!r}; expected 'BODY[,BODY]:#rrggbb'")
        bpart, col = cspec.split(":", 1)
        colors.append(([b.strip() for b in bpart.split(",") if b.strip()], col.strip()))

    res = render_brep_step(
        args.sc,
        args.out_png,
        view=view_spec,
        scale=args.scale,
        dpi=args.dpi,
        hide_bodies=args.hide,
        explode_moves=explodes,
        color_groups=colors,
        export_svg=not args.no_svg,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
