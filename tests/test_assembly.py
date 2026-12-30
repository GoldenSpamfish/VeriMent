"""Build plans: tool room, order, suggestions, orders that can't work, and tools a project adds."""

import base64
import math

import numpy as np
import pytest

from env_core import assembly, connectors, tools


def body(name, tris):
    return {"name": name, "positions_b64": base64.b64encode(np.asarray(tris, "<f4").tobytes()).decode()}


def quad(a, b, c, d):
    return [[a, b, c], [a, c, d]]


def tube(x, y, z0, z1, outer, inner=0.0, n=24, square=False):
    """An upright cylinder, or a square block with a round hole when `square`."""
    ring = lambda r, z: [(x + r * math.cos(2 * math.pi * i / n), y + r * math.sin(2 * math.pi * i / n), z) for i in range(n)]  # noqa: E731
    def rim(z):
        if not square:
            return ring(outer, z)
        return [(x + outer * c / max(abs(c), abs(s)), y + outer * s / max(abs(c), abs(s)), z) for c, s in ((math.cos(2 * math.pi * i / n), math.sin(2 * math.pi * i / n)) for i in range(n))]
    lo, hi, out = rim(z0), rim(z1), []
    a, b = ring(inner or 1e-3, z0), ring(inner or 1e-3, z1)
    for i in range(n):
        j = (i + 1) % n
        out += quad(lo[i], lo[j], hi[j], hi[i]) + quad(hi[i], hi[j], b[j], b[i]) + quad(a[i], a[j], lo[j], lo[i])
        if inner:
            out += quad(b[i], b[j], a[j], a[i])
    return out


def scene(hole=1.3, roof=30.0):
    """A base, a plate on it, one M3 screw through both, and a roof `roof` mm above the plate."""
    screw = tube(0, 0, 10, 13, 2.75, 0, 32) + tube(0, 0, 0, 10, 1.5, 0, 32)
    return {"bodies": [
        body("Base", tube(0, 0, -10, 5, 30, hole, square=True)), body("Plate", tube(0, 0, 5, 10, 30, 1.7, square=True)),
        body("Bolt_1", screw), body("Roof", tube(0, 0, 10 + roof, 15 + roof, 60, square=True))]}


STEPS = [
    {"id": "base", "title": "Base", "place": ["Base"]}, {"id": "roof", "title": "Roof", "place": ["Roof"]},
    {"id": "plate", "title": "Plate", "place": ["Plate"], "screws": ["Bolt_*"]}]


def check(tmp_path, steps=STEPS, **k):
    book = tools.load(tmp_path)
    tree = [{"name": n, "bodies": [n]} for n in ("Base", "Plate", "Bolt_1", "Roof")]
    m = assembly.Model(scene(**k), tree)
    m.measure(book)
    plan, bad = assembly.clean({"steps": steps})
    assert not bad
    return assembly.Check(m, book, {}), plan, m


def test_a_roof_keeps_the_drill_out_until_the_order_changes(tmp_path):
    c, plan, _ = check(tmp_path)
    now = c.run(plan, "power")
    (row,) = now["steps"][2]["screws"]
    assert row["size"].startswith("M3") and "cordless_drill" not in row["ways"]
    ideas = c.ideas(plan, "power")
    assert ideas and ideas[0]["order"] == ["base", "plate", "roof"]
    then = c.run({**plan, "steps": [plan["steps"][i] for i in (0, 2, 1)]}, "power")
    assert "cordless_drill" in then["steps"][1]["screws"][0]["ways"]


def test_no_order_is_suggested_where_a_screw_would_have_nothing_to_hold(tmp_path):
    """The hole is for a heat-set insert, wider than the screw, so its far end has to be looked for."""
    c, plan, m = check(tmp_path, hole=2.1)
    assert set(m.data["holds"]["Bolt_1"]) == {"Base", "Plate"}
    wrong = {**plan, "steps": [plan["steps"][i] for i in (2, 0, 1)]}
    assert any(x["kind"] == "early" for x in c.run(wrong, "power")["issues"])
    assert all(i["order"].index("plate") > i["order"].index("base") for i in c.ideas(plan, "power"))


