"""Tests for looking at a part before it is saved: from files, libraries and words, and what the user changes."""

from __future__ import annotations

import base64
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiassist_utils import loading_api
from kiassist_utils.config_store import load_config, update_config
from kiassist_utils.importer import part_lookup
from kiassist_utils.importer.library_index import LibraryIndex
from kiassist_utils.importer.library_writer import write_footprint_to_library, write_symbol_to_library
from kiassist_utils.importer.loaded_part import LoadedPart, read_rules, write_rules
from kiassist_utils.importer.models import ImportResult
from kiassist_utils.importer.part_files import read_files
from kiassist_utils.importer.part_library import project_target, save_part
from kiassist_utils.importer.same_footprint import find_same
from kiassist_utils.importer.simple_parts import from_catalogue, from_words
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad_parser.library import kicad_documents_dir
from kiassist_utils.loading_api import number_in
from tests.test_chat_streaming import api  # noqa: F401
from tests.test_part_library import _part, model, project, settings  # noqa: F401

OLD = Path(__file__).parent / "fixtures" / "kicad5"


# --------------------------------------------------------------- the pieces


class TestWords:
    @pytest.mark.parametrize("words, found", [
        ("resistor 4.7k 0603 1%", ["R_4.7k_0603_1%"]),
        ("4k7 0402", ["R_4.7k_0402"]),
        ("100nF", ["C_100nF_0402", "C_100nF_0603", "C_100nF_0805"]),
        ("cap 10uF 25V X5R 0805", ["C_10uF_0805_25V_X5R"]),
        ("inductor 10uH 0805", ["L_10uH_0805"]),
        ("LM358", []), ("buck converter 3.3V 1A", []), ("10k NTC", []), ("resistor", []), ("USB-C connector", []), ("", []),
    ])
    def test_simple_parts(self, words, found):
        assert [part.name for part in from_words(words)] == found

    def test_simple_part_of_a_shop(self):
        row = {
            "category": "Chip Resistor - Surface Mount", "package": "0603", "mpn": "0603WAF4701T5E",
            "specs": {"Resistance": "4.7kΩ", "Tolerance": "±1%", "Power(Watts)": "100mW", "Temperature Coefficient": "±100ppm/℃"},
        }
        part = from_catalogue(row)
        assert (part.name, part.footprint) == ("R_4.7k_0603_0.1W_1%", "Resistor_SMD:R_0603_1608Metric")
        assert part.symbol({}) == "Device:R_Small_US" and part.symbol({"resistor": "Device:R"}) == "Device:R"
        assert from_catalogue({**row, "category": "Operational Amplifier"}) is None
        assert from_catalogue({**row, "package": "SMD,8x8mm"}) is None

    @pytest.mark.parametrize("link, mpn, lcsc", [
        ("https://www.lcsc.com/product-detail/C7950.html", "", "C7950"),
        ("https://jlcpcb.com/partdetail/TexasInstruments-LM358DR/C7950", "", "C7950"),
        ("https://www.digikey.com/en/products/detail/texas-instruments/LM358DR/404889", "LM358DR", ""),
        ("https://www.mouser.de/ProductDetail/Texas-Instruments/LM358DR?qs=abc", "LM358DR", ""),
        ("https://www.snapeda.com/parts/LM358DR/Texas%20Instruments/view-part/", "LM358DR", ""),
        ("c7950", "", "C7950"), ("LM358DR", "", ""), ("https://evil.example/parts/LM358DR", "", ""),
    ])
    def test_links(self, link, mpn, lcsc):
        assert number_in(link) == {"mpn": mpn, "lcsc": lcsc}


