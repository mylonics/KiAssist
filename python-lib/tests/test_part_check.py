"""A symbol and its footprint against the pin table of the datasheet."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List

import pytest

from kiassist_utils.kicad.circuit import Part, Pin
from kiassist_utils.kicad.part_check import (
    Pad, PartChecks, Subject, _alike, _names, _same, compare_with_datasheet, subject_of_library, subject_of_part,
)
from kiassist_utils.kicad.session import KiCadError

#: As the text of a PDF comes out: a name with a subscript is in two pieces.
PAGE = """Pin Functions
PIN          I/O   DESCRIPTION
NAME   NO.
GND    1     -     Ground
V OUT  2, 4  O     Output of the regulator
IN     3     I     Input supply. 0.65 mm pitch, 1.5 mm x 2.3 mm
EN     5     I     Enable
"""
ROWS = [
    {"pin": "1", "name": "GND"}, {"pin": "2, 4", "name": "VOUT"}, {"pin": "3", "name": "IN"}, {"pin": "5", "name": "EN"},
]


def _two_rows(count: int, pitch: float = 0.95, apart: float = 2.6, clockwise: bool = False) -> List[Pad]:
    """Pads down the left side and up the right one, as seen from the top."""
    half, pads = math.ceil(count / 2), []
    for n in range(count):
        left = n < half
        x = -apart / 2 if left != clockwise else apart / 2
        y = (n if left else count - 1 - n) * pitch
        pads.append(Pad(str(n + 1), x, y, 0.6, 0.5))
    return pads


def _regulator(pins: Dict[str, str] | None = None, pads: List[Pad] | None = None) -> Subject:
    names = {"1": "GND", "2": "VO", "3": "VIN", "4": "VO", "5": "EN"} if pins is None else pins
    return Subject("U1", "Test:Regulator", "Test:SOT-23-5", names, _two_rows(5) if pads is None else pads)


def _compare(subject: Subject, rows: List[Dict[str, Any]] = ROWS, **more: Any) -> Dict[str, Any]:
    return compare_with_datasheet(subject, rows, [4], lambda page: PAGE if page == 4 else "", **more)


def test_the_right_part():
    found = _compare(_regulator())
    assert (found["result"], found["pins_that_match"], found["pins_in_datasheet"]) == ("matches", 5, 5)
    assert found["wrong"] == found["unclear"] == []


def test_swapped_pins():
    found = _compare(_regulator({"1": "IN", "2": "VO", "3": "GND", "4": "VO", "5": "EN"}))
    assert found["result"] == "differs"
    assert found["wrong"] == [
        "Pin 1 is GND in the datasheet, but IN in the symbol, which has GND on pin 3.",
        "Pin 3 is IN in the datasheet, but GND in the symbol, which has IN on pin 1.",
    ]


def test_other_names_need_a_reason():
    pins = {"1": "GND", "2": "VO", "3": "VIN", "4": "VO", "5": "CTRL"}
    found = _compare(_regulator(pins))
    assert found["result"] == "unclear" and "Pin 5 is EN in the datasheet and CTRL in the symbol" in found["unclear"][0]
    said = [*ROWS[:3], {"pin": "5", "name": "EN", "symbol_name": "CTRL"}]
    assert _compare(_regulator(pins), said)["result"] == "matches"
    # It is no way around a mistake.
    pins = {"1": "GND", "2": "VO", "3": "EN", "4": "VO", "5": "VIN"}
    said = [*ROWS[:2], {"pin": "3", "name": "IN", "symbol_name": "EN"}, {"pin": "5", "name": "EN", "symbol_name": "VIN"}]
    assert _compare(_regulator(pins), said)["result"] == "differs"


def test_a_table_that_is_not_there():
    found = _compare(_regulator(), [*ROWS[:3], {"pin": "5", "name": "BYPASS"}])
    assert found["result"] == "unclear" and found["pins_that_match"] == 0
    assert found["unclear"] == ["Not on page 4 of the datasheet: 5 BYPASS. Read the table again."]
    found = _compare(_regulator(), [{"pin": "2", "name": "GND"}, *ROWS[2:]])
    assert "not in one line with their numbers: 2 GND" in found["unclear"][0]


def test_numbers_and_pads():
    found = _compare(_regulator({"1": "GND", "2": "VO", "3": "VIN", "6": "NC"}, _two_rows(4)))
    assert found["wrong"][0] == "The symbol has no pin 4 (VOUT), 5 (EN)."
    assert found["wrong"][1] == "The datasheet has no pin 6 (NC), but the symbol does."
    assert found["wrong"][2] == "The footprint has no pad 5 (EN)."
    found = _compare(_regulator(pads=[]))
    assert found["result"] == "matches" and "was not found in the libraries" in found["not_compared"][0]


def test_measures():
    pads = [*_two_rows(4, pitch=0.65, apart=2.9), Pad("5", 0, 0.325, 1.6, 2.4)]
    fits = _compare(_regulator(pads=pads), package={"pitch": 0.65, "exposed_pad": [2.3, 1.5]})
    assert fits["result"] == "matches" and len(fits["notes"]) == 2
    other = _compare(_regulator(pads=_two_rows(5, pitch=0.5)), package={"pitch": 0.65, "exposed_pad": [1.5, 2.3]})
    assert other["wrong"] == [
        "The pitch of the pins is 0.65 mm in the datasheet and 0.5 mm in the footprint.",
        "The exposed pad is 1.5 x 2.3 mm in the datasheet, and the footprint has none.",
    ]
    invented = _compare(_regulator(pads=pads), package={"pitch": 0.66})
    assert "0.66 mm is not in the text of the page" in invented["unclear"][0]


def test_a_mirrored_footprint():
    assert "numbered with the clock" in _compare(_regulator(pads=_two_rows(5, clockwise=True)))["wrong"][0]
    connector = _regulator(pads=_two_rows(5, clockwise=True))
    connector.is_chip = False
    assert _compare(connector)["result"] == "matches"


def test_the_exposed_pad_has_a_number_in_the_symbol():
    page = "1 IN Input\n2 OUT Output\nEP GND Exposed pad"
    rows = [{"pin": "1", "name": "IN"}, {"pin": "2", "name": "OUT"}, {"pin": "EP", "name": "GND"}]
    subject = Subject("U1", "", "", {"1": "IN", "2": "OUT", "3": "GND"}, [])
    found = compare_with_datasheet(subject, rows, [1], lambda _page: page)
    assert found["result"] == "matches" and found["notes"] == ["Pin 3 of the symbol is taken for the exposed pad."]


@pytest.mark.parametrize(("one", "other", "same", "alike"), [
    ("~{RESET}", "RESET", True, False), ("PA9/USART1_TX", "PA9", True, False), ("OUT A", "OUT B", False, False),
    ("IN+", "+IN", True, False), ("1IN+", "+", False, True), ("1IN\u2212", "-", False, True), ("1IN+", "-", False, False),
    ("VIN", "IN", False, True), ("VDD", "VSS", False, False), ("AGND", "PGND", False, False), ("AGND", "GND", False, True),
    ("D+", "D-", False, False), ("RST", "RESET", False, True),
])
def test_names(one, other, same, alike):
    assert _same(one, other) is same, (_names(one), _names(other))
    if not same:
        assert _alike(one, other) is alike


@pytest.mark.parametrize("rows", [[], "1 GND", [{"pin": "1"}], [{"pin": "1", "name": "A"}, {"pin": "1-2", "name": "B"}]])
def test_tables_that_make_no_sense(rows):
    with pytest.raises(KiCadError):
        _compare(_regulator(), rows)


# ------------------------------------------------------------ from the design

_SYMBOLS = """(kicad_symbol_lib (version 20241209) (generator "test")
 (symbol "Reg" (property "Reference" "U" (at 0 0 0))
  (symbol "Reg_1_1"
   (pin power_in line (at 0 0 0) (length 2.54) (name "GND" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
   (pin input line (at 0 5 0) (length 2.54) (name "IN" (effects (font (size 1 1)))) (number "[2-3]" (effects (font (size 1 1)))))))
 (symbol "Reg-3.3" (extends "Reg") (property "Reference" "U" (at 0 0 0))))"""
_FOOTPRINT = """(footprint "R" (version 20241229) (layer "F.Cu")
 (pad "1" smd rect (at -1 0 90) (size 1 0.5) (layers "F.Cu")) (pad "2" smd rect (at 1 0) (size 1 0.5) (layers "F.Cu"))
 (pad "3" smd rect (at 1 2) (size 1 0.5) (layers "F.Cu")) (pad "" np_thru_hole circle (at 3 3) (size 1 1) (drill 1) (layers "*.Cu")))"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "Own.kicad_sym").write_text(_SYMBOLS, encoding="utf-8")
    (tmp_path / "Own.pretty").mkdir()
    (tmp_path / "Own.pretty" / "R.kicad_mod").write_text(_FOOTPRINT, encoding="utf-8")
    for table, tag, file in (("sym-lib-table", "sym_lib_table", "Own.kicad_sym"), ("fp-lib-table", "fp_lib_table", "Own.pretty")):
        (tmp_path / table).write_text(
            f'({tag} (version 7) (lib (name "Own") (type "KiCad") (uri "${{KIPRJMOD}}/{file}") (options "") (descr "")))',
            encoding="utf-8",
        )
    return tmp_path


def test_from_the_libraries(project):
    subject = subject_of_library("Own:Reg-3.3", "Own:R", project)
    assert subject.pins == {"1": "GND", "2": "IN", "3": "IN"}
    assert [(pad.number, pad.width, pad.height) for pad in subject.pads] == [("1", 0.5, 1), ("2", 1, 0.5), ("3", 1, 0.5)]
    with pytest.raises(KiCadError, match="no symbol library 'Other'"):
        subject_of_library("Other:Reg", "Own:R", project)
    with pytest.raises(KiCadError, match="no symbol Nothing"):
        subject_of_library("Own:Nothing", "Own:R", project)


def test_what_was_compared_is_kept(project):
    def part(name: str, first: str) -> Part:
        return Part(name, lib_id="Own:Reg", footprint="Own:R", pins=[Pin(name, "1", first), Pin(name, "[2-3]", "IN")])

    checks, right, changed = PartChecks(project), part("U1", "GND"), part("U2", "OUT")
    assert checks.split([right, changed], project) == ([], [right, changed])
    subject = subject_of_part(right, project)
    page = "1 GND Ground\n2-3 IN Input"
    found = compare_with_datasheet(subject, [{"pin": "1", "name": "GND"}, {"pin": "2-3", "name": "IN"}], [7], lambda _page: page)
    assert found["result"] == "matches"
    checks.keep(subject, found, {"title": "Reg data sheet"})
    [(done, record)], open_ = checks.split([right, changed], project)
    assert done is right and open_ == [changed]
    assert record["datasheet"] == "Reg data sheet" and record["pages"] == [7]


def test_the_check_before_an_order(project):
    from kiassist_utils.kicad.circuit import Circuit
    from kiassist_utils.kicad.order_check import BLOCKER, OK, _pin_items

    parts = [Part(name, lib_id="Own:Reg", footprint="Own:R", pins=[Pin(name, "1", one), Pin(name, "[2-3]", other)])
             for name, one, other in (("U1", "GND", "IN"), ("U2", "IN", "GND"), ("U3", "EN", "IN"))]
    circuit = Circuit([*parts, Part("R1"), Part("U4", dnp=True)])
    items, not_checked = _pin_items(circuit, project)
    assert items == [] and not_checked == ["Whether the pins of U1, U2, U3 are those of the datasheet. They were not compared, or without a clear result."]
    rows, page = [{"pin": "1", "name": "GND"}, {"pin": "2-3", "name": "IN"}], "1 GND Ground\n2-3 IN Input"
    for part in parts[:2]:
        subject = subject_of_part(part, project)
        PartChecks(project).keep(subject, compare_with_datasheet(subject, rows, [7], lambda _page: page), {"title": "Reg"})
    (wrong, right), not_checked = _pin_items(circuit, project)
    assert (wrong.status, right.status) == (BLOCKER, OK) and right.evidence == ("U1: Reg, page 7",)
    assert "U2: " in wrong.evidence[0] and "U3" in not_checked[0]
    assert _pin_items(Circuit([Part("R1")]), project) == ([], [])
