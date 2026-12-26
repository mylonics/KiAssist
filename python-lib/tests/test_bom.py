"""Tests for the bill of materials, with JLCPCB's answers made up."""

from __future__ import annotations

import csv
import io
import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from kiassist_utils.cancellation import Cancelled
from kiassist_utils.kicad import bom as bom_module
from kiassist_utils.kicad.bom import add_offers, bill_of_materials, to_csv
from kiassist_utils.kicad.circuit import Circuit, Part, Place
from kiassist_utils.kicad.session import KiCadError

R0603, C0402 = "Resistor_SMD:R_0603_1608Metric", "Capacitor_SMD:C_0402_1005Metric"
YAGEO = {"MPN": "RC0603FR-0710KL", "Manufacturer": "Yageo"}


def row(lcsc: str, mpn: str, **more):
    return {
        "lcsc_pn": lcsc, "mpn": mpn, "brand": "YAGEO", "description": "100mW 10kΩ 75V Thick Film Resistor ±1% 0603",
        "package": "0603", "stock": 5000, "basic": False, "min_qty": 1, "url": "",
        "price_breaks": [{"quantity": 1, "price": 0.002}, {"quantity": 1000, "price": 0.001}], **more,
    }


class Shop:
    """Stands in for JLCPCB and remembers what it was asked."""

    def __init__(self, monkeypatch, answers, up=True):
        self.asked, self.answers, self.up = [], {"C1525": [row("C1525", "CL05B104KO5NNNC")], **answers}, up
        monkeypatch.setattr(bom_module, "jlcpcb_parts", self)

    def __call__(self, keyword, limit=10):
        self.asked.append(keyword)
        return self.answers.get(keyword, []) if self.up else []


def r(reference: str, value: str = "10k", footprint: str = R0603, **more) -> Part:
    return Part(reference, value=value, footprint=footprint, **more)


def test_parts_are_grouped():
    bom = bill_of_materials(Circuit([
        r("R10", fields=YAGEO), r("R2", fields={"Mfr. Part #": "rc0603fr-0710kl", "LCSC Part #": "c98220"}),
        r("R3"), r("R4", "22k"), r("R5", dnp=True), Part("H1", value="M3", in_bom=False),
    ]))
    assert [(line.references, line.mpn, line.lcsc) for line in bom.lines] == [
        (["R2", "R10"], "rc0603fr-0710kl", "C98220"), (["R3"], "", ""), (["R4"], "", ""),
    ]
    assert bom.lines[0].manufacturer == "Yageo"
    assert [line.references for line in bom.not_placed] == [["R5"]]
    assert [line.references for line in bom.excluded] == [["H1"]]
    # The design itself knows a part for R3, but it is not taken over without asking.
    said = "R3 (10k, R_0603_1608Metric) has no part number. R2, R10 with the same value and footprint"
    assert said in bom.missing()[0]
    assert bom.lines[1].twin is bom.lines[0] and bom.lines[2].twin is None
    # The page offers the numbers next to each part, so its list says only the rest.
    assert len(bom.missing()) == 2 and bom.missing(numbers=False) == []


def test_parts_of_a_design_with_and_without_prices(monkeypatch, tmp_path):
    shop = Shop(monkeypatch, {YAGEO["MPN"]: [row("C98220", YAGEO["MPN"])]})
    monkeypatch.setattr(bom_module, "read_circuit", lambda path: Circuit([r("R1", fields=YAGEO)]))
    schematic = tmp_path / "a.kicad_sch"
    schematic.write_text("(kicad_sch)")
    assert not bom_module.read_bom(schematic, 5).has_offers and not shop.asked
    found = bom_module.read_bom(schematic, 5, prices=True)
    assert found.has_offers and found.boards == 5 and found.lines[0].offer.lcsc == "C98220"
    assert (tmp_path / ".kiassist" / "offers.json").is_file()


