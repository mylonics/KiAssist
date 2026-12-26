"""Tests for drawing and changing symbols of a library."""

from __future__ import annotations

import pytest

from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad_parser.sexpr import parse
from kiassist_utils.kicad_parser.symbol_lib import SymbolDef, SymbolLibrary
from kiassist_utils.symbol_making import change_symbol, compare_with_footprint, create_symbol, every_symbol

ROWS = [
    {"number": "1", "name": "VIN", "type": "power_in"}, {"number": "2", "name": "EN", "type": "input"},
    {"number": "3", "name": "GND", "type": "power_in"}, {"number": "4, 5", "name": "OUT", "type": "power_out"},
]


@pytest.fixture
def library() -> SymbolLibrary:
    library = SymbolLibrary()
    create_symbol(library, "REG", ROWS, properties={"Datasheet": "https://x"})
    return library


def pins(library: SymbolLibrary, name: str = "REG") -> dict:
    return {pin.number: pin for pin in library.find_by_name(name).pins()}


def place(pin) -> tuple:
    return pin.position.x, pin.position.y, pin.position.angle


def body(library: SymbolLibrary, name: str = "REG") -> list:
    text = str(library.find_by_name(name).to_tree())
    return [text[text.index(tag):].split("]")[0] for tag in ("'start'", "'end'")]


class TestNewOnes:
    def test_goes_into_the_library(self, library):
        symbol = library.find_by_name("REG")
        fields = {one.key: one.value for one in symbol.properties}
        assert fields["Reference"] == "U" and fields["Value"] == "REG" and fields["Datasheet"] == "https://x"
        assert len(symbol.pins()) == 5

    def test_the_answer_says_where_the_pins_are(self):
        answer = create_symbol(SymbolLibrary(), "REG", ROWS, prefix="IC")
        assert answer["sides"] == {"left": ["2 EN"], "right": ["4 OUT", "5 OUT"], "top": ["1 VIN"], "bottom": ["3 GND"]}
        assert answer["replaced"] is False and answer["pins"] == 5

    def test_one_that_is_there_is_only_replaced_when_asked(self, library):
        with pytest.raises(KiCadError, match="symbol_lib_modify_symbol"):
            create_symbol(library, "REG", ROWS[:2])
        assert create_symbol(library, "REG", ROWS[:2], replace=True, properties={"MPN": "R1"})["replaced"]
        fields = {one.key: one.value for one in library.find_by_name("REG").properties}
        assert len(library.symbols) == 1 and len(pins(library)) == 2
        assert fields["Datasheet"] == "https://x" and fields["MPN"] == "R1"


    def test_it_is_found_without_reading_the_whole_library(self, library, tmp_path, monkeypatch):
        create_symbol(library, "REG-2", ROWS[:2])
        library.save(tmp_path / "own.kicad_sym")
        monkeypatch.setattr(SymbolLibrary, "load", None)
        for name, count in (("REG", 5), ("REG-2", 2)):
            found = SymbolLibrary.load_only(tmp_path / "own.kicad_sym", name)
            assert len(found.symbols) == 1 and len(pins(found, name)) == count


