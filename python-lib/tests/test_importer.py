"""Tests for the symbol/footprint importer package."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Module-level imports
# ---------------------------------------------------------------------------
from kiassist_utils.importer.models import ImportedComponent, ImportMethod
from kiassist_utils.importer.field_normalizer import normalize_fields, build_raw_field_dict
from kiassist_utils.importer.library_writer import (
    write_symbol_to_library,
    write_footprint_to_library,
    _safe_sym_name,
    _safe_fp_name,
)

# Fixtures
FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE_SYM = FIXTURE_DIR / "test_symbol_lib.kicad_sym"
FIXTURE_FP = FIXTURE_DIR / "test_footprint.kicad_mod"


# ===========================================================================
# FieldSet & field normalizer
# ===========================================================================


class TestFieldNormalizer:
    """Tests for normalize_fields() and related helpers."""

    def test_mpn_direct(self):
        fs = normalize_fields({"MPN": "NE555D"})
        assert fs.mpn == "NE555D"

    def test_mpn_fallback_to_value(self):
        """MPN should fall back to Value when not explicitly set."""
        fs = normalize_fields({"Value": "NE555D"})
        assert fs.mpn == "NE555D"

    def test_mpn_explicit_wins_over_value(self):
        fs = normalize_fields({"MPN": "NE555D", "Value": "SomeValue"})
        assert fs.mpn == "NE555D"

    def test_manufacturer_aliases(self):
        for alias in ("Manufacturer", "MF", "mfg", "Mfr"):
            fs = normalize_fields({alias: "Texas Instruments"})
            assert fs.manufacturer == "Texas Instruments", f"Failed for alias {alias!r}"

    def test_digikey_aliases(self):
        for alias in ("DKPN", "Digikey", "dk_pn", "DigiKey Part Number"):
            fs = normalize_fields({alias: "296-8011-5-ND"})
            assert fs.digikey_pn == "296-8011-5-ND", f"Failed for alias {alias!r}"

    def test_mouser_aliases(self):
        for alias in ("MSPN", "Mouser", "mouser_pn"):
            fs = normalize_fields({alias: "595-NE555DR"})
            assert fs.mouser_pn == "595-NE555DR", f"Failed for alias {alias!r}"

    def test_lcsc_aliases(self):
        for alias in ("LCSC", "LCSC_PN", "LCSC Part Number"):
            fs = normalize_fields({alias: "C8082"})
            assert fs.lcsc_pn == "C8082", f"Failed for alias {alias!r}"

    def test_junk_fields_removed(self):
        fs = normalize_fields({"ki_keywords": "timer", "MPN": "NE555"})
        assert "ki_keywords" not in fs.extra

    def test_empty_values_skipped(self):
        fs = normalize_fields({"MPN": "", "Manufacturer": "  "})
        assert fs.mpn == ""
        assert fs.manufacturer == ""

    def test_extra_fields_preserved(self):
        fs = normalize_fields({"MPN": "NE555", "CustomField": "custom_val"})
        assert fs.extra.get("CustomField") == "custom_val"

    def test_to_kicad_properties_contains_mpn(self):
        fs = normalize_fields({"MPN": "NE555", "Manufacturer": "TI"})
        props = fs.to_kicad_properties()
        names = [p["name"] for p in props]
        assert "MPN" in names
        assert "MF" in names

    def test_build_raw_field_dict(self):
        pairs = [("Key1", "Val1"), ("Key1", "Val2")]
        d = build_raw_field_dict(pairs)
        assert d["Key1"] == "Val2"  # last value wins


# ===========================================================================
# ImportedComponent model
# ===========================================================================


class TestImportedComponent:
    def test_default_construction(self):
        comp = ImportedComponent(name="Test")
        assert comp.name == "Test"
        assert comp.fields.mpn == ""
        assert comp.model_paths == []

    def test_import_method_default(self):
        comp = ImportedComponent(name="X")
        assert comp.import_method == ImportMethod.ZIP


# ===========================================================================
# Library writer
# ===========================================================================


MINIMAL_SYM = """\
(kicad_symbol_lib (version 20231120) (generator test)
  (symbol "R"
    (in_bom yes) (on_board yes)
    (property "Reference" "R" (at 0 0 0) (effects (font (size 1.27 1.27))))
    (property "Value" "R" (at 0 -2 0) (effects (font (size 1.27 1.27))))
    (property "MPN" "RC0402JR-0710KL" (at 0 0 0) (effects (font (size 1.27 1.27))))
  )
)
"""

MINIMAL_FP = """\
(footprint "R_0402" (layer "F.Cu")
  (fp_text reference "R?" (at 0 -1.5) (layer "F.SilkS")
    (effects (font (size 1 1))))
  (fp_text value "R_0402" (at 0 1.5) (layer "F.Fab")
    (effects (font (size 1 1))))
  (pad "1" smd rect (at -1.0 0) (size 0.9 0.9) (layers "F.Cu"))
  (pad "2" smd rect (at  1.0 0) (size 0.9 0.9) (layers "F.Cu"))
)
"""

class TestLibraryWriter:
    def test_safe_sym_name_basic(self):
        assert _safe_sym_name("NE555") == "NE555"

    def test_safe_sym_name_spaces(self):
        assert _safe_sym_name("My Part 1") == "My_Part_1"

    def test_safe_fp_name(self):
        assert _safe_fp_name("R_0402") == "R_0402"

    def test_write_symbol_creates_library(self, tmp_path):
        sym_lib = tmp_path / "parts.kicad_sym"
        comp = ImportedComponent(
            name="NE555",
            symbol_sexpr=MINIMAL_SYM,
        )
        comp.fields = normalize_fields({"MPN": "NE555D", "Manufacturer": "TI"})
        ok, name = write_symbol_to_library(comp, sym_lib)
        assert ok
        assert sym_lib.exists()
        # Load back and verify
        from kiassist_utils.kicad_parser.symbol_lib import SymbolLibrary
        lib = SymbolLibrary.load(sym_lib)
        assert lib.find_by_name(name) is not None

    def test_write_symbol_adds_to_existing(self, tmp_path):
        sym_lib = tmp_path / "parts.kicad_sym"
        shutil.copy(FIXTURE_SYM, sym_lib)

        comp = ImportedComponent(name="NE555", symbol_sexpr=MINIMAL_SYM)
        comp.fields = normalize_fields({"MPN": "NE555D"})
        ok, name = write_symbol_to_library(comp, sym_lib)
        assert ok

        from kiassist_utils.kicad_parser.symbol_lib import SymbolLibrary
        lib = SymbolLibrary.load(sym_lib)
        # Original symbols still present
        assert lib.find_by_name("R") is not None
        assert lib.find_by_name("C") is not None
        # New symbol added
        assert lib.find_by_name(name) is not None

    def test_write_symbol_no_overwrite_renames(self, tmp_path):
        sym_lib = tmp_path / "parts.kicad_sym"
        comp1 = ImportedComponent(name="R", symbol_sexpr=MINIMAL_SYM)
        comp1.fields = normalize_fields({"MPN": "R"})
        write_symbol_to_library(comp1, sym_lib)

        comp2 = ImportedComponent(name="R", symbol_sexpr=MINIMAL_SYM)
        comp2.fields = normalize_fields({"MPN": "R"})
        ok, name = write_symbol_to_library(comp2, sym_lib, overwrite=False)
        assert ok
        assert name == "R_2"

    def test_write_footprint_creates_dir(self, tmp_path):
        fp_dir = tmp_path / "parts.pretty"
        comp = ImportedComponent(name="R_0402", footprint_sexpr=MINIMAL_FP)
        ok, fp_path, models = write_footprint_to_library(comp, fp_dir)
        assert ok
        assert Path(fp_path).exists()
        assert fp_dir.is_dir()

    def test_write_footprint_copies_3d_model(self, tmp_path):
        fp_dir = tmp_path / "parts.pretty"
        models_dir = tmp_path / "3d"
        # Create a fake .step file
        step_file = tmp_path / "R_0402.step"
        step_file.write_text("ISO-10303-21;")

        comp = ImportedComponent(name="R_0402", footprint_sexpr=MINIMAL_FP)
        comp.model_paths = [step_file]

        ok, fp_path, copied = write_footprint_to_library(comp, fp_dir, models_dir=models_dir)
        assert ok
        assert len(copied) == 1
        assert copied[0].exists()

    def test_write_footprint_injects_3d_model_ref(self, tmp_path):
        fp_dir = tmp_path / "parts.pretty"
        models_dir = tmp_path / "3d"  # outside fp_dir
        step_file = tmp_path / "R_0402.step"
        step_file.write_text("ISO-10303-21;")

        comp = ImportedComponent(name="R_0402", footprint_sexpr=MINIMAL_FP)
        comp.model_paths = [step_file]

        ok, fp_path, copied = write_footprint_to_library(comp, fp_dir, models_dir=models_dir)
        assert ok
        content = Path(fp_path).read_text()
        assert "(model" in content
        assert "R_0402" in content
        # The models are in no folder that KiCad has a name for.
        assert f'(model "{copied[0].resolve().as_posix()}"' in content

    def test_model_inside_the_library_is_named_from_there(self, tmp_path):
        """KiCad has no ${FOOTPRINTLIB_DIR}; it looks for a relative path in the folder of the library."""
        fp_dir = tmp_path / "parts.pretty"
        # Store model inside fp_dir (default location)
        step_file = tmp_path / "R_0402.step"
        step_file.write_text("ISO-10303-21;")

        comp = ImportedComponent(name="R_0402", footprint_sexpr=MINIMAL_FP)
        comp.model_paths = [step_file]

        # Use default models_dir (fp_dir / "3dmodels") so model lands inside fp_dir
        ok, fp_path, copied = write_footprint_to_library(comp, fp_dir)
        assert ok
        content = Path(fp_path).read_text()
        assert '(model "3dmodels/R_0402.step"' in content


# ===========================================================================
# LCSC importer (availability check only; full import requires network)
# ===========================================================================


class TestLcscImporter:
    def test_is_available_returns_bool(self):
        from kiassist_utils.importer.lcsc_importer import is_available
        assert isinstance(is_available(), bool)

    def test_import_without_package_gives_error(self):
        """When easyeda2kicad is not installed, import_lcsc returns an error result."""
        from kiassist_utils.importer.lcsc_importer import is_available, import_lcsc
        if is_available():
            pytest.skip("easyeda2kicad is installed; skipping unavailability test")
        with tempfile.TemporaryDirectory() as tmp_dir:
            result = import_lcsc("C14663", output_dir=tmp_dir)
        assert not result.success
        assert "easyeda2kicad" in result.error


# ===========================================================================
# Symbols without a library
# ===========================================================================


class TestWriteSymbolSexpr:
    def test_write_symbol_sexpr_creates_library(self, tmp_path):
        sym_lib = tmp_path / "gen.kicad_sym"
        comp = ImportedComponent(name="MyIC", symbol_sexpr=MINIMAL_SYM)
        assert write_symbol_to_library(comp, sym_lib) == (True, "MyIC")
        assert sym_lib.exists()

    def test_write_symbol_sexpr_empty_makes_a_stub(self, tmp_path):
        ok, _ = write_symbol_to_library(ImportedComponent(name="MyIC", symbol_sexpr=""), tmp_path / "gen.kicad_sym")
        assert ok
