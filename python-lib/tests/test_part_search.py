"""Tests for finding parts by what they have to do, with JLCPCB's answers made up."""

from __future__ import annotations

import asyncio
import threading

import pytest

from kiassist_utils.cancellation import Cancelled, cancel_scope
from kiassist_utils.importer.library_index import SymbolEntry
from kiassist_utils.kicad import part_search
from kiassist_utils.kicad.circuit import Circuit, Part
from kiassist_utils.kicad.part_search import Entry, search_parts, words_of
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.mcp_server import in_process_call

LDO = {"Output Voltage": "3.3V", "Output Current": "500mA", "Voltage - Supply": "16V"}


def row(lcsc: str, mpn: str, specs=None, **more):
    return {
        "lcsc_pn": lcsc, "mpn": mpn, "brand": "Maker", "description": "", "package": "SOT-23-5", "stock": 5000,
        "category": "Linear, Low Drop Out (LDO) Regulators", "basic": False, "min_qty": 1,
        "url": "https://www.lcsc.com/p", "datasheet": "https://www.lcsc.com/d.pdf",
        "price_breaks": [{"quantity": 1, "price": 0.2}, {"quantity": 100, "price": 0.1}],
        "specs": LDO if specs is None else specs, **more,
    }


class Shop:
    """Stands in for JLCPCB: answers by the words it is asked for, and remembers them."""

    def __init__(self, monkeypatch, answers, up=True):
        self.asked, self.answers, self.up = [], {"C1525": [row("C1525", "CL05B104KO5NNNC")], **answers}, up
        monkeypatch.setattr(part_search, "jlcpcb_parts", self)

    def __call__(self, keyword, limit=10, *, basic=False, specs=False):
        asked = f"{keyword} (basic)" if basic else keyword
        self.asked.append(asked)
        return self.answers.get(asked, []) if self.up else []

    @property
    def searches(self):
        """What it was asked for, without the questions for basic parts that go along."""
        return [asked for asked in self.asked if not asked.endswith("(basic)")]


class Index:
    """Stands in for the installed libraries."""

    def __init__(self, *symbols: SymbolEntry):
        self.symbols = symbols

    def list_symbol_libraries(self):
        return [{"nickname": "Regulator_Linear", "uri": "${KICAD11_SYMBOL_DIR}/Regulator_Linear.kicad_sym"},
                {"nickname": "mine", "uri": "${KIPRJMOD}/mine.kicad_sym"}]

    def symbols_in(self, libraries):
        return [symbol for symbol in self.symbols if symbol.library in libraries]


@pytest.fixture(autouse=True)
def index(monkeypatch):
    found = Index()
    monkeypatch.setattr(part_search, "current_index", lambda project_dir: found)
    return found


def numbers(result):
    return [part.offer.lcsc for part in result.found]


# ----------------------------------------------------------------- words


@pytest.mark.parametrize("text, words", [
    ("24-bit ADC, SPI, 3.3 V", ["24-bit", "ADC", "SPI", "3.3V"]),
    ("a buck converter for 5V at 1 A", ["buck", "converters", "5V", "1A"]),
    ("USB-C receptacle 16 pin", ["USB", "Connectors", "Type-C", "16P"]),
    ("USB-C PD controller", ["USB-C", "PD", "controller"]),  # no connector
    ("op amp rail to rail", ["Operational", "Amplifier", "rail-to-rail"]),
    ("LM358 lm358", ["lm358"]),
    (" , ", []),
])
def test_words_are_those_of_the_catalogue(text, words):
    assert words_of(text) == words


@pytest.mark.parametrize("word, text, said", [
    ("3.3V", "Output Voltage: 3.3V", "yes"),
    ("3V", "Output Voltage: 3.3V", ""),
    ("30V", "Vds: 130V", ""),
    ("0.1uF", "Capacitance: 100nF", "yes"),
    ("500mA", "Output Current: 0.5A", "yes"),
    ("1A", "Output Current: 1mA", ""),
    ("3.3V", "Voltage - Supply: 1.8V~3.6V, 5V", "in range"),
    ("4V", "Voltage - Supply: 1.8V~3.6V, 5V", ""),  # between the range and the 5 V is nothing
    ("3.3V", "3.8V-6V input voltage range", ""),
    ("5V", "3.8V-6V input voltage range", "in range"),
    ("24-bit", "24 Bits", "yes"),
    ("ADC", "Analog to Digital Converters (ADC)", "yes"),
    ("ADC", "RADCAL", ""),
    ("converters", "DC-DC Converter", "yes"),
    ("rail-to-rail", "Rail to Rail output", "yes"),
    ("SOT23-5", "SOT-23-5", "yes"),
    ("ads1256", "ADS1256IDBR", "yes"),
    ("1%", "±1%", "yes"),
    ("1%", "±0.1%", ""),
])
def test_what_an_entry_says(word, text, said):
    assert Entry(text).says(word) == said