class TestFields:
    def test_what_earlier_versions_saved(self):
        saved = [{"key": name, "enabled": on} for name, on in (("Reference", "true"), ("MPN", "true"), ("Manufacturer", "true"), ("DKPN", "false"), ("Cost", "true"))]
        rules = {rule.name: (rule.used, rule.known) for rule in read_rules(saved)}
        assert rules == {
            "MPN": (True, "MPN"), "Manufacturer": (True, "MF"), "DKPN": (False, "DKPN"), "Cost": (True, ""),
            "LCSC": (False, "LCSC"), "MSPN": (False, "MSPN"), "Package": (False, "Package"),
        }
        assert [rule.name for rule in read_rules("nothing") if rule.used] == ["MF", "MPN", "LCSC", "DKPN"]

    def test_round_trip(self):
        rules = read_rules(write_rules([{"name": "Mfr", "used": True, "known": "MF"}, {"name": "My note", "used": False}]))
        assert [(rule.name, rule.used, rule.known) for rule in rules[:2]] == [("Mfr", True, "MF"), ("My note", False, "")]
        for wrong in ([{"name": " "}], [{"name": "value"}], [{"name": "A"}, {"name": "a"}]):
            with pytest.raises(ValueError):
                write_rules(wrong)

    def test_on_a_part(self):
        part = LoadedPart.of(_part(manufacturer="Maker", lcsc_pn="C1", package="SOT-23"), read_rules([
            {"key": "Mfr", "enabled": "true", "known": "MF"}, {"key": "Note", "enabled": "true"},
        ]))
        rows = {row["name"]: (row["value"], row["used"]) for row in part.rows()}
        assert rows["Mfr"] == ("Maker", True) and rows["Note"] == ("", True) and rows["LCSC"] == ("C1", False)
        part.change(" New name ", {"Note": "mine", "Datasheet": "https://x"}, {"LCSC": True, "Value": False})
        saved = part.component()
        assert (saved.name, saved.fields.value, saved.fields.datasheet, saved.fields.lcsc_pn) == ("New name", "X1", "https://x", "C1")
        assert saved.fields.extra == {"Mfr": "Maker", "Note": "mine"} and not saved.fields.package and not saved.fields.mpn
        # What is shown stays as it was.
        assert part.fields.mpn == "X1"
        part.change(fields={"Note": None})
        assert "Note" not in part.fields.extra
        with pytest.raises(KiCadError):
            part.change(name="  ")
        with pytest.raises(KiCadError):
            part.change(fields={"footprint": "x"})


