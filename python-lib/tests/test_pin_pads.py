"""Tests for matching a symbol with a footprint before saving a part."""

from __future__ import annotations

import pytest

from kiassist_utils.importer.models import FieldSet, ImportedComponent
from kiassist_utils.importer.part_library import Library, PinMismatch, Target, save_part
from kiassist_utils.importer.pin_pads import (
    check_pins_and_pads,
    footprint_pad_numbers,
    symbol_pin_numbers,
)
from kiassist_utils.kicad.session import KiCadError


def _symbol(*numbers: str, name: str = "U") -> str:
    pins = "".join(
        f'(pin passive line (at 0 0 0) (length 2.54) (name "P{n}") (number "{n}"))' for n in numbers
    )
    return f'(symbol "{name}" (property "Reference" "U" (at 0 0 0)) (symbol "{name}_1_1" {pins}))'


def _footprint(*numbers: str, name: str = "FP") -> str:
    pads = "".join(
        f'(pad "{n}" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))' for n in numbers
    )
    return f'(footprint "{name}" (layer "F.Cu") {pads})'


def test_matching_part():
    check = check_pins_and_pads(_symbol("1", "2"), _footprint("1", "2"))
    assert check.matches and not check.error() and not check.warning()


def test_pins_without_a_pad_are_an_error():
    check = check_pins_and_pads(_symbol(*map(str, range(1, 13))), _footprint(*map(str, range(1, 9))))
    assert check.pins_without_pad == ("9", "10", "11", "12")
    assert "no pad for pins 9, 10, 11, 12" in check.error()


def test_thermal_pad_without_a_pin_is_only_a_warning():
    check = check_pins_and_pads(_symbol("1", "2"), _footprint("1", "2", "3", ""))
    assert check.matches
    assert "no pin for 3" in check.warning()


def test_stacked_and_lettered_pins():
    assert symbol_pin_numbers(_symbol("[1,3,5-7]", "A1", "[B1-B3]")) == {
        "1", "3", "5", "6", "7", "A1", "B1", "B2", "B3",
    }
    assert footprint_pad_numbers('(footprint "X" (pad 1 smd rect) (pad "" np_thru_hole circle))') == {"1"}


def test_nothing_to_compare():
    assert check_pins_and_pads('(symbol "A" (extends "B"))', _footprint("1")) is None


class TestSaving:
    @pytest.fixture
    def save(self, tmp_path):
        def run(symbol: str, footprint: str, **options):
            part = ImportedComponent("Part", FieldSet(reference="U"), symbol_sexpr=symbol, footprint_sexpr=footprint)
            target = Target(Library("my", tmp_path / "my.kicad_sym"), Library("my", tmp_path / "my.pretty"))
            return save_part(part, target, **options)
        return run

    def test_mixed_parts_are_not_saved(self, save, tmp_path):
        with pytest.raises(PinMismatch) as stopped:
            save(_symbol("1", "2", "3"), _footprint("1", "2"))
        assert stopped.value.match.pins_without_pad == ("3",)
        assert not (tmp_path / "my.kicad_sym").exists() and not (tmp_path / "my.pretty").exists()

    def test_user_can_save_anyway(self, save, tmp_path):
        saved = save(_symbol("1", "2", "3"), _footprint("1", "2"), allow_pin_mismatch=True)
        assert "do not match" in saved.warnings[0] and (tmp_path / "my.kicad_sym").exists()

    def test_matching_part_is_saved_and_linked(self, save, tmp_path):
        saved = save(_symbol("1", "2"), _footprint("1", "2"))
        # Neither library is in KiCad's lists here, and these are not there to add to.
        assert [("does not know" in w) for w in saved.warnings] == [True, True]
        assert saved.footprint == saved.symbol == "my:Part"
        assert "my:Part" in (tmp_path / "my.kicad_sym").read_text()

    def test_failed_footprint_does_not_leave_an_unlinked_symbol(self, save, tmp_path):
        (tmp_path / "my.pretty").write_text("a file, not a folder")
        with pytest.raises(KiCadError, match="footprint could not be saved"):
            save(_symbol("1", "2"), _footprint("1", "2"))
        assert not (tmp_path / "my.kicad_sym").exists()