# ------------------------------------------------------------- the catalogue


def test_the_best_confirmed_and_most_common_come_first(monkeypatch):
    Shop(monkeypatch, {"LDO 3.3V": [
        row("C1", "FEW", stock=10), row("C2", "MANY", stock=90000), row("C3", "NONE", stock=0),
        row("C4", "BASIC", basic=True), row("C5", "RANGE", {"Output Voltage": "1.2V~5V"}, stock=10**6),
        row("C6", "1V8", {"Output Voltage": "1.8V"}), row("C7", "LDO 3.3V", brand="JLCPCB Assembly"),
    ]})
    result = search_parts("LDO 3.3V", limit=5)
    # C6 is half of what was asked for, and C7 is work and no part.
    assert numbers(result) == ["C4", "C2", "C1", "C5", "C3"]
    assert result.notes == []
    assert numbers(search_parts("LDO 3.3V", limit=2)) == ["C4", "C2"]


def test_a_part_with_its_values(monkeypatch):
    shop = Shop(monkeypatch, {"24 ADC": [row(
        "C28186", "ADS1256IDBR", {"Resolution (Bits)": "24", "Features": "Multiplexers、Input buffer"},
        category="Analog to Digital Converters (ADC)", url="javascript:alert(1)", datasheet="",
    )]})
    [part] = search_parts("24-bit ADC", quantity=100, limit=1).to_dict()["found"]
    assert shop.searches == ["24 ADC"]  # as the catalogue writes it
    assert part["not_said"] == [] and part["unit_price"] == 0.1 and part["lcsc"] == "C28186"
    assert part["specs"]["Features"] == "Multiplexers, Input buffer"
    assert part["url"] == part["datasheet"] == ""  # not a web address
    assert "description" not in part  # it only repeats the values


def test_a_word_that_finds_nothing_is_looked_for_in_the_answers(monkeypatch):
    shop = Shop(monkeypatch, {"EEPROM 256Kbit": [
        row("C1", "SPI-ONE", {"Memory Size": "256Kbit", "Interface": "SPI"}, category="EEPROM", stock=10**6),
        row("C2", "I2C-ONE", {"Memory Size": "256Kbit", "Interface": "I2C"}, category="EEPROM"),
    ]})
    result = search_parts("EEPROM 256Kbit I2C", limit=1)
    assert shop.searches == ["EEPROM 256Kbit I2C", "EEPROM 256Kbit"]
    assert numbers(result) == ["C2"] and result.notes == []


def test_what_no_part_confirms_is_said(monkeypatch):
    Shop(monkeypatch, {"LDO 3.3V 500mA": [row("C1", "X")]})
    result = search_parts("LDO 3.3V 500mA automotive")
    assert [part.not_said for part in result.found] == [("automotive",)]
    assert result.notes == ["No part confirms everything. Not found: automotive."]


def test_a_full_answer_is_completed_with_basic_parts(monkeypatch):
    many = [row(f"C{i}", f"X{i}") for i in range(100, 200)]
    shop = Shop(monkeypatch, {"LDO": many, "LDO (basic)": [row("C5", "BASIC", basic=True), many[0]]})
    assert numbers(search_parts("LDO"))[0] == "C5"
    assert shop.asked == ["LDO", "LDO (basic)"]
    # Several words find many, so both are asked for at once.
    shop.answers.update({"LDO 3.3V": many, "LDO 3.3V (basic)": [row("C6", "BASIC", basic=True)]})
    assert numbers(search_parts("LDO 3.3V"))[0] == "C6"
    assert sorted(shop.asked[2:]) == ["LDO 3.3V", "LDO 3.3V (basic)"]


def test_price(monkeypatch):
    Shop(monkeypatch, {"LDO": [
        row("C1", "DEAR", stock=10**6), row("C2", "CHEAP", price_breaks=[{"quantity": 1, "price": 0.05}]),
        row("C3", "UNKNOWN", price_breaks=[]),
    ]})
    assert numbers(search_parts("LDO", order="price")) == ["C2", "C1", "C3"]
    result = search_parts("LDO", max_price=0.15)
    assert numbers(result) == ["C2"] and result.notes == ["2 more cost over 0.15 USD or have no price."]
    assert numbers(search_parts("LDO", max_price=0.15, quantity=100)) == ["C1", "C2"]


