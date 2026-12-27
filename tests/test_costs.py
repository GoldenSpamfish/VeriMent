"""What the parts list costs, and where each price comes from."""

from env_core import buying, make


def _project(tmp_path):
    (tmp_path / "system.yaml").write_text("project: {id: t, name: T}\n")
    (tmp_path / "bom.csv").write_text(
        "Supplier,Category,Part Description,SKU / Spec,Req Qty,Order Qty,Unit USD,Ext USD,CAD Ref\n"
        "McMaster,Screws,M3 screw,91290A115,156,2,9.50,19.00,\n"
        "Amazon,Motors,Stepper,NEMA17,4,4,11,,\n"
        "Bambu,Prints,ASA filament,1 kg ASA spool,1,1,24,24.00,\n"
        "SendCutSend,Custom Sheet Metal,plate.step - 5052,sheet,2,2,5,10.00,plate.sc\n"
        "SendCutSend,Custom Sheet Metal,spare.step - 5052,sheet,1,1,7,7.00,spare.sc\n")
    (tmp_path / "buying.yaml").write_text(
        "links:\n  91290A115:\n    - {shop: McMaster-Carr, url: 'https://www.mcmaster.com/91290A115/', checked: 2026-12-26, price: 13.23, pack: 100}\n")
    return tmp_path


def _by_key(root):
    return {r["key"]: r for r in buying.rows(root)}


def test_the_best_source_wins(tmp_path):
    p = _project(tmp_path)
    r = _by_key(p)
    assert r["91290A115"]["cost"]["by"] == "shop" and buying.line_total(r["91290A115"]) == 26.46  # 156 screws are two packs of 100
    assert r["NEMA17"]["cost"] == {"by": "bom", "total": 44.0}  # no total in the file, so the unit price times the quantity
    buying.set_price(p, "NEMA17", 9.5, "Quote 12")
    r = _by_key(p)["NEMA17"]
    assert (r["cost"]["by"], r["cost"]["from"], buying.line_total(r)) == ("set", "Quote 12", 38.0)
    buying.set_price(p, "NEMA17", None)
    assert _by_key(p)["NEMA17"]["cost"]["by"] == "bom"


def test_made_parts_and_lines_no_file_claims(tmp_path):
    p = _project(tmp_path)
    d = {"parts": [{"file": "cad/plate.sc", "body": "Plate", "qty": 2, "kind": "sheet", "material": "5052"}, {"file": "cad/arm.sc", "body": "Arm", "qty": 1, "kind": "print", "material": "ASA"}, {"file": "cad/lid.sc", "body": "Lid", "qty": 1, "kind": "print", "material": "PETG"}], "boards": [], "wires": [{"id": "W1", "qty": 1}]}
    only = buying.add_costs(p, d, buying.rows(p))
    assert [q["cost"] and q["cost"]["by"] for q in d["parts"]] == ["bom", "spool", None]
    assert d["parts"][0]["cost"]["total"] == 10 and d["wires"][0]["cost"] is None
    assert [(o["part"], o["kind"], o["cost"]["total"]) for o in only] == [("spare.step - 5052", "sheet", 7.0)]


def test_a_price_needs_a_source_and_a_number(tmp_path, capsys):
    p = _project(tmp_path)
    assert buying.main(["--project", str(p), "NEMA17", "9.5"]) == 2 and not (p / buying.PRICES).exists()
    assert buying.main(["--project", str(p), "NEMA17", "cheap", "--from", "x"]) == 2
    assert buying.main(["--project", str(p), "NEMA17", "9.5", "--from", "Quote 12"]) == 0
    assert "About $105.46" in capsys.readouterr().out  # 26.46 + 38 + 24 + 10 + 7
    (p / buying.PRICES).write_text("{broken")
    assert buying.prices(p) == {} and make.ask(p)["buying"]["rows"]
