"""Tests for the dock's page "Parts": fetching a part, giving it to KiCad's panel, and placing it."""

from __future__ import annotations

import base64
import json
import shutil
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from kipy.errors import ApiError
from kipy.proto.common import ApiStatusCode

from kiassist_utils import loading_api, part_api
from kiassist_utils.importer import part_lookup
from kiassist_utils.importer.models import ImportResult
from kiassist_utils.importer.part_library import panel_folders, project_target, save_part
from kiassist_utils.kicad import drafts as drafts_module
from kiassist_utils.kicad.circuit import Circuit, Part, Pin, Place
from kiassist_utils.kicad.session import KiCadError, in_plain_words
from kiassist_utils.kicad_parser.library import find_model
from tests.test_chat_streaming import api  # noqa: F401
from tests.test_part_library import REFERENCE, _models, _part, model, project  # noqa: F401


@pytest.fixture
def window(api, project, monkeypatch):  # noqa: F811
    """The backend with a project open that has an empty schematic, and nothing drawn."""
    (project / "psu.kicad_sch").write_text("(kicad_sch)")
    api._current_project_path = str(project)
    monkeypatch.setattr(api, "_start_library_index", lambda rebuild=False: None)
    monkeypatch.setattr(loading_api, "_pictures", lambda part: (["data:symbol"], "data:footprint"))
    monkeypatch.setattr(loading_api, "find_same", lambda *_: "")
    monkeypatch.setattr(loading_api, "current_index", lambda folder: SimpleNamespace())
    monkeypatch.setattr(api, "_placed", lambda path, lib_id: [])
    return api


@pytest.fixture
def shop(monkeypatch):
    """Parts by their number, as if they came from the internet."""
    parts = {}

    def import_by_part(mpn="", lcsc="", output_dir=None, on_progress=None, partners=True):
        assert not partners  # nobody waits for who else has it
        on_progress("Importing from EasyEDA…")
        if mpn not in parts:
            return ImportResult(success=False, error=f"No part with the number {mpn} was found.")
        return ImportResult(success=True, component=parts[mpn], warnings=["Old data."])

    monkeypatch.setattr(part_lookup, "import_by_part", import_by_part)
    return parts


def _load(window, shop, part) -> dict:
    shop[part.name] = part
    result = window.load_part(part.name)
    assert result["success"], result
    return result["part"]


def _text(asset: dict) -> str:
    return base64.b64decode(asset["content"]).decode("utf-8")


class TestLoading:
    def test_says_what_there_is(self, window, shop, model):  # noqa: F811
        shown = _load(window, shop, _part(pads="123", model=model, package="SOT-23", manufacturer="Maker"))
        assert (shown["prefix"], shown["package"], shown["library"]) == ("U", "SOT-23", "kiassist_parts")
        assert (shown["pins"], shown["pads"], shown["mismatch"], shown["has_model"]) == (2, 3, "", True)
        assert shown["warnings"] == ["Old data.", "The symbol has no pin for 3 of the footprint."]
        assert not shown["already_there"] and shown["symbol_pictures"] == ["data:symbol"]

    def test_pins_without_pads(self, window, shop):
        assert "no pad for pin 2" in _load(window, shop, _part(pads="1"))["mismatch"]

    def test_unknown_part(self, window, shop):
        assert window.load_part("NOPE") == {"success": False, "error": "No part with the number NOPE was found."}

    def test_stop(self, window, monkeypatch):
        def import_by_part(on_progress, **_):
            window.cancel_design_job()
            on_progress("Going on")
            raise AssertionError("not stopped")

        monkeypatch.setattr(part_lookup, "import_by_part", import_by_part)
        assert window.load_part("X1")["cancelled"]

    def test_only_the_last_ones_are_kept(self, window, shop):
        first = _load(window, shop, _part("P0"))["id"]
        window._loaded.update({str(number): window._loaded[first] for number in range(loading_api._KEPT - 1)})
        for number in (1, 2):
            last = _load(window, shop, _part(f"P{number}"))["id"]
        assert "Open it again" in window.save_loaded_part(first)["error"]
        assert window.save_loaded_part(last)["success"]