def test_what_is_made_with_the_board_is_not_bought():
    names = ("MountingHole:MountingHole_3.2mm_M3", "TestPoint:TestPoint_Pad_D1.0mm", "Jumper:SolderJumper-2_P1.3mm")
    parts = [r(f"H{i}", "X", name) for i, name in enumerate(names)]
    parts += [r("TP1", "5000", "TestPoint:TestPoint_Keystone_5000-5004_Miniature"), r("R1", "0", "")]
    bom = bill_of_materials(Circuit(parts))
    assert [line.references for line in bom.lines] == [["R1"], ["TP1"]]
    assert [line.references for line in bom.excluded] == [["H0"], ["H1"], ["H2"]]


def test_two_shop_numbers_are_two_lines():
    fields = {"MPN": "ABC123"}
    bom = bill_of_materials(Circuit([
        r("R1", fields={**fields, "LCSC": "C1"}), r("R2", fields={**fields, "LCSC": "C2"}), r("R3", fields=fields),
    ]))
    assert [(line.references, line.lcsc) for line in bom.lines] == [(["R1", "R3"], "C1"), (["R2"], "C2")]


def test_placeholders_are_no_part_numbers():
    fields = {"MPN": "n/a", "LCSC": "123-45"}
    bom = bill_of_materials(Circuit([r("R1", fields={"MPN": "~"}), r("R2", fields=fields)]))
    assert not any(line.has_part_number for line in bom.lines)
    assert any("'123-45' is not an LCSC number" in note for note in bom.notes)
    # The number of another shop is not taken for one of LCSC.
    assert bill_of_materials(Circuit([r("R1", fields={"Supplier Part": "603-RC0603"})])).lines[0].lcsc == ""


def test_parts_with_the_same_reference():
    """A copied part has the number of the other one, and only one of them would be bought."""
    twice = replace(r("R1"), places=(Place("/", 10, 10), Place("/", 20, 10)))
    units = replace(r("U1"), places=(Place("/", 10, 10, unit=1), Place("/", 20, 10, unit=2)))
    [note] = bill_of_materials(Circuit([twice, units, r("R2")])).notes
    assert "too few in this list: R1 (2 parts)." in note


def test_prices_and_stock(monkeypatch):
    shop = Shop(monkeypatch, {"RC0603FR-0710KL": [row("C9", "RC0603FR-0710KL-X"), row("C98220", "RC0603FR-0710KL")]})
    said = []
    bom = bill_of_materials(Circuit([r("R1", fields=YAGEO), r("R2", fields=YAGEO)]))
    add_offers(bom, 100, progress=said.append)
    [line] = bom.lines
    assert (line.status, line.offer.lcsc, line.cost(100)) == ("found", "C98220", pytest.approx(0.4))
    found = bom.to_dict()
    assert found["lines"][0]["offer"]["enough_stock"] and found["lines"][0]["offer"]["unit_price"] == 0.002
    assert (found["cost"]["total"], found["cost"]["per_board"], found["cost"]["complete"]) == (0.4, 0.004, True)
    assert datetime.fromisoformat(found["cost"]["checked"]) <= datetime.now(timezone.utc)
    assert said == ["Asking JLCPCB for RC0603FR-0710KL"]

    add_offers(bom, 1000)  # a lower price from 1000, and fewer than that in stock
    assert bom.lines[0].cost(3000) == pytest.approx(6.0) and bom.lines[0].enough_stock(3000) is False
    add_offers(bom, 3000)
    assert "has 5000 of RC0603FR-0710KL, and 6000 are needed" in bom.lines[0].note
    short = bom.cost()["not_enough_stock"]
    assert (short["references"], short["cost"]) == (["R1", "R2"], bom.cost()["total"]) and "not_enough_stock" not in found["cost"]
    assert shop.asked == ["RC0603FR-0710KL"]  # the rest came from what was kept


def test_the_list_for_a_model_is_shorter(monkeypatch):
    Shop(monkeypatch, {"RC0603FR-0710KL": [row("C98220", "RC0603FR-0710KL")]})
    bom = bill_of_materials(Circuit([r("R1", fields=YAGEO)]))
    add_offers(bom, 10)
    brief, whole = bom.brief(), bom.to_dict()
    assert brief["missing"] == [] and "excluded" not in brief and brief["cost"]["total"] == whole["cost"]["total"]
    offer = brief["lines"][0]["offer"]
    assert offer["buy"] and offer["unit_price"] and offer["basic"] == whole["lines"][0]["offer"]["basic"]
    assert "prices" not in offer and "prices" in whole["lines"][0]["offer"]
    assert len(str(brief["lines"])) < 0.6 * len(str(whole["lines"]))
    # What is wrong with a line is still there.
    add_offers(bom, 9000)
    [line] = bom.brief()["lines"]
    assert line["offer"]["enough_stock"] is False and "9000 are needed" in line["note"]


