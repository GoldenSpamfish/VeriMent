"""The assembled board as one STEP file, for any CAD program: `env-pcb-cad board.kicad_pcb`.

The board and every part are solids with their own names (`U1 LM5164`), so a mechanical engineer can measure to them, mate to
them, or hide them. KiCad's models go in accurately (including non-unit `(scale ...)` via OCC scaling); other parts are the
procedural shapes from `parts3d.py`. With `--rooms`, the space each plug and its wires need is added as extra bodies called `ROOM J1`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from cad_adapters.kicad import board_model, parts3d
from cad_adapters.kicad.sexpr import child_float, first_child, iter_children, parse_sexpr
from cad_adapters.kicad.stackup import solder_mask_palette

WORD = re.compile(r"'(?:[^']|'')*'|#(\d+)")


class Step:
    """The entities of one STEP file, renumbered to fit into another."""

    def __init__(self, text: str, start: int) -> None:
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        a = text.index("DATA;") + 5
        data = text[a:text.rindex("ENDSEC;")]
        self.rows: Dict[int, str] = {}
        at = 0
        for m in re.finditer(r"'(?:[^']|'')*'|;", data):
            if m[0] == ";":
                row = data[at:m.start()].strip()
                at = m.end()
                k = re.match(r"#(\d+)\s*=\s*", row)
                if k:
                    body = WORD.sub(lambda q: q[0] if q[1] is None else f"#{int(q[1]) + start}", row[k.end():])
                    self.rows[int(k[1]) + start] = re.sub(r"\s*\n\s*", "", body)
        self.last = max(self.rows)
        used = {self._refs(b)[1] for b in self.rows.values() if b.startswith("NEXT_ASSEMBLY_USAGE_OCCURRENCE")}
        shown = {}
        for b in self.rows.values():
            if b.startswith("SHAPE_DEFINITION_REPRESENTATION"):
                d, rep = self._refs(b)[:2]
                pd = next((r for r in self._refs(self.rows[d]) if self.rows[r].startswith("PRODUCT_DEFINITION(") or self.rows[r].startswith("PRODUCT_DEFINITION_WITH")), None)
                if pd is not None and pd not in used:
                    shown[pd] = rep
        if not shown:
            raise ValueError("no shape in the STEP file")
        self.definition, self.shape = next(iter(shown.items()))
        items = self._refs(self.rows[self.shape])
        self.context = items[-1]
        self.origin = next((r for r in items if self.rows[r].startswith("AXIS2_PLACEMENT_3D")), None)
        self.solids = [i for i, b in self.rows.items() if b.startswith("MANIFOLD_SOLID_BREP")]

    @staticmethod
    def _refs(body: str) -> List[int]:
        return [int(m[1]) for m in WORD.finditer(body) if m[1]]

    def rename(self, name: str) -> None:
        """Rename the root PRODUCT associated with `self.definition` (safe on multi-product STEP assemblies — KICAD-22)."""
        # Follow PRODUCT_DEFINITION -> PRODUCT_DEFINITION_FORMATION -> PRODUCT
        pd_body = self.rows.get(self.definition, "")
        for ref_pdf in self._refs(pd_body):
            pdf_body = self.rows.get(ref_pdf, "")
            if pdf_body.startswith("PRODUCT_DEFINITION_FORMATION"):
                for ref_prod in self._refs(pdf_body):
                    prod_body = self.rows.get(ref_prod, "")
                    if prod_body.startswith("PRODUCT("):
                        self.rows[ref_prod] = re.sub(
                            r"^PRODUCT\('(?:[^']|'')*','(?:[^']|'')*'",
                            lambda _: f"PRODUCT('{_say(name)}','{_say(name)}'",
                            prod_body,
                        )
                        return
        # Fallback: first PRODUCT entity
        for i, b in self.rows.items():
            if b.startswith("PRODUCT("):
                self.rows[i] = re.sub(r"^PRODUCT\('(?:[^']|'')*','(?:[^']|'')*'", lambda _: f"PRODUCT('{_say(name)}','{_say(name)}'", b)
                return


def _say(t: str) -> str:
    return "".join(c if " " <= c <= "~" else f"\\X2\\{ord(c):04X}\\X0\\" if ord(c) < 65536 else "?" for c in t).replace("'", "''")


def _unit(v: Sequence[float]) -> List[float]:
    ln = math.sqrt(sum(float(x) ** 2 for x in v))
    if ln <= 1e-12:
        return [1.0, 0.0, 0.0]
    return [float(x) / ln for x in v]


def _make(jobs: Sequence[Mapping[str, Any]]) -> None:
    """Solids (or scaled STEP files) to STEP files, joined where they share a color. Runs in its own process."""
    import gmsh

    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        for job in jobs:
            gmsh.clear()
            if "scale_step" in job:
                # Apply non-unit 3D model scale geometrically via OCC so ISO 10303-21 DIRECTION vectors stay unit length (KICAD-22)
                sx, sy, sz = [float(v) for v in job["scale"]]
                ents = occ.importShapes(str(job["scale_step"]), highestDimOnly=False)
                occ.dilate(ents, 0.0, 0.0, 0.0, sx, sy, sz)
                occ.synchronize()
                gmsh.write(job["out"])
                continue
            if "outline" in job:
                _plate(occ, job)
                tones = [list(job.get("board_rgb") or [0.09, 0.33, 0.22])]
            else:
                by: Dict[Tuple[float, ...], List[Tuple[int, int]]] = {}
                for s in job["solids"]:
                    if s[0] == "box":
                        dx, dy, dz = s[4] - s[1], s[5] - s[2], s[6] - s[3]
                        if abs(dx) < 1e-6 or abs(dy) < 1e-6 or abs(dz) < 1e-6:
                            continue
                        t = occ.addBox(s[1], s[2], s[3], dx, dy, dz)
                    elif s[0] == "poly":
                        pts2d, z0, z1 = s[1], float(s[2]), float(s[3])
                        if len(pts2d) < 3 or abs(z1 - z0) < 1e-6:
                            continue
                        p_tags = [occ.addPoint(float(px), float(py), z0) for px, py in pts2d]
                        loop = occ.addCurveLoop([occ.addLine(p_tags[i], p_tags[(i + 1) % len(p_tags)]) for i in range(len(p_tags))])
                        surf = occ.addPlaneSurface([loop])
                        ext = [e for e in occ.extrude([(2, surf)], 0, 0, z1 - z0) if e[0] == 3]
                        if not ext:
                            continue
                        t = ext[0][1]
                    else:
                        L = math.sqrt(s[4] ** 2 + s[5] ** 2 + s[6] ** 2)
                        if L < 1e-6 or s[7] < 1e-6:
                            continue
                        t = occ.addCylinder(*s[1:8])
                    by.setdefault(tuple(s[-1]), []).append((3, t))
                of: Dict[int, Tuple[float, ...]] = {}
                for tone, l in by.items():
                    got = occ.fuse(l[:1], l[1:])[0] if len(l) > 1 else l
                    of.update({t: tone for _, t in got})
                tones = [list(of[t]) for t in sorted(of)]
            occ.synchronize()
            gmsh.write(job["out"])
            Path(job["out"] + ".json").write_text(json.dumps(tones), encoding="utf-8")
    finally:
        gmsh.finalize()


def _plate(occ: Any, job: Mapping[str, Any]) -> None:
    """The bare board, cutting ALL holes & slots via robust 3D boolean `occ.cut()` (safe on edge-touching slots — KICAD-22)."""
    z, h = -job["thick"], job["thick"]

    def ring(r: Sequence[float]) -> int:
        p = [occ.addPoint(r[i], -r[i + 1], z) for i in range(0, len(r), 2)]
        return occ.addCurveLoop([occ.addLine(p[i], p[(i + 1) % len(p)]) for i in range(len(p))])

    loops = [ring(r) for r in job["outline"]]
    body = [e for e in occ.extrude([(2, occ.addPlaneSurface(loops))], 0, 0, h) if e[0] == 3]
    tools: List[Tuple[int, int]] = []
    for d, x0, y0, x1, y1 in job["holes"]:
        if d <= 1e-4:
            continue
        if math.hypot(x1 - x0, y1 - y0) < 1e-3:
            tools.append((3, occ.addCylinder(x0, -y0, z - 1.0, 0.0, 0.0, h + 2.0, d / 2.0)))
        else:
            n = math.hypot(x1 - x0, y1 - y0)
            tools += [(3, occ.addCylinder(x, -y, z - 1.0, 0.0, 0.0, h + 2.0, d / 2.0)) for x, y in ((x0, y0), (x1, y1))]
            b = occ.addBox(-n / 2.0, -d / 2.0, z - 1.0, n, d, h + 2.0)
            occ.rotate([(3, b)], 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, math.atan2(-(y1 - y0), x1 - x0))
            occ.translate([(3, b)], (x0 + x1) / 2.0, -(y0 + y1) / 2.0, 0.0)
            tools.append((3, b))
    if tools:
        occ.cut(body, tools)


def _color(s: Step, solid: int, rgb: Sequence[float], n: int, clear: float = 0.0) -> int:
    rows = [f"COLOUR_RGB('',{rgb[0]:.4f},{rgb[1]:.4f},{rgb[2]:.4f})", f"FILL_AREA_STYLE_COLOUR('',#{n + 1})", f"FILL_AREA_STYLE('',(#{n + 2}))", f"SURFACE_STYLE_FILL_AREA(#{n + 3})"]
    use = [n + 4]
    if clear:
        rows += [f"SURFACE_STYLE_TRANSPARENT({clear:.2f})", f"SURFACE_STYLE_RENDERING_WITH_PROPERTIES(.NORMAL_SHADING.,#{n + 1},(#{n + 5}))"]
        use.append(n + 6)
    k = n + len(rows)
    rows += [f"SURFACE_SIDE_STYLE('',({','.join(f'#{u}' for u in use)}))", f"SURFACE_STYLE_USAGE(.BOTH.,#{k + 1})", f"PRESENTATION_STYLE_ASSIGNMENT((#{k + 2}))", f"STYLED_ITEM('color',(#{k + 3}),#{solid})", f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',(#{k + 4}),#{s.context})"]
    for i, r in enumerate(rows, 1):
        s.rows[n + i] = r
    return n + len(rows)


def _has_non_unit_scale(model: Mapping[str, Any]) -> bool:
    sc = model.get("scale") or [1.0, 1.0, 1.0]
    return any(abs(float(v) - 1.0) > 1e-4 for v in sc)


def write(pcb: Path, out: Path, rooms: Optional[Mapping[str, Sequence[float]]] = None) -> Dict[str, Any]:
    pcb, out = Path(pcb), Path(out)
    tree = parse_sexpr(pcb.read_text(encoding="utf-8"), coerce_numbers=True)
    from cad_adapters.kicad.fab import Fab

    fab = Fab(pcb, tree=tree)
    thick = child_float(first_child(tree, "general") or [None], "thickness", 1.6)
    board_rgb, _, _, _ = solder_mask_palette(fab.mask_color)
    pairs = parts3d.footprints(pcb, tree=tree)
    shape = parts3d.shapes([p for _, p in pairs], board_thick=thick)
    bodies: Dict[int, str] = {}
    n = 60
    kinds: Dict[str, Tuple[Step, str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        jobs: List[Dict[str, Any]] = [{
            "out": f"{tmp}/board.step",
            "thick": thick,
            "board_rgb": list(board_rgb),
            "outline": board_model._rings(fab.board.outline, 0.005),
            "holes": [[d, *a, *b] for d, a, b, _, _ in fab.drills if d >= 0.6],
        }]
        seen_keys = list(dict.fromkeys(p.shape_key() for _, p in pairs))
        drawn = {skey: shape[skey] for skey in seen_keys if shape[skey]["source"] in ("drawn", "estimate")}
        for i, (skey, s) in enumerate(drawn.items()):
            jobs.append({"out": f"{tmp}/{i}.step", "solids": s["solids"]})

        # Pre-scale any KiCad STEP model that specifies non-unit `(scale (xyz ...))` (KICAD-22)
        scaled_kicad: Dict[str, str] = {}
        for i, skey in enumerate(seen_keys):
            s = shape[skey]
            if s["source"] == "kicad" and _has_non_unit_scale(s["model"]):
                out_scaled = f"{tmp}/scaled_{i}.step"
                jobs.append({"out": out_scaled, "scale_step": s["file"], "scale": s["model"]["scale"]})
                scaled_kicad[skey] = out_scaled

        for i, (ref, r) in enumerate((rooms or {}).items()):
            jobs.append({"out": f"{tmp}/r{i}.step", "solids": [["box", *r, [0.23, 0.51, 0.96]]]})

        r = subprocess.run([sys.executable, "-m", "cad_adapters.kicad.board_step", "--make"], input=json.dumps(jobs), capture_output=True, text=True, timeout=600, cwd=Path(__file__).resolve().parents[2])
        if not all(Path(j["out"]).is_file() for j in jobs):
            raise RuntimeError(f"A shape couldn't be made: {(r.stderr or '').strip()[-200:]}")

        def take(file: str, name: str, clear: float = 0.0) -> Step:
            nonlocal n
            s = Step(Path(file).read_text(encoding="utf-8", errors="replace"), n)
            s.rename(name)
            n = s.last
            if Path(file + ".json").is_file():
                tones = json.loads(Path(file + ".json").read_text(encoding="utf-8"))
                for q, c in zip(sorted(s.solids), tones if len(tones) == len(s.solids) else tones[:1] * len(s.solids)):
                    n = _color(s, q, c, n, clear)
            if s.origin is None:
                s.rows.update({n + 1: "CARTESIAN_POINT('',(0.,0.,0.))", n + 2: "DIRECTION('',(0.,0.,1.))", n + 3: "DIRECTION('',(1.,0.,0.))", n + 4: f"AXIS2_PLACEMENT_3D('',#{n + 1},#{n + 2},#{n + 3})"})
                s.origin = n + 4
                n += 4
            bodies.update(s.rows)
            return s

        use: List[Tuple[Step, str, Any]] = [(take(f"{tmp}/board.step", f"{pcb.stem} board"), "Board", None)]
        for i, (skey, s) in enumerate(drawn.items()):
            base_name = skey.split("@@", 1)[0].split(":")[-1]
            kinds[skey] = (take(f"{tmp}/{i}.step", base_name), skey)
        for skey in seen_keys:
            s = shape[skey]
            if s["source"] == "kicad":
                base_name = skey.split("@@", 1)[0].split(":")[-1]
                step_src = scaled_kicad.get(skey, s["file"])
                kinds[skey] = (take(step_src, base_name), skey)

        for g, p in pairs:
            skey = p.shape_key()
            if skey not in kinds:
                continue
            words = {str(q[1]).lower(): str(q[2]) for q in [*iter_children(g, "property"), *iter_children(g, "fp_text")] if len(q) > 2}
            m = board_model.matrix(g, thick)
            if shape[skey]["source"] == "kicad":
                # Scale was already baked into geometry via OCC if non-unit, so apply pure rotation + offset here
                m_rot_only = {**shape[skey]["model"], "scale": [1.0, 1.0, 1.0]}
                t = parts3d.spin(m_rot_only)
                m = [[sum(m[i][k] * t[k][j] for k in range(3)) + (m[i][3] if j == 3 else 0) for j in range(4)] for i in range(3)]
            use.append((kinds[skey][0], f"{words.get('reference', '?')} {words.get('value', '')}".strip(), m))
        for i, ref in enumerate(rooms or {}):
            use.append((take(f"{tmp}/r{i}.step", f"ROOM {ref}", 0.75), f"ROOM {ref}", None))

    head = {
        1: "APPLICATION_CONTEXT('automotive design')", 2: "APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#1)", 3: "PRODUCT_CONTEXT('',#1,'mechanical')", 4: f"PRODUCT('{_say(pcb.stem)}','{_say(pcb.stem)}','',(#3))",
        5: "PRODUCT_DEFINITION_FORMATION('','',#4)", 6: "PRODUCT_DEFINITION_CONTEXT('part definition',#1,'design')", 7: "PRODUCT_DEFINITION('design','',#5,#6)", 8: "PRODUCT_DEFINITION_SHAPE('','',#7)", 9: "PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#4))",
        10: "( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) )", 11: "( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) )", 12: "( NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT() )", 13: "UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-07),#10,'distance_accuracy_value','confusion accuracy')",
        14: "( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#13)) GLOBAL_UNIT_ASSIGNED_CONTEXT((#10,#11,#12)) REPRESENTATION_CONTEXT('Context #1','3D Context with UNIT and UNCERTAINTY') )",
        15: "CARTESIAN_POINT('',(0.,0.,0.))", 16: "DIRECTION('',(0.,0.,1.))", 17: "DIRECTION('',(1.,0.,0.))", 18: "AXIS2_PLACEMENT_3D('',#15,#16,#17)",
    }
    frames = [18]
    for i, (s, name, m) in enumerate(use, 1):
        at = 18
        if m is not None:
            num = lambda v: f"{v + 0.0:.7f}".rstrip("0") if v else "0."  # noqa: E731
            pt = lambda v: "(" + ",".join(num(round(q, 7)) for q in v) + ")"  # noqa: E731
            # Strictly unit-normalized DIRECTION vectors per ISO 10303-21 (KICAD-22)
            z_dir = _unit([m[k][2] for k in range(3)])
            x_dir = _unit([m[k][0] for k in range(3)])
            bodies.update({
                n + 1: f"CARTESIAN_POINT('',{pt([m[k][3] for k in range(3)])})",
                n + 2: f"DIRECTION('',{pt(z_dir)})",
                n + 3: f"DIRECTION('',{pt(x_dir)})",
                n + 4: f"AXIS2_PLACEMENT_3D('',#{n + 1},#{n + 2},#{n + 3})",
            })
            at = n + 4
            n += 4
            frames.append(at)
        bodies.update({
            n + 1: f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('{i}','{_say(name)}','',#7,#{s.definition},$)",
            n + 2: f"PRODUCT_DEFINITION_SHAPE('Placement','Placement of an item',#{n + 1})",
            n + 3: f"ITEM_DEFINED_TRANSFORMATION('','',#{s.origin},#{at})",
            n + 4: f"( REPRESENTATION_RELATIONSHIP('','',#{s.shape},#19) REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#{n + 3}) SHAPE_REPRESENTATION_RELATIONSHIP() )",
            n + 5: f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{n + 4},#{n + 2})",
        })
        n += 5
    head[19] = f"SHAPE_REPRESENTATION('',({','.join(f'#{k}' for k in frames)}),#14)"
    head[20] = "SHAPE_DEFINITION_REPRESENTATION(#8,#19)"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="ascii", errors="replace") as f:
        f.write("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('Assembled circuit board'),'2;1');\n" + f"FILE_NAME('{_say(out.name)}','{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')}',(''),(''),'Veriment','Veriment','');\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN {{ 1 0 10303 214 1 1 1 1 }}'));\nENDSEC;\nDATA;\n")
        for k in sorted({**head, **bodies}):
            f.write(f"#{k} = {head[k] if k in head else bodies[k]};\n")
        f.write("ENDSEC;\nEND-ISO-10303-21;\n")
    return {"step": str(out), "parts": len(use), "estimate": sorted({p.name.split(":")[-1] for _, p in pairs if shape[p.shape_key()]["source"] == "estimate"})}


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["--make"]:
        _make(json.load(sys.stdin))
        return 0
    import argparse

    ap = argparse.ArgumentParser(prog="env-pcb-cad", description="The assembled board as a STEP file, with every part named.")
    ap.add_argument("board", type=Path)
    ap.add_argument("-o", "--out", type=Path, help="default: exports/NAME.step beside the board")
    ap.add_argument("--rooms", action="store_true", help="add the space each plug and its wires need")
    ap.add_argument("--sc", action="store_true", help="also save it as a SolidCraft file")
    a = ap.parse_args(argv)
    try:
        rooms = {}
        if a.rooms:
            d = board_model.build(a.board.parent, a.board, {})
            rooms = {p["ref"]: p["plug"]["room"] for p in d["parts"] if p.get("plug")}
        got = write(a.board, a.out or a.board.parent / "exports" / f"{a.board.stem}.step", rooms)
        print(f"{got['parts']} bodies in {got['step']}")
        if got["estimate"]:
            print("Heights that are only typical, so check these: " + ", ".join(got["estimate"]))
        if a.sc:
            from cad_adapters.solidcraft.engine.sc_client import resolve_solidcraft_exe

            sc = Path(got["step"]).with_suffix(".sc")
            subprocess.run([str(resolve_solidcraft_exe()), "run", "--in", got["step"], "--save", str(sc), "--quiet"], check=True)
            print(f"SolidCraft file: {sc}")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
