"""What the window says about a library, and how a repair is shown, made and taken back."""

from pathlib import Path

import pytest

from kiassist_utils.kicad import library_health
from kiassist_utils.kicad.libraries import kicad_loads
from kiassist_utils.library_api import LibraryCalls

_EFFECTS = "(effects (font (size 1.27 1.27)))"


def _symbol(name: str, footprint: str = "", *, reference: str = "U", pins: str = "12", uuid: bool = False, datasheet: str = "https://x.com/a.pdf") -> str:
    fields = {"Reference": reference, "Value": name, "Footprint": footprint, "Datasheet": datasheet, "Description": ""}
    lines = [f'(property "{key}" "{value}" (at 0 0 0) {_EFFECTS})' for key, value in fields.items()]
    ids = '(uuid "7b7b7b7b-0000-4000-8000-000000000001")' if uuid else ""
    drawn = [
        f'(pin passive line (at {number * 2.54} 0 0) (length 2.54) (name "P{pin}" {_EFFECTS}) (number "{pin}" {_EFFECTS}) {ids})'
        for number, pin in enumerate(pins)
    ]
    return (
        f'(symbol "{name}" (exclude_from_sim no) (in_bom yes) (on_board yes) {" ".join(lines)} '
        f'(symbol "{name}_1_1" {" ".join(drawn)}))'
    )


def _footprint(name: str, pads: str = "12", model: str = "") -> str:
    drawn = [f'(pad "{pad}" smd rect (at {number} 0) (size 0.5 0.5) (layers "F.Cu" "F.Mask" "F.Paste"))' for number, pad in enumerate(pads)]
    return "\n".join([
        f'(footprint "{name}" (version 20241229) (generator "pcbnew") (layer "F.Cu") (descr "A part") (tags "a")',
        f'(property "Reference" "REF**" (at 0 -2 0) (layer "F.SilkS") {_EFFECTS})',
        f'(property "Value" "{name}" (at 0 2 0) (layer "F.Fab") {_EFFECTS})', "(attr smd)",
        '(fp_rect (start -1 -1) (end 2 1) (stroke (width 0.05) (type default)) (fill no) (layer "F.CrtYd"))',
        '(fp_rect (start -1 -1) (end 2 1) (stroke (width 0.1) (type default)) (fill no) (layer "F.Fab"))', *drawn,
        f'(model "{model}" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))' if model else "", ")",
    ])


class Calls(LibraryCalls):
    def __init__(self, project_dir: str = "") -> None:
        self._project_dir = project_dir or None
        self.told = 0
        self._start_library_calls()

    def _libraries_changed(self) -> None:
        self.told += 1


@pytest.fixture
def library(tmp_path, monkeypatch):
    """The library MyParts in KiCad's list, to fill with symbols and footprints."""
    config = tmp_path / "config" / "11.0"
    config.mkdir(parents=True)
    symbols, footprints = tmp_path / "MyParts.kicad_sym", tmp_path / "MyParts.pretty"
    footprints.mkdir()
    (config / "sym-lib-table").write_text(f'(sym_lib_table (version 7) (lib (name "MyParts")(type "KiCad")(uri "{symbols.as_posix()}")(options "")(descr "")))')
    (config / "fp-lib-table").write_text(f'(fp_lib_table (version 7) (lib (name "MyParts")(type "KiCad")(uri "{footprints.as_posix()}")(options "")(descr "")))')
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("KIASSIST_HOME", str(tmp_path / "home"))

    def fill(*parts: str, **drawings: str) -> Calls:
        symbols.write_text(f'(kicad_symbol_lib (version 20241209) (generator "kicad_symbol_editor") {" ".join(parts)})')
        for name, text in drawings.items():
            (footprints / f"{name}.kicad_mod").write_text(text)
        return Calls()

    fill.symbols, fill.footprints = symbols, footprints
    return fill


def _health(calls: Calls) -> dict:
    found = calls.check_library("MyParts")
    assert found["success"], found
    return found["health"]


def _said(health: dict) -> list:
    return [(problem["part"], problem["message"], problem["repair"]) for problem in health["problems"]]