def test_only_part_numbers_leave_the_computer(monkeypatch, tmp_path):
    shop = Shop(monkeypatch, {})
    parts = [
        r("R1", fields={"MPN": "RC0603FR-0710KL", "Project": "secret"}), r("SECRET1", "Secret sensor", "Secret:Chip"),
        Part("C1", value="100nF 16V", footprint=C0402), Part("U1", value="Secret-MCU", footprint="Package_SO:SOIC-8"),
    ]
    add_offers(bill_of_materials(Circuit(parts), project_dir=tmp_path / "secret"), 5)
    assert set(shop.asked) == {"RC0603FR-0710KL", "100nF 0402", "C1525"}


def test_generic_values_stay_open(monkeypatch):
    fits = dict(brand="Samsung", package="0402", basic=True, price_breaks=[{"quantity": 1, "price": 0.0023}])
    shop = Shop(monkeypatch, {"100nF 0402": [
        row("C1525", "CL05B104KO5NNNC", description="100nF 16V X7R ±10% 0402", **fits),
        row("C2", "TOO-LOW", description="100nF 6.3V X5R ±10% 0402", **fits),
        row("C3", "OTHER-VALUE", description="10nF 50V X7R ±10% 0402", **fits),
        row("C4", "NONE-LEFT", description="100nF 16V X7R ±10% 0402", **{**fits, "stock": 3}),
        row("C5", "NOT-BASIC", description="100nF 16V X7R ±10% 0402", **{**fits, "basic": False}),
    ]})
    capacitor = Part("C1", value="100nF", footprint=C0402, fields={"Voltage": "16V"})
    bom = bill_of_materials(Circuit([capacitor, r("R1", "LM358")]))
    add_offers(bom, 5)
    capacitor, other = bom.lines
    assert (capacitor.status, capacitor.offer, capacitor.lcsc_number) == ("open", None, "")
    assert [offer.lcsc for offer in capacitor.suggestions] == ["C1525"] and "Choose one" in capacitor.note
    assert other.status == "open" and not other.suggestions
    assert shop.asked == ["100nF 0402"]
    assert bom.cost()["without_price"] == ["C1", "R1"] and not bom.cost()["complete"]


def test_two_makers_of_one_number(monkeypatch):
    diodes = row("C2", "1N4148W", brand="Diodes Incorporated", basic=True)
    Shop(monkeypatch, {"1N4148W": [row("C1", "1N4148W", brand="CJ"), diodes]})

    def line(**fields):
        part = Part("D1", value="1N4148W", fields={"MPN": "1N4148W", **fields})
        return add_offers(bill_of_materials(Circuit([part])), 1).lines[0]

    open_ = line()
    assert open_.status == "unclear" and open_.offer is None
    assert [offer.lcsc for offer in open_.suggestions] == ["C2", "C1"]
    named = line(Manufacturer="Diodes Inc.")
    assert (named.status, named.offer.lcsc) == ("found", "C2")
    assert line(Manufacturer="Vishay").status == "unclear"


def test_numbers_that_contradict_each_other(monkeypatch):
    Shop(monkeypatch, {"C98220": [row("C98220", "RC0603FR-0710KL")]})
    def only_line(mpn):
        return add_offers(bill_of_materials(Circuit([r("R1", fields={"MPN": mpn, "LCSC": "C98220"})])), 1).lines[0]

    wrong = only_line("RC0603FR-0722KL")
    assert wrong.status == "unclear" and wrong.offer is None and "One of them is wrong" in wrong.note
    reel = only_line("RC0603FR-0710KL-TR")
    assert reel.status == "found"


