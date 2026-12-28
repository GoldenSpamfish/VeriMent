"""Autonomous Multi-Angle Standalone Part Inspector & Knife-Edge / Bed-Fit Auditor (`antigravity_cad.part_gallery`).

Eliminates the #1 blind spot of assembled-only CAD inspection: defects on the hidden underside,
mating back-face, internal channels, or grazing feather-edges of individual printable parts that
are occluded when viewed only inside the full assembly!

For each target printed body in one or more `.sc` files:
  1. Computes exact 3D bounding box & build-plate fit (`<= bed_mm`), volume (cm³), opposing-normal
     wall thickness (`p1`, `p5`, median, `% < 1.2 mm`, worst coordinate), and sharp acute knife-edge
     wedges (`< 25 deg` dihedral edge backed by `< 1.2 mm` wall).
  2. Renders 4 high-contrast matte standalone views via native Vulkan GPU (`Front 3/4`, `Rear 3/4`,
     `Underside 3/4`, `Top/Side`) with auto-framed cameras around the body's exact centroid & radius,
     and stitches them into a single labeled 2x2 contact sheet (`gallery_<Body>.png`) for rapid
     visual inspection!

CLI Usage:
    python -m antigravity_cad.part_gallery --spec parts.json --out-dir gallery/ [--bed-mm 256]
    python -m antigravity_cad.part_gallery part.sc --bodies BodyA,BodyB --out-dir gallery/
"""

from __future__ import annotations

import argparse
import json
import math
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.spatial import cKDTree
import trimesh

from . import sc_client as SC

DISTINCT_COLORS = [
    "#00C4E6", "#FF7B00", "#E6B800", "#9D4EDD", "#FF0099",
    "#2ED573", "#FF4757", "#3742FA", "#1E90FF", "#20BF6B",
]


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    )
    for fp in candidates:
        if Path(fp).exists():
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