def test_who_builds_it_changes_the_tool(tmp_path):
    c, plan, _ = check(tmp_path, roof=400.0)
    used = {s: c.run(plan, s)["steps"][2]["screws"][0]["tool"] for s in tools.STYLES}
    assert tools.built_in()[used["power"]]["kind"] == "power" and tools.built_in()[used["hand"]]["kind"] == "hand"
    assert tools.built_in()[used["robot"]]["kind"] == "robot"


def test_only_changed_parts_are_measured_again(tmp_path):
    c, plan, m = check(tmp_path)
    first = c.run(plan, "power")
    again = assembly.Model(scene(), [{"name": n, "bodies": [n]} for n in ("Base", "Plate", "Bolt_1", "Roof")])
    again.measure(c.book, m.data)
    assert again.took < 1.0
    then = assembly.Check(again, c.book, {}).run(plan, "power")
    assert then["count"] == first["count"]
    lifted = assembly.Model(scene(roof=400.0), [{"name": n, "bodies": [n]} for n in ("Base", "Plate", "Bolt_1", "Roof")])
    lifted.measure(c.book, m.data)
    assert "cordless_drill" in assembly.Check(lifted, c.book, {}).run(plan, "power")["steps"][2]["screws"][0]["ways"]


def test_a_project_can_add_and_rule_out_tools(tmp_path):
    (tmp_path / "tools.yaml").write_text(
        "avoid: [cordless_drill]\ntools:\n  my_driver: {label: My driver, kind: power, torque: 3, shape: [{from: [0, 0, 0], to: [0, 0, 20], dia: 5}]}\n  broken: {label: Broken, kind: power, shape: nope}\n", encoding="utf-8")
    book = tools.load(tmp_path)
    assert "my_driver" in book["tools"] and "broken" not in book["tools"]
    assert "cordless_drill" in book["avoid"] or "cordless_drill" not in tools.rank(book, "power")


@pytest.mark.parametrize("bad", [{"steps": 5}, {"steps": [5]}, {"steps": [{"id": "a", "place": {"x": 1}, "path": "up"}]}])
def test_a_broken_plan_is_named_not_a_crash(bad):
    plan, said = assembly.clean(bad)
    assert isinstance(plan.get("steps", []), list) and (said or plan["steps"])


DEVS = {"board": {"label": "Board", "ports": {"M1": {"type": "jst-xh-4", "pins": {1: "2B", 2: "2A", 3: "1A", 4: "1B"}}, "PWR": {"type": "micro-fit-2", "pins": {1: "24V", 2: "GND"}}}},
        "motor": {"label": "Motor", "ports": {"MOTOR": {"type": "jst-ph-6", "pins": {1: "A+", 3: "B+", 4: "A-", 6: "B-"}, "leave": [2, 5]}, "PWR": {"type": "micro-fit-2", "pins": {1: "GND", 2: "24V"}}}}}


def harness(pins, **k):
    bad = []
    h = {"id": "H", "type": "round", "pins": pins, "gauge": "24 AWG", **k}
    connectors.check(h, connectors.devices(DEVS, {}, bad))
    assert not bad
    return " / ".join(x["text"] for x in h["checks"] if x["level"] == "fail")


def test_a_right_harness_passes():
    assert harness([{"color": "BLK", "a": "board.M1.1", "b": "motor.MOTOR.1"}]) == ""


@pytest.mark.parametrize("pins,more,word", [
    ([{"a": "board.M1.9", "b": "motor.MOTOR.1"}], {}, "9"),
    ([{"a": "board.M1.1", "b": "motor.MOTOR.1"}, {"a": "board.M1.1", "b": "motor.MOTOR.3"}], {}, "two wires"),
    ([{"a": "board.M1.1", "b": "motor.MOTOR.2"}], {}, "empty"),
    ([{"a": "board.PWR.1", "b": "motor.PWR.1"}], {}, "24V"),
    ([{"a": "board.M1.1", "b": "motor.MOTOR.1"}], {"gauge": "22 AWG"}, "22 AWG"),
    ([{"a": "board.M1.1", "b": "motor.MOTOR.1"}], {"amps": 5}, "5"),
])
def test_each_wiring_mistake_is_caught(pins, more, word):
    assert word.lower() in harness(pins, **more).lower()


