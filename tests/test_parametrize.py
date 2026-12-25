"""`agcad-parametrize`: tracing always runs; the link and flex test needs solidcraft-cli 0.72 or newer."""

import importlib
import json
from pathlib import Path
import sys

import pytest

from cad_adapters.solidcraft.engine import parametrize as P
from cad_adapters.solidcraft.engine import sc_client as SC

CONSTS = "PLATE_WIDE = 60.0\nPLATE_TALL = 40.0\nPLATE_THICK = 6.0\nHOLE_DIA = 5.4\nEDGE_GAP = 10.0\n"
BUILD = '''
from pathlib import Path
from antigravity_cad.sc_client import run_script
import {c} as K

def rect_circle():
    x = K.PLATE_WIDE / 2 - K.EDGE_GAP
    dia = float(K.HOLE_DIA)
    return [
        {{"command": "sketch.create", "params": {{"plane": "XY", "name": "Plate_Sk"}}}},
        {{"command": "sketch.draw.dimensioned", "params": {{"command": "sketch.rectangle.center",
          "params": {{"center": [0.0, 0.0], "corner": [K.PLATE_WIDE / 2, K.PLATE_TALL / 2]}},
          "dimensions": {{"width": f"{{K.PLATE_WIDE:.4f}} mm", "height": f"{{K.PLATE_TALL:.4f}} mm"}}, "locate": True}}}},
        {{"command": "sketch.finish", "params": {{}}}},
        {{"command": "solid.extrude", "params": {{"distance": f"{{K.PLATE_THICK:.4f}} mm", "direction": "positive",
          "operation": "new", "body_name": "Plate", "name": "Plate_Ext"}}}},
        {{"command": "sketch.create", "params": {{"plane": "XY", "name": "Hole_Sk"}}}},
        {{"command": "sketch.draw.dimensioned", "params": {{"command": "sketch.circle.center",
          "params": {{"center": [x, 12.0], "diameter": dia}}, "dimensions": {{"diameter": f"{{dia:.4f}} mm"}}, "locate": True}}}},
        {{"command": "sketch.finish", "params": {{}}}},
        {{"command": "solid.extrude", "params": {{"distance": f"{{K.PLATE_THICK:.4f}} mm", "direction": "positive",
          "operation": "cut", "targets": ["Plate"], "name": "Hole_Ext"}}}},
    ]

def build_plate():
    run_script(rect_circle(), save_file=Path(__file__).with_name("plate.sc"), force_overwrite=True)
'''


@pytest.fixture
def project(tmp_path):
    consts = f"plate_constants_{tmp_path.name}".replace("-", "_")
    script = tmp_path / f"build_{consts}.py"
    (tmp_path / f"{consts}.py").write_text(CONSTS)
    script.write_text(BUILD.format(c=consts))
    yield script, consts
    sys.path[:] = [p for p in sys.path if p != str(tmp_path)]
    for m in (script.stem, consts):
        sys.modules.pop(m, None)


def test_arithmetic_keeps_the_source_expression():
    a, b = P.Traced(100.0, "OUTER"), P.Traced(20.0, "INNER")
    assert (float(a - b), (a - b).expr) == (80.0, "OUTER - INNER")
    assert (a - (b + 2)).expr == "OUTER - (INNER + 2 mm)"
    assert ((a - b) / 2).expr == "(OUTER - INNER) / 2"
    assert (a + -3).expr == "OUTER - 3 mm"
    assert not isinstance(a * b, P.Traced)  # an area is not a length


def test_trace_finds_constants_and_restores_modules(project):
    script, consts = project
    dims, values = P.trace_build(script, "build_plate", consts)
    assert values["PLATE_WIDE"] == 60.0
    assert (6.0, "PLATE_THICK") in dims["Plate_Ext"]
    assert (5.4, "HOLE_DIA") in dims["Hole_Sk"]
    assert (20.0, "PLATE_WIDE / 2 - EDGE_GAP") in dims["Hole_Sk"]
    assert (12.0, None) in dims["Hole_Sk"]  # typed in the script, so no name to give it
    assert not script.with_name("plate.sc").exists()
    assert type(importlib.import_module(consts).PLATE_WIDE) is float
    assert SC.run_script.__module__ == SC.__name__


def test_ambiguous_sizes_are_reported_not_guessed():
    doc = {"features": [{"name": "F", "param_names": ["d1", "d2", "d3"]}]}
    links, unsure = P.match(doc, {"d1": 5.0, "d2": 5.0, "d3": 9.0}, {"F": [(5.0, "AAA"), (5.0, "BBB")]})
    assert links == {} and unsure == ["F: 5 mm"]


def test_link_refuses_to_overwrite_the_original(tmp_path):
    with pytest.raises(ValueError, match="new file"):
        P.link(tmp_path / "a.sc", tmp_path / "b.py", "f", "c", tmp_path / "a.sc")


@pytest.mark.skipif(SC.get_solidcraft_version() < (0, 72, 0), reason="needs solidcraft-cli 0.72 or newer")
def test_link_then_flex_on_a_real_part(project, tmp_path):
    script, consts = project
    sys.path.insert(0, str(tmp_path))
    importlib.import_module(script.stem).build_plate()
    part, out = tmp_path / "plate.sc", tmp_path / "named.sc"
    original = part.read_bytes()
    r = P.link(part, script, "build_plate", consts, out)
    assert part.read_bytes() == original
    assert set(r["parameters"]) == {"PLATE_WIDE", "PLATE_TALL", "PLATE_THICK", "HOLE_DIA", "EDGE_GAP"}
    f = P.flex(out)
    assert {x["result"] for x in f["rows"]} == {"ok"}
    thick = P.measure(out, PLATE_THICK="12 mm")
    assert thick["volume_mm3"] == pytest.approx(2 * r["shape"]["volume_mm3"], rel=1e-6)
    json.dumps([r, f])