def analyze_mesh_walls_and_wedges(mesh: trimesh.Trimesh, *, samples: int = 10000) -> Dict[str, Any]:
    """Compute opposing-normal wall thickness AND sharp acute knife-edge wedge metrics."""
    ext = [float(x) for x in mesh.extents]
    bmin = [float(x) for x in mesh.bounds[0]]
    bmax = [float(x) for x in mesh.bounds[1]]
    center = [0.5 * (bmin[k] + bmax[k]) for k in range(3)]
    vol_cm3 = float(mesh.volume) / 1000.0

    pts, fidx = trimesh.sample.sample_surface(mesh, samples)
    nrm = mesh.face_normals[fidx]
    n_pts = len(pts)
    tree = cKDTree(pts)
    k_q = min(40, max(1, n_pts))
    dists, idxs = tree.query(pts, k=k_q, distance_upper_bound=22.0)
    if k_q == 1:
        dists = dists[:, None]
        idxs = idxs[:, None]

    # Vectorized opposing-normal medial thickness filter (replaces 400k-iter nested Python loop)
    valid = (idxs < n_pts) & (dists >= 0.20)
    safe_idxs = np.where(valid, idxs, 0)
    n_nbr = nrm[safe_idxs]  # (N, K, 3)
    dot_n = np.einsum("ij,ikj->ik", nrm, n_nbr)
    vec = pts[safe_idxs] - pts[:, None, :]
    proj = np.einsum("ikj,ij->ik", vec, -nrm)
    ok_mask = valid & (dot_n < -0.75) & (proj > 0.18) & ((proj / np.maximum(dists, 1e-9)) > 0.75)
    has_hit = np.any(ok_mask, axis=1)
    first_col = np.argmax(ok_mask, axis=1)
    hit_rows = np.nonzero(has_hit)[0]
    arr = dists[hit_rows, first_col[hit_rows]].astype(float) if len(hit_rows) else np.asarray([99.0], dtype=float)
    thin_mask = arr < 1.2
    thin_pts: List[Tuple[float, np.ndarray]] = (
        [(float(d), pts[int(r)]) for d, r in zip(arr[thin_mask], hit_rows[thin_mask])]
        if len(hit_rows) and np.any(thin_mask)
        else []
    )
    p1 = float(np.percentile(arr, 1))
    p5 = float(np.percentile(arr, 5))
    med = float(np.median(arr))
    sub12_pct = float(np.mean(arr < 1.2) * 100.0)
    thin_pts.sort(key=lambda t: t[0])

    # Detect sharp convex knife-edge wedges (adjacent faces whose outward normals differ by >152 deg -> solid interior angle <28 deg!)
    knife_edge_mm = 0.0
    knife_sample = None
    try:
        adj = mesh.face_adjacency
        adj_ang = mesh.face_adjacency_angles  # angle between outward normals in radians (pi = 0 deg knife-edge!)
        adj_conv = mesh.face_adjacency_convex
        edges_v = mesh.face_adjacency_edges
        sharp_mask = adj_conv & (adj_ang > math.radians(152.0))
        if np.any(sharp_mask):
            se = edges_v[sharp_mask]
            lens = np.linalg.norm(mesh.vertices[se[:, 1]] - mesh.vertices[se[:, 0]], axis=1)
            knife_edge_mm = float(np.sum(lens))
            k_best = int(np.argmax(lens))
            mid = 0.5 * (mesh.vertices[se[k_best, 0]] + mesh.vertices[se[k_best, 1]])
            knife_sample = [round(float(v), 1) for v in mid]
    except Exception:
        pass

    return {
        "extents_mm": [round(x, 1) for x in ext],
        "bounds_min": [round(x, 1) for x in bmin],
        "bounds_max": [round(x, 1) for x in bmax],
        "center": [round(x, 2) for x in center],
        "diag_mm": round(float(math.sqrt(sum(e * e for e in ext))), 1),
        "volume_cm3": round(vol_cm3, 1),
        "p1_mm": round(p1, 2),
        "p5_mm": round(p5, 2),
        "median_mm": round(med, 2),
        "sub12_pct": round(sub12_pct, 2),
        "min_mm": round(float(thin_pts[0][0]) if thin_pts else float(np.min(arr)), 2),
        "min_pt": [round(float(v), 1) for v in thin_pts[0][1]] if thin_pts else None,
        "knife_edge_len_mm": round(knife_edge_mm, 1),
        "knife_sample_pt": knife_sample,
    }


