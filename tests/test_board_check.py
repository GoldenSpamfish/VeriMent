"""DRC and ERC without KiCad. `data/board` is a real board that KiCad 10 passes without a finding. Each test breaks it once."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import shutil

import pytest

from cad_adapters.kicad import board_check as bc

SRC = Path(__file__).parent / "data" / "board"
NAME = "toolhead_breakout"


@pytest.fixture
def board(tmp_path: Path):
    for f in SRC.iterdir():
        shutil.copy(f, tmp_path)

    def check(pcb=None, sch=None, dru=None) -> Counter:
        for ext, change in (("kicad_pcb", pcb), ("kicad_sch", sch), ("kicad_dru", dru)):
            if change:
                p = tmp_path / f"{NAME}.{ext}"
                was = p.read_text(encoding="utf-8")
                now = change(was)
                assert now != was, "the test changed nothing"
                p.write_text(now, encoding="utf-8")
        d = bc.check_board(tmp_path / f"{NAME}.kicad_pcb", tmp_path / f"{NAME}.kicad_sch")
        e = bc.check_schematic(tmp_path / f"{NAME}.kicad_sch")
        return Counter(v["type"] for v in d["violations"] + d["unconnected_items"] + d["schematic_parity"] + e["sheets"][0]["violations"])

    return check


def first(tag: str, change):
    """Change the first block of this kind."""
    def go(t: str) -> str:
        i = t.index(f"\n\t({tag}") + 1
        j = t.index("\n\t)", i) + 3
        return t[:i] + change(t[i:j]) + t[j:]
    return go


def test_a_board_kicad_passes_passes_here_too(board) -> None:
    assert board() == Counter()


@pytest.mark.parametrize("change, expect", [
    (first("segment", lambda s: re.sub(r"\(width [\d.]+", "(width 0.1", s)), "track_width"),
    (first("segment", lambda s: re.sub(r'\(net "[^"]*"', '(net "MADE_UP"', s)), "shorting_items"),
    (first("segment", lambda s: re.sub(r"\((start|end) ([\d.]+)", lambda m: f"({m[1]} {float(m[2]) + 300}", s)), "copper_edge_clearance"),
    (first("via", lambda s: re.sub(r"\(size [\d.]+", "(size 0.4", s)), "annular_width"),
    (first("footprint", lambda s: ""), "missing_footprint"),
    (lambda t: re.sub(r"\n\t\t\(filled_polygon.*?\n\t\t\)", "", t, flags=re.S), "unfilled_zone"),
    (lambda t: re.sub(r"\n\t\(gr_line.*?\n\t\)", "", t, count=1, flags=re.S), "invalid_outline"),
    (lambda t: re.sub(r"\n\t\(segment.*?\n\t\)", "", t, flags=re.S), "unconnected_items"),
])
def test_a_fault_on_the_board_is_found(board, change, expect: str) -> None:
    assert board(pcb=change)[expect]


@pytest.mark.parametrize("change, expect", [
    (lambda t: re.sub(r"\n\t\(no_connect.*?\n\t\)", "", t, count=1, flags=re.S), "pin_not_connected"),
    (lambda t: re.sub(r"\n\t\(wire.*?\n\t\)", "", t, flags=re.S), "pin_not_connected"),
    (lambda t: re.sub(r'(\(global_label ")NTC_PA2"', r'\1NTC_GND"', t, count=1), "net_conflict"),
])
def test_a_fault_in_the_schematic_is_found(board, change, expect: str) -> None:
    src = (SRC / f"{NAME}.kicad_sch").read_text(encoding="utf-8")
    if change(src) == src:
        pytest.skip("this schematic has none")
    assert board(sch=change)[expect]


def test_a_custom_rule_counts_and_one_that_cant_be_read_is_an_error(board) -> None:
    assert board(dru=lambda t: t.replace("0.70mm", "9mm"))["clearance"]
    assert board(dru=lambda t: t + '\n(rule "odd" (condition "A.insideArea(\'x\') && A.Foo == 1") (constraint clearance (min 1mm)))')["rule_not_read"] == 1


def test_conditions() -> None:
    class R:
        def net_classes(self, n):
            return {"P": ["HV"], "S": ["Default"]}[n]

    a, b = bc.Item("Track", "P", {}, (0, 0), "a"), bc.Item("Pad", "S", {}, (0, 0), "b", ref="J1")
    t = lambda s: bc._condition(s)(a, b, R())  # noqa: E731
    assert t("A.NetClass == 'HV' && B.NetClass != 'HV'") and not t("A.NetClass != 'HV'")
    assert t("!(B.Type == 'Track') || A.NetName == 'S'") and t("B.Reference == 'J*'") and t("A.hasNetclass('HV')") and t("")
    for bad in ("A.NetClass ==", "(A.Type == 'Pad'", "A.Width > 1mm", "A.Type == 'Pad' garbage"):
        with pytest.raises(ValueError):
            bc._condition(bad)