class TestCheck:
    def test_a_library_without_problems(self, library):
        health = _health(library(_symbol("AMP", "MyParts:SOT"), SOT=_footprint("SOT")))
        assert (health["symbols"], health["footprints"], health["models"], health["problems"]) == (1, 1, 0, [])
        assert health["no_datasheet"] == [] and health["undo"] == ""
        assert health["parts"] == [{"name": "AMP", "description": ""}]

    def test_a_footprint_that_is_named_without_its_library(self, library):
        health = _health(library(_symbol("AMP", "SOT"), _symbol("LOST", "Other:TQFP"), SOT=_footprint("SOT")))
        assert _said(health) == [
            ("AMP", "KiCad does not find the footprint of AMP.", True), ("LOST", "KiCad does not find the footprint of LOST.", False),
        ]
        assert "The library has it as MyParts:SOT." in health["problems"][0]["why"]

    def test_a_pin_without_a_pad(self, library):
        health = _health(library(_symbol("AMP", "MyParts:SOT", pins="123"), SOT=_footprint("SOT")))
        assert _said(health) == [("AMP", "The footprint of AMP has no pad for pin 3.", False)]

    def test_a_3d_model_that_only_the_library_knows(self, library):
        calls = library(_symbol("AMP"), SOT=_footprint("SOT", model="${GONE}/SOT.step"))
        assert _said(_health(calls)) == [("SOT", "KiCad does not find the 3D model of SOT.", False)]
        (library.footprints / "SOT.step").write_text("a model")
        assert _said(_health(calls)) == [("SOT", "KiCad does not find the 3D model of SOT.", True)]

    def test_what_is_said_about_many_pins_is_said_once(self, library):
        health = _health(library(_symbol("AMP", pins="123", uuid=True)))
        assert _said(health) == [("AMP", "Pins 1, 2, 3 of AMP have UUIDs.", True)]
        assert "cannot load the library" in health["problems"][0]["why"]

    def test_datasheets_are_missed_on_chips_only(self, library):
        parts = [_symbol("AMP", datasheet=""), _symbol("R", reference="R", datasheet="~"), _symbol("GND", reference="#PWR", datasheet="")]
        assert _health(library(*parts))["no_datasheet"] == ["AMP"]

    def test_small_things_name_their_parts(self, library):
        bare = _footprint("SOT").replace('(descr "A part") ', "")
        assert _health(library(_symbol("AMP"), SOT=bare))["small"] == [
            {"what": "No description", "parts": ["SOT"]}, {"what": "No 3D model", "parts": ["SOT"]},
        ]

    def test_a_damaged_file(self, library):
        calls = library(_symbol("AMP"))
        library.symbols.write_text(library.symbols.read_text() + ")")
        assert _said(_health(calls)) == [("MyParts.kicad_sym", "KiCad cannot read MyParts.kicad_sym.", True)]

    def test_the_list_says_what_is_gone(self, library):
        calls = library(_symbol("AMP"))
        library.symbols.unlink()
        library.footprints.rmdir()
        (listed,) = calls.list_libraries()["libraries"]
        assert listed["group"] == "yours" and not listed["readable"] and "there is nothing" in listed["problem"]
        assert not calls.check_library("MyParts")["success"]

    def test_libraries_of_the_project_are_a_group(self, library, tmp_path):
        library(_symbol("AMP"))
        project = tmp_path / "project"
        project.mkdir()
        (project / "sym-lib-table").write_text('(sym_lib_table (version 7) (lib (name "here")(type "KiCad")(uri "${KIPRJMOD}/here.kicad_sym")(options "")(descr "")))')
        (project / "here.kicad_sym").write_text(library.symbols.read_text())
        listed = Calls(str(project)).list_libraries()["libraries"]
        assert [(one["id"], one["group"], one["readable"]) for one in listed] == [("here", "project", True), ("MyParts", "yours", True)]


