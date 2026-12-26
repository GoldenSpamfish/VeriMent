"""KiCad's libraries in one compressed file, fetched only when a board needs a part."""

from pathlib import Path

import pytest

from cad_adapters.kicad import get_libraries as g, libraries as l

SYM = '(kicad_symbol_lib\n\t(symbol "R"\n\t\t(symbol "R_1_1" (pin passive line (at 0 2.54 270) (length 1.27) (name "~") (number "1")))\n\t)\n)\n'
MOD = '(footprint "R_0603" (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu")) (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu")))'


@pytest.fixture
def bare(tmp_path, monkeypatch):
    """A computer with no KiCad and no libraries."""
    monkeypatch.setattr(l, "find_kicad_share", lambda: None)
    monkeypatch.setattr(g, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(g.Path, "is_file", lambda self, _was=Path.is_file: False if str(self).startswith("/opt/veriment") else _was(self))
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _share(at: Path) -> Path:
    (at / "symbols").mkdir(parents=True)
    (at / "symbols" / "Device.kicad_sym").write_text(SYM)
    d = at / "footprints" / "Resistor_SMD.pretty"
    d.mkdir(parents=True)
    (d / "R_0603.kicad_mod").write_text(MOD)
    return at


def test_nothing_is_fetched_until_a_board_needs_a_part(bare, monkeypatch):
    asked = []

    def fetch(*_a, **_k):
        asked.append(1)
        (bare / "home").mkdir()
        g.squeeze(_share(bare / "kicad"), bare / "home" / g.PACK)

    monkeypatch.setattr(g, "fetch", fetch)
    monkeypatch.setattr(g.shutil, "which", lambda _n: "/usr/bin/dpkg-deb")
    assert not l.has_parts() and not asked  # looking doesn't fetch
    s, f = l.SymbolLibraryCache(), l.FootprintLibraryCache()
    assert not asked
    assert s.load("Device:R").pins_by_unit["1"]["1"].y == 2.54
    assert [p.number for p in f.load("Resistor_SMD:R_0603").pads] == ["1", "2"]
    assert s.search("device:r") == ["Device:R"] and f.search("0603") == ["Resistor_SMD:R_0603"]
    assert asked == [1] and l.has_parts()
    # Only what a board used is written out, exactly as KiCad has it
    assert [p.read_text() for p in (bare / "home" / "used").rglob("*.kicad_mod")] == [MOD]
    with pytest.raises(FileNotFoundError):
        f.load("Resistor_SMD:Nope")


def test_without_a_connection_it_says_what_to_do(bare, monkeypatch):
    monkeypatch.setenv("VERIMENT_FETCH", "off")
    with pytest.raises(FileNotFoundError, match="internet connection"):
        l.SymbolLibraryCache().load("Device:R")


def test_setup_does_not_fetch_it():
    root = Path(__file__).parents[1]
    assert "pcb-libraries" not in (root / "scripts" / "setup_cloud.sh").read_text()
    assert "if not has_parts()" in (root / "scripts" / "check_setup.py").read_text()
