"""Bought parts: read from the project's BOM, linked only where somebody checked, and never guessed."""

from pathlib import Path

import pytest

from env_core import buying, views

BOM = """Supplier,Category,Part Description,SKU / Spec,Req Qty,Order Qty,Ext USD,Build Notes
McMaster-Carr,Screws,"M3 × 10 mm SHCS (ISO 4762)",91290A115 (100-pk),156,2,26.46,note
McMaster-Carr,Screws,"M3 × 35 mm SHCS",91290A033 (25-pk),16,1,7.80,
Amazon,Fans,2510 24V fan,2510 24V,4,1,16.99,
JLCPCB,Custom PCBs,Spine board,eda/spine/,1,5,55,
"""


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "hardware_bom.csv").write_text(BOM, encoding="utf-8")
    (tmp_path / "buying.yaml").write_text("""links:
  91290A115:
    - {shop: McMaster-Carr, url: "https://www.mcmaster.com/91290A115/", title: "M3 x 0.5, 10 mm", checked: 2026-12-26, price: 13.23, pack: 100}
    - {shop: Bad, url: "javascript:alert(1)", checked: 2026-12-26}
wrong:
  91290A033: M2.6 x 10, not M3 x 35
""", encoding="utf-8")
    return tmp_path


def test_reads_the_bom(root: Path) -> None:
    rows = buying.rows(root, sets=2)
    assert [r["key"] for r in rows] == ["91290A115", "91290A033", "2510 24V"]  # the board is made, not bought
    assert (rows[0]["qty"], rows[0]["order"]) == (312, 4)
    assert rows[1]["wrong"].startswith("M2.6")


def test_only_safe_checked_links(root: Path) -> None:
    links = buying.rows(root)[0]["links"]
    assert [q["shop"] for q in links] == ["McMaster-Carr"] and links[0]["checked"] == "2026-12-26" and links[0]["pack"] == 100
    d = buying.ask(root)
    assert d["checked"] == 1 and d["bom"] == "docs/hardware_bom.csv"


def test_search_words_and_shops(root: Path) -> None:
    r = buying.ask(root)["rows"][0]
    assert r["search"]["mcmaster"] == "https://www.mcmaster.com/m3-x-10-mm-shcs/"
    assert r["search"]["amazon"] == "https://www.amazon.com/s?k=M3+x+10+mm+SHCS"


def test_preferences_are_yours_and_keep_other_shops(root: Path, tmp_path: Path, monkeypatch) -> None:
    from env_core import user_profile

    box = {"vendors": {"preferred": ["bambu_store", "amazon"]}}
    monkeypatch.setattr(user_profile, "load_profile", lambda: box)
    monkeypatch.setattr(user_profile, "save_profile", lambda p, **_: box.update(p))
    assert buying.prefer(["misumi", "nope", "mcmaster", "misumi"]) == ["misumi", "mcmaster"]
    assert box["vendors"]["preferred"] == ["misumi", "mcmaster", "bambu_store"]
    assert buying.preferred() == ["misumi", "mcmaster"]


def test_a_bom_outside_the_project_is_ignored(root: Path) -> None:
    (root / "parts.yaml").write_text("bom: ../../etc/passwd\n", encoding="utf-8")
    assert buying.bom_file(root) == root / "docs" / "hardware_bom.csv"


def test_views_can_name_their_group(tmp_path: Path) -> None:
    (tmp_path / "views").mkdir()
    f = tmp_path / "views" / "heat.yaml"
    f.write_text("title: Heat\ngroup: Thermal\nnodes: [{id: a, label: A}]\n", encoding="utf-8")
    assert views.read(tmp_path, f)["group"] == "Thermal"
