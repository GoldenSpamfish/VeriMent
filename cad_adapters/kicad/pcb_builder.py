"""Boards as code: check the placement, route, fill, check, and export. With KiCad 10 where it's installed, on our own where it isn't."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
import fnmatch
import json
import math
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from cad_adapters.kicad import board_writer
from cad_adapters.kicad.libraries import (
    LIBRARY_HELP,
    FootprintDef,
    FootprintLibraryCache,
    PadDef,
    ensure_kicad_lib_tables,
    find_footprint_dir,
    has_parts,
    find_kicad_cli,
    find_kicad_python,
    kicad_can_build,
)
from cad_adapters.kicad.router import MultiLayerRouter, PadObstacle, point_in_poly_with_margin
from cad_adapters.kicad.schematic import NetClassSpec, SchematicBuilder
from cad_adapters.kicad.sexpr import extract_balanced_block, iter_children, parse_sexpr
from cad_adapters.kicad.stackup import StackupSpec, resolve_stackup


@dataclass
class PlacementSpec:
    x_mm: float
    y_mm: float
    rot_deg: float = 0.0
    side: str = "F"          # "F" or "B"
    height_mm: Optional[float] = None
    custom_3d_model: Optional[str] = None
    show_ref_silk: Optional[bool] = None


@dataclass
class ZoneSpec:
    layer: str
    net: Optional[str]
    poly_mm: List[Tuple[float, float]]
    clearance_mm: float = 0.25
    min_width_mm: float = 0.20
    priority: int = 0
    thermal_relief: bool = True
    thermal_gap_mm: float = 0.22
    thermal_spoke_mm: float = 0.30
    keep_islands: bool = False
    is_keepout: bool = False
    keepout_copper: bool = True
    keepout_tracks: bool = False
    keepout_vias: bool = False
    keepout_pads: bool = False
    keepout_footprints: bool = False
    no_tht_protrusion: bool = False   # If True on B.Cu keepout, forbids THT pads inside this XY zone!


@dataclass
class RouteRule:
    net_pattern: str
    width_mm: float = 0.25
    clearance_mm: float = 0.18
    via_dia_mm: float = 0.55
    via_drill_mm: float = 0.25
    allowed_layers: Optional[List[str]] = None
    priority: int = 10


def _pad_reaches_zone_via_existing(
    router: MultiLayerRouter,
    zn: str,
    pad: PadObstacle,
    pads: Sequence[PadObstacle],
    zlist: Sequence[Tuple[str, List[Tuple[float, float]]]],
) -> bool:
    """Return True if existing custom-routed tracks/vias already connect `pad` into a zone or in-zone pad."""
    net_tracks = [t for t in router.tracks if t.net == zn]
    if not net_tracks:
        return False
    net_vias = [v for v in router.vias if v.net == zn]

    def _in_any_zone(x: float, y: float, layer: Optional[str]) -> bool:
        for ly, zp in zlist:
            if (layer is None or ly == layer) and point_in_poly_with_margin(x, y, zp, -0.35):
                return True
        return False

    # Build graph nodes from track endpoints & vias on net `zn`
    nodes: List[Tuple[float, float, Optional[str]]] = []
    for t in net_tracks:
        nodes.append((t.x1, t.y1, t.layer))
        nodes.append((t.x2, t.y2, t.layer))
    for v in net_vias:
        nodes.append((v.x, v.y, None))
    for p2 in pads:
        if p2 is not pad and (p2.is_tht or any(ly == ("B.Cu" if "B.Cu" in p2.layers else "F.Cu") and point_in_poly_with_margin(p2.x, p2.y, zp, -0.35) for ly, zp in zlist)):
            nodes.append((p2.x, p2.y, None if p2.is_tht else ("B.Cu" if "B.Cu" in p2.layers else "F.Cu")))

    # Seed BFS from track endpoints landing on `pad` (within pad envelope)
    px, py = pad.x, pad.y
    r_seed = max(0.25, 0.5 * max(pad.size_x, pad.size_y) + 0.10)
    queue: List[int] = []
    visited = set()
    for idx, (nx_, ny_, nly) in enumerate(nodes):
        if nly is None or nly in pad.layers:
            if abs(nx_ - px) <= r_seed and abs(ny_ - py) <= r_seed and math.hypot(nx_ - px, ny_ - py) <= r_seed:
                queue.append(idx)
                visited.add(idx)
    if not queue:
        return False

    # Also pre-map track segment endpoints so edges follow tracks & vias
    seg_pairs = [(2 * k, 2 * k + 1) for k in range(len(net_tracks))]
    while queue:
        cur = queue.pop(0)
        cx, cy, cly = nodes[cur]
        if cly is None and _in_any_zone(cx, cy, None):
            return True
        if cly is not None and _in_any_zone(cx, cy, cly):
            return True
        # Track edge traversal
        for u, v in seg_pairs:
            if cur == u and v not in visited:
                visited.add(v)
                queue.append(v)
            elif cur == v and u not in visited:
                visited.add(u)
                queue.append(u)
        # Vertex/via/pad proximity (<0.18mm same layer or through-via)
        for nxt, (nx_, ny_, nly) in enumerate(nodes):
            if nxt in visited:
                continue
            if (cly is None or nly is None or cly == nly) and math.hypot(cx - nx_, cy - ny_) <= 0.18:
                visited.add(nxt)
                queue.append(nxt)
    return False


def parse_kicad_netlist(net_path: Path) -> Tuple[Dict[str, Dict[str, str]], Dict[str, List[Tuple[str, str]]]]:
    """Parse a KiCad 10 `.net` S-expression file into `(components, nets)`."""
    tree = parse_sexpr(net_path.read_text(encoding="utf-8"), coerce_numbers=False)
    comps: Dict[str, Dict[str, str]] = {}
    nets: Dict[str, List[Tuple[str, str]]] = {}

    comps_node = next(iter_children(tree, "components"), None)
    if comps_node:
        for c in iter_children(comps_node, "comp"):
            ref_n = next(iter_children(c, "ref"), None)
            val_n = next(iter_children(c, "value"), None)
            fp_n = next(iter_children(c, "footprint"), None)
            ref = str(ref_n[1]) if ref_n and len(ref_n) > 1 else ""
            if not ref:
                continue
            fields: Dict[str, str] = {}
            fields_n = next(iter_children(c, "fields"), None)
            if fields_n:
                for fd in iter_children(fields_n, "field"):
                    if not isinstance(fd, list):
                        continue
                    fn_n = next(iter_children(fd, "name"), None)
                    fname = str(fn_n[1]) if fn_n and len(fn_n) > 1 else ""
                    fval = str(fd[2]) if len(fd) > 2 else ""
                    if fname and fval and fname not in ("Footprint", "Datasheet", "Reference", "Value"):
                        fields[fname] = fval
            comps[ref] = {
                "value": str(val_n[1]) if val_n and len(val_n) > 1 else "",
                "footprint": str(fp_n[1]) if fp_n and len(fp_n) > 1 else "",
                "fields": fields,
            }

    nets_node = next(iter_children(tree, "nets"), None)
    if nets_node:
        for n in iter_children(nets_node, "net"):
            name_n = next(iter_children(n, "name"), None)
            if not name_n or len(name_n) < 2:
                continue
            nname = str(name_n[1])
            if nname.startswith("/"):
                nname = nname[1:]
            nodes: List[Tuple[str, str]] = []
            for nd in iter_children(n, "node"):
                r_n = next(iter_children(nd, "ref"), None)
                p_n = next(iter_children(nd, "pin"), None)
                if r_n and p_n and len(r_n) > 1 and len(p_n) > 1:
                    nodes.append((str(r_n[1]), str(p_n[1])))
            if nodes:
                nets[nname] = nodes
    return comps, nets


def _inject_stackup_into_pcb(pcb_path: Path, stackup: StackupSpec) -> None:
    """Write physical `StackupSpec` thickness/Er/tanD into `.kicad_pcb` `(setup ...)` and sync copper layer roles in `(layers ...)`."""
    txt = pcb_path.read_text(encoding="utf-8")
    setup_blk = extract_balanced_block(txt, "(setup")
    if not setup_blk:
        return
    stackup_blk = extract_balanced_block(setup_blk, "(stackup")
    new_stackup = "\n".join(stackup.to_kicad_sexpr_lines())
    if stackup_blk:
        new_setup = setup_blk.replace(stackup_blk, new_stackup, 1)
    else:
        # Insert right after (setup
        idx = setup_blk.find("\n")
        if idx < 0:
            new_setup = setup_blk[:-1] + "\n" + new_stackup + "\n\t)"
        else:
            new_setup = setup_blk[: idx + 1] + new_stackup + "\n" + setup_blk[idx + 1 :]
    txt_out = txt.replace(setup_blk, new_setup, 1)

    layers_blk = extract_balanced_block(txt_out, "(layers")
    if layers_blk:
        role_map = {"plane": "power", "mixed": "mixed", "signal": "signal"}
        new_layers = layers_blk
        for ly in stackup.copper_layers:
            ktype = role_map.get(getattr(ly, "role", "signal"), "signal")
            pat = re.compile(rf'(\(\s*\d+\s+"{re.escape(ly.name)}"\s+)(?:signal|power|mixed|jumper)\b')
            new_layers = pat.sub(rf"\g<1>{ktype}", new_layers, count=1)
        if new_layers != layers_blk:
            txt_out = txt_out.replace(layers_blk, new_layers, 1)

    rough_items = [
        f"{ly.name}={float(getattr(ly, 'roughness_um', 0.7)):.3g}"
        for ly in stackup.copper_layers
    ]
    r_line = f'\t\t(comment 9 "veriment_roughness_um:{",".join(rough_items)}")'
    tb_blk = extract_balanced_block(txt_out, "(title_block")
    if tb_blk:
        new_tb = re.sub(r'\n?\s*\(comment\s+9\s+"veriment_roughness_um:[^"]*"\)', "", tb_blk)
        idx_end = new_tb.rfind(")")
        if idx_end >= 0:
            new_tb = new_tb[:idx_end].rstrip() + "\n" + r_line + "\n\t)"
            txt_out = txt_out.replace(tb_blk, new_tb, 1)
    else:
        setup_now = extract_balanced_block(txt_out, "(setup")
        if setup_now:
            txt_out = txt_out.replace(setup_now, f"(title_block\n{r_line}\n\t)\n\t" + setup_now, 1)

    pcb_path.write_text(txt_out, encoding="utf-8")


class PCBBuilder:
    """End-to-end KiCad 10 PCB layout generator, validator, router & exporter."""

    def __init__(
        self,
        project_name: str,
        board_w_mm: float,
        board_h_mm: float,
        *,
        corner_r_mm: float = 2.0,
        outline_polygon: Optional[List[Tuple[float, float]]] = None,
        stackup: str | StackupSpec = "JLC_4L_7628_1OZ",
        routable_layers: Optional[List[str]] = None,
        grid_mm: float = 0.25,
        extra_footprint_dirs: Optional[List[Path]] = None,
        max_height_f_mm: Optional[float] = None,
        max_height_b_mm: Optional[float] = None,
        fp_cache: Optional[FootprintLibraryCache] = None,
        show_ref_silk_default: bool = True,
    ) -> None:
        self.project_name = project_name
        self.board_w = float(board_w_mm)
        self.board_h = float(board_h_mm)
        self.corner_r = float(corner_r_mm)
        self.outline_polygon = outline_polygon
        self.stackup = resolve_stackup(stackup)
        self.routable_layers = routable_layers or ["F.Cu", "B.Cu"]
        self.grid_mm = float(grid_mm)
        self.extra_footprint_dirs = [Path(d) for d in (extra_footprint_dirs or [])]
        self.max_height_f_mm = max_height_f_mm
        self.max_height_b_mm = max_height_b_mm
        self.fp_cache = fp_cache or FootprintLibraryCache()
        self.show_ref_silk_default = bool(show_ref_silk_default)

        self.placements: Dict[str, PlacementSpec] = {}
        self.zones: List[ZoneSpec] = []
        self.route_rules: List[RouteRule] = []
        self.full_connect_pads: List[Dict[str, Any]] = []
        self.tight_clearance_refs: Dict[str, float] = {}

    def place(
        self,
        ref: str,
        x_mm: float,
        y_mm: float,
        rot_deg: float = 0.0,
        side: str = "F",
        *,
        height_mm: Optional[float] = None,
        custom_3d_model: Optional[str] = None,
        show_ref_silk: Optional[bool] = None,
    ) -> None:
        self.placements[ref] = PlacementSpec(
            x_mm=x_mm,
            y_mm=y_mm,
            rot_deg=rot_deg,
            side=side,
            height_mm=height_mm,
            custom_3d_model=custom_3d_model,
            show_ref_silk=show_ref_silk,
        )

    def inset_board_polygon(self, inset_mm: float = 0.5) -> List[Tuple[float, float]]:
        """Return a clean inset polygon matching the rounded rectangle (or custom polygon) for copper pours."""
        if self.outline_polygon:
            # Simple centroid-inward inset fallback for convex/near-convex polygons
            cx = sum(p[0] for p in self.outline_polygon) / len(self.outline_polygon)
            cy = sum(p[1] for p in self.outline_polygon) / len(self.outline_polygon)
            out: List[Tuple[float, float]] = []
            for x, y in self.outline_polygon:
                dx, dy = x - cx, y - cy
                ln = max(math.hypot(dx, dy), 1e-6)
                out.append((x - inset_mm * dx / ln, y - inset_mm * dy / ln))
            return out
        w, h, r = self.board_w, self.board_h, self.corner_r
        ri = max(0.0, r - inset_mm)
        if ri <= 0.1:
            return [(inset_mm, inset_mm), (w - inset_mm, inset_mm), (w - inset_mm, h - inset_mm), (inset_mm, h - inset_mm)]
        # Approximate each rounded corner cleanly with 3 points so copper clears Edge.Cuts arcs!
        pts: List[Tuple[float, float]] = []
        corners = [
            (w - inset_mm - ri, inset_mm + ri, -90.0, 0.0),
            (w - inset_mm - ri, h - inset_mm - ri, 0.0, 90.0),
            (inset_mm + ri, h - inset_mm - ri, 90.0, 180.0),
            (inset_mm + ri, inset_mm + ri, 180.0, 270.0),
        ]
        for cx, cy, a0, a1 in corners:
            for k in (0.0, 0.5, 1.0):
                ang = math.radians(a0 + (a1 - a0) * k)
                pts.append((round(cx + ri * math.cos(ang), 3), round(cy + ri * math.sin(ang), 3)))
        return pts

    def add_zone(self, zone: ZoneSpec) -> None:
        self.zones.append(zone)

    def add_route_rule(self, rule: RouteRule) -> None:
        self.route_rules.append(rule)

    def set_full_connect(self, ref: str, pads: Sequence[str] = ()) -> None:
        self.full_connect_pads.append({"ref": ref, "pads": list(pads)})

    def _rule_for_net(self, net_name: str, default_w: float = 0.25, default_clr: float = 0.18) -> RouteRule:
        matches = [r for r in self.route_rules if fnmatch.fnmatch(net_name, r.net_pattern)]
        if matches:
            matches.sort(key=lambda r: r.priority)
            return matches[0]
        return RouteRule(net_name, width_mm=default_w, clearance_mm=default_clr)

    def _sync_route_rules_to_netclasses(self, sch_builder: SchematicBuilder) -> None:
        """Auto-sync RouteRule clearances into SchematicBuilder.netclasses when not already set in DRC."""
        existing_names = {nc.name for nc in sch_builder.netclasses}
        for idx_r, rule in enumerate(sorted(self.route_rules, key=lambda r: r.priority)):
            pat = rule.net_pattern
            already_in_nc = any(
                nc.name != "Default"
                and (
                    nc.name == pat
                    or pat in nc.patterns
                    or any(fnmatch.fnmatchcase(pat, p) for p in nc.patterns)
                )
                for nc in sch_builder.netclasses
            )
            tok = pat.strip("*?")
            already_in_dru = any(
                (pat in cdr.condition or (tok and tok in cdr.condition))
                and any("clearance" in c.lower() for c in cdr.constraints)
                for cdr in sch_builder.custom_drc_rules
            )
            if already_in_nc or already_in_dru:
                continue
            if pat == "*":
                for nc in sch_builder.netclasses:
                    if nc.name == "Default":
                        nc.clearance = max(float(nc.clearance), float(rule.clearance_mm))
                continue
            base = re.sub(r"[^A-Za-z0-9_]+", "_", pat).strip("_") or f"Rule_{idx_r}"
            nc_name = base
            suffix = 1
            while nc_name in existing_names:
                nc_name = f"{base}_{suffix}"
                suffix += 1
            existing_names.add(nc_name)
            sch_builder.add_netclass(
                NetClassSpec(
                    name=nc_name,
                    clearance=float(rule.clearance_mm),
                    track_width=float(rule.width_mm),
                    via_diameter=float(rule.via_dia_mm),
                    via_drill=float(rule.via_drill_mm),
                    patterns=[pat],
                    priority=int(rule.priority),
                )
            )

    def validate_placements(
        self,
        comps: Dict[str, Dict[str, str]],
        fp_defs: Dict[str, FootprintDef],
    ) -> List[str]:
        """Mathematical pre-route placement check (bounds, courtyards, THT-vs-SMD, keepouts, heights)."""
        errors: List[str] = []
        missing = sorted(set(comps.keys()) - set(self.placements.keys()))
        if missing:
            errors.append(f"Missing placements for components: {missing}")
            return errors

        bboxes: Dict[str, Tuple[str, float, float, float, float]] = {}
        t_pads_by_ref: Dict[str, List[PadDef]] = {}

        for ref, pl in self.placements.items():
            if ref not in fp_defs:
                continue
            fd = fp_defs[ref]
            bx1, by1, bx2, by2 = fd.transformed_courtyard(pl.x_mm, pl.y_mm, pl.rot_deg, pl.side)
            bboxes[ref] = (pl.side, bx1, by1, bx2, by2)
            t_pads_by_ref[ref] = fd.transformed_pads(pl.x_mm, pl.y_mm, pl.rot_deg, pl.side)

            if bx1 < -0.20 or by1 < -0.20 or bx2 > self.board_w + 0.20 or by2 > self.board_h + 0.20:
                errors.append(f"Out of bounds {ref} ({pl.side}): X=[{bx1:.2f},{bx2:.2f}] Y=[{by1:.2f},{by2:.2f}]")
            if pl.height_mm is not None:
                lim = self.max_height_f_mm if pl.side == "F" else self.max_height_b_mm
                if lim is not None and pl.height_mm > lim:
                    errors.append(f"Height exceeded for {ref} ({pl.side}): {pl.height_mm:.2f} mm > {lim:.2f} mm")

        # Same-side courtyard overlaps
        refs = sorted(bboxes.keys())
        for i in range(len(refs)):
            r1 = refs[i]
            s1, ax1, ay1, ax2, ay2 = bboxes[r1]
            for j in range(i + 1, len(refs)):
                r2 = refs[j]
                s2, bx1, by1, bx2, by2 = bboxes[r2]
                if s1 != s2:
                    continue
                ox = min(ax2, bx2) - max(ax1, bx1)
                oy = min(ay2, by2) - max(ay1, by1)
                if ox > 0.03 and oy > 0.03:
                    errors.append(f"Courtyard overlap ({s1}): {r1} <-> {r2} ({ox:.2f} x {oy:.2f} mm)")

        # THT pads colliding with opposite-side courtyards & no_tht_protrusion keepouts
        for ref_t, pads in t_pads_by_ref.items():
            for pad in pads:
                if not pad.is_tht:
                    continue
                pr = max(pad.size_x, pad.size_y, pad.drill) * 0.5 + 0.25
                for ref_b, (sb, bx1, by1, bx2, by2) in bboxes.items():
                    if sb == "B" and ref_b != ref_t:
                        if (bx1 - pr <= pad.x <= bx2 + pr) and (by1 - pr <= pad.y <= by2 + pr):
                            errors.append(
                                f"THT pin {ref_t}.{pad.number} ({pad.x:.1f},{pad.y:.1f}) collides with B.Cu component {ref_b}"
                            )
                for z in self.zones:
                    if not z.is_keepout or len(z.poly_mm) < 3:
                        continue
                    if not (z.no_tht_protrusion or (z.layer == "B.Cu" and (z.keepout_pads or z.keepout_footprints))):
                        continue
                    if point_in_poly_with_margin(pad.x, pad.y, z.poly_mm, margin_mm=pr):
                        errors.append(
                            f"THT pin {ref_t}.{pad.number} ({pad.x:.1f},{pad.y:.1f}) violates B.Cu/no-THT keepout!"
                        )

        # Keepout footprints checks
        for z in self.zones:
            if z.is_keepout and z.keepout_footprints:
                xs = [p[0] for p in z.poly_mm]
                ys = [p[1] for p in z.poly_mm]
                kx1, ky1, kx2, ky2 = min(xs), min(ys), max(xs), max(ys)
                for ref, (side, bx1, by1, bx2, by2) in bboxes.items():
                    if ((side == "F" and z.layer == "F.Cu") or (side == "B" and z.layer == "B.Cu")):
                        if min(bx2, kx2) > max(bx1, kx1) and min(by2, ky2) > max(by1, ky1):
                            errors.append(f"Component {ref} ({side}) violates {z.layer} footprint keepout [{kx1:.1f}..{kx2:.1f}, {ky1:.1f}..{ky2:.1f}]")

        return errors

    def build(
        self,
        out_dir: Path,
        sch_builder: SchematicBuilder,
        *,
        route_hook: Optional[Callable[[MultiLayerRouter, Dict[str, Any]], None]] = None,
        auto_route_remaining: bool = True,
        skip_nets: Sequence[str] = (),
        run_erc: bool = True,
        run_drc: bool = True,
        export_manufacturing: bool = False,
        export_renders: bool = False,
        fail_on_erc_drc: bool = True,
    ) -> Dict[str, Any]:
        out_dir = Path(out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        ensure_kicad_lib_tables()
        own = not kicad_can_build()  # no KiCad 10 here, so Veriment writes and checks the same files itself
        kicad_cli, kicad_py = (None, None) if own else (find_kicad_cli(), find_kicad_python())
        if own and not self.extra_footprint_dirs and not has_parts(get=True):
            raise RuntimeError(LIBRARY_HELP)

        # 1. Sync RouteRule clearances into netclasses if absent, then write schematic + project + rules + BOM
        self._sync_route_rules_to_netclasses(sch_builder)
        sch_files = sch_builder.write(out_dir)
        sch_path = sch_files["sch"]
        net_path = out_dir / f"{self.project_name}.net"
        pcb_path = out_dir / f"{self.project_name}.kicad_pcb"

        # 2. Parts and nets: read from the schematic here, or exported by KiCad
        if own:
            sch_path.write_text(board_writer.schematic_for_everyone(sch_path.read_text(encoding="utf-8")), encoding="utf-8")
            comps, nets = board_writer.netlist(sch_path)
            net_path.unlink(missing_ok=True)
        else:
            p_net = subprocess.run(
                [str(kicad_cli), "sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(net_path), str(sch_path)],
                capture_output=True, text=True, timeout=60,
            )
            if p_net.returncode != 0 or not net_path.exists():
                raise RuntimeError(f"kicad-cli netlist export failed: {p_net.stderr}\n{p_net.stdout}")

            comps, nets = parse_kicad_netlist(net_path)
        net_names = sorted(nets.keys())
        net_codes = {n: i + 1 for i, n in enumerate(net_names)}

        pin_to_net: List[Tuple[str, str, str]] = []
        pin_to_net_map: Dict[Tuple[str, str], str] = {}
        for nname, nodes in nets.items():
            for ref, pnum in nodes:
                pin_to_net.append((ref, pnum, nname))
                pin_to_net_map[(ref, pnum)] = nname

        # 3. Load footprints and validate placement BEFORE routing
        fp_defs: Dict[str, FootprintDef] = {}
        for ref, info in comps.items():
            fp_defs[ref] = self.fp_cache.load(info["footprint"], extra_search_dirs=self.extra_footprint_dirs)

        place_errs = self.validate_placements(comps, fp_defs)
        if place_errs:
            raise ValueError("Pre-route placement validation failed:\n  - " + "\n  - ".join(place_errs))

        # 4. Initialize MultiLayerRouter & register pads + keepouts
        rules_cfg = sch_builder.design_rules
        router = MultiLayerRouter(
            self.board_w,
            self.board_h,
            self.routable_layers,
            grid_mm=self.grid_mm,
            edge_clearance_mm=float(rules_cfg.get("min_copper_edge_clearance", 0.40)),
            hole_to_hole_mm=float(rules_cfg.get("min_hole_to_hole", 0.40)),
            hole_to_copper_mm=float(rules_cfg.get("min_hole_clearance", 0.25)),
            board_polygon=self.outline_polygon,
        )

        # Register keepouts (preserve exact polygonal masks so circular hole keepouts don't bloat into bounding squares)
        for z in self.zones:
            if z.is_keepout and (z.keepout_tracks or z.keepout_vias):
                if len(z.poly_mm) >= 3:
                    router.mark_keepout_poly(
                        [z.layer], z.poly_mm,
                        block_tracks=z.keepout_tracks, block_vias=z.keepout_vias,
                    )

        # Register pads
        pad_lookup: Dict[Tuple[str, str], PadObstacle] = {}
        pad_lookup_all: Dict[Tuple[str, str], List[PadObstacle]] = {}
        for ref, pl in self.placements.items():
            if ref not in fp_defs:
                continue
            for tp in fp_defs[ref].transformed_pads(pl.x_mm, pl.y_mm, pl.rot_deg, pl.side):
                nname = pin_to_net_map.get((ref, tp.number), "")
                ncode = net_codes.get(nname, 0)
                obs = PadObstacle(
                    ref=ref,
                    pad_num=tp.number,
                    net=nname,
                    net_code=ncode,
                    x=tp.x,
                    y=tp.y,
                    size_x=tp.size_x,
                    size_y=tp.size_y,
                    angle=tp.angle,
                    drill=tp.drill_x,
                    is_tht=tp.is_tht,
                    is_npth=tp.is_npth,
                    layers=tp.layers,
                    pad_clearance=self.tight_clearance_refs.get(ref, 0.06),
                )
                router.register_pad(obs, tight_clearance=self.tight_clearance_refs.get(ref))
                pad_lookup[(ref, tp.number)] = obs
                pad_lookup_all.setdefault((ref, tp.number), []).append(obs)

        # 5. Execute custom route hook (diff pairs, escapes, power trunks, Faraday fences)
        ctx = {
            "comps": comps,
            "nets": nets,
            "net_codes": net_codes,
            "pad_lookup": pad_lookup,
            "pad_lookup_all": pad_lookup_all,
            "placements": self.placements,
            "fp_defs": fp_defs,
            "stackup": self.stackup,
        }
        if route_hook is not None:
            route_hook(router, ctx)

        # 6. Auto-route plane fanouts & remaining point-to-point nets via Prim MST + A*
        failed_segments: List[Tuple[str, str, str]] = []
        skip_set = set(skip_nets)
        if auto_route_remaining:
            zone_polys_by_net: Dict[str, List[Tuple[str, List[Tuple[float, float]]]]] = {}
            for z in self.zones:
                if not z.is_keepout and z.net and len(z.poly_mm) >= 3:
                    zone_polys_by_net.setdefault(z.net, []).append((z.layer, z.poly_mm))

            # First fan out SMD pads belonging to plane/zone nets onto their internal/opposite copper planes!
            unconnected_plane_pads: Dict[str, List[PadObstacle]] = {}
            connected_plane_pads: Dict[str, List[PadObstacle]] = {}
            fan_offsets = [
                (0.95, 0.0), (-0.95, 0.0), (0.0, 0.95), (0.0, -0.95),
                (1.35, 0.0), (-1.35, 0.0), (0.0, 1.35), (0.0, -1.35),
                (1.05, 1.05), (-1.05, 1.05), (1.05, -1.05), (-1.05, -1.05),
                (1.90, 0.0), (-1.90, 0.0), (0.0, 1.90), (0.0, -1.90),
                (2.60, 0.0), (-2.60, 0.0), (0.0, 2.60), (0.0, -2.60),
            ]
            for zn, zlist in zone_polys_by_net.items():
                if zn in skip_set or zn not in nets:
                    continue
                ncode = net_codes[zn]
                rule = self._rule_for_net(zn, default_w=0.25, default_clr=0.20)
                pads = [obs for (r, p) in nets[zn] for obs in pad_lookup_all.get((r, p), [])]
                for p in pads:
                    if p.is_tht:
                        in_any = any(point_in_poly_with_margin(p.x, p.y, zp, -0.35) for _, zp in zlist)
                        if in_any:
                            connected_plane_pads.setdefault(zn, []).append(p)
                        else:
                            unconnected_plane_pads.setdefault(zn, []).append(p)
                        continue
                    # SMD pad: already directly on a same-layer zone?
                    pad_side = "B.Cu" if "B.Cu" in p.layers else "F.Cu"
                    direct_hit = any(ly == pad_side and point_in_poly_with_margin(p.x, p.y, zp, -0.35) for ly, zp in zlist)
                    if direct_hit:
                        connected_plane_pads.setdefault(zn, []).append(p)
                        continue
                    # Already connected via custom route_hook tracks to any zone via or in-zone THT pad?
                    if _pad_reaches_zone_via_existing(router, zn, p, pads, zlist):
                        connected_plane_pads.setdefault(zn, []).append(p)
                        continue
                    # Try dropping a fanout via into any zone polygon containing `(vx, vy)`
                    placed_v = False
                    li = router.layer_to_idx.get(pad_side, 0)
                    stub_w = min(max(rule.width_mm, 0.22), max(min(p.size_x, p.size_y) * 0.85, 0.22))
                    for k_off, (ox, oy) in enumerate([*fan_offsets, *fan_offsets]):
                        vx, vy = p.x + ox, p.y + oy
                        if k_off < len(fan_offsets) and router.in_small_pad(vx, vy):
                            continue  # beside a pad first, and in one only when there's no other way
                        if not any(point_in_poly_with_margin(vx, vy, zp, -0.45) for _, zp in zlist):
                            continue
                        if not router.via_ok(vx, vy, rule.via_dia_mm, rule.via_drill_mm, ncode, max(rule.clearance_mm, 0.20)):
                            continue
                        # Verify stub line doesn't cross foreign copper
                        steps = max(2, int(math.ceil(math.hypot(ox, oy) / max(router.g * 0.6, 0.12))))
                        line_ok = True
                        for st in range(1, steps):
                            ts = st / steps
                            ix_s, iy_s = router._to_ij(p.x + ox * ts, p.y + oy * ts)
                            c_val = int(router.occ[li, iy_s, ix_s])
                            if c_val != 0 and c_val != ncode:
                                line_ok = False
                                break
                        if not line_ok:
                            continue
                        router.add_track_and_mark(zn, ncode, li, p.x, p.y, vx, vy, stub_w)
                        router.add_via_and_mark(zn, ncode, vx, vy, rule.via_dia_mm, rule.via_drill_mm)
                        placed_v = True
                        break
                    if placed_v:
                        connected_plane_pads.setdefault(zn, []).append(p)
                    else:
                        unconnected_plane_pads.setdefault(zn, []).append(p)

            # Bridge any plane pads that couldn't reach a zone directly
            for zn, plist in unconnected_plane_pads.items():
                ncode = net_codes[zn]
                rule = self._rule_for_net(zn, default_w=0.25, default_clr=0.20)
                allow_idxs = (
                    [router.layer_to_idx[ly] for ly in rule.allowed_layers if ly in router.layer_to_idx]
                    if rule.allowed_layers else list(range(router.nl))
                )
                targets = connected_plane_pads.get(zn, [])
                for p in plist:
                    if not targets:
                        targets.append(p)
                        continue
                    tgt = min(targets, key=lambda q: math.hypot(q.x - p.x, q.y - p.y))
                    la = allow_idxs[0] if p.is_tht else (router.layer_to_idx.get("B.Cu", allow_idxs[-1]) if "B.Cu" in p.layers else allow_idxs[0])
                    lb = allow_idxs[0] if tgt.is_tht else (router.layer_to_idx.get("B.Cu", allow_idxs[-1]) if "B.Cu" in tgt.layers else allow_idxs[0])
                    ok = router.route_two_points(
                        zn, ncode, (p.x, p.y, la), (tgt.x, tgt.y, lb),
                        min(rule.width_mm, 0.35), rule.clearance_mm, rule.via_dia_mm, rule.via_drill_mm,
                        allowed_layers=allow_idxs,
                    )
                    if not ok:
                        failed_segments.append((zn, f"{p.ref}.{p.pad_num}", f"{tgt.ref}.{tgt.pad_num}"))
                    targets.append(p)

            zone_nets = set(zone_polys_by_net.keys())
            ordered_nets = sorted(
                [n for n in net_names if n not in skip_set and n not in zone_nets],
                key=lambda n: (self._rule_for_net(n).priority, len(nets.get(n, []))),
            )
            for nname in ordered_nets:
                ncode = net_codes[nname]
                rule = self._rule_for_net(nname)
                allow_idxs = (
                    [router.layer_to_idx[ly] for ly in rule.allowed_layers if ly in router.layer_to_idx]
                    if rule.allowed_layers
                    else list(range(router.nl))
                )
                pads = [obs for (r, p) in nets[nname] for obs in pad_lookup_all.get((r, p), [])]
                if len(pads) < 2:
                    continue

                # Build MST on Euclidean distance
                connected = [pads[0]]
                remaining = list(pads[1:])
                while remaining:
                    best_pair = None
                    best_b_idx = 0
                    best_d = 1e12
                    for a in connected:
                        for b_idx, b in enumerate(remaining):
                            d = math.hypot(a.x - b.x, a.y - b.y)
                            if d < best_d:
                                best_d = d
                                best_pair = (a, b)
                                best_b_idx = b_idx
                    a, b = best_pair  # type: ignore[misc]
                    la = allow_idxs[0] if a.is_tht else (router.layer_to_idx.get("B.Cu", allow_idxs[-1]) if "B.Cu" in a.layers else allow_idxs[0])
                    lb = allow_idxs[0] if b.is_tht else (router.layer_to_idx.get("B.Cu", allow_idxs[-1]) if "B.Cu" in b.layers else allow_idxs[0])
                    ok = router.route_two_points(
                        nname, ncode,
                        (a.x, a.y, la), (b.x, b.y, lb),
                        rule.width_mm, rule.clearance_mm, rule.via_dia_mm, rule.via_drill_mm,
                        allowed_layers=allow_idxs,
                    )
                    if not ok and (a.is_tht or b.is_tht):
                        alt_la = (1 - la) if (a.is_tht and router.nl > 1) else la
                        alt_lb = (1 - lb) if (b.is_tht and router.nl > 1) else lb
                        ok = router.route_two_points(
                            nname, ncode,
                            (a.x, a.y, alt_la), (b.x, b.y, alt_lb),
                            rule.width_mm, rule.clearance_mm, rule.via_dia_mm, rule.via_drill_mm,
                            allowed_layers=allow_idxs,
                        )
                    if not ok:
                        # Bounded fallback retry to nearest existing track/via nodes (avoid 100k-node stalls on blocked pads)
                        cands = list(router.net_nodes.get(ncode, []))
                        cands.sort(key=lambda q: math.hypot(q[0] - b.x, q[1] - b.y))
                        for cp in cands[:4]:
                            ok = router.route_two_points(
                                nname, ncode, cp, (b.x, b.y, lb),
                                max(0.16, min(rule.width_mm, 0.20)), max(0.15, rule.clearance_mm * 0.85),
                                rule.via_dia_mm, rule.via_drill_mm, allowed_layers=allow_idxs,
                                max_expansions=25000,
                            )
                            if ok:
                                break
                    if not ok:
                        failed_segments.append((nname, f"{a.ref}.{a.pad_num}", f"{b.ref}.{b.pad_num}"))
                    connected.append(b)
                    remaining.pop(best_b_idx)

        # Post-route keepout enforcement (catches any manual route_hook violation as well as auto-router bugs!)
        ko_errs: List[str] = []
        for z in self.zones:
            if not z.is_keepout or len(z.poly_mm) < 3:
                continue
            if z.keepout_tracks:
                for tr in router.tracks:
                    if tr.layer != z.layer:
                        continue
                    n_chk = max(2, int(math.ceil(tr.length_mm / 0.20)) + 1)
                    for k in range(n_chk):
                        u = k / max(n_chk - 1, 1)
                        px = tr.x1 + (tr.x2 - tr.x1) * u
                        py = tr.y1 + (tr.y2 - tr.y1) * u
                        if point_in_poly_with_margin(px, py, z.poly_mm, 0.5 * tr.width_mm - 0.02):
                            ko_errs.append(f"Track {tr.net} on {tr.layer} enters keepout at ({px:.2f},{py:.2f})")
                            break
            if z.keepout_vias:
                for vv in router.vias:
                    if point_in_poly_with_margin(vv.x, vv.y, z.poly_mm, 0.5 * vv.dia_mm - 0.02):
                        ko_errs.append(f"Via {vv.net} at ({vv.x:.2f},{vv.y:.2f}) violates {z.layer} keepout")
        if ko_errs:
            raise ValueError("Post-route keepout violation(s):\n  - " + "\n  - ".join(ko_errs[:15]))

        # Block silkscreen placement over every footprint courtyard (+0.15 mm silk outline margin)
        for r_c, pl_c in self.placements.items():
            fd_c = fp_defs.get(r_c)
            if fd_c is not None:
                cx1, cy1, cx2, cy2 = fd_c.transformed_courtyard(pl_c.x_mm, pl_c.y_mm, pl_c.rot_deg, pl_c.side)
                cbox = (cx1 - 0.15, cy1 - 0.15, cx2 + 0.15, cy2 + 0.15)
                if pl_c.side == "B":
                    router.silk_block_boxes_b.append(cbox)
                else:
                    router.silk_block_boxes_f.append(cbox)

        # Reserve verified pad/via/hole-clear visible RefDes silkscreen spots & mark THT/mech parts excluded from SMT CPL
        comp_specs: List[Dict[str, Any]] = []
        sch_comp_map = {c.ref: c for c in getattr(sch_builder, "components", [])}
        for ref in sorted(comps.keys()):
            pl = self.placements[ref]
            fp_id = comps[ref]["footprint"]
            fp_id_l = fp_id.lower()
            fp_def = fp_defs.get(ref)
            in_bom = bool(sch_comp_map[ref].in_bom) if ref in sch_comp_map else True
            is_mech = (not in_bom) or ("mountinghole" in fp_id_l) or ("fiducial" in fp_id_l)
            all_tht = bool(fp_def and fp_def.pads) and all(p.is_tht or p.is_npth for p in fp_def.pads)
            exclude_from_pos = is_mech or all_tht

            want_ref = self.show_ref_silk_default if pl.show_ref_silk is None else bool(pl.show_ref_silk)
            if is_mech and pl.show_ref_silk is None:
                want_ref = False
            ref_pos = None
            ref_visible = False
            if want_ref:
                silk_layer = "B.SilkS" if pl.side == "B" else "F.SilkS"
                spot = router.reserve_clean_silk_spot(
                    ref, pl.x_mm, pl.y_mm,
                    layer=silk_layer, size_mm=0.80,
                    search_radii=(1.6, 2.5, 3.5, 4.6, 5.8, 7.2, 8.8, 10.5),
                )
                if spot is not None:
                    ref_pos = [round(spot[0], 3), round(spot[1], 3)]
                    ref_visible = True

            comp_specs.append({
                "ref": ref,
                "value": comps[ref]["value"],
                "footprint": fp_id,
                "x": pl.x_mm,
                "y": pl.y_mm,
                "rot": pl.rot_deg,
                "side": pl.side,
                "custom_3d_model": pl.custom_3d_model,
                "show_ref_silk": ref_visible,
                "ref_pos": ref_pos,
                "ref_size_mm": 0.80,
                "in_bom": in_bom,
                "exclude_from_pos_files": exclude_from_pos,
                "fields": {
                    k: v
                    for k, v in (sch_comp_map[ref].fields if ref in sch_comp_map else comps[ref].get("fields", {})).items()
                    if k and v and k not in ("Footprint", "Datasheet", "Reference", "Value")
                },
            })

        # 7. Emit JSON build spec & run KiCad `pcbnew_bridge.py`
        bridge_spec = {
            "pcb_path": str(pcb_path),
            "footprint_dir": str(find_footprint_dir() or ""),
            "extra_footprint_dirs": [str(d) for d in self.extra_footprint_dirs],
            "copper_layer_count": self.stackup.copper_layer_count,
            "board_thickness_mm": self.stackup.total_thickness_mm,
            "board_w_mm": self.board_w,
            "board_h_mm": self.board_h,
            "corner_r_mm": self.corner_r,
            "outline_polygon": self.outline_polygon,
            "design_rules": rules_cfg,
            "nets": net_names,
            "pin_to_net": pin_to_net,
            "components": comp_specs,
            "full_connect_pads": self.full_connect_pads,
            "zones": [
                {
                    "layer": z.layer,
                    "net": z.net,
                    "poly": z.poly_mm,
                    "clearance_mm": z.clearance_mm,
                    "min_width_mm": z.min_width_mm,
                    "priority": z.priority,
                    "thermal_relief": z.thermal_relief,
                    "thermal_gap_mm": z.thermal_gap_mm,
                    "thermal_spoke_mm": z.thermal_spoke_mm,
                    "keep_islands": z.keep_islands,
                    "is_keepout": z.is_keepout,
                    "keepout_copper": z.keepout_copper,
                    "keepout_tracks": z.keepout_tracks,
                    "keepout_vias": z.keepout_vias,
                    "keepout_pads": z.keepout_pads,
                    "keepout_footprints": z.keepout_footprints,
                }
                for z in self.zones
            ],
            "tracks": [
                {
                    "layer": t.layer,
                    "net": t.net,
                    "x1": t.x1,
                    "y1": t.y1,
                    "x2": t.x2,
                    "y2": t.y2,
                    "width_mm": t.width_mm,
                }
                for t in router.tracks
            ],
            "vias": [
                {"net": v.net, "x": v.x, "y": v.y, "dia_mm": v.dia_mm, "drill_mm": v.drill_mm}
                for v in router.vias
            ],
            "silk_texts": [
                {
                    "text": s.text,
                    "x": s.x,
                    "y": s.y,
                    "layer": s.layer,
                    "size_mm": s.size_mm,
                    "thick_mm": s.thick_mm,
                    "rot_deg": s.rot_deg,
                }
                for s in router.silk_texts
            ],
        }
        spec_json = out_dir / "_pcbnew_build_spec.json"
        spec_json.write_text(json.dumps(bridge_spec, indent=2), encoding="utf-8")

        if own:
            board_writer.write_board(bridge_spec, self.stackup)
        else:
            bridge_py = Path(__file__).resolve().parent / "pcbnew_bridge.py"
            p_br = subprocess.run([str(kicad_py), str(bridge_py), str(spec_json)], capture_output=True, text=True, timeout=120)
            if p_br.returncode != 0 or not pcb_path.exists():
                raise RuntimeError(f"pcbnew_bridge failed ({p_br.returncode}):\n{p_br.stderr}\n{p_br.stdout}")

            # Inject accurate physical dielectric & copper stackup into .kicad_pcb
            _inject_stackup_into_pcb(pcb_path, self.stackup)

            # Re-fill zones via kicad-cli so saved .kicad_pcb obeys .kicad_pro/.kicad_dru & NPTH hole clearances
            refill_json = out_dir / "_zone_refill_tmp.json"
            subprocess.run(
                [
                    str(kicad_cli), "pcb", "drc",
                    "--refill-zones", "--save-board",
                    "--format", "json", "-o", str(refill_json), str(pcb_path),
                ],
                capture_output=True, text=True, timeout=120,
            )
            refill_json.unlink(missing_ok=True)
            _inject_stackup_into_pcb(pcb_path, self.stackup)

        result: Dict[str, Any] = {
            "project_name": self.project_name,
            "sch_path": str(sch_path),
            "pcb_path": str(pcb_path),
            "pro_path": str(sch_files["pro"]),
            "bom_path": str(sch_files["bom"]),
            "net_path": "" if own else str(net_path),
            "made_with": "Veriment" if own else "KiCad",
            "failed_route_segments": failed_segments,
            "track_count": len(router.tracks),
            "via_count": len(router.vias),
            "vias_in_pads": sum(router.in_small_pad(v.x, v.y) for v in router.vias),  # these need filled vias, which cost extra
            "component_count": len(comps),
        }

        # 8. ERC and DRC: Veriment's own without KiCad, KiCad's otherwise
        if own and (run_erc or run_drc):
            from cad_adapters.kicad import board_check

            def tally(rows: Sequence[Dict[str, Any]], sev: str) -> int:
                return sum(1 for v in rows if v.get("severity") == sev and not v.get("excluded"))

            if run_erc:
                rep = board_check.check_schematic(sch_path)
                erc_json = out_dir / "erc_report.json"
                erc_json.write_text(json.dumps(rep, indent=1), encoding="utf-8")
                rows = [v for sh in rep["sheets"] for v in sh["violations"]]
                result.update(erc_report=str(erc_json), erc_errors=tally(rows, "error"), erc_warnings=tally(rows, "warning"))
            if run_drc:
                rep = board_check.check_board(pcb_path, sch_path)
                drc_json = out_dir / "drc_report.json"
                drc_json.write_text(json.dumps(rep, indent=1), encoding="utf-8")
                result.update(drc_report=str(drc_json), drc_errors=tally(rep["violations"], "error"), drc_warnings=tally(rep["violations"], "warning"),
                              unconnected_items=len(rep["unconnected_items"]), parity_errors=tally(rep["schematic_parity"], "error"))
        elif run_erc:
            erc_json = out_dir / "erc_report.json"
            p_erc = subprocess.run(
                [str(kicad_cli), "sch", "erc", "--format", "json", "--severity-all", "--severity-exclusions", "-o", str(erc_json), str(sch_path)],
                capture_output=True, text=True, timeout=120,
            )
            if erc_json.exists():
                ed = json.loads(erc_json.read_text(encoding="utf-8"))
                erc_errs = sum(1 for sh in ed.get("sheets", []) for v in sh.get("violations", []) if v.get("severity") == "error" and not v.get("excluded"))
                erc_warns = sum(1 for sh in ed.get("sheets", []) for v in sh.get("violations", []) if v.get("severity") == "warning" and not v.get("excluded"))
                result["erc_report"] = str(erc_json)
                result["erc_errors"] = erc_errs
                result["erc_warnings"] = erc_warns
            elif p_erc.returncode not in (0, 5):
                raise RuntimeError(f"kicad-cli sch erc failed: {p_erc.stderr}")

        if run_drc and not own:
            drc_json = out_dir / "drc_report.json"
            p_drc = subprocess.run(
                [str(kicad_cli), "pcb", "drc", "--format", "json", "--schematic-parity", "--all-track-errors", "--severity-all", "--severity-exclusions", "-o", str(drc_json), str(pcb_path)],
                capture_output=True, text=True, timeout=150,
            )
            if drc_json.exists():
                dd = json.loads(drc_json.read_text(encoding="utf-8"))
                drc_errs = sum(1 for v in dd.get("violations", []) if v.get("severity") == "error" and not v.get("excluded"))
                drc_warns = sum(1 for v in dd.get("violations", []) if v.get("severity") == "warning" and not v.get("excluded"))
                unconn = len(dd.get("unconnected_items", []))
                parity_err = sum(1 for v in dd.get("schematic_parity", []) if v.get("severity") == "error" and not v.get("excluded"))
                result["drc_report"] = str(drc_json)
                result["drc_errors"] = drc_errs
                result["drc_warnings"] = drc_warns
                result["unconnected_items"] = unconn
                result["parity_errors"] = parity_err
            elif p_drc.returncode not in (0, 5):
                raise RuntimeError(f"kicad-cli pcb drc failed: {p_drc.stderr}")

        if fail_on_erc_drc:
            if (
                result.get("erc_errors", 0) > 0
                or result.get("drc_errors", 0) > 0
                or result.get("unconnected_items", 0) > 0
                or result.get("parity_errors", 0) > 0
                or bool(result.get("failed_route_segments"))
            ):
                raise RuntimeError(
                    f"ERC/DRC gate failed for {self.project_name}: "
                    f"ERC={result.get('erc_errors')}, DRC={result.get('drc_errors')}, "
                    f"Unconn={result.get('unconnected_items')}, Parity={result.get('parity_errors')}, "
                    f"FailedRoutes={len(result.get('failed_route_segments', []))}"
                )

        # 9. Manufacturing & 3D Exports
        if export_manufacturing:
            exp = self.export_manufacturing(out_dir, kicad_cli=kicad_cli, sch_path=sch_path, pcb_path=pcb_path)
            result["exports"] = exp
        if export_renders:
            rnd = self.export_renders(out_dir, kicad_cli=kicad_cli, pcb_path=pcb_path)
            result["renders"] = rnd

        return result

    def export_manufacturing(
        self,
        out_dir: Path,
        *,
        kicad_cli: Optional[Path] = None,
        sch_path: Optional[Path] = None,
        pcb_path: Optional[Path] = None,
    ) -> Dict[str, str]:
        kicad_cli = kicad_cli or (find_kicad_cli() if kicad_can_build() else None)
        sch_path = sch_path or (out_dir / f"{self.project_name}.kicad_sch")
        pcb_path = pcb_path or (out_dir / f"{self.project_name}.kicad_pcb")
        exp_dir = out_dir / "exports"
        if not kicad_cli:
            from cad_adapters.kicad import fab

            return fab.export(pcb_path, exp_dir)
        gerb_dir = exp_dir / "gerbers"
        gerb_dir.mkdir(parents=True, exist_ok=True)

        cu_names = [ly.name for ly in self.stackup.copper_layers]
        layers_str = ",".join([*cu_names, "F.Paste", "B.Paste", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask", "Edge.Cuts"])

        subprocess.run([str(kicad_cli), "pcb", "export", "gerbers", "--output", str(gerb_dir), "--layers", layers_str, str(pcb_path)], check=True, capture_output=True, timeout=60)
        subprocess.run([str(kicad_cli), "pcb", "export", "drill", "--output", str(gerb_dir) + "/", "--format", "excellon", "--excellon-units", "mm", str(pcb_path)], check=True, capture_output=True, timeout=60)

        cpl_path = exp_dir / f"{self.project_name}_cpl.csv"
        subprocess.run([str(kicad_cli), "pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both", "--output", str(cpl_path), str(pcb_path)], check=True, capture_output=True, timeout=60)

        sch_pdf = exp_dir / f"{self.project_name}_schematic.pdf"
        subprocess.run([str(kicad_cli), "sch", "export", "pdf", "--output", str(sch_pdf), str(sch_path)], check=True, capture_output=True, timeout=60)

        step_path = exp_dir / f"{self.project_name}.step"
        subprocess.run([str(kicad_cli), "pcb", "export", "step", "--subst-models", "--output", str(step_path), str(pcb_path)], check=True, capture_output=True, timeout=120)

        # Zip Gerbers for 1-click JLCPCB upload
        import zipfile
        zip_path = exp_dir / f"{self.project_name}_gerbers.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for fp in sorted(gerb_dir.iterdir()):
                if fp.is_file():
                    zf.write(fp, fp.name)

        return {
            "gerbers_dir": str(gerb_dir),
            "gerbers_zip": str(zip_path),
            "cpl_csv": str(cpl_path),
            "schematic_pdf": str(sch_pdf),
            "step_3d": str(step_path),
        }

    def export_renders(
        self,
        out_dir: Path,
        *,
        kicad_cli: Optional[Path] = None,
        pcb_path: Optional[Path] = None,
    ) -> Dict[str, str]:
        kicad_cli = kicad_cli or (find_kicad_cli() if kicad_can_build() else None)
        pcb_path = pcb_path or (out_dir / f"{self.project_name}.kicad_pcb")
        exp_dir = out_dir / "exports"
        exp_dir.mkdir(parents=True, exist_ok=True)
        if not kicad_cli:  # flat pictures; the 3D view of the parts needs KiCad
            from cad_adapters.kicad import fab

            drawn, out = fab.Fab(pcb_path), {}
            for side, word in (("F", "top"), ("B", "bottom")):
                p = exp_dir / f"{self.project_name}_{word}.svg"
                p.write_text(drawn.picture(side), encoding="utf-8")
                out[f"picture_{word}"] = str(p)
            return out
        out: Dict[str, str] = {}
        views = [
            ("top", "top", ["-w", "1600", "-h", "1100", "--side", "top", "--perspective", "--zoom", "0.95", "--quality", "high"]),
            ("bottom", "bottom", ["-w", "1600", "-h", "1100", "--side", "bottom", "--perspective", "--zoom", "0.95", "--quality", "high"]),
            ("iso", "iso", ["-w", "1600", "-h", "1100", "--side", "top", "--rotate", "-38,0,28", "--perspective", "--zoom", "0.90", "--quality", "high"]),
        ]
        for key, suffix, flags in views:
            png = exp_dir / f"{self.project_name}_3d_{suffix}.png"
            p = subprocess.run(
                [str(kicad_cli), "pcb", "render", *flags, "--background", "opaque", "-o", str(png), str(pcb_path)],
                capture_output=True, text=True, timeout=240,
            )
            if p.returncode == 0 and png.exists():
                out[f"pcb_3d_{key}"] = str(png)
        return out