PLAN = """# My plan
style: power  # drills
steps:
  # Frame first
  - {id: base, title: Base, place: [Base]}
  # The roof is heavy
  - id: roof
    title: Roof   # two people
    place: [Roof]

  - {id: plate, title: Plate, place: [Plate], screws: ["Bolt_*"], note: "Go slowly: twice"}
# The end
"""


def test_a_change_from_the_page_keeps_the_rest_of_the_file(tmp_path):
    f = tmp_path / "assembly.yaml"
    f.write_text(PLAN, encoding="utf-8")
    assembly.edit(tmp_path, tmp_path, {"what": "order", "order": ["base", "plate", "roof"]})
    assembly.edit(tmp_path, tmp_path, {"what": "step", "id": "plate", "tool": "hex_l_key"})
    assembly.edit(tmp_path, tmp_path, {"what": "style", "style": "hand"})
    text = f.read_text(encoding="utf-8")
    for c in ("# My plan", "# Frame first", "# The roof is heavy", "# two people", "# The end", "# drills"):
        assert c in text
    assert text.index("# The roof is heavy") < text.index("id: roof") and text.index("id: plate") < text.index("id: roof")
    plan, bad = assembly.read(tmp_path)
    assert not bad and plan["style"] == "hand" and [s["id"] for s in plan["steps"]] == ["base", "plate", "roof"]
    assert plan["steps"][1]["tool"] == "hex_l_key" and plan["steps"][1]["note"] == "Go slowly: twice"
    with pytest.raises(ValueError):
        assembly.edit(tmp_path, tmp_path, {"what": "order", "order": ["base"]})


def test_a_leaning_tool_is_checked_all_the_way_down():
    """An overhang that is clear once the screw is in can still stop the tool while the screw stands proud."""
    import re

    import numpy as np
    import trimesh

    from env_core import reach

    lean = np.array([np.sin(np.radians(22)), 0, np.cos(np.radians(22))])
    tool = {"shape": [{"from": [0, 0, 0.8], "to": list(100 * lean), "dia": 4.5}], "turns": 4}
    # A bar just above the shaft at the seated height
    at = 60 * lean + np.array([0, 0, 18.0])
    bar = trimesh.creation.box([4, 30, 4], trimesh.transformations.translation_matrix(at))
    clouds = [reach.cloud(np.asarray(bar.triangles), 1.0)]
    room = lambda travel: reach.tool_room([0, 0, 0], [0, 0, 1], travel, {"t": tool}, reach.Blocks(clouds, 16.0), reach.Blocks(clouds, 40.0))["t"]  # noqa: E731
    start, seated = room(20.0)
    assert list(start) == [0] and seated == {}
    assert room(2.0) == [{}, {}]
    js = open(reach.__file__.replace("reach.py", "assets/build3d.js"), encoding="utf-8").read()
    assert re.search(rf"1 - a\) \* {reach.OUT:g};", js)  # the animation backs off exactly as far as was checked