class TestChanges:
    def test_only_what_is_named(self, library):
        before = {number: place(pin) for number, pin in pins(library).items()}
        answer = change_symbol(library, "REG", [{"number": "4-5", "type": "passive"}, {"number": "2", "name": "~{EN}", "style": "inverted"}])
        after = pins(library)
        assert {number: place(pin) for number, pin in after.items()} == before
        assert [after[n].electrical_type for n in "12345"] == ["power_in", "input", "power_in", "passive", "passive"]
        assert after["2"].name == "~{EN}" and after["2"].graphic_style == "inverted"
        assert answer["changed"][0] == "4 OUT: power_out → passive" and "problems" not in answer

    def test_two_pins_take_each_others_number(self, library):
        change_symbol(library, "REG", [{"number": "1", "new_number": "3"}, {"number": "3", "new_number": "1"}])
        assert pins(library)["3"].name == "VIN" and pins(library)["1"].name == "GND"

    def test_a_new_pin_goes_to_a_free_place_and_the_body_grows(self, library):
        before, size = {number: place(pin) for number, pin in pins(library).items()}, body(library)
        more = [{"number": str(n), "name": f"IO{n}", "type": "input"} for n in range(6, 12)]
        answer = change_symbol(library, "REG", add_pins=more)
        after = pins(library)
        assert len({place(pin) for pin in after.values()}) == 11 and "problems" not in answer
        assert {place(after[str(n)])[::2] for n in range(6, 12)} == {before["2"][::2]}  # below EN
        assert [place(after[n]) for n in "1245"] == [before[n] for n in "1245"]
        # The ground is still at the lower edge.
        assert body(library) != size and place(after["3"])[1] < before["3"][1]
        assert place(after["3"])[1] < min(place(after[str(n)])[1] for n in range(6, 12))
        assert all(abs(value / 2.54 - round(value / 2.54)) < 1e-6 for pin in after.values() for value in place(pin)[:2])

    def test_a_gap_is_used_when_the_side_is_full(self, library):
        change_symbol(library, "REG", add_pins=[{"number": str(n), "name": f"IO{n}", "type": "output"} for n in range(6, 9)])
        size, free = body(library), place(pins(library)["6"])
        change_symbol(library, "REG", remove_pins=["6"])
        for _ in range(9):  # below the last one first, as long as there is room
            number = str(len(pins(library)) + 10)
            change_symbol(library, "REG", add_pins=[{"number": number, "name": "X", "type": "output"}])
            if place(pins(library)[number]) == free:
                break
        assert body(library) == size and place(pins(library)[number]) == free

    def test_at_a_place_that_was_given(self, library):
        change_symbol(library, "REG", add_pins=[{"number": "9", "name": "X", "type": "input", "x": -12.7, "y": 10.16, "angle": 0}])
        assert place(pins(library)["9"]) == (-12.7, 10.16, 0)

    def test_pins_that_hide_each_other_are_told(self, library):
        at = dict(zip(("x", "y", "angle"), place(pins(library)["2"])))
        answer = change_symbol(library, "REG", add_pins=[{"number": "9", "name": "X", "type": "input", **at}])
        assert answer["problems"] == ["Pins 2, 9 are on one place."]

    def test_fields(self, library):
        answer = change_symbol(library, "REG", properties={"Datasheet": "https://y", "MPN": "R1"})
        assert answer["changed"] == ["Datasheet: 'https://x' → 'https://y'", "MPN: 'R1'"]
        create_symbol(library, "TWO", ROWS)
        assert every_symbol(library, {"Manufacturer": "ACME"})["symbols"] == 2
        assert all(any(one.value == "ACME" for one in symbol.properties) for symbol in library.symbols)

    @pytest.mark.parametrize("change, problem", [
        ({}, "Nothing"), ({"pins": [{"number": "9", "type": "input"}]}, "no pin '9'"), ({"pins": [{"number": "1", "type": "magic"}]}, "magic"),
        ({"pins": [{"number": "1"}]}, "what to change"), ({"pins": [{"number": "1", "typ": "input"}]}, "does not know typ"),
        ({"pins": [{"number": "1", "new_number": "2"}]}, "Two pins"), ({"pins": [{"number": "4-5", "new_number": "7"}]}, "1 numbers for 2"),
        ({"pins": "1"}, "list"), ({"add_pins": [{"number": "3", "name": "X", "type": "input"}]}, "Two pins"), ({"remove_pins": ["8"]}, "no pin '8'"),
        ({"add_pins": [{"number": "9", "name": "X", "type": "input", "unit": 4}]}, "no unit 4"), ({"pins": [{"number": "1", "x": "far"}]}, "far"),
    ])
    def test_what_cannot_be_done(self, library, change, problem):
        with pytest.raises(KiCadError, match=problem):
            change_symbol(library, "REG", **change)

    def test_a_symbol_that_takes_its_pins_from_another(self, library):
        library.add_symbol(SymbolDef.from_tree(parse('(symbol "REG2" (extends "REG") (property "Value" "REG2" (at 0 0 0)))')))
        with pytest.raises(KiCadError, match="from REG"):
            change_symbol(library, "REG2", [{"number": "1", "type": "input"}])
        change_symbol(library, "REG2", properties={"MPN": "R2"})

    def test_supplies_on_one_place_are_no_mistake(self, library):
        at = dict(zip(("x", "y", "angle"), place(pins(library)["3"])))
        assert "problems" not in change_symbol(library, "REG", add_pins=[{"number": "9", "name": "GND", "type": "power_in", **at}])

    def test_a_body_that_is_no_rectangle(self):
        library = SymbolLibrary()
        pin = '(pin input line (at 0 0 0) (length 2.54) (name "A") (number "1"))'
        library.add_symbol(SymbolDef.from_tree(parse(f'(symbol "AMP" (symbol "AMP_1_1" {pin}))')))
        with pytest.raises(KiCadError, match="Give x, y"):
            change_symbol(library, "AMP", add_pins=[{"number": "2", "name": "B", "type": "input"}])


class TestFootprint:
    @pytest.fixture
    def project(self, tmp_path):
        (tmp_path / "a.kicad_pro").write_text("{}")
        (tmp_path / "own.kicad_sym").write_text("(kicad_symbol_lib)")
        for table, file in (("sym", "own.kicad_sym"), ("fp", "own.pretty")):
            own = f'(lib (name "own")(type "KiCad")(uri "${{KIPRJMOD}}/{file}")(options "")(descr ""))'
            (tmp_path / f"{table}-lib-table").write_text(f"({table}_lib_table {own})")
        (tmp_path / "own.pretty").mkdir()
        return tmp_path

    def compared(self, library, project, pads: int = 0, link: str = "own:REG") -> dict:
        if pads:
            text = "".join(f'(pad "{n}" smd rect (at {n} 0) (size 0.5 0.5) (layers "F.Cu"))' for n in range(1, pads + 1))
            (project / "own.pretty" / "REG.kicad_mod").write_text(f'(footprint "REG" (layer "F.Cu") {text})')
        change_symbol(library, "REG", properties={"Footprint": link})
        return compare_with_footprint(library.find_by_name("REG"), project / "own.kicad_sym")

    def test_fits(self, library, project):
        assert self.compared(library, project, 5) == {"lib_id": "own:REG", "footprint": "own:REG has a pad for every pin, and no others"}

    def test_does_not_fit(self, library, project):
        assert "no pad for pin" in self.compared(library, project, 4)["footprint"]

    def test_is_not_there(self, library, project):
        assert self.compared(library, project)["footprint"] == "own:REG was not found"
        assert self.compared(library, project, link="")["footprint"] == "none is set"

    def test_a_library_that_kicad_does_not_know(self, library, project):
        assert "Manage Symbol Libraries" in compare_with_footprint(library.find_by_name("REG"), project / "more.kicad_sym")["note"]
