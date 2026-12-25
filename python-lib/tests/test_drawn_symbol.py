"""Tests for drawing a symbol from the pin table of a datasheet."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiassist_utils import datasheets, loading_api
from kiassist_utils.importer.drawn_symbol import draw_symbol, drawn_parts, read_pins
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad_parser.sexpr import parse
from kiassist_utils.kicad_parser.symbol_lib import SymbolDef
from kiassist_utils.mcp_server import in_process_call
from tests.test_chat_streaming import api  # noqa: F401
from tests.test_loading_api import kicad, window  # noqa: F401
from tests.test_part_library import project, settings  # noqa: F401

PAGE = "Pin Functions\nVIN 1 I Supply\nEN 2 I Enable\nGND 3 - Ground\nOUT 4, 5 O Output\nRESET 6 O Low when it starts\n"
ROWS = [
    {"number": "1", "name": "VIN", "type": "power_in"}, {"number": "2", "name": "EN", "type": "input"},
    {"number": "3", "name": "GND", "type": "power_in"}, {"number": "4, 5", "name": "OUT", "type": "power_out"},
    {"number": "6", "name": "~{RESET}", "type": "open_collector"},
]


def _places(text: str) -> dict[str, tuple[float, float, float]]:
    return {pin.number: (pin.position.x, pin.position.y, pin.position.angle) for pin in SymbolDef.from_tree(parse(text)).pins()}


class TestDrawing:
    def test_usual_sides(self):
        places = _places(draw_symbol("REG", read_pins(ROWS)))
        assert {number: angle for number, (_, _, angle) in places.items()} == {"1": 270, "2": 0, "3": 90, "4": 180, "5": 180, "6": 180}
        assert places["4"][1] > places["5"][1] > places["6"][1]
        assert all(abs(value / 2.54 - round(value / 2.54)) < 1e-6 for x, y, _ in places.values() for value in (x, y))
        assert len(set(places.values())) == len(places)

    def test_many_pins_that_can_be_anywhere(self):
        rows = [{"number": str(n), "name": f"PA{n}", "type": "bidirectional"} for n in range(1, 101)]
        places = _places(draw_symbol("MCU", read_pins([*rows, {"number": "101", "name": "VDD", "type": "power_in", "side": "left"}])))
        left = [number for number, (x, _, _) in places.items() if x < 0]
        assert len(left) == 51 and {"1", "50", "101"} <= set(left) and len(set(places.values())) == 101
        # Long numbers need longer lines.
        assert min(x for x, _, _ in places.values()) <= -4 * 2.54

    @pytest.mark.parametrize("rows, problem", [
        ([], "list"), ("x", "list"), ([{"number": "1"}], "number and name"), ([{"number": "1", "name": "A", "type": "magic"}], "magic"),
        ([{"number": "1", "name": "A", "side": "under"}], "side"), ([{"number": "1-3", "name": "A"}, {"number": "2", "name": "B"}], "twice"),
    ])
    def test_what_cannot_be_drawn(self, rows, problem):
        with pytest.raises(KiCadError, match=problem):
            read_pins(rows)

    @pytest.mark.kicad
    def test_kicad_draws_it(self):
        text = draw_symbol('5V "REG"/A', read_pins(ROWS))
        assert len(loading_api._symbol_pictures(text, "U", "REG")) == 1


class TestTool:
    @pytest.fixture
    def sheet(self, monkeypatch):
        found = SimpleNamespace(source="https://maker.example/reg.pdf", id="d1", title="REG")
        monkeypatch.setattr(datasheets, "find_datasheet", lambda source, project=None: found)
        monkeypatch.setattr(datasheets, "read_pages", lambda sheet, pages: {"pages": [{"page": 5, "text": PAGE}]})

    def _draw(self, project, **more):  # noqa: F811
        return asyncio.run(in_process_call("part_draw", {
            "name": "REG-5", "pins": ROWS, "datasheet": "https://maker.example/reg.pdf", "pages": "5", "project_path": str(project), **more,
        }))

    def test_the_user_opens_it(self, window, project, sheet):  # noqa: F811
        done = self._draw(project, manufacturer="Maker")
        assert done["status"] == "ok" and done["data"]["in_datasheet"] and done["data"]["pins"] == 6
        shown = window.open_drawn_part("reg-5")["part"]
        assert (shown["name"], shown["mpn"], shown["pins"], shown["datasheet"]) == ("REG-5", "REG-5", 6, "https://maker.example/reg.pdf")
        assert shown["symbol_from"] == "Drawn from page 5 of the datasheet" and shown["warnings"] == []
        saved = window.save_loaded_part(shown["id"])
        assert saved["lib_id"] == "kiassist_parts:REG-5"
        assert "draw it again" in window.open_drawn_part("OTHER")["error"]

    def test_pins_that_the_datasheet_does_not_have(self, window, project, sheet):  # noqa: F811
        wrong = self._draw(project, pins=[*ROWS, {"number": "7", "name": "SYNC", "type": "input"}], footprint="Package:LM358")["data"]
        assert any("Not on page 5 of the datasheet: 7 SYNC" in one for one in wrong["problems"])
        assert any("no pad" in one for one in wrong["problems"])
        assert drawn_parts.get("REG-5").warnings == wrong["problems"]
        assert self._draw(project, footprint="Package:Nope")["status"] == "error"
        assert self._draw(project, pins=[])["status"] == "error"