def _zip(place: Path, files: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(place, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return place


def _files(name: str, folder: Path, **more) -> dict[str, str]:
    """The files of a part, as CAD sites give them."""
    part = _part(name, **more)
    write_symbol_to_library(part, folder / f"{name}.kicad_sym")
    return {f"{name}.kicad_sym": (folder / f"{name}.kicad_sym").read_text(), f"{name}.kicad_mod": part.footprint_sexpr}


class TestFiles:
    def test_each_archive_is_a_part(self, tmp_path):
        archives = [
            _zip(tmp_path / f"{name}.zip", {**_files(name, tmp_path), f"3D/{name}.step": "ISO", "__MACOSX/x": ""}) for name in ("AAA1", "BBB2")
        ]
        parts, problems = read_files([*archives, tmp_path / "gone.zip", tmp_path / "AAA1.kicad_sym"], tmp_path / "out")
        assert [(one.part.name, one.part.source_info, [m.name for m in one.part.model_paths]) for one in parts] == [
            ("AAA1", "AAA1.zip", ["AAA1.step"]), ("BBB2", "BBB2.zip", ["BBB2.step"]), ("AAA1", "AAA1.kicad_sym", []),
        ]
        assert parts[0].part.footprint_sexpr and not parts[2].part.footprint_sexpr
        assert problems == ["gone.zip is not there any more."]

    def test_loose_files_of_one_name(self, tmp_path):
        for name, text in {**_files("AAA1", tmp_path), "AAA1.step": "ISO", "other.step": "ISO", "note.pdf": "x"}.items():
            (tmp_path / name).write_text(text)
        parts, problems = read_files([tmp_path / name for name in ("AAA1.kicad_mod", "other.step", "AAA1.kicad_sym", "AAA1.step", "note.pdf")], tmp_path / "out")
        assert [(bool(p.part.symbol_sexpr), bool(p.part.footprint_sexpr), len(p.part.model_paths)) for p in parts] == [(True, True, 1), (False, False, 1)]
        assert "note.pdf" in problems[0]

    def test_a_library_has_several_parts(self, tmp_path):
        for name in ("AAA1", "BBB2"):
            write_symbol_to_library(_part(name), tmp_path / "all.kicad_sym")
        archive = _zip(tmp_path / "all.zip", {
            "all.kicad_sym": (tmp_path / "all.kicad_sym").read_text(), "BBB2.kicad_mod": _part("BBB2").footprint_sexpr,
            "CCC.kicad_mod": _part("CCC").footprint_sexpr, "info.txt": "Manufacturer: Maker",
        })
        parts, _ = read_files([archive], tmp_path / "out")
        assert [(p.part.name, bool(p.part.footprint_sexpr), sorted(p.footprints)) for p in parts] == [
            ("AAA1", False, ["BBB2", "CCC"]), ("BBB2", True, ["BBB2", "CCC"]),
        ]

    def test_details_beside_it_fill_the_gaps(self, tmp_path):
        archive = _zip(tmp_path / "x.zip", {**_files("AAA1", tmp_path, manufacturer="Maker"), "part.csv": "MPN,Manufacturer,LCSC\nother,Other,C5\n"})
        [found], _ = read_files([archive], tmp_path / "out")
        assert (found.part.fields.mpn, found.part.fields.manufacturer, found.part.fields.lcsc_pn) == ("AAA1", "Maker", "C5")

    def test_bad_archives(self, tmp_path):
        (tmp_path / "broken.zip").write_text("no archive")
        files = [
            tmp_path / "broken.zip", _zip(tmp_path / "out.zip", {"../../evil.kicad_mod": "x"}),
            _zip(tmp_path / "none.zip", {"readme.txt": "Hello"}),
        ]
        parts, problems = read_files(files, tmp_path / "out")
        assert not parts and len(problems) == 3 and "outside" in problems[1] and "no symbol" in problems[2]
        assert not list(tmp_path.glob("**/evil*"))

    @pytest.mark.kicad
    def test_kicad_converts_what_is_older_than_kicad_6(self, tmp_path):
        parts, problems = read_files([OLD / "LM358.lib", OLD / "old.mod"], tmp_path / "out")
        assert problems == []
        assert [one.part.name for one in parts] == ["LM358", "LM324A", "TL072", "R_0603"]
        amplifier, resistor = parts[0].part, parts[-1].part
        for text in ("pin", "polyline", "rectangle", "circle", "arc", "_3_1"):
            assert text in amplifier.symbol_sexpr
        assert len(LoadedPart.of(resistor).footprint.text) > 200 and resistor.footprint_sexpr.count("(pad ") == 2
        # KiCad reads the library that it is saved into.
        assert len(loading_api._symbol_pictures(amplifier.symbol_sexpr, "U", "LM358")) == 3
        assert loading_api.footprint_picture(resistor.footprint_sexpr).startswith("data:image/svg")

    def test_older_than_kicad_6_without_kicad(self, tmp_path):
        parts, problems = read_files([OLD / "LM358.lib"], tmp_path / "out")
        assert not parts and "Only KiCad can convert it" in problems[0]


# ---------------------------------------------------------------- the calls


def _library(folder: Path, name: str, parts) -> tuple[Path, Path]:
    symbols, footprints = folder / "symbols" / f"{name}.kicad_sym", folder / "footprints" / f"{name}.pretty"
    for part in parts:
        if part.footprint_sexpr:
            write_footprint_to_library(part, footprints)
        if part.symbol_sexpr:
            write_symbol_to_library(part, symbols)
    return symbols, footprints


@pytest.fixture
def kicad(tmp_path, settings, monkeypatch):  # noqa: F811
    """KiCad's own libraries, small ones, and a library of the user."""
    share = tmp_path / "share"
    resistor = _part("R_Small_US", pads="", description="Resistor, small US symbol")
    resistor.fields.mpn, resistor.fields.value, resistor.fields.reference = "", "R", "R"
    _library(share, "Device", [resistor])
    _library(share, "Resistor_SMD", [_part("R_0603_1608Metric", pins="")])
    chip = _part("LM358", description="Dual amplifier")
    chip.fields.footprint, chip.fields.mpn, chip.fields.value = "Package:LM358", "", "LM358"
    _library(share, "Package", [chip])
    mine = _part("MINE", manufacturer="Me")
    mine.fields.footprint = "MyParts:MINE"
    symbols, footprints = _library(tmp_path / "own", "MyParts", [mine])

    def table(tag: str, rows: list[tuple[str, str]]) -> str:
        return f"({tag}\n  (version 7)\n" + "".join(f'  (lib (name "{name}")(type "KiCad")(uri "{uri}")(options "")(descr ""))\n' for name, uri in rows) + ")\n"

    (settings / "sym-lib-table").write_text(table("sym_lib_table", [
        ("Device", "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"), ("Package", "${KICAD10_SYMBOL_DIR}/Package.kicad_sym"), ("MyParts", symbols.as_posix()),
    ]))
    (settings / "fp-lib-table").write_text(table("fp_lib_table", [
        ("Resistor_SMD", "${KICAD10_FOOTPRINT_DIR}/Resistor_SMD.pretty"), ("Package", "${KICAD10_FOOTPRINT_DIR}/Package.pretty"), ("MyParts", footprints.as_posix()),
    ]))
    (settings / "kicad_common.json").write_text(json.dumps({"environment": {"vars": {
        "KICAD10_SYMBOL_DIR": str(share / "symbols"), "KICAD10_FOOTPRINT_DIR": str(share / "footprints"),
    }}}))
    return SimpleNamespace(share=share, symbols=symbols, footprints=footprints, settings=settings)


@pytest.fixture
def window(api, project, kicad, monkeypatch):  # noqa: F811
    """The backend with a project open, KiCad's libraries, and nothing drawn."""
    (project / "psu.kicad_sch").write_text("(kicad_sch)")
    api._current_project_path = str(project)
    monkeypatch.setattr(api, "_start_library_index", lambda rebuild=False: None)
    monkeypatch.setattr(loading_api, "_pictures", lambda part: ([], ""))

    def index(folder):
        made = LibraryIndex(folder, defer_cache_load=True)
        made.build()
        return made

    monkeypatch.setattr(loading_api, "current_index", index)
    monkeypatch.setattr("kiassist_utils.kicad.part_search.current_index", index)
    monkeypatch.setattr("kiassist_utils.kicad.part_search._in_design", lambda path, words: [])
    return api


def _shown(result: dict) -> dict:
    assert result["success"], result
    return result["part"]


def _given(*files: Path) -> list[dict[str, str]]:
    return [{"name": file.name, "content": base64.b64encode(file.read_bytes()).decode()} for file in files]


class TestOwnParts:
    def test_all_places_at_once(self, window):
        found = window.find_own_parts("LM358")
        assert [one["lib_id"] for one in found["in_kicad"]] == ["Package:LM358"] and found["in_libraries"] == []
        assert [one["lib_id"] for one in window.find_own_parts("MINE")["in_libraries"]] == ["MyParts:MINE"]
        [resistor] = window.find_own_parts("resistor 4.7k 0603")["simple"]
        assert (resistor["symbol"], resistor["footprint"]) == ("Device:R_Small_US", "Resistor_SMD:R_0603_1608Metric")

    def test_a_link(self, window):
        found = window.find_own_parts("https://www.digikey.com/en/products/detail/ti/LM358/404889")
        assert found["number"]["mpn"] == found["words"] == "LM358" and found["in_kicad"]

    def test_for_the_chooser(self, window):
        assert [one["link"] for one in window.find_drawings("footprint", "0603")["found"]] == ["Resistor_SMD:R_0603_1608Metric"]
        assert [one["link"] for one in window.find_drawings("symbol", "", "Device")["found"]] == ["Device:R_Small_US"]
        assert window.find_drawings("symbol", " ")["found"] == []


class TestFromLibraries:
    def test_kicads_part_is_placed_from_there(self, window):
        shown = _shown(window.load_library_part("Package:LM358"))
        assert shown["keep"] and shown["footprint_from"] == "Package:LM358" and shown["mpn"] == "" and shown["mismatch"] == ""
        assert not window.load_library_part("Package:NOPE")["success"]
        # Changed parts can be placed from there as well: only what is different goes onto the sheet.
        window.change_part(shown["id"], fields={"MPN": "LM358DR"})
        loaded = window._loaded_part(shown["id"])
        assert window._as_shown(loaded) == {"fields": {"MPN": "LM358DR"}}
        shown = _shown(window.copy_footprint(shown["id"]))
        assert not shown["can_keep"]
        with pytest.raises(KiCadError):
            window._as_shown(loaded)

    def test_a_resistor_from_words(self, window):
        shown = _shown(window.load_simple_part("resistor", "4.7k", "0603", {"Tolerance": "1%"}))
        assert (shown["name"], shown["prefix"], shown["value"], shown["keep"]) == ("R_4.7k_0603_1%", "R", "4.7k", True)
        assert window._as_shown(window._loaded_part(shown["id"])) == {
            "value": "4.7k", "footprint": "Resistor_SMD:R_0603_1608Metric", "fields": {"Tolerance": "1%"},
        }
        saved = window.save_loaded_part(shown["id"], "project")
        assert saved["lib_id"] == "kiassist_parts:R_4.7k_0603_1%"
        assert "no Device" in window.load_simple_part("capacitor", "1uF", "0603")["error"]
        assert not window.load_simple_part("relay", "1", "0603")["success"]

    def test_a_resistor_of_a_shop(self, window, monkeypatch):
        part = _part("0603WAF4701T5E", lcsc_pn="C23162")
        part.fields.reference = "R?"
        monkeypatch.setattr(part_lookup, "import_by_part", lambda **_: ImportResult(True, part))
        monkeypatch.setattr(part_lookup, "jlcpcb_parts", lambda *_, **__: [{
            "lcsc_pn": "C23162", "category": "Chip Resistor - Surface Mount", "package": "0603", "specs": {"Resistance": "4.7kΩ", "Tolerance": "±1%"},
        }])
        shown = _shown(window.load_part("0603WAF4701T5E"))
        assert (shown["name"], shown["mpn"], shown["footprint_from"]) == ("R_4.7k_0603_1%", "0603WAF4701T5E", "Resistor_SMD:R_0603_1608Metric")
        assert not shown["keep"] and shown["own_symbol"] == shown["own_footprint"] == "EasyEDA"
        # The drawings of the shop are there as well.
        shown = _shown(window.choose_footprint(shown["id"]))
        assert shown["footprint_from"] == "EasyEDA" and shown["own_footprint"] == "" and not shown["can_keep"]


class TestFilesInTheWindow:
    def test_two_archives_stay_two_parts(self, window, tmp_path):
        archives = [_zip(tmp_path / f"{name}.zip", _files(name, tmp_path)) for name in ("AAA1", "BBB2")]
        found = window.load_files(_given(*archives))
        assert [(one["name"], one["missing"]) for one in found["parts"]] == [("AAA1", ["3D model"]), ("BBB2", ["3D model"])]
        assert "part" not in found and _shown(window.get_loaded_part(found["parts"][1]["id"]))["name"] == "BBB2"

    def test_what_the_open_part_lacks(self, window, tmp_path):
        first = _shown(window.load_files(_given(_zip(tmp_path / "a.zip", _files("AAA1", tmp_path, manufacturer="Maker")))))
        for name, joins in (("AAA1", True), ("BBB2", False)):
            (tmp_path / f"{name}.step").write_text("ISO")
            found = window.load_files(_given(tmp_path / f"{name}.step"), first["id"])
            assert (found["parts"] == []) is joins and (found["part"]["id"] == first["id"]) is joins
        # The other one by hand.
        other = window.load_files(_given(_zip(tmp_path / "b.zip", _files("BBB2", tmp_path, pads="123"))))["part"]
        joined = _shown(window.take_from_part(first["id"], other["id"], ["footprint"]))
        assert (joined["pads"], joined["manufacturer"], joined["has_model"]) == (3, "Maker", True)
        assert joined["source"] == "a.zip + AAA1.step + b.zip"

    def test_link_to_a_library(self, window, tmp_path):
        part = _part("AAA1", pads="")
        part.fields.footprint = "Resistor_SMD:R_0603_1608Metric"
        write_symbol_to_library(part, tmp_path / "AAA1.kicad_sym")
        shown = window.load_files(_given(tmp_path / "AAA1.kicad_sym"))["part"]
        assert shown["footprint_from"] == "Resistor_SMD:R_0603_1608Metric" and shown["footprint_linked"]
        saved = window.save_loaded_part(shown["id"], "project")
        assert '"Resistor_SMD:R_0603_1608Metric"' in (project_target(window._project_dir).symbols.path).read_text() and saved["warnings"] == []

    def test_damaged(self, window):
        assert "as a whole" in window.load_files([{"name": "../../x.zip", "content": "%%%"}])["error"]


class TestChoosing:
    def test_symbol_and_footprint(self, window, tmp_path):
        shown = window.load_files(_given(_zip(tmp_path / "a.zip", _files("AAA1", tmp_path))))["part"]
        shown = _shown(window.choose_symbol(shown["id"], "Device:R_Small_US"))
        assert (shown["symbol_from"], shown["own_symbol"], shown["name"]) == ("Device:R_Small_US", "a.zip", "AAA1")
        shown = _shown(window.choose_symbol(shown["id"]))
        assert (shown["symbol_from"], shown["own_symbol"]) == ("a.zip", "")
        assert "was not found" in window.choose_footprint(shown["id"], "Resistor_SMD:Nope")["error"]

    def test_same_footprint_of_kicad(self, window, kicad, tmp_path):
        shown = window.load_files(_given(_zip(tmp_path / "a.zip", _files("AAA1", tmp_path))))["part"]
        assert shown["kicad_footprint"] == ""  # the names do not say that they could be the same
        part = _part("LM358-SOIC")
        assert find_same(part.footprint_sexpr, "R_0603", "0603", window_index(window)) == "Resistor_SMD:R_0603_1608Metric"

    def test_model(self, window, tmp_path, model):  # noqa: F811
        archive = _zip(tmp_path / "a.zip", {**_files("AAA1", tmp_path), "AAA1.step": "ISO-10303-21;"})
        shown = window.load_files(_given(archive))["part"]
        assert _shown(window.place_part_model(shown["id"], [1, 0, 0.5], [0, 0, 90]))["has_model"]
        seen = window.get_part_model(shown["id"])
        assert base64.b64decode(seen["step"]) == b"ISO-10303-21;" and seen["movable"]
        assert (seen["offset"], seen["rotate"], seen["scale"]) == ([1, 0, 0.5], [0, 0, 90], [1, 1, 1])
        window.save_loaded_part(shown["id"])
        saved = (project_target(window._project_dir).footprints.path / "AAA1.kicad_mod").read_text()
        assert "90" in saved[saved.index("(model"):]
        library = _shown(window.load_library_part("Package:LM358"))
        assert not window.get_part_model(library["id"])["success"]


def window_index(window) -> LibraryIndex:
    return loading_api.current_index(window._project_dir)


class TestTargets:
    def _load(self, window, tmp_path, name="AAA1", **more) -> dict:
        return window.load_files(_given(_zip(tmp_path / f"{name}.zip", _files(name, tmp_path, **more))))["part"]

    def test_where_parts_go(self, window, kicad, tmp_path):
        targets = window.get_part_targets()
        assert (targets["usual"], targets["project"], [one["id"] for one in targets["libraries"]]) == ("project", "kiassist_parts", ["MyParts"])
        shown = self._load(window, tmp_path)
        assert shown["library"] == "kiassist_parts"
        changed = window.set_new_part_settings({"goes": "library", "symbols": "MyParts"})
        assert changed["success"] and window.get_loaded_part(shown["id"])["part"]["library"] == "MyParts"
        assert window.save_loaded_part(shown["id"])["lib_id"] == "MyParts:AAA1"
        assert (kicad.footprints / "AAA1.kicad_mod").is_file()
        assert window.save_loaded_part(shown["id"], "project")["lib_id"] == "kiassist_parts:AAA1"

    def test_a_new_library(self, window, kicad, tmp_path, monkeypatch):
        monkeypatch.setenv("KICAD_DOCUMENTS_HOME", str(tmp_path / "documents"))
        folder = kicad_documents_dir()
        assert folder.is_relative_to(tmp_path / "documents") and folder.name == "11.0"
        place = window.new_part_library("Sensors")["target"]
        assert Path(place) == folder / "symbols" / "Sensors.kicad_sym" and not Path(place).exists()
        assert not window.new_part_library("MyParts")["success"] and not window.new_part_library("//")["success"]
        shown = self._load(window, tmp_path)
        assert window.look_at_target(shown["id"], place) == {"success": True, "library": "Sensors", "already_there": False, "comparison": None}
        assert window.save_loaded_part(shown["id"], place)["lib_id"] == "Sensors:AAA1"
        assert (folder / "footprints" / "Sensors.pretty" / "AAA1.kicad_mod").is_file()
        assert window.look_at_target(shown["id"], "Sensors")["already_there"]

    def test_the_question_when_a_part_is_there(self, window, tmp_path, project, model):  # noqa: F811
        target = project_target(project)
        mine = _part("AAA1", pads="", description="mine")
        mine.fields.extra["Shelf"] = "B4"
        mine.fields.mpn = ""
        save_part(mine, target)
        text = target.symbols.path.read_text().replace('"Shelf"', '"My shelf"')
        target.symbols.path.write_text(text)
        archive = _zip(tmp_path / "a.zip", {**_files("AAA1", tmp_path, manufacturer="Maker"), "AAA1.step": "ISO"})
        shown = window.load_files(_given(archive))["part"]
        assert shown["already_there"]
        asked = window.look_at_target(shown["id"])["comparison"]
        assert asked["there"] == "kiassist_parts:AAA1" and asked["same_pins"]
        assert asked["adds"] == ["footprint", "3D model", "part number", "manufacturer"]
        assert {"what": "Footprint", "yours": "none", "this": "there", "problem": True} in asked["rows"]
        assert window.save_loaded_part(shown["id"], existing="update")["lib_id"] == "kiassist_parts:AAA1"
        after = _shown(window.load_library_part("kiassist_parts:AAA1"))
        assert (after["description"], after["manufacturer"], after["has_footprint"], after["has_model"]) == ("mine", "Maker", True, True)
        assert {"name": "My shelf", "value": "B4", "used": True, "about": ""} in after["fields"]

    def test_a_footprint_alone(self, window, tmp_path):
        (tmp_path / "AAA1.kicad_mod").write_text(_part("AAA1").footprint_sexpr)
        shown = window.load_files(_given(tmp_path / "AAA1.kicad_mod"))["part"]
        assert shown["has_footprint"] and not shown["has_symbol"]
        assert window.save_loaded_part(shown["id"])["lib_id"] == "kiassist_parts:AAA1"
        assert window.save_loaded_part(shown["id"])["comparison"]["there"] == "kiassist_parts:AAA1"
        assert window.save_loaded_part(shown["id"], existing="both")["lib_id"] == "kiassist_parts:AAA1_2"


class TestSettings:
    def test_change(self, window):
        settings = window.get_new_part_settings()  # noqa: F811
        assert (settings["goes"], settings["project_library"], settings["footprint_libraries"]) == ("project", "kiassist_parts", ["MyParts"])
        fields = [{**field, "used": field["name"] == "MPN"} for field in settings["fields"]]
        after = window.set_new_part_settings({"fields": [*fields, {"name": "Cost", "used": True}], "simple": {"resistor": "Package:LM358"}})
        assert [field["name"] for field in after["fields"] if field["used"]] == ["MPN", "Cost"]
        assert after["simple"]["resistor"] == "Package:LM358" and after["simple"]["capacitor"] == "Device:C_Small"
        for wrong in ({"goes": "away"}, {"simple": {"resistor": "Device:Nope"}}, {"fields": [{"name": ""}]}):
            assert not window.set_new_part_settings(wrong)["success"]
        assert load_config()["symbol_field_defaults"][0]["key"] == "MF"

    def test_nothing_chosen(self, window):
        update_config({"new_parts_go": "library"})
        assert window.get_part_targets()["usual"] == "project"
        assert "Choose the library" in window.save_loaded_part(_shown(window.load_library_part("Package:LM358"))["id"])["error"]
