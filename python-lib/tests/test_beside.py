"""What the user opens beside the chat: pages of datasheets, and curves."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest

from kiassist_utils import datasheets, simulations, tool_texts
from kiassist_utils.ai.base import AIChunk, AIToolCall
from kiassist_utils.kicad.png import png_size
from kiassist_utils.kicad.simulation import _curve
from tests.test_chat_streaming import _Provider, _use, _wait_done, api  # noqa: F401
from tests.test_datasheets import PAGES, write_pdf

MM = 25.4 / 72


@pytest.fixture
def sheet(tmp_path):
    return datasheets.find_datasheet(str(write_pdf(tmp_path / "xr2101.pdf", PAGES)))


def _turned(path, turn: int):
    """Write the same pages, turned as a wide table is."""
    data = write_pdf(path, PAGES).read_bytes()
    # The places in the file do not count for a reader that repairs it.
    path.write_bytes(data.replace(b"/MediaBox [0 0 595 842]", b"/MediaBox [0 0 595 842] /Rotate %d" % turn))
    return datasheets.find_datasheet(str(path))


class TestPage:
    def test_what_was_found_is_marked(self, sheet):
        [found] = [one for one in datasheets.search(sheet, "supply voltage range")["found"] if one["page"] == 2][:1]
        assert "2.3" in found["text"]
        picture = datasheets.page_view(sheet, 2, "supply voltage range")
        assert (picture.width, picture.height) == (pytest.approx(595 * MM, abs=0.1), pytest.approx(842 * MM, abs=0.1))
        # "VDD ... 2.3 3.3 5.5 V" is written 540 points above the lower edge.
        x, y = 340 * MM, (842 - 540) * MM
        assert any(left < x < left + width and top < y < top + height for _, left, top, width, height in picture.marks)
        assert {kind for kind, *_ in picture.marks} == {"read"}
        # The first page has nothing about it, and without a question nothing is marked.
        assert datasheets.page_view(sheet, 3, "supply voltage range").marks == ()
        assert datasheets.page_view(sheet, 2).marks == ()

    @pytest.mark.parametrize("turn", [90, 180, 270])
    def test_a_turned_page(self, tmp_path, turn):
        sheet = _turned(tmp_path / "turned.pdf", turn)
        picture = datasheets.page_view(sheet, 2, "supply voltage range")
        wide, high = (595, 842) if turn == 180 else (842, 595)
        assert (picture.width, picture.height) == (pytest.approx(wide * MM, abs=0.1), pytest.approx(high * MM, abs=0.1))
        x, y = {90: (540, 340), 180: (595 - 340, 540), 270: (842 - 540, 595 - 340)}[turn]
        assert any(
            left < x * MM < left + width and top < y * MM < top + height for _, left, top, width, height in picture.marks
        ), picture.marks

    def test_the_lines_are_those_of_the_text(self, sheet):
        for number in (1, 2, 4):
            text = datasheets.read_pages(sheet, number)["pages"][0]["text"].split("\n")
            _, places = datasheets._drawn(sheet.file, sheet.file.stat().st_mtime_ns, number, 72)
            assert [bool(line) for line in text] == [bool(place) for place in places["lines"]]

    def test_call(self, api, sheet):  # noqa: F811
        shown = api.get_datasheet_page(sheet.id, 2, "supply voltage range")
        assert (shown["success"], shown["title"], shown["page"], shown["pages"]) == (True, "XR2101 regulator", 2, 4)
        assert shown["picture"]["marks"][0]["kind"] == "read" and shown["address"] == ""
        assert api.get_datasheet_page(sheet.id, 99)["page"] == 4
        # Only what was read before: no files, no addresses.
        for other in (str(sheet.file), "https://www.ti.com/lit/gpn/lm358", "0" * 16):
            assert "Ask the assistant" in api.get_datasheet_page(other, 1)["error"]
        sheet.file.unlink()
        assert not api.get_datasheet_page(sheet.id, 1)["success"]

    def test_a_file_that_changed_is_drawn_again(self, sheet):
        small = datasheets.page_picture(sheet, 1, 50)
        write_pdf(sheet.file, ["100 100 m 200 200 l S\n"])
        os.utime(sheet.file, ns=(1, 1))
        assert datasheets.page_picture(sheet, 1, 50) != small
        assert png_size(small)[0] == pytest.approx(595 / 72 * 50, abs=1)


class TestCurves:
    def test_no_peak_is_lost(self):
        times = [step / 100_000 for step in range(100_001)]
        values = [math.sin(at * 2 * math.pi * 5) for at in times]
        values[54_321] = 9.0
        drawn = _curve(times, values)
        assert len(drawn) <= 802 and [0.54321, 9.0] in drawn
        assert drawn[0] == [0, 0] and drawn[-1][0] == 1 and drawn == sorted(drawn)
        assert _curve([0.0, 1.0], [3.0, 4.0]) == [[0, 3], [1, 4]]

    def test_only_the_latest_are_kept(self, monkeypatch):
        monkeypatch.setattr(simulations, "_KEPT", 2)
        ids = []
        for number in range(3):
            ids.append(simulations.keep({"analysis": "ac", "curves": {"OUT": [[number, 0, 0]]}}))
            file = simulations._folder() / f"{ids[-1]}.json"
            # Whole seconds: Windows keeps times in steps of 100 ns, so 1 and 2 ns are the same there.
            os.utime(file, (number + 1, number + 1))
        # The last one is newer than any of the times above when it is saved.
        assert [bool(list(simulations._folder().glob(f"{id}.json"))) for id in ids] == [False, True, True]
        assert simulations.get(ids[2])["curves"]["OUT"] == [[2, 0, 0]]

    def test_call(self, api):  # noqa: F811
        id = simulations.keep({"analysis": "transient", "curves": {}})
        assert api.get_simulation(id)["simulation"]["analysis"] == "transient"
        for other in ("0" * 12, "../config", ""):
            assert not api.get_simulation(other)["success"]


class TestSteps:
    def test_what_a_step_shows(self):
        read = {"status": "ok", "data": {
            "datasheet": {"id": "abc", "title": "XR2101", "pages": 30, "source": "x"},
            "found": [{"page": 14, "text": ""}, {"page": 3, "text": ""}, {"page": 14, "text": ""}],
        }}
        assert tool_texts.shows("datasheet_read", json.dumps(read)) == {
            "datasheet": "abc", "title": "XR2101", "of": 30, "pages": [14, 3],
        }
        curves = {"status": "ok", "data": {"analysis": "transient", "simulation": "0a", "results": {"OUT": {}, "I(IN)": {}}}}
        assert tool_texts.shows("simulate_circuit", json.dumps(curves)) == {"simulation": "0a", "title": "OUT, I(IN) over time"}
        for name, content in (
            ("simulate_circuit", json.dumps({"status": "ok", "data": {"analysis": "op", "results": {}}})),
            ("datasheet_read", "cut"), ("datasheet_read", '{"status": "ok"}'), ("schematic_open", "{}"),
        ):
            assert tool_texts.shows(name, content) is None

    def test_a_chat_keeps_it(self, api, monkeypatch):  # noqa: F811
        # One outside the project would need the user's yes.
        file = write_pdf(Path(api._current_project_path, "xr2101.pdf"), PAGES)

        class Reads(_Provider):
            def supports_tool_calling(self):
                return True

            async def chat_stream(self, messages, tools=None, system_prompt=None):
                self.calls += 1
                call = AIToolCall("c", "datasheet_read", {"source": str(file), "question": "supply voltage range"})
                yield AIChunk(text="See page 2.", is_final=True, tool_calls=[call] if self.calls == 1 else [])

        _use(api, monkeypatch, Reads())
        _wait_done(api, api.start_stream_message("What may I feed it with?")["stream_id"], timeout=20)
        [step] = api.get_active_session()["messages"][-1]["meta"]["tool_history"]
        assert step["shows"]["title"] == "XR2101 regulator" and step["shows"]["pages"][0] == 2
        assert api.get_datasheet_page(step["shows"]["datasheet"], 2, step["arguments"]["question"])["picture"]["marks"]
