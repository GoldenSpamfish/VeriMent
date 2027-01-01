"""A BOM line says which drawn parts it pays for, so only what really has no price counts as missing."""

import json
from pathlib import Path

import pytest

from env_core import buying, covers, make

BODIES = {"frame": ["Bracket_1", "Bracket_2", "Rail", "Motor", "Motor (2)", "Foot", "M5_Foot", "Odd"], "arm": ["Arm_Base", "Arm_Link"], "load": ["Workpiece"], "extra": ["Room", "Door"]}
BOM = ("Group,Part,SKU,Supplier,Qty,Unit cost,Cost,Note,Process,Covers\n"
       "Frame,Corner bracket,BR-30,Misumi,3,2,6,,,frame/Bracket_*\n"
       "Frame,Motor,M-17,Any,1,12,12,,,\n"
       "Frame,Foot,,Made by us,4,1.5,6,,FDM,\n"
       "Arm,Motor,M-20,Any,1,40,40,,,\n"
       "Arm,Robot arm,RA-1,Maker,1,900,900,,,\n"
       "Arm,Wire,,Any,1,30,30,,,wire/W*\n")  # fmt: skip


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "system.yaml").write_text("project: {id: t, name: T}\n")
    (tmp_path / "bom.csv").write_text(BOM)
    (tmp_path / "views").mkdir()
    (tmp_path / "views" / "wiring.yaml").write_text("kind: harness\nharnesses:\n  - {id: W1, length: 300 mm}\n  - {id: X9, length: 100 mm}\n")
    files = {n: tmp_path / f"{n}.sc" for n in BODIES}
    monkeypatch.setattr(make, "assembly", lambda _r: tmp_path / "all.sc")
    monkeypatch.setattr(make, "screws", lambda _r: {})
    monkeypatch.setattr("env_core.workbench_modes.product_tree", lambda _r, _f: [{"name": n, "bodies": list(b)} for n, b in BODIES.items()])
    monkeypatch.setattr("env_core.cad_context.find_part", lambda _r, _m, b: next({"file": str(files[n]), "body": b} for n, l in BODIES.items() if b in l))
    return tmp_path


def _write(root: Path, text: str) -> dict:
    (root / covers.FILE).write_text(text)
    return make.ask(root)


ALL = """
lines:
  Frame:
    Motor: {parts: [frame/Motor, "+frame/Motor (*)"], note: The second body is its plug}
    Foot: {parts: [frame/Foot, +frame/M5_Foot]}
inside: {Robot arm: [Arm_*]}
product: {The part being made: [load/*]}
drawn: {Room for a plug: [Room]}
later: {Doors: [Door]}
"""


def test_every_part_has_a_home_or_is_missing(root: Path) -> None:
    d = _write(root, ALL)
    by = {r["body"]: r for r in d["parts"]}
    assert by["Bracket_1"]["kind"] == "buy" and by["Bracket_1"]["cost"] == {"by": "line", "from": "Corner bracket"}
    assert by["Motor (2)"]["cost"]["from"] == "Motor"
    assert {n: by[n]["cost"]["by"] for n in ("Arm_Base", "Workpiece", "Room", "Door")} == {"Arm_Base": "inside", "Workpiece": "product", "Room": "drawn", "Door": "later"}
    assert all(by[n]["kind"] == "aside" for n in ("Arm_Link", "Workpiece", "Room", "Door"))
    assert [r["body"] for r in d["parts"] if not r["cost"]] == ["Odd", "Rail"] and d["covers"]["open"] == ["Rail", "Odd"]
    assert [bool(w["cost"]) for w in d["wires"]] == [True, False]  # one harness is in the wire line, the other isn't priced


def test_counts_are_compared(root: Path) -> None:
    d = _write(root, ALL)
    line = {(e["group"], e["name"]): e for e in d["covers"]["entries"]}
    assert (line["Frame", "Corner bracket"]["count"], line["Frame", "Corner bracket"]["qty"], line["Frame", "Corner bracket"]["differs"]) == (2, 3, True)
    assert line["Frame", "Motor"]["count"] == 1 and not line["Frame", "Motor"]["differs"]  # the + body isn't a second motor
    b = next(b for b in d["buying"]["rows"] if b["part"] == "Corner bracket")
    assert b["bodies"] == ["Bracket_1", "Bracket_2"] and b["drawn"] == 2 and b["differs"]
    said = "\n".join(covers.describe(d["covers"]))
    assert "Counts differ: Corner bracket in Frame, 3 in the BOM, 2 drawn" in said and "2 are on no line:\n  Rail\n  Odd" in said


def test_a_line_you_make_gives_its_cost_to_its_parts(root: Path) -> None:
    d = _write(root, ALL)
    foot = next(r for r in d["parts"] if r["body"] == "Foot")
    assert foot["kind"] == "print" and foot["cost"]["total"] == 6 and foot["key"] == "Foot"
    assert not any(b["part"] == "Foot" for b in d["buying"]["rows"]) and not d["only_bom"]
    total = sum(buying.line_total(r) or 0 for r in [*d["parts"], *d["wires"], *d["buying"]["rows"], *d["only_bom"]])
    assert total == 6 + 12 + 6 + 40 + 900 + 30  # nothing is counted twice or lost
    buying.set_price(root, "Foot", 2, "Quote 7")
    foot = next(r for r in make.ask(root)["parts"] if r["body"] == "Foot")
    assert foot["cost"]["by"] == "set" and foot["cost"]["total"] == 8  # four on the bill, whatever is drawn


def test_a_made_line_without_a_drawing_stays_on_the_list(root: Path) -> None:
    d = _write(root, "inside: {Robot arm: [Arm_*]}")
    assert [(o["part"], o["kind"], o["cost"]["total"]) for o in d["only_bom"]] == [("Foot", "print", 6.0)]


def test_mistakes_are_said(root: Path) -> None:
    d = _write(root, "lines:\n  Motor: [frame/Motor]\n  Winch: [Winch]\n  Foot: {lot: true}\ninside: {Box: [Box_*]}\nbought: {}\n")
    said = " | ".join(d["covers"]["problems"])
    for w in ("2 lines called Motor", "no line called Winch", "Nothing in the CAD is called Box_* (Box)", "nothing reads bought"):
        assert w in said
    (root / covers.FILE).write_text("lines: [")
    assert "can't be read" in make.ask(root)["covers"]["problems"][0]


def test_nothing_changes_without_it(root: Path) -> None:
    (root / "bom.csv").write_text("Part,Supplier,Qty,Cost\nMotor,Any,1,12\n")
    d = make.ask(root)
    assert "covers" not in d and not any("claims" in r or "open" in r for r in d["parts"])
    assert all(r["cost"] is None for r in d["parts"]) and len(d["wires"]) == 2


def test_what_is_missing_is_named(root: Path, capsys) -> None:
    _write(root, ALL)
    assert buying.main(["--project", str(root), "--covers"]) == 0
    out = capsys.readouterr().out
    assert "3 lines have no price:" in out and "  Odd, frame.sc" in out and "  X9" in out
    assert make.main([str(root), "--list"]) == 0 and "1: left out for now (Doors)" in capsys.readouterr().out


def test_the_bill_survives_the_trip_to_the_page(root: Path) -> None:
    d = json.loads(json.dumps(_write(root, ALL)))
    assert d["kinds"]["aside"] and [e["by"] for e in d["covers"]["entries"]].count("line") == 4