class TestRepair:
    def test_one_part_is_shown_then_repaired_then_put_back(self, library):
        calls = library(_symbol("AMP", "SOT"), _symbol("REG", "SOT"), SOT=_footprint("SOT"))
        old = library.symbols.read_text()
        shown = calls.show_library_repair("MyParts", ["symbol:AMP"])["repair"]
        assert [change["part"] for change in shown["changes"]] == ["AMP"]
        assert any(line.startswith("-") and '"SOT"' in line for line in shown["changes"][0]["lines"])
        assert any(line.startswith("+") and '"MyParts:SOT"' in line for line in shown["changes"][0]["lines"])
        assert library.symbols.read_text() == old, "nothing is changed by looking"

        made = calls.make_library_repair(shown["id"])
        assert made["success"] and calls.told == 1
        assert [part for part, *_ in _said(_health(calls))] == ["REG"]
        assert (Path(made["copy"]) / "000 MyParts.kicad_sym").read_text() == old
        assert _health(calls)["undo"]

        assert calls.undo_library_repair("MyParts")["success"]
        assert library.symbols.read_text() == old and _health(calls)["undo"] == ""

    def test_all_parts_at_once(self, library):
        calls = library(_symbol("AMP", "SOT"), _symbol("REG", uuid=True), SOT=_footprint("SOT", model="${GONE}/SOT.step"))
        (library.footprints / "SOT.step").write_text("a model")
        shown = calls.show_library_repair("MyParts")["repair"]
        assert [change["key"] for change in shown["changes"]] == ["symbol:AMP", "symbol:REG", "footprint:SOT"]
        assert calls.make_library_repair(shown["id"])["success"]
        health = _health(calls)
        assert health["problems"] == [] and health["models"] == 1

    def test_a_library_that_changed_in_the_meantime(self, library):
        calls = library(_symbol("AMP", "SOT"), SOT=_footprint("SOT"))
        shown = calls.show_library_repair("MyParts")["repair"]
        library.symbols.write_text(library.symbols.read_text() + "\n")
        assert "changed in the meantime" in calls.make_library_repair(shown["id"])["error"]

    def test_a_repair_is_not_put_back_over_newer_changes(self, library):
        calls = library(_symbol("AMP", "SOT"), SOT=_footprint("SOT"))
        calls.make_library_repair(calls.show_library_repair("MyParts")["repair"]["id"])
        library.symbols.write_text(library.symbols.read_text() + "\n")
        assert _health(calls)["undo"] == ""
        assert not calls.undo_library_repair("MyParts")["success"]

    def test_a_damaged_file_is_mended(self, library):
        calls = library(_symbol("AMP"))
        library.symbols.write_text(library.symbols.read_text() + ")")
        shown = calls.show_library_repair("MyParts", ["file:MyParts.kicad_sym"])["repair"]
        assert calls.make_library_repair(shown["id"])["success"]
        assert _health(calls)["problems"] == []

    def test_nothing_to_repair(self, library):
        assert "nothing here" in library(_symbol("AMP")).show_library_repair("MyParts")["error"]

    def test_only_some_copies_are_kept(self, library, monkeypatch):
        monkeypatch.setattr(library_health, "_COPIES", 2)
        for _ in range(4):
            calls = library(_symbol("AMP", "SOT"), SOT=_footprint("SOT"))
            copy = calls.make_library_repair(calls.show_library_repair("MyParts")["repair"]["id"])["copy"]
        assert len(list(Path(copy).parent.iterdir())) == 2 and Path(copy).is_dir()


@pytest.mark.kicad
class TestWithKiCad:
    def test_kicad_agrees(self, library):
        calls = library(_symbol("AMP", uuid=True), SOT=_footprint("SOT"))
        assert kicad_loads(library.symbols) is False and kicad_loads(library.footprints) is True
        calls.make_library_repair(calls.show_library_repair("MyParts")["repair"]["id"])
        assert kicad_loads(library.symbols) is True

    def test_what_only_kicad_finds(self, library):
        calls = library(_symbol("AMP").replace("(in_bom yes)", "(in_bom perhaps)"))
        assert _said(_health(calls)) == [("MyParts.kicad_sym", "KiCad cannot load MyParts.kicad_sym.", False)]

    def test_a_footprint_that_only_kicad_finds_wrong(self, library):
        calls = library(_symbol("AMP"), GOOD=_footprint("GOOD"), BAD=_footprint("BAD").replace("(attr smd)", "(attr glued)"))
        assert _said(_health(calls)) == [("MyParts.pretty", "KiCad cannot load MyParts.pretty.", False)]

    def test_the_repair_of_one_of_two_broken_parts(self, library):
        calls = library(_symbol("AMP", uuid=True), _symbol("REG", uuid=True))
        shown = calls.show_library_repair("MyParts", ["symbol:AMP"])["repair"]
        assert any("after this repair either" in note for note in shown["notes"])
        assert calls.make_library_repair(shown["id"])["success"]
        assert [part for part, *_ in _said(_health(calls))] == ["REG"]
