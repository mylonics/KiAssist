"""Tests for the KiCad symbol library (.kicad_sym) parser."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from kiassist_utils.kicad_parser.sexpr import QStr, serialize
from kiassist_utils.kicad_parser.symbol_lib import (
    Pin,
    SymbolDef,
    SymbolLibrary,
)

# Path to the bundled fixture symbol library
FIXTURE_SYM = Path(__file__).parent / "fixtures" / "test_symbol_lib.kicad_sym"


class TestSymbolLibraryLoad:
    """Tests for SymbolLibrary.load()."""

    def test_load_fixture_file(self):
        """Loads the fixture file without raising."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib is not None

    def test_version_parsed(self):
        """File format version is parsed."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib.version == 20231120

    def test_generator_parsed(self):
        """Generator string is parsed."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib.generator == "kicad_symbol_editor"

    def test_symbols_count(self):
        """Correct number of symbols is loaded."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert len(lib.symbols) == 2

    def test_symbol_names(self):
        """Symbol names are parsed correctly."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        names = [s.name for s in lib.symbols]
        assert "R" in names
        assert "C" in names

    def test_symbol_properties(self):
        """Symbol properties are parsed."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        r = lib.find_by_name("R")
        assert r is not None
        prop_keys = [p.key for p in r.properties]
        assert "Reference" in prop_keys
        assert "Value" in prop_keys

    def test_symbol_pins(self):
        """Symbol pins are parsed."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        r = lib.find_by_name("R")
        assert r is not None
        pins = r.pins()
        assert len(pins) == 2

    def test_pin_numbers(self):
        """Pin numbers are parsed."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        r = lib.find_by_name("R")
        pin_numbers = {p.number for p in r.pins()}
        assert "1" in pin_numbers
        assert "2" in pin_numbers

    def test_pin_electrical_type(self):
        """Pin electrical type is parsed."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        r = lib.find_by_name("R")
        for pin in r.pins():
            assert pin.electrical_type == "passive"

    def test_nonexistent_file_raises(self):
        """Loading a nonexistent file raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            SymbolLibrary.load("/nonexistent/path.kicad_sym")

    def test_invalid_content_raises(self):
        """Loading invalid content raises ValueError."""
        with tempfile.NamedTemporaryFile(suffix=".kicad_sym", mode="w", delete=False) as f:
            f.write("(not_a_symbol_lib (version 1))")
            name = f.name
        with pytest.raises(ValueError):
            SymbolLibrary.load(name)


class TestSymbolLibrarySave:
    """Tests for SymbolLibrary.save()."""

    def test_save_creates_file(self):
        """save() creates a file at the given path."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            assert out.exists()

    def test_save_round_trip_symbol_count(self):
        """Symbol count survives a save → reload round-trip."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        assert len(lib2.symbols) == len(lib.symbols)

    def test_save_round_trip_symbol_names(self):
        """Symbol names survive a save → reload round-trip."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        original_names = sorted(s.name for s in lib.symbols)
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        reloaded_names = sorted(s.name for s in lib2.symbols)
        assert reloaded_names == original_names

    def test_save_round_trip_pin_count(self):
        """Pin count for each symbol survives save → reload."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        for orig in lib.symbols:
            reloaded = lib2.find_by_name(orig.name)
            assert reloaded is not None
            assert len(reloaded.pins()) == len(orig.pins())


class TestSymbolLibraryFindByName:
    """Tests for SymbolLibrary.find_by_name()."""

    def test_find_existing_symbol(self):
        """Returns the symbol when it exists."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        sym = lib.find_by_name("R")
        assert sym is not None
        assert sym.name == "R"

    def test_find_nonexistent_returns_none(self):
        """Returns None for a symbol that does not exist."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib.find_by_name("DOES_NOT_EXIST") is None


class TestSymbolLibraryAddSymbol:
    """Tests for SymbolLibrary.add_symbol()."""

    def test_add_symbol_increases_count(self):
        """add_symbol() increases the count."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        new_sym = SymbolDef(name="TestNew")
        lib.add_symbol(new_sym)
        assert lib.find_by_name("TestNew") is not None

    def test_add_duplicate_raises(self):
        """Adding a duplicate name raises ValueError."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        dup = SymbolDef(name="R")
        with pytest.raises(ValueError):
            lib.add_symbol(dup)

    def test_added_symbol_survives_round_trip(self):
        """Newly added symbol survives a save → reload cycle."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        lib.add_symbol(SymbolDef(name="MyNewSymbol"))
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        assert lib2.find_by_name("MyNewSymbol") is not None