def test_populated_pcbs_drop_in_as_single_units_not_individual_smt_parts(tmp_path):
    """Both KiCad-style RefDes PCBs and COTS Ref_* modules drop in as one rigid unit, not chip-by-chip."""
    book = tools.load(tmp_path)
    # 1) Flat-tree scene: one chassis + one KiCad PCB (Board + U1/R1/C1/J1) + one Ref_* module + one switch with separate panel nut
    sc = {"bodies": [
        body("Base_Chassis", tube(0, 0, -5, 0, 80, square=True)),
        # KiCad PCB at x=-25
        body("Main_PCB", tube(-25, 0, 2, 3.6, 15, square=True)),
        body("U1 LM5164", tube(-25, 0, 3.6, 5.2, 3, square=True)),
        body("C1 10uF", tube(-20, 4, 3.6, 4.8, 1.5, square=True)),
        body("R1 10k", tube(-20, -4, 3.6, 4.4, 1.0, square=True)),
        body("J1 USB-C", tube(-35, 0, 3.6, 6.8, 4.0, square=True)),
        # COTS module at x=+25
        body("Ref_IP2368_PD", tube(25, 0, 2, 3.6, 14, square=True)),
        body("Ref_IP2368_IC", tube(25, 0, 3.6, 4.8, 3, square=True)),
        body("Ref_IP2368_Cap0", tube(30, 3, 3.6, 5.6, 2.0, square=True)),
        body("Ref_IP2368_USBC", tube(15, 0, 3.6, 6.8, 3.5, square=True)),
        # Panel-mount switch + separate hollow panel nut at x=0, y=35
        body("Ref_Power_Switch", tube(0, 35, 2, 10, 6)),
        body("Ref_Power_Switch_LED", tube(0, 35, 10, 11, 5)),
        body("Ref_Power_Switch_Nut", tube(0, 35, 3, 6, 8, inner=6.2)),
    ]}
    flat_tree = [{"name": b["name"], "bodies": [b["name"]]} for b in sc["bodies"]]
    m = assembly.Model(sc, flat_tree)
    m.measure(book)

    assert set(m.units["Main_PCB"]) == {"Main_PCB", "U1 LM5164", "C1 10uF", "R1 10k", "J1 USB-C"}
    assert set(m.units["Ref_IP2368_PD"]) == {"Ref_IP2368_PD", "Ref_IP2368_IC", "Ref_IP2368_Cap0", "Ref_IP2368_USBC"}
    assert set(m.units["Ref_Power_Switch"]) == {"Ref_Power_Switch", "Ref_Power_Switch_LED"}
    assert m.units["Ref_Power_Switch_Nut"] == ["Ref_Power_Switch_Nut"]
    assert m.units["Base_Chassis"] == ["Base_Chassis"]

    plan, bad = assembly.clean({"steps": [
        {"id": "base", "title": "Base", "place": ["Base_Chassis"]},
        {"id": "pcbs", "title": "Install PCBs", "place": [b["name"] for b in sc["bodies"][1:]]},
    ]})
    assert not bad
    res = assembly.Check(m, book, {}).run(plan, "hand")
    step = res["steps"][1]
    assert step["units"] == ["Main_PCB", "Ref_IP2368_PD", "Ref_Power_Switch", "Ref_Power_Switch_Nut"]
    # Each populated PCB moves as one lot containing all its SMT parts (4 lots total, never 12!)
    assert len(step["each"]) == 4
    by_unit = {e["unit"]: set(e["bodies"]) for e in step["each"]}
    assert by_unit["Main_PCB"] == {"Main_PCB", "U1 LM5164", "C1 10uF", "R1 10k", "J1 USB-C"}
    assert by_unit["Ref_IP2368_PD"] == {"Ref_IP2368_PD", "Ref_IP2368_IC", "Ref_IP2368_Cap0", "Ref_IP2368_USBC"}

    # 2) Linked/imported KiCad PCB STEP containing onboard pins & screw terminals must NOT be shattered by bag-of-hardware logic
    linked_sc = {"bodies": [
        body("Board", tube(0, 0, 0, 1.6, 20, square=True)),
        body("U1 MCU", tube(0, 0, 1.6, 3.0, 4, square=True)),
        body("C1 100nF", tube(6, 0, 1.6, 2.4, 1, square=True)),
        body("Pin_1", tube(-10, 0, 1.6, 6.0, 0.8)),
        body("Pin_2", tube(-10, 2.54, 1.6, 6.0, 0.8)),
        body("ScrewTerminal_1", tube(10, 0, 1.6, 9.0, 4, square=True)),
    ]}
    linked_tree = [{"name": "Toolhead_PCB", "bodies": [b["name"] for b in linked_sc["bodies"]]}]
    m2 = assembly.Model(linked_sc, linked_tree)
    assert list(m2.units.keys()) == ["Toolhead_PCB"]
    assert set(m2.units["Toolhead_PCB"]) == {b["name"] for b in linked_sc["bodies"]}
    assert m2.small == []