def test_nothing_found_is_not_the_same_as_no_answer(monkeypatch):
    shop = Shop(monkeypatch, {})
    result = search_parts("one two three four five")
    assert not result.found and "nothing that fits" in result.notes[0]
    assert len(shop.searches) == 5  # all words, three times without one, and if anybody is there
    Shop(monkeypatch, {}, up=False)
    with pytest.raises(KiCadError, match="did not answer"):
        search_parts("LDO")


def test_wrong_questions(monkeypatch):
    shop = Shop(monkeypatch, {})
    for text, more in (("  ", {}), ("LDO", {"quantity": 0}), ("LDO", {"max_price": 0}), ("LDO", {"limit": 0})):
        with pytest.raises(KiCadError):
            search_parts(text, **more)
    assert not shop.asked


def test_it_can_be_stopped(monkeypatch):
    shop, stop = Shop(monkeypatch, {}), threading.Event()
    said = []

    def progress(stage):
        said.append(stage)
        if len(said) == 2:
            stop.set()

    with cancel_scope(stop), pytest.raises(Cancelled):
        search_parts("LDO 3.3V 500mA", progress=progress)
    assert len(shop.searches) == 1


# ------------------------------------------------------- what the user has


def test_what_the_user_has_comes_first(monkeypatch, tmp_path, index):
    Shop(monkeypatch, {})
    regulator = {
        "value": "AP2112K-3.3", "footprint": "Package_TO_SOT_SMD:SOT-23-5", "keywords": "linear regulator ldo fixed positive",
        "description": "600mA low dropout linear regulator, 3.8V-6V input voltage range, 3.3V fixed positive output",
        "fields": {"MPN": "AP2112K-3.3TRG1"},
    }
    circuit = Circuit([Part("U2", **regulator), Part("U1", **regulator), Part("U3", value="LM358"), Part("R1", value="3.3k")])
    monkeypatch.setattr(part_search, "read_circuit", lambda path: circuit)
    index.symbols = [
        SymbolEntry("mine", "XC6206", description="LDO regulator, 3.3V, SOT-23-5"),
        SymbolEntry("mine", "TLV75533", description="500mA regulator, 3.3V", searchable_norm="tlv75533 500ma regulator ldo"),
        SymbolEntry("Regulator_Linear", "MCP1700", description="LDO 3.3V 500mA SOT-23-5"),
    ]
    schematic = tmp_path / "a.kicad_sch"
    schematic.write_text("(kicad_sch)")
    found = search_parts("LDO 3.3V 500mA SOT-23-5", schematic).to_dict()
    [part] = found["in_design"]
    assert part["references"] == ["U1", "U2"] and part["mpn"] == "AP2112K-3.3TRG1" and part["not_said"] == ["500mA"]
    # KiCad's own libraries are for library_search.
    assert [(one["lib_id"], one["not_said"]) for one in found["in_libraries"]] == [
        ("mine:XC6206", ["500mA"]), ("mine:TLV75533", ["SOT-23-5"]),
    ]


def test_a_design_that_cannot_be_read_does_not_stop_the_search(monkeypatch, tmp_path):
    Shop(monkeypatch, {"LDO": [row("C1", "X")]})

    def fail(path):
        raise KiCadError("KiCad 11 is needed.")

    monkeypatch.setattr(part_search, "read_circuit", fail)
    schematic = tmp_path / "a.kicad_sch"
    schematic.write_text("(kicad_sch)")
    result = search_parts("LDO", schematic)
    assert numbers(result) == ["C1"] and result.notes == ["The parts of the design were not looked through: KiCad 11 is needed."]


# ------------------------------------------------------------------ the tool


def call(**arguments):
    return asyncio.run(in_process_call("part_search", arguments))


def test_tool(monkeypatch):
    Shop(monkeypatch, {"LDO": [row("C1", "X")]})
    answer = call(words="LDO", max_price=1, limit=1)
    assert answer["status"] == "ok" and answer["data"]["found"][0]["mpn"] == "X"
    assert call(words="")["status"] == "error"
    assert "extension" in call(words="LDO", path="/tmp/a.txt")["message"]
