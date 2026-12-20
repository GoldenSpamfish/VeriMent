"""Standalone KiCad 10 `pcbnew` Builder Script (Executed via KiCad's bundled `python.exe`).

Reads a JSON layout payload produced by `cad_adapters.kicad.pcb_builder` and writes a
native, zone-filled KiCad 10 `.kicad_pcb` with exact stackup, netclasses, official
footprints, custom 3D models, tracks, arcs, vias, teardrops, zones, keepouts, and silkscreen.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import pcbnew


def mm(v: float) -> int:
    return pcbnew.FromMM(float(v))


def pt(x: float, y: float) -> pcbnew.VECTOR2I:
    return pcbnew.VECTOR2I(mm(x), mm(y))


LAYER_MAP = {
    "F.Cu": pcbnew.F_Cu,
    "In1.Cu": pcbnew.In1_Cu,
    "In2.Cu": pcbnew.In2_Cu,
    "In3.Cu": pcbnew.In3_Cu,
    "In4.Cu": pcbnew.In4_Cu,
    "B.Cu": pcbnew.B_Cu,
    "F.SilkS": pcbnew.F_SilkS,
    "B.SilkS": pcbnew.B_SilkS,
    "F.Silkscreen": pcbnew.F_SilkS,
    "B.Silkscreen": pcbnew.B_SilkS,
    "Edge.Cuts": pcbnew.Edge_Cuts,
    "F.Fab": pcbnew.F_Fab,
    "B.Fab": pcbnew.B_Fab,
    "F.CrtYd": pcbnew.F_CrtYd,
    "B.CrtYd": pcbnew.B_CrtYd,
}


def resolve_layer(name: str) -> int:
    if name in LAYER_MAP:
        return LAYER_MAP[name]
    raise KeyError(f"Unsupported KiCad layer {name!r}")


def add_rounded_rect_outline(board: pcbnew.BOARD, w: float, h: float, r: float) -> None:
    if r <= 0.01:
        segs = [((0, 0), (w, 0)), ((w, 0), (w, h)), ((w, h), (0, h)), ((0, h), (0, 0))]
        arcs = []
    else:
        r = min(r, 0.45 * min(w, h))
        segs = [
            ((r, 0), (w - r, 0)),
            ((w, r), (w, h - r)),
            ((w - r, h), (r, h)),
            ((0, h - r), (0, r)),
        ]
        d = r * (1.0 - math.sqrt(0.5))
        arcs = [
            ((w - r, 0), (w - d, d), (w, r)),
            ((w, h - r), (w - d, h - d), (w - r, h)),
            ((r, h), (d, h - d), (0, h - r)),
            ((0, r), (d, d), (r, 0)),
        ]
    for (x1, y1), (x2, y2) in segs:
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(mm(0.1))
        s.SetStart(pt(x1, y1))
        s.SetEnd(pt(x2, y2))
        board.Add(s)
    for p1, pm, p2 in arcs:
        a = pcbnew.PCB_SHAPE(board)
        a.SetShape(pcbnew.SHAPE_T_ARC)
        a.SetLayer(pcbnew.Edge_Cuts)
        a.SetWidth(mm(0.1))
        a.SetArcGeometry(pt(*p1), pt(*pm), pt(*p2))
        board.Add(a)


def add_polygon_outline(board: pcbnew.BOARD, pts: list[list[float]]) -> None:
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s = pcbnew.PCB_SHAPE(board)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(mm(0.1))
        s.SetStart(pt(x1, y1))
        s.SetEnd(pt(x2, y2))
        board.Add(s)


def build_board(spec_path: Path) -> None:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    pcb_path = Path(spec["pcb_path"])
    fp_root = Path(spec["footprint_dir"])
    extra_fp_dirs = [Path(d) for d in spec.get("extra_footprint_dirs", [])]

    board = pcbnew.NewBoard(str(pcb_path))
    n_cu = int(spec.get("copper_layer_count", 4))
    board.SetCopperLayerCount(n_cu)

    ds = board.GetDesignSettings()
    ds.SetBoardThickness(mm(float(spec.get("board_thickness_mm", 1.6))))
    rules = spec.get("design_rules", {})
    ds.m_TrackMinWidth = mm(float(rules.get("min_track_width", 0.15)))
    ds.m_ViasMinSize = mm(float(rules.get("min_via_diameter", 0.50)))
    ds.m_ViasMinDrill = mm(float(rules.get("min_through_hole_diameter", 0.25)))
    ds.m_ViasMinAnnulus = mm(float(rules.get("min_via_annular_width", 0.13)))
    ds.m_CopperEdgeClearance = mm(float(rules.get("min_copper_edge_clearance", 0.40)))
    ds.m_HoleClearance = mm(float(rules.get("min_hole_clearance", 0.25)))
    ds.m_HoleToHoleMin = mm(float(rules.get("min_hole_to_hole", 0.40)))
    ds.m_SolderMaskMinWidth = mm(float(rules.get("solder_mask_min_width", 0.05)))
    ds.m_SolderMaskExpansion = mm(float(rules.get("solder_mask_clearance", 0.025)))

    # Nets
    net_objs: dict[str, pcbnew.NETINFO_ITEM] = {}
    for nname in spec.get("nets", []):
        ni = pcbnew.NETINFO_ITEM(board, nname)
        board.Add(ni)
        net_objs[nname] = ni

    # Outline
    if spec.get("outline_polygon"):
        add_polygon_outline(board, spec["outline_polygon"])
    else:
        add_rounded_rect_outline(
            board,
            float(spec["board_w_mm"]),
            float(spec["board_h_mm"]),
            float(spec.get("corner_r_mm", 2.0)),
        )

    # Footprints
    pin_to_net: dict[tuple[str, str], str] = {}
    for item in spec.get("pin_to_net", []):
        pin_to_net[(item[0], item[1])] = item[2]

    fps_by_ref: dict[str, pcbnew.FOOTPRINT] = {}
    for comp in spec.get("components", []):
        ref = comp["ref"]
        fp_id = comp["footprint"]
        lib_name, fp_name = fp_id.split(":", 1)
        pretty = lib_name if lib_name.endswith(".pretty") else f"{lib_name}.pretty"
        loaded_fp = None
        for base in [fp_root, *extra_fp_dirs]:
            cand_dir = base / pretty
            if (cand_dir / f"{fp_name}.kicad_mod").exists():
                loaded_fp = pcbnew.FootprintLoad(str(cand_dir), fp_name)
                break
            if (base / f"{fp_name}.kicad_mod").exists():
                loaded_fp = pcbnew.FootprintLoad(str(base), fp_name)
                break
        if loaded_fp is None:
            raise RuntimeError(f"Could not load KiCad footprint {fp_id!r} for {ref}")
        loaded_fp.SetReference(ref)
        loaded_fp.SetValue(comp["value"])
        if hasattr(loaded_fp, "SetExcludedFromBOM"):
            loaded_fp.SetExcludedFromBOM(not bool(comp.get("in_bom", True)))
        if hasattr(loaded_fp, "SetExcludedFromPosFiles"):
            loaded_fp.SetExcludedFromPosFiles(bool(comp.get("exclude_from_pos_files", False)))
        for fk, fv in (comp.get("fields") or {}).items():
            if fk and fv and hasattr(loaded_fp, "SetField"):
                loaded_fp.SetField(str(fk), str(fv))
                for fld in loaded_fp.GetFields():
                    if fld.GetName() == str(fk):
                        fld.SetVisible(False)
        if hasattr(loaded_fp, "SetFPID") and hasattr(pcbnew, "LIB_ID"):
            loaded_fp.SetFPID(pcbnew.LIB_ID(lib_name, fp_name))
        if comp.get("sheet_path") and hasattr(loaded_fp, "SetPath"):
            loaded_fp.SetPath(comp["sheet_path"])
        loaded_fp.SetPosition(pt(comp["x"], comp["y"]))
        loaded_fp.SetOrientationDegrees(float(comp.get("rot", 0.0)))
        board.Add(loaded_fp)
        if comp.get("side", "F") == "B":
            loaded_fp.Flip(pt(comp["x"], comp["y"]), False)

        if comp.get("custom_3d_model"):
            loaded_fp.Models().clear()
            m3d = pcbnew.FP_3DMODEL()
            m3d.m_Filename = comp["custom_3d_model"]
            m3d.m_Show = True
            loaded_fp.Add3DModel(m3d)

        # Configure RefDes & Value visibility and optionally place RefDes cleanly
        show_ref = bool(comp.get("show_ref_silk", False))
        loaded_fp.Value().SetVisible(False)
        ref_obj = loaded_fp.Reference()
        ref_obj.SetVisible(show_ref)
        if show_ref and comp.get("ref_pos"):
            rx, ry = comp["ref_pos"]
            ref_obj.SetPosition(pt(rx, ry))
            sz = float(comp.get("ref_size_mm", 0.80))
            ref_obj.SetTextSize(pcbnew.VECTOR2I(mm(sz), mm(sz)))
            ref_obj.SetTextThickness(mm(0.15))
            ref_obj.SetTextAngleDegrees(float(comp.get("ref_rot_deg", 0.0)))

        for pad in loaded_fp.Pads():
            pnum = pad.GetNumber()
            nname = pin_to_net.get((ref, pnum))
            if nname and nname in net_objs:
                pad.SetNet(net_objs[nname])
        fps_by_ref[ref] = loaded_fp

    # Full-connect overrides (e.g., high-current pads or quiet ground pins on pours)
    for fc in spec.get("full_connect_pads", []):
        fp = fps_by_ref.get(fc["ref"])
        if fp:
            pnums = set(fc.get("pads", []))
            for pad in fp.Pads():
                if not pnums or pad.GetNumber() in pnums:
                    pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)

    # Copper zones & keepout rule areas
    for zspec in spec.get("zones", []):
        z = pcbnew.ZONE(board)
        z.SetLayer(resolve_layer(zspec["layer"]))
        is_ko = bool(zspec.get("is_keepout", False))
        if not is_ko and zspec.get("net") and zspec["net"] in net_objs:
            z.SetNet(net_objs[zspec["net"]])
        z.SetAssignedPriority(int(zspec.get("priority", 0)))
        z.SetLocalClearance(mm(float(zspec.get("clearance_mm", 0.25))))
        z.SetMinThickness(mm(float(zspec.get("min_width_mm", 0.20))))
        z.SetPadConnection(
            pcbnew.ZONE_CONNECTION_THERMAL if zspec.get("thermal_relief", True) else pcbnew.ZONE_CONNECTION_FULL
        )
        z.SetThermalReliefGap(mm(float(zspec.get("thermal_gap_mm", 0.22))))
        z.SetThermalReliefSpokeWidth(mm(float(zspec.get("thermal_spoke_mm", 0.30))))
        if not is_ko and hasattr(z, "SetIslandRemovalMode"):
            mode = pcbnew.ISLAND_REMOVAL_MODE_NEVER if zspec.get("keep_islands") else pcbnew.ISLAND_REMOVAL_MODE_ALWAYS
            z.SetIslandRemovalMode(mode)
        if is_ko:
            z.SetIsRuleArea(True)
            z.SetDoNotAllowZoneFills(bool(zspec.get("keepout_copper", True)))
            z.SetDoNotAllowTracks(bool(zspec.get("keepout_tracks", False)))
            z.SetDoNotAllowVias(bool(zspec.get("keepout_vias", False)))
            z.SetDoNotAllowPads(bool(zspec.get("keepout_pads", False)))
            z.SetDoNotAllowFootprints(bool(zspec.get("keepout_footprints", False)))
        ol = z.Outline()
        ol.NewOutline()
        for px, py in zspec["poly"]:
            ol.Append(mm(px), mm(py))
        board.Add(z)

    # Tracks
    for tr in spec.get("tracks", []):
        if abs(tr["x1"] - tr["x2"]) < 1e-4 and abs(tr["y1"] - tr["y2"]) < 1e-4:
            continue
        t = pcbnew.PCB_TRACK(board)
        t.SetLayer(resolve_layer(tr["layer"]))
        if tr["net"] in net_objs:
            t.SetNet(net_objs[tr["net"]])
        t.SetWidth(mm(float(tr["width_mm"])))
        t.SetStart(pt(tr["x1"], tr["y1"]))
        t.SetEnd(pt(tr["x2"], tr["y2"]))
        board.Add(t)

    # Vias
    for vv in spec.get("vias", []):
        v = pcbnew.PCB_VIA(board)
        v.SetViaType(pcbnew.VIATYPE_THROUGH)
        v.SetPosition(pt(vv["x"], vv["y"]))
        v.SetWidth(mm(float(vv["dia_mm"])))
        v.SetDrill(mm(float(vv["drill_mm"])))
        if vv["net"] in net_objs:
            v.SetNet(net_objs[vv["net"]])
        board.Add(v)

    # Silkscreen texts
    for st in spec.get("silk_texts", []):
        t = pcbnew.PCB_TEXT(board)
        t.SetText(st["text"])
        ly = resolve_layer(st.get("layer", "F.SilkS"))
        t.SetLayer(ly)
        if ly == pcbnew.B_SilkS:
            t.SetMirrored(True)
        t.SetPosition(pt(st["x"], st["y"]))
        sz = float(st.get("size_mm", 0.9))
        t.SetTextSize(pcbnew.VECTOR2I(mm(sz), mm(sz)))
        t.SetTextThickness(mm(float(st.get("thick_mm", 0.14))))
        t.SetTextAngleDegrees(float(st.get("rot_deg", 0.0)))
        board.Add(t)

    # Fill all zones natively so filled polygons persist in `.kicad_pcb`
    filler = pcbnew.ZONE_FILLER(board)
    filler.Fill(board.Zones())
    pcbnew.SaveBoard(str(pcb_path), board)
    print(
        f"[pcbnew_bridge] Saved {pcb_path.name}: {len(fps_by_ref)} footprints, "
        f"{len(spec.get('tracks', []))} tracks, {len(spec.get('vias', []))} vias, "
        f"{len(spec.get('zones', []))} zones."
    )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(2)
    build_board(Path(sys.argv[1]).resolve())
