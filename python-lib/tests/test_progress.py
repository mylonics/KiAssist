"""What the user sees of a call while it runs: what it is about, what it does right now, and for how long."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
from pathlib import Path

import pytest

from kiassist_utils import tool_texts
from kiassist_utils.ai.base import AIChunk
from kiassist_utils.events import EventHub
from kiassist_utils.mcp_server import in_process_call
from kiassist_utils.progress import progress_scope, say
from kiassist_utils.runs import Run
from tests.test_chat_streaming import _use, _wait_done, api  # noqa: F401
from tests.test_chat_tools import _call, _Scripted, _shown, _wait_for


def _run() -> Run:
    return Run(EventHub(), "local", "m")


class TestLabels:
    @pytest.mark.parametrize("name, arguments, label", [
        ("schematic_get_symbol", {"path": "a", "reference": "U3"}, "Reading U3 in the schematic"),
        ("schematic_get_nets", {"path": "a", "net": "SDA"}, "Reading the net SDA"),
        ("schematic_get_nets", {"path": "a"}, "Reading nets"),
        ("library_search", {"query": "AP2112K"}, "Searching symbols for “AP2112K”"),
        ("library_search", {"query": "SOT-23", "kind": "footprint"}, "Searching footprints for “SOT-23”"),
        ("datasheet_read", {"source": "U1", "question": "dropout"}, "Reading the datasheet of U1: dropout"),
        ("datasheet_read", {"source": "https://www.ti.com/lit/a.pdf", "pages": "3-5"}, "Reading the datasheet from www.ti.com, pages 3-5"),
        ("datasheet_read", {"source": "/home/me/secret/LM358.pdf"}, "Reading the datasheet LM358.pdf"),
        ("datasheet_read", {"source": "0123456789abcdef", "pages": "7"}, "Reading the datasheet, page 7"),
        ("load_skill", {"name": "new-board"}, "Reading the instructions for new board"),
        ("load_tools", {"groups": ["board_details", "order"]}, "Getting the tools for board details, order"),
        ("kicad_draft", {"changes": [
            {"action": "add_symbol", "lib_id": "Device:R", "value": "10k"}, {"action": "connect", "pins": ["R1.1"], "net": "SDA"},
            {"action": "add_no_connect", "pins": ["U1.4"]}, {"action": "remove", "references": ["R9"]},
        ]}, "Drafting: add 10k, connect R1.1 to SDA and 2 more changes"),
        ("kicad_draft", {"changes": [{"action": "remove", "references": ["R1", "R2", "R3", "R4", "R5"]}]},
         "Drafting: remove R1, R2, R3 and 2 more"),
        ("kicad_draft", {"changes": [{"action": "set_copper_layers", "count": 4}, {"action": "stitch_vias", "net": "GND"}]},
         "Drafting: make it 4 copper layers, join the copper of GND with vias"),
        ("kicad_draft", {"changes": [{"action": "move_footprint", "references": ["U3", "C4"], "dy": 5}, {"action": "lock", "references": "all", "locked": False}]},
         "Drafting: move U3, C4, unlock all"),
        ("kicad_draft", {"changes": [{"action": "renumber"}, {"action": "add_text", "text": "Gain = 11"}, {"action": "set_title_block", "title": "a"}]},
         "Drafting: renumber the parts, write “Gain = 11” and 1 more change"),
    ])
    def test_it_says_what_the_call_is_about(self, name, arguments, label):
        assert tool_texts.doing(name, arguments) == label

    @pytest.mark.parametrize("name", [*tool_texts._ABOUT, "nobody_knows_it"])
    @pytest.mark.parametrize("junk", [None, 7, "", [], {}, [None], [{}], "x" * 5000 + "\nline"])
    def test_whatever_the_model_sends(self, name, junk):
        keys = ("path", "reference", "references", "net", "nets", "query", "kind", "source", "changes", "name", "groups",
                "step", "address", "place", "near", "words", "probes", "action", "text", "pin_name")
        for arguments in ({}, dict.fromkeys(keys, junk)):
            label = tool_texts.doing(name, arguments)
            assert label and len(label) <= 90 and "\n" not in label

    def test_a_large_draft_counts_while_it_is_written(self):
        writing = tool_texts.Writing("kicad_draft")
        pieces = ['{"changes": [{"action": "add_block", "parts": [{"li', 'b_id": "Device:R"}', ', {"lib_id": "Device:C"}', "]}"]
        assert [writing.add(piece) for piece in pieces] == [*["Drafting the change"] * 2, *["Drafting the change, 2 parts so far"] * 2]


    def test_what_makes_the_model_look_again_is_said(self):
        draft = {"changes": ["a"], "new_issues": [], "hard_to_read": ["Texts overlap"] * 4}
        assert tool_texts.outcome("kicad_draft", json.dumps({"data": draft}), False) == "1 change, nothing new in the check, 4 things hard to read"

    @pytest.mark.parametrize("name, data, said", [
        ("schematic_get_nets", {"GND": ["U1:4", "C1:2"]}, "GND, 2 pins"),
        ("schematic_get_nets", {"GND": ["U1:4"], "PGND": ["U2:1"]}, "2 nets"),
        ("pcb_list_tracks", {"nets": []}, "No tracks"),
        ("pcb_nearby", {"place": "C1", "parts": []}, "Nothing near C1"),
        ("pcb_nearby", {"place": "C1", "not_shown": "9 more parts. Use a smaller radius.", "parts": [
            {"reference": f"R{n}", "gap_mm": n / 2} for n in range(1, 6)]}, "R1 0.5 mm, R2 1 mm, R3 1.5 mm and 11 more"),
        ("pcb_free_space", {"near": "C1", "places": [{"mm": 4.53}, {"mm": 6}]}, "2 places, the closest 4.53 mm away"),
        ("pcb_check_decoupling", {"supply_pins": 18, "pins_without_a_close_capacitor": 7}, "7 of 18 supply pins without a close one"),
        ("pcb_check_decoupling", {"supply_pins": 12, "pins_without_a_close_capacitor": 0}, "Every one of 12 supply pins has a close one"),
        ("pcb_score_placement", {"score": 2672.8, "length_mm": 1322.8, "crossings": 27}, "27 crossings, 1323 mm of connections"),
        ("pcb_get_layer_stackup", {"thickness_mm": 1.6, "layers": [{"name": "F.Cu"}, {"name": "dielectric 1"}, {"name": "B.Cu"}]}, "2 copper layers, 1.6 mm"),
        ("kicad_picture", {"shows": "/"}, "The main sheet"),
        ("calculate", {"results": [{"resistance": "604Ω", "current": "1.99mA", "error_percent": 1}]}, "Resistance 604Ω, current 1.99mA"),
        ("calculate", {"results": [{"values": ["10kΩ", "4.99kΩ"], "total": "3.33kΩ"}]}, "Values 10kΩ + 4.99kΩ, total 3.33kΩ"),
        ("design_bom", {"part_count": 48, "cost": {"total": 1142.379}}, "48 parts, $1,142.38"),
        ("part_lookup", {"found": False}, "Not known"),
        ("project_read_memory", {"content": ""}, "No notes yet"),
    ])
    def test_what_a_step_found(self, name, data, said):
        assert tool_texts.outcome(name, json.dumps({"status": "ok", "data": data}), False) == said

    def test_real_answers_can_be_read(self, tmp_path):
        """No lists as Python writes them, and "Done" only where there is nothing to say."""
        shutil.copytree(Path(__file__).parent / "fixtures" / "kicad11", tmp_path / "p")
        shutil.copy(Path(__file__).parent / "fixtures" / "test_symbol_lib.kicad_sym", tmp_path)
        shutil.copy(Path(__file__).parent / "fixtures" / "test_footprint.kicad_mod", tmp_path)
        schematic, board = (str(tmp_path / "p" / f"kicad11.kicad_{kind}") for kind in ("sch", "pcb"))
        part = json.loads(self._answer("schematic_search", path=schematic))["data"][0]["reference"]
        symbols = str(tmp_path / "test_symbol_lib.kicad_sym")
        calls = [
            *((name, {"path": schematic}) for name in (
                "schematic_open", "schematic_search", "schematic_get_nets", "schematic_lint")),
            *((name, {"path": board}) for name in (
                "pcb_open", "pcb_list_nets", "pcb_list_footprints", "pcb_list_tracks", "pcb_list_vias", "pcb_check_decoupling",
                "pcb_get_layer_stackup", "pcb_score_placement")),
            ("pcb_nearby", {"path": board, "place": part}), ("pcb_nearby", {"path": board, "place": part, "radius": 50}),
            ("pcb_free_space", {"path": board, "near": part, "width": 1, "height": 1}),
            ("schematic_get_symbol", {"path": schematic, "reference": part}),
            ("symbol_lib_open", {"path": symbols}),
            ("symbol_lib_get_symbol", {"path": symbols, "name": json.loads(self._answer("symbol_lib_open", path=symbols))["data"]["symbols"][0]}),
            ("footprint_get_details", {"path": str(tmp_path / "test_footprint.kicad_mod")}),
            ("kicad_get_project_info", {"project_path": str(tmp_path / "p" / "kicad11.kicad_pro")}),
            ("project_get_context", {"project_path": str(tmp_path / "p")}), ("project_read_memory", {"project_path": str(tmp_path / "p")}),
            ("calculate", {"kind": "led_resistor", "inputs": {"supply": 3.3, "vf": 2.1, "current": 0.002}}),
        ]
        for name, arguments in calls:
            answer = self._answer(name, **arguments)
            failed = json.loads(answer)["status"] == "error"
            said = tool_texts.outcome(name, answer, failed, arguments)
            assert not failed or name == "pcb_free_space", (name, said)
            assert said != "Done" and not re.search(r"[\[{]['\"{]|^/$", said) and len(said) < 120, (name, said)

    @staticmethod
    def _answer(name, /, **arguments) -> str:
        return json.dumps(asyncio.run(in_process_call(name, arguments)))

    @pytest.mark.parametrize("steps, label", [
        ([], ""),
        ([("schematic_run_erc", "2 errors, 0 warnings", False)], "Going through the result: 2 errors, 0 warnings"),
        ([("web_read", "Done", False)], "Going through the result"),
        ([("pcb_open", "3 nets", False), ("pcb_nearby", "x", False)], "Going through 2 results"),
        ([("kicad_draft", "1 change", False), ("kicad_place", "In the design", False)], "The change is in the design, looking at what is left to do"),
        ([("kicad_place", "You declined: on the left", True)], "Going on with your answer"),
        ([("kicad_draft", "1 change, 2 new findings", False)], "Looking at the draft again: 1 change, 2 new findings"),
        ([("pcb_open", "There is no board", True)], "Looking at what did not work"),
        ([("load_skill", "Read", False)], "Following the instructions"),
    ])
    def test_the_time_after_a_step_has_a_label(self, steps, label):
        assert tool_texts.considering([dict(zip(("name", "result", "is_error"), step)) for step in steps]) == label


class TestStages:
    def test_nobody_listens(self):
        say("Running ERC")

    def test_a_listener_that_fails_stops_no_tool(self):
        with progress_scope(lambda stage: 1 / 0):
            say("Running ERC")

    def test_a_step_has_its_own_clock(self, monkeypatch):
        now = [100.0]
        monkeypatch.setattr("kiassist_utils.runs.time.monotonic", lambda: now[0])
        run = _run()
        first = run.start_tool("order_check", "Checking", {})
        now[0] += 5
        second = run.start_tool("pcb_open", "Reading", {})
        now[0] += 2
        run.finish_tool(second, "{}", "Done", False, 2000)
        run.tell_stage(first, "Running DRC")
        shown = run.snapshot()["tool_history"]
        assert [(step["duration_ms"], step.get("stage")) for step in shown] == [(7000, "Running DRC"), (2000, None)]

    def test_a_stage_ends_with_its_step(self):
        run = _run()
        step = run.start_tool("order_check", "Checking", {})
        run.tell_stage(step, "Running DRC")
        run.finish_tool(step, "{}", "Done", False, 5)
        run.tell_stage(step, "Making the files")  # it was stopped, and its thread goes on for a moment
        assert "stage" not in run.snapshot()["tool_history"][step]

    def test_what_goes_on_in_other_words_keeps_its_clock(self, monkeypatch):
        now = [0.0]
        monkeypatch.setattr("kiassist_utils.runs.time.monotonic", lambda: now[0])
        run = _run()
        run.set_activity("Drafting the change")
        now[0] = 4.0
        run.set_activity("Drafting the change, 2 parts so far", goes_on=True)
        assert run.snapshot()["activity_ms"] == 4000
        run.set_activity("Reading")
        assert run.snapshot()["activity_ms"] == 0

    def test_the_chat_shows_what_a_tool_says(self, api, monkeypatch):  # noqa: F811
        go_on = threading.Event()

        async def execute(name: str, arguments: dict):
            say("Running ERC on the change")
            await asyncio.to_thread(go_on.wait, 5)
            return json.dumps({"status": "ok", "data": {}}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        _use(api, monkeypatch, _Scripted([_call("schematic_get_symbol", path="a.kicad_sch", reference="U3")]))
        stream = api.start_stream_message("look")["stream_id"]
        step = _wait_for(lambda: next((s for s in _shown(api, stream)["tool_history"] if s.get("stage")), None))
        assert (step["label"], step["stage"]) == ("Reading U3 in the schematic", "Running ERC on the change")
        go_on.set()
        assert "stage" not in _wait_done(api, stream)["tool_history"][0]

    def test_the_chat_shows_a_call_while_it_is_written(self, api, monkeypatch):  # noqa: F811
        seen = []

        class Model(_Scripted):
            async def chat_stream(self, messages, tools=None, system_prompt=None):
                if not self.seen:
                    yield AIChunk(calling="kicad_draft")
                    for _ in range(3):
                        yield AIChunk(arguments='{"lib_id": "Device:R"}')
                    seen.append(api._run.activity)
                async for chunk in super().chat_stream(messages, tools, system_prompt):
                    yield chunk

        _use(api, monkeypatch, Model())
        _wait_done(api, api.start_stream_message("draw")["stream_id"])
        assert seen == ["Drafting the change, 3 parts so far"] and api._run.activity is None


class TestAfterAStep:
    """Newer models say nothing for seconds after the answer of a tool."""

    def test_it_is_said_until_the_first_word(self, api, monkeypatch):  # noqa: F811
        seen = []

        class Model(_Scripted):
            async def chat_stream(self, *args, **kwargs):
                if self.seen:
                    seen.append(api._run.activity)
                    yield AIChunk(thinking="Hm.")
                    seen.append(api._run.activity)
                    yield AIChunk(text="All")
                    seen.append(api._run.activity)
                async for chunk in super().chat_stream(*args, **kwargs):
                    yield chunk

        async def execute(name, arguments):
            return json.dumps({"status": "ok", "data": [1, 2]}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        _use(api, monkeypatch, Model([_call("pcb_list_nets", path="/a")]))
        assert _wait_done(api, api.start_stream_message("go")["stream_id"])["error"] is None
        assert seen == ["Going through the result: 2 nets"] * 2 + [None]