class TestSymbolLibraryRemoveSymbol:
    """Tests for SymbolLibrary.remove_symbol()."""

    def test_remove_existing_symbol(self):
        """Removing an existing symbol decreases the count."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        initial = len(lib.symbols)
        result = lib.remove_symbol("R")
        assert result is True
        assert len(lib.symbols) == initial - 1

    def test_remove_nonexistent_returns_false(self):
        """Removing a symbol that does not exist returns False."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib.remove_symbol("NOT_HERE") is False

    def test_removed_symbol_absent_after_round_trip(self):
        """Removed symbol is absent after save → reload."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        lib.remove_symbol("C")
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        assert lib2.find_by_name("C") is None


class TestSymbolLibraryModifySymbol:
    """Tests for SymbolLibrary.modify_symbol()."""

    def test_modify_existing_symbol(self):
        """Modifying an existing symbol returns True."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        result = lib.modify_symbol("R", pin_numbers_hide=True)
        assert result is True
        assert lib.find_by_name("R").pin_numbers_hide is True

    def test_modify_nonexistent_returns_false(self):
        """Modifying a nonexistent symbol returns False."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib.modify_symbol("NOT_HERE", pin_numbers_hide=True) is False

    def test_modify_unknown_attribute_raises(self):
        """It used to report success without changing anything."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        with pytest.raises(TypeError):
            lib.modify_symbol("R", colour="red")


class TestEditingKeepsTheRest:
    """KiCad 11 has things in a symbol that KiAssist does not know."""

    LIBRARY = """(kicad_symbol_lib (version 20261130) (generator "kicad_symbol_editor") (generator_version "11.0")
        (symbol "REG" (power global) (in_bom yes) (on_board yes)
          (property "Reference" "U" (at 0 5 0) (effects (font (size 1.27 1.27))))
          (property private "Note" "keep me" (at 0 0 0) (hide yes) (effects (font (size 1.27 1.27))))
          (pin_maps (pin_map "SOT-23" (entry "1" "[4,9]")))
          (symbol "REG_1_1"
            (pin power_in line (at -5.08 0 0) (length 2.54)
              (name "IN" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27))))
              (alternate "SENSE" input line)))))"""

    @pytest.fixture
    def path(self, tmp_path):
        path = tmp_path / "x.kicad_sym"
        path.write_text(self.LIBRARY)
        return path

    def _saved(self, path):
        return " ".join(path.read_text().split())

    def test_property_change(self, path):
        lib = SymbolLibrary.load(path)
        lib.find_by_name("REG").set_property("Value", "AMS1117")
        lib.save(path)
        saved = self._saved(path)
        for kept in ('(power global)', '(property private "Note" "keep me"', '(entry "1" "[4,9]")',
                     '(alternate "SENSE" input line)', '(hide yes)'):
            assert kept in saved, kept
        again = SymbolLibrary.load(path).find_by_name("REG")
        assert {p.key: p.value for p in again.properties}["Value"] == "AMS1117"

    def test_added_pin(self, path):
        lib = SymbolLibrary.load(path)
        lib.find_by_name("REG").add_pin(Pin(number="2", name="OUT", electrical_type="power_out"))
        lib.save(path)
        pins = SymbolLibrary.load(path).find_by_name("REG").units[0].pins
        assert [(pin.number, pin.name) for pin in pins] == [("1", "IN"), ("2", "OUT")]
        # KiCad refuses a library whose pins have an id.
        assert "uuid" not in self._saved(path)