class TestForThePanel:
    def test_files_fit_the_places_that_kicad_gives_them(self, window, shop, project, model):  # noqa: F811
        """Save the files the way KiCad does, and see that they find each other."""
        shown = _load(window, shop, _part(model=model))
        given = window.get_panel_part(shown["id"])
        assert given["success"] and (given["lib_id"], given["known"]) == ("kiassist_parts:X1", [])
        json.dumps(given)

        folders = panel_folders(project)
        for folder in (folders.symbols.path.parent, folders.footprints.path, folders.models):
            folder.mkdir(parents=True)
        for asset in given["assets"]:
            place = {
                "symbol": folders.symbols.path, "footprint": folders.footprints.path / f"{asset['name']}.kicad_mod",
                "3dmodel": folders.models / asset["name"],
            }[asset["type"]]
            place.write_bytes(base64.b64decode(asset["content"]))
        assert '"Footprint" "kiassist_parts:X1"' in folders.symbols.path.read_text()
        [body] = _models(folders.footprints.path / "X1.kicad_mod")
        assert body == "${KIPRJMOD}/RemoteLibrary/kiassist_3d/X1.step"
        assert find_model(body, folders.footprints.path, project).read_text() == "ISO-10303-21;"
        assert window.panel_saved_part(shown["id"]) == {"success": True}
        # The next time it is there.
        assert window.load_part("X1")["part"]["already_there"]

    def test_the_one_the_project_has(self, window, shop, project):  # noqa: F811
        save_part(_part(description="mine"), project_target(project))
        shown = _load(window, shop, _part(description="theirs"))
        [asset] = window.get_panel_part(shown["id"], True)["assets"]
        assert asset["type"] == "symbol" and '"mine"' in _text(asset)
        assert "theirs" in _text(window.get_panel_part(shown["id"])["assets"][-1])

    def test_saved_into_another_project(self, window, shop):
        shown = _load(window, shop, _part())
        assert "not into this project" in window.panel_saved_part(shown["id"])["error"]

    def test_without_a_symbol(self, window, shop):
        shown = _load(window, shop, _part(pins=""))
        assert "no symbol" in window.get_panel_part(shown["id"])["error"]

    def test_works_without_the_api_of_kicad(self, window, shop, monkeypatch):
        def refuse(path, lib_id):
            raise KiCadError("off")

        monkeypatch.setattr(window, "_placed", refuse)
        assert window.get_panel_part(_load(window, shop, _part())["id"])["known"] is None

    def test_waiting_for_the_click(self, window, monkeypatch):
        answers = [[{"id": "old", "reference": "U1"}], KiCadError("busy"), [{"id": "old", "reference": "U1"}, {"id": "new", "reference": "U2"}]]

        def placed(path, lib_id):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(window, "_placed", placed)
        seen = [window.look_for_placed("lib:X1", ["old"]) for _ in range(3)]
        assert [(one["reference"], one["busy"]) for one in seen] == [(None, False), (None, True), ("U2", False)]


class TestSaving:
    def test_twice(self, window, shop):
        shown = _load(window, shop, _part())
        assert window.save_loaded_part(shown["id"])["lib_id"] == "kiassist_parts:X1"
        # What was fetched stays as it was, so it can be saved into another project.
        assert window._loaded_part(shown["id"]).fields.footprint == ""
        asked = window.save_loaded_part(shown["id"])
        assert not asked["success"] and asked["comparison"]["there"] == "kiassist_parts:X1"
        saved = [window.save_loaded_part(shown["id"], "", answer)["lib_id"] for answer in ("both", "both", "replace", "use", "update")]
        assert saved == ["kiassist_parts:X1_2", "kiassist_parts:X1_3", *["kiassist_parts:X1"] * 3]

    def test_mismatch_is_saved_only_on_purpose(self, window, shop, project):  # noqa: F811
        shown = _load(window, shop, _part(pads="1"))
        assert "do not match" in window.save_loaded_part(shown["id"])["error"]
        assert not (project / "RemoteLibrary").exists()
        assert window.save_loaded_part(shown["id"], allow_pin_mismatch=True)["success"]

    def test_without_a_project(self, window, shop):
        shown = _load(window, shop, _part())
        window._current_project_path = None
        assert "Open a project" in window.save_loaded_part(shown["id"])["error"]


def _circuit(*parts: Part) -> Circuit:
    return Circuit(parts)


@pytest.fixture
def made(window, monkeypatch):
    """The changes that were made in the schematic."""
    changes = []
    monkeypatch.setattr(part_api, "drafts", SimpleNamespace(
        make=lambda path, edits: changes.append(edits) or SimpleNamespace(id="d1"), place=lambda draft_id: {"where": "KiCad"},
    ))
    monkeypatch.setattr(part_api, "find_open", lambda path: None)
    return changes