def test_no_answer_is_not_taken_for_an_unknown_part(monkeypatch):
    circuit = Circuit([r("R1", fields={"MPN": "A1234"}), r("R2", "22k", fields={"MPN": "B1234"})])
    shop = Shop(monkeypatch, {}, up=False)
    bom = add_offers(bill_of_materials(circuit), 1)
    assert [line.status for line in bom.lines] == ["no_answer", "no_answer"]
    assert shop.asked.count("C1525") == 1  # and then no more
    shop.up = True
    bom = add_offers(bill_of_materials(circuit), 1)
    assert [line.status for line in bom.lines] == ["not_found", "not_found"]
    assert "does not list A1234" in bom.missing()[0]


def test_answers_are_kept_for_a_day(monkeypatch, tmp_path):
    shop = Shop(monkeypatch, {"C98220": [row("C98220", "RC0603FR-0710KL")]})
    circuit = Circuit([r("R1", fields={"LCSC": "C98220"})])

    def ask():
        return add_offers(bill_of_materials(circuit, project_dir=tmp_path), 1).lines[0].status

    assert ask() == ask() == "found" and shop.asked == ["C98220"]
    file = tmp_path / ".kiassist" / "offers.json"
    kept = json.loads(file.read_text())
    kept["answers"]["C98220"]["checked"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    file.write_text(json.dumps(kept))
    assert ask() == "found" and shop.asked == ["C98220"] * 2
    file.write_text("not json")
    assert ask() == "found" and shop.asked == ["C98220"] * 3


def test_stopping_keeps_what_was_found(monkeypatch, tmp_path):
    cancel, asked = threading.Event(), []

    def shop(keyword, limit=10):
        asked.append(keyword)
        if keyword != "C1":
            cancel.wait(10)
        return [row(keyword, keyword)]

    monkeypatch.setattr(bom_module, "jlcpcb_parts", shop)
    parts = [r(f"R{number}", f"{number}k", fields={"LCSC": f"C{number}"}) for number in range(1, 21)]
    bom = bill_of_materials(Circuit(parts), project_dir=tmp_path)
    with pytest.raises(Cancelled):
        add_offers(bom, 1, cancel, lambda text: cancel.set() if "1 of 20" in text else None)
    assert len(asked) < 10 and "C1" in json.loads((tmp_path / ".kiassist" / "offers.json").read_text())["answers"]


def test_several_are_asked_for_at_the_same_time(monkeypatch):
    together = threading.Barrier(4, timeout=10)

    def shop(keyword, limit=10):
        together.wait()  # nobody gets an answer before four have asked
        return [row(keyword, keyword)]

    monkeypatch.setattr(bom_module, "jlcpcb_parts", shop)
    parts = [r(f"R{number}", f"{number}k", fields={"LCSC": f"C{number}"}) for number in range(1, 9)]
    said = []
    bom = add_offers(bill_of_materials(Circuit(parts)), 1, progress=said.append)
    assert [line.offer.lcsc for line in bom.lines] == [f"C{number}" for number in range(1, 9)]
    assert said[0] == "Asking JLCPCB for stock and prices" and said[-1].endswith("7 of 8 parts done") and len(said) == 8


def test_csv(monkeypatch):
    Shop(monkeypatch, {"RC0603FR-0710KL": [row("C98220", "RC0603FR-0710KL")]})
    bom = bill_of_materials(Circuit([
        r("R1", fields=YAGEO), r("R2", fields=YAGEO), r("R3", "1k"), r("R4", dnp=True),
        r("W1", "Cable", "", on_board=False),
    ]))
    add_offers(bom, 10, suggest=False)
    assert to_csv(bom, "jlcpcb") == (
        "Comment,Designator,Footprint,JLCPCB Part #\r\n"
        '10k,"R1,R2",R_0603_1608Metric,C98220\r\n1k,R3,R_0603_1608Metric,\r\n'
    )
    rows = list(csv.DictReader(io.StringIO(to_csv(bom))))
    assert [(line["References"], line["Quantity"], line["Note"][:10]) for line in rows] == [
        ("R1, R2", "20", ""), ("R3", "10", "Choose a p"), ("W1", "10", "Choose a p"), ("R4", "0", "Not placed"),
    ]
    with pytest.raises(KiCadError, match="general or jlcpcb"):
        to_csv(bom, "xml")


def test_number_of_boards():
    with pytest.raises(KiCadError, match="1 or more"):
        bill_of_materials(Circuit([]), boards=0)