class TestSymbolLibJustifyRoundTrip:
    """Tests for multi-word justify in symbol lib effects."""

    def test_hidden_property_parsed(self):
        """Hidden property effects are parsed correctly."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        r_sym = lib.find_by_name("R")
        footprint_prop = next(p for p in r_sym.properties if p.key == "Footprint")
        assert footprint_prop.effects is not None
        assert footprint_prop.effects.hide is True

    def test_hidden_property_survives_round_trip_after_modify(self):
        """Hidden property effect survives save → reload after modify clears raw_tree."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        lib.modify_symbol("R", pin_names_offset=1.016)
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        r_sym = lib2.find_by_name("R")
        fp_prop = next(p for p in r_sym.properties if p.key == "Footprint")
        assert fp_prop.effects is not None
        assert fp_prop.effects.hide is True

    def test_property_bold_round_trip_after_modify(self):
        """Bold property effect survives after modify clears raw_tree."""
        from kiassist_utils.kicad_parser.models import Effects, Position, Property
        lib = SymbolLibrary.load(FIXTURE_SYM)
        # Add a symbol with a bold property effect
        sym = SymbolDef(name="TestBold")
        sym.properties = [
            Property(
                key="Reference",
                value="T",
                position=Position(0.0, 0.0, 0.0),
                effects=Effects(font_size=(1.27, 1.27), bold=True),
            )
        ]
        lib.add_symbol(sym)
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        t_sym = lib2.find_by_name("TestBold")
        ref_prop = next(p for p in t_sym.properties if p.key == "Reference")
        assert ref_prop.effects is not None
        assert ref_prop.effects.bold is True

    def test_symbol_lib_generator_version_not_in_fixture(self):
        """generator_version defaults to empty string when absent in file."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        assert lib.generator_version == ""

    def test_symbol_lib_generator_version_survives_round_trip(self):
        """generator_version is written and re-read when set."""
        lib = SymbolLibrary.load(FIXTURE_SYM)
        lib.generator_version = "8.0"
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "out.kicad_sym"
            lib.save(out)
            lib2 = SymbolLibrary.load(out)
        assert lib2.generator_version == "8.0"


class TestLoadOnly:
    """One symbol of a library, without reading the others."""

    @pytest.fixture
    def file(self, tmp_path):
        """A library in which one symbol is made from another, as KiCad writes it."""
        def symbol(name, inside):
            return f"\n\t(symbol {serialize(QStr(name))}{inside}\n\t)"

        def unit(name, number):
            return (
                f'\n\t\t(symbol "{name}_1_1"\n\t\t\t(pin passive line\n\t\t\t\t(at 0 0 0)\n\t\t\t\t(length 2.54)'
                f'\n\t\t\t\t(name "IN")\n\t\t\t\t(number "{number}")\n\t\t\t)\n\t\t)'
            )

        file = tmp_path / "Own.kicad_sym"
        file.write_text("(kicad_symbol_lib\n\t(version 20251024)\n\t(generator \"kicad_symbol_editor\")" + "".join([
            symbol("Base", unit("Base", "1")), symbol("Base+", unit("Base+", "2")),
            symbol('Made "5"', '\n\t\t(extends "Base+")\n\t\t(property "Value" "Made")'),
        ]) + "\n)\n", encoding="utf-8")
        return file

    @pytest.fixture
    def whole(self, monkeypatch):
        """The libraries that were read as a whole."""
        read, load = [], SymbolLibrary.load.__func__
        monkeypatch.setattr(SymbolLibrary, "load", classmethod(lambda cls, path: read.append(path) or load(cls, path)))
        return read

    def test_only_what_is_wanted_is_read(self, file, whole):
        found = SymbolLibrary.load_only(file, 'Made "5"', "Base")
        assert [symbol.name for symbol in found.symbols] == ['Made "5"', "Base", "Base+"] and not whole
        library = SymbolLibrary.load(file)
        for name in ('Made "5"', "Base"):
            assert found.standalone(name).to_tree() == library.standalone(name).to_tree()
            assert found.drawn(name) == library.drawn(name)

    def test_a_name_that_is_not_there(self, file, whole):
        assert SymbolLibrary.load_only(file, "Bas").find_by_name("Bas") is None
        assert SymbolLibrary.load_only(file, "Base_1_1").find_by_name("Base_1_1") is None
        with pytest.raises(FileNotFoundError):
            SymbolLibrary.load_only(file.with_name("None.kicad_sym"), "Base")

    @pytest.mark.parametrize("change", [
        lambda text: " ".join(text.split()),
        lambda text: text.replace("\n\t)", ")"),
        lambda text: text.replace("\t", "   "),
        lambda text: text.replace('(symbol "Base+"', '(symbol "Base+")\n\t(symbol "Other"'),
    ])
    def test_a_file_that_kicad_did_not_write(self, file, whole, change):
        """The whole file is read when one symbol cannot be told from the next."""
        file.write_text(change(file.read_text(encoding="utf-8")), encoding="utf-8")
        found = SymbolLibrary.load_only(file, "Base+").find_by_name("Base+")
        assert whole == [file] and found == SymbolLibrary.load(file).find_by_name("Base+")
        assert SymbolLibrary.load_only(FIXTURE_SYM, "C").find_by_name("C") == SymbolLibrary.load(FIXTURE_SYM).find_by_name("C")