class TestSelected:
    def _resistor(self, reference: str, **more) -> Part:
        return Part(reference, "10k", footprint="Resistor_SMD:R_0603_1608Metric", **more)

    def test_what_to_look_for(self, window, monkeypatch):
        circuit = _circuit(
            self._resistor("R1"), self._resistor("R2"), self._resistor("R3", fields={"MPN": "RC0603"}),
            Part("J1", "Conn_01x04", footprint="Connector:X"), Part("U1", "LM358"),
            Part("D1", "green", "Device:LED", "LED_SMD:LED_0603_1608Metric"),
        )
        monkeypatch.setattr(part_api, "read_circuit", lambda path: circuit)
        both = window.describe_parts(["R2", "R1", "R9"])["part"]
        assert (both["references"], both["size"], both["search"]) == (["R2", "R1"], "0603", "10kΩ 0603")
        assert window.describe_parts(["R1", "R3"])["part"] is None
        assert window.describe_parts([])["part"] is None
        assert [window.describe_parts([name])["part"]["search"] for name in ("R3", "J1", "U1", "D1")] == [
            "RC0603", "", "LM358", "LED green 0603",
        ]

    def test_number_goes_into_the_fields_that_are_there(self, window, made, monkeypatch):
        circuit = _circuit(
            self._resistor("R1", fields={"Mfr. Part #": "", "Manufacturer Part Number": "", "LCSC Part": "C1"}),
            self._resistor("R2", datasheet="https://maker.example/r.pdf"),
        )
        monkeypatch.setattr(part_api, "read_circuit", lambda path: circuit)
        result = window.use_part_for(["R1", "R2"], "RC0603", "Yageo", "C98220", "https://www.lcsc.com/r.pdf")
        assert result == {"success": True, "draft_id": "d1", "where": "KiCad"}
        [first, second] = made[0]
        assert first["fields"] == {
            "Manufacturer Part Number": "RC0603", "MF": "Yageo", "LCSC Part": "C98220", "Datasheet": "https://www.lcsc.com/r.pdf",
        }
        assert second["fields"] == {"MPN": "RC0603", "MF": "Yageo", "LCSC": "C98220"}
        assert "no part number" in window.use_part_for(["R1"], "")["error"]
        assert "no part R7" in window.use_part_for(["R7"], "RC0603")["error"]

    def test_numbers_of_several_parts_are_one_change(self, window, made, monkeypatch):
        circuit = _circuit(self._resistor("R1"), self._resistor("R2"), Part("U1", "LM358"))
        monkeypatch.setattr(part_api, "read_circuit", lambda path: circuit)
        resistors = {"references": ["R1", "R2"], "mpn": "RC0603", "lcsc": "C98220"}
        assert window.use_parts([resistors, {"references": ["U1"], "mpn": "LM358DR"}])["success"]
        [changes] = made
        assert [(change["reference"], change["fields"]) for change in changes] == [
            ("R1", {"MPN": "RC0603", "LCSC": "C98220"}), ("R2", {"MPN": "RC0603", "LCSC": "C98220"}), ("U1", {"MPN": "LM358DR"}),
        ]
        # One part that cannot be written stops all of them.
        assert "no part number" in window.use_parts([resistors, {"references": ["U1"]}])["error"]
        assert "no part U7" in window.use_parts([resistors, {"references": ["U7"], "mpn": "LM358DR"}])["error"]
        assert "no part" in window.use_parts([])["error"]
        assert len(made) == 1


class TestPlacing:
    def test_all_units_get_one_reference(self, window, shop, made, monkeypatch):
        part = _part(pins="1", pads="1")
        part.symbol_sexpr = part.symbol_sexpr[:-1] + '(symbol "X1_2_1") (symbol "X1_0_1"))'
        monkeypatch.setattr(part_api, "read_circuit", lambda path: _circuit(Part("U1"), Part("U3"), Part("R2")))
        placed = window.place_loaded_part(_load(window, shop, part)["id"], "R2")
        assert (placed["reference"], placed["near"], placed["draft_id"]) == ("U2", "R2", "d1")
        assert [(change["unit"], change["reference"], change["near"]) for change in made[0]] == [(1, "U2", "R2"), (2, "U2", "U2")]
        assert made[0][0]["lib_id"] == "kiassist_parts:X1"

    def test_on_the_sheet_that_is_shown(self, window, shop, made, monkeypatch):
        monkeypatch.setattr(part_api, "read_circuit", lambda path: _circuit())
        monkeypatch.setattr(part_api, "find_open", lambda path: (None, SimpleNamespace(sheet="/Power/")))
        placed = window.place_loaded_part(_load(window, shop, _part())["id"], "GND")
        assert placed["near"] == "" and made == [
            [{"action": "add_symbol", "lib_id": "kiassist_parts:X1", "unit": 1, "reference": "U1", "sheet": "/Power/"}],
        ]
        # Again, with the one that is there now.
        window.place_loaded_part(_load(window, shop, _part())["id"], existing="use")
        assert made[1] == made[0]

    def test_a_symbol_that_is_not_there(self, window, made):
        assert "Nope:X was not found" in window.place_library_symbol("Nope:X")["error"]

    def test_what_is_left(self, window, made, monkeypatch, project):  # noqa: F811
        amplifier = Part(
            "U1", lib_id="lib:LM358", places=(Place("/", 0, 0, unit=2),), unit_count=3,
            pins=[Pin("U1", "5", net="IN"), Pin("U1", "6"), Pin("U1", "7", kind="no_connect")],
        )
        monkeypatch.setattr(part_api, "read_circuit", lambda path: _circuit(amplifier))
        (project / "psu.kicad_pcb").write_text("")
        left = window.look_at_placed("U1")
        assert (left["pins"], left["open_pins"], left["missing_units"], left["has_board"]) == (3, ["6"], [1, 3], True)
        window.place_missing_units("U1")
        assert [(change["unit"], change["near"]) for change in made[0]] == [(1, "U1"), (3, "U1")]