def render_part_contact_sheet(
    sc_path: Path,
    body_name: str,
    out_png: Path,
    *,
    color: str = "#00C4E6",
    bed_mm: float = 256.0,
    tile_w: int = 700,
    tile_h: int = 500,
    session: Optional[SC.SolidCraftSession] = None,
    use_warm: bool = True,
) -> Dict[str, Any]:
    """Export one body standalone, measure wall/wedge metrics, and render a labeled 2x2 4-view contact sheet."""
    warm_sess = session
    owns_session = False
    if warm_sess is None and use_warm and SC.supports_068():
        warm_sess = SC.warm_session(sc_path)
        owns_session = True

    try:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            stl_p = td_p / f"{SC.sanitize_filename(body_name)}.stl"

            if warm_sess is not None:
                insp = warm_sess.inspect_design(measure=False, sketches=False)
                all_names = [b["name"] for b in insp.get("bodies", []) if isinstance(b, dict) and b.get("name")]
                if body_name not in all_names:
                    raise ValueError(f"Body {body_name!r} not found in {sc_path.name} (available: {all_names})")
                warm_sess.export_file(stl_p, format="stl", bodies=[body_name], timeout=90)
            else:
                ev = SC.eval_design(sc_path)
                all_names = [b["name"] for b in ev["bodies"]]
                if body_name not in all_names:
                    raise ValueError(f"Body {body_name!r} not found in {sc_path.name} (available: {all_names})")
                SC.run_script([SC.cmd("file.export", path=str(stl_p), bodies=[body_name])], in_file=sc_path, timeout=90)

            mesh = trimesh.load(str(stl_p), force="mesh")
            metrics = analyze_mesh_walls_and_wedges(mesh)

            c = metrics["center"]
            dist = max(120.0, metrics["diag_mm"] * 1.95)
            views = [
                ("FRONT 3/4",     {"target": c, "yaw": -0.72, "pitch": +0.34, "distance": dist}),
                ("REAR 3/4",      {"target": c, "yaw": +2.38, "pitch": +0.34, "distance": dist}),
                ("UNDERSIDE 3/4", {"target": c, "yaw": -0.68, "pitch": -0.52, "distance": dist}),
                ("BACK / INNER",  {"target": c, "yaw": +0.78, "pitch": -0.30, "distance": dist}),
            ]

            tiles: List[Image.Image] = []
            if warm_sess is not None:
                prep_cmds: List[SC.Cmd] = [
                    SC.cmd("browser.visibility", items=[body_name], visible=True, isolate=True),
                    SC.assign_appearance(color=color, bodies=[body_name]),
                ]
                warm_sess.batch(prep_cmds)
                for idx, (lbl, cam) in enumerate(views):
                    tp = td_p / f"v_{idx}.png"
                    warm_sess.screenshot(tp, camera=cam, width=tile_w, height=tile_h, no_grid=True, no_axes=True)
                    im = Image.open(tp).convert("RGB")
                    draw = ImageDraw.Draw(im)
                    f_lbl = _load_font(15, bold=True)
                    draw.rectangle([(8, 8), (156, 34)], fill=(18, 24, 34))
                    draw.text((16, 12), lbl, fill=(56, 189, 248), font=f_lbl)
                    tiles.append(im)
                if not owns_session:
                    try:
                        warm_sess.call_command("browser.visibility", {"folder": "bodies", "visible": True})
                    except Exception:
                        pass
            else:
                hide_others = [n for n in all_names if n != body_name]
                base_cmds: List[SC.Cmd] = []
                if hide_others:
                    base_cmds.append(SC.cmd("browser.visibility", items=hide_others, visible=False))
                base_cmds.append(SC.assign_appearance(color=color, bodies=[body_name]))
                for idx, (lbl, cam) in enumerate(views):
                    tp = td_p / f"v_{idx}.png"
                    SC.snapshot_cad(
                        sc_path, tp, commands=base_cmds, camera=cam,
                        width=tile_w, height=tile_h, quality="fine", no_grid=True, no_axes=True,
                    )
                    im = Image.open(tp).convert("RGB")
                    draw = ImageDraw.Draw(im)
                    f_lbl = _load_font(15, bold=True)
                    draw.rectangle([(8, 8), (156, 34)], fill=(18, 24, 34))
                    draw.text((16, 12), lbl, fill=(56, 189, 248), font=f_lbl)
                    tiles.append(im)

            pad = 8
            hdr = 52
            sheet = Image.new("RGB", (2 * tile_w + 3 * pad, hdr + 2 * tile_h + 3 * pad), (15, 20, 28))
            sdraw = ImageDraw.Draw(sheet)
            f_title = _load_font(18, bold=True)
            f_sub = _load_font(13, bold=False)

            fits = all(e <= bed_mm for e in metrics["extents_mm"])
            flag = "PASS" if (fits and metrics["sub12_pct"] <= 1.0 and metrics["knife_edge_len_mm"] <= 20.0) else "CHECK"
            flag_col = (56, 229, 77) if flag == "PASS" else (255, 165, 2)

            sdraw.text((14, 8), f"STANDALONE PART AUDIT: {body_name}  [{sc_path.name}]", fill=(241, 245, 249), font=f_title)
            ext = metrics["extents_mm"]
            sub = (
                f"BBox: {ext[0]}x{ext[1]}x{ext[2]}mm ({'OK' if fits else 'OVER'})  |  Vol: {metrics['volume_cm3']}cm3  |  "
                f"Wall p1/med: {metrics['p1_mm']}/{metrics['median_mm']}mm  |  <1.2mm: {metrics['sub12_pct']}%  |  "
                f"Knife-edge(<28deg): {metrics['knife_edge_len_mm']}mm"
            )
            sdraw.text((14, 31), sub, fill=(148, 163, 184), font=f_sub)
            sdraw.text((sheet.width - 88, 14), f"[{flag}]", fill=flag_col, font=f_title)

            for idx, im in enumerate(tiles):
                r, col = divmod(idx, 2)
                sheet.paste(im, (pad + col * (tile_w + pad), hdr + pad + r * (tile_h + pad)))

            out_png.parent.mkdir(parents=True, exist_ok=True)
            sheet.save(out_png, optimize=True)
    finally:
        if owns_session and warm_sess is not None:
            warm_sess.close()

    metrics["body"] = body_name
    metrics["sc_file"] = str(sc_path)
    metrics["sheet_png"] = str(out_png)
    metrics["fits_bed"] = fits
    metrics["status"] = flag
    return metrics


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Standalone 4-View Part Inspector & Knife-Edge Auditor")
    ap.add_argument("sc_file", type=Path, nargs="?", default=None, help="Single .sc file to audit")
    ap.add_argument("--bodies", type=str, default=None, help="Comma-separated body names")
    ap.add_argument("--spec", type=Path, default=None, help="JSON list of {sc, body, color?} entries")
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory for 2x2 contact sheets & JSON")
    ap.add_argument("--bed-mm", type=float, default=256.0, help="Printer bed max dimension (mm)")
    ap.add_argument("--cold", action="store_true", help="Disable warm MCP session reuse and use cold CLI per view")
    args = ap.parse_args(argv)

    t0 = time.time()
    use_warm = (not args.cold) and SC.supports_068()
    shared_sess: Optional[SC.SolidCraftSession] = None
    items: List[Tuple[Path, str, str]] = []
    try:
        if args.spec:
            raw = json.loads(args.spec.read_text(encoding="utf-8-sig"))
            for idx, it in enumerate(raw):
                items.append((Path(it["sc"]), it["body"], it.get("color", DISTINCT_COLORS[idx % len(DISTINCT_COLORS)])))
            if use_warm and items:
                shared_sess = SC.warm_session(items[0][0])
        elif args.sc_file:
            if use_warm:
                shared_sess = SC.warm_session(args.sc_file)
                insp = shared_sess.inspect_design(measure=False, sketches=False)
                avail = [b["name"] for b in insp.get("bodies", []) if isinstance(b, dict) and b.get("name")]
            else:
                ev = SC.eval_design(args.sc_file)
                avail = [b["name"] for b in ev["bodies"]]
            bds = [s.strip() for s in args.bodies.split(",")] if args.bodies else [b for b in avail if not b.startswith("Ref_")]
            for idx, b in enumerate(bds):
                items.append((args.sc_file, b, DISTINCT_COLORS[idx % len(DISTINCT_COLORS)]))
        else:
            ap.error("Provide either sc_file or --spec")

        args.out_dir.mkdir(parents=True, exist_ok=True)
        report: List[Dict[str, Any]] = []
        current_sc: Optional[Path] = items[0][0].resolve() if (shared_sess and items) else None
        print(f"=== ANTIGRAVITY-CAD STANDALONE PART GALLERY ({len(items)} parts, mode={'warm-mcp' if shared_sess else 'cold-cli'}) ===")
        for sc_p, bname, col in items:
            if shared_sess is not None and sc_p.resolve() != current_sc:
                shared_sess.open_design(sc_p)
                current_sc = sc_p.resolve()
            png = args.out_dir / f"gallery_{SC.sanitize_filename(bname)}.png"
            m = render_part_contact_sheet(
                sc_p, bname, png, color=col, bed_mm=args.bed_mm, session=shared_sess, use_warm=use_warm
            )
            report.append(m)
            print(
                f"  [{m['status']:5s}] {bname:22s} | {m['extents_mm'][0]:5.1f}x{m['extents_mm'][1]:5.1f}x{m['extents_mm'][2]:5.1f} | "
                f"p1={m['p1_mm']:4.2f} <1.2={m['sub12_pct']:4.1f}% | knife={m['knife_edge_len_mm']:5.1f}mm -> {png.name}"
            )
    finally:
        if shared_sess is not None:
            shared_sess.close()

    out_json = args.out_dir / "part_gallery_report.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Done in {time.time() - t0:.1f}s -> {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