def test_symbols_in_an_open_schematic(monkeypatch, project):  # noqa: F811
    schematic = project / "psu.kicad_sch"
    schematic.write_text("(kicad_sch)")
    items = [("a", "lib:X1", "U1"), ("b", "lib:Y", "U2")]

    def symbols():
        if items is None:
            raise ApiError("busy")
        return [SimpleNamespace(id=SimpleNamespace(value=i), definition=SimpleNamespace(id=lib), reference=r) for i, lib, r in items]

    @contextmanager
    def opened(socket, path):
        yield SimpleNamespace(get_symbols=symbols)

    monkeypatch.setattr(part_api, "open_document", opened)
    monkeypatch.setattr(part_api, "editor_of", lambda design: None)
    assert part_api.PartCalls._placed(str(schematic), "lib:X1") == []
    monkeypatch.setattr(part_api, "editor_of", lambda design: SimpleNamespace(socket="s"))
    assert part_api.PartCalls._placed(str(schematic), "lib:X1") == [{"id": "a", "reference": "U1"}]
    items = None
    with pytest.raises(KiCadError):
        part_api.PartCalls._placed(str(schematic), "lib:X1")


@pytest.mark.kicad
def test_from_the_shop_into_the_schematic(api, shop, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "kicad11"
    shutil.copytree(REFERENCE, folder)
    schematic = folder / "kicad11.kicad_sch"
    api._current_project_path = str(folder)
    monkeypatch.setattr(api, "_start_library_index", lambda rebuild=False: None)
    part = _part("AMP", pins="1", pads="123")
    second = part.symbol_sexpr[part.symbol_sexpr.index('(symbol "AMP_1_1"'):-1]
    part.symbol_sexpr = part.symbol_sexpr[:-1] + second.replace("AMP_1_1", "AMP_2_1").replace('"1"', '"2"') + ")"

    shown = _load(api, shop, part)
    assert len(shown["symbol_pictures"]) == 2 and shown["footprint_picture"].startswith("data:image/svg+xml;base64,")
    placed = api.place_loaded_part(shown["id"], "")
    assert placed["success"], placed
    assert schematic.read_text().count('(lib_id "kiassist_parts:AMP")') == 2
    left = api.look_at_placed(placed["reference"])
    assert (left["pins"], left["open_pins"], left["missing_units"]) == (2, ["1", "2"], [])
    assert api.use_part_for([placed["reference"]], "AMP-2")["success"]
    assert '"AMP-2"' in schematic.read_text()

    # KiCad stops answering right after the change: the part is there all the same, and can be taken back.
    def busy(document, changes):
        raise ApiError("KiCad is busy", code=ApiStatusCode.AS_BUSY)

    with monkeypatch.context() as patch:
        patch.setattr(drafts_module, "read_items", busy)
        again = api.place_library_symbol("kiassist_parts:AMP", placed["reference"])
    assert again["success"] and again["reference"] != placed["reference"]
    assert schematic.read_text().count('(lib_id "kiassist_parts:AMP")') == 4
    assert api.undo_draft(again["draft_id"])["success"]
    assert schematic.read_text().count('(lib_id "kiassist_parts:AMP")') == 2


def test_what_kicad_says_in_plain_words():
    assert "leave it with Esc" in in_plain_words(ApiError("KiCad is busy", code=ApiStatusCode.AS_BUSY))
    assert in_plain_words(ApiError("No such net")).startswith("KiCad reported a problem: ")
