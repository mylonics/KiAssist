"""What the user and the model say to each other while a reply is running."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest

from kiassist_utils.call_guard import CallGuard
from tests.test_chat_streaming import _Provider, _store, _use, _wait_done, api  # noqa: F401
from tests.test_chat_tools import _add, _approval, _call, _Scripted, _shown, ran  # noqa: F401


def _texts(model: _Scripted) -> list[tuple[str, str]]:
    """What the model saw with its last request, without tool results."""
    return [(m.role, m.content) for m in model.seen[-1] if m.role != "tool" and m.content]


class _Gated(_Scripted):
    """Waits before its first answer until the test is ready."""

    def __init__(self, *rounds: Any) -> None:
        super().__init__(*rounds)
        self.open = threading.Event()

    async def chat_stream(self, messages, tools=None, system_prompt=None):
        while not self.open.is_set():
            await asyncio.sleep(0.01)
        async for chunk in super().chat_stream(messages, tools, system_prompt):
            yield chunk


class TestCorrections:
    def test_it_reaches_the_model_with_the_next_results(self, api, monkeypatch, ran):  # noqa: F811
        model = _Gated([_call("schematic_open", path="/a.kicad_sch")])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("add a divider")["stream_id"]
        assert api.correct_stream("use 0402 parts")["success"]
        assert _shown(api, stream)["corrections"][0]["text"] == "use 0402 parts"
        model.open.set()
        done = _wait_done(api, stream)
        assert ran == ["schematic_open"] and not done["cancelled"]
        assert _texts(model)[-1] == ("user", "use 0402 parts")
        assert [part["type"] for part in done["parts"]] == ["tool", "user", "text"]
        assert done["corrections"] == []

    def test_it_reaches_a_model_that_wanted_to_stop(self, api, monkeypatch, ran):  # noqa: F811
        model = _Gated()
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("explain")["stream_id"]
        api.correct_stream("in short")
        model.open.set()
        done = _wait_done(api, stream)
        assert len(model.seen) == 2
        assert _texts(model)[-2:] == [("assistant", "done"), ("user", "in short")]
        assert [part["type"] for part in done["parts"]] == ["text", "user", "text"]

    def test_the_chat_shows_it_inside_the_reply(self, api, monkeypatch, ran):  # noqa: F811
        model = _Gated()
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("explain")["stream_id"]
        api.correct_stream("in short")
        model.open.set()
        _wait_done(api, stream)
        shown = api.get_active_session()["messages"]
        assert [entry["role"] for entry in shown] == ["user", "assistant"]
        assert [part["type"] for part in shown[1]["meta"]["parts"]] == ["text", "user", "text"]
        # The next message comes with everything that was said.
        _use(api, monkeypatch, later := _Scripted())
        _wait_done(api, api.start_stream_message("thanks")["stream_id"])
        assert ("user", "in short") in _texts(later)

    def test_it_can_be_taken_back(self, api, monkeypatch, ran):  # noqa: F811
        model = _Gated()
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("explain")["stream_id"]
        correction = api.correct_stream("in short")["correction_id"]
        assert api.withdraw_correction(correction)["success"]
        model.open.set()
        _wait_done(api, stream)
        assert len(model.seen) == 1
        assert not api.withdraw_correction(correction)["success"]

    def test_a_stopped_reply_gives_it_back(self, api, monkeypatch, ran):  # noqa: F811
        model = _Gated()
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("explain")["stream_id"]
        api.correct_stream("in short")
        api.cancel_stream(stream)
        assert _wait_done(api, stream)["corrections"][0]["text"] == "in short"

    def test_too_late_for_a_finished_reply(self, api, monkeypatch, ran):  # noqa: F811
        assert api.correct_stream("hello")["code"] == "finished"
        _use(api, monkeypatch, _Scripted())
        _wait_done(api, api.start_stream_message("explain")["stream_id"])
        assert api.correct_stream("in short")["code"] == "finished"


class TestReasons:
    def test_the_model_gets_the_reason(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_add(api)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("add it")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "deny", "use the LM393 ")
        _wait_done(api, stream)
        (result,) = model.results()
        assert result.is_error and "use the LM393" in result.content


class TestRepeats:
    @pytest.fixture
    def failing(self, api, monkeypatch):  # noqa: F811
        calls = []

        async def execute(name, arguments):
            calls.append(name)
            return "KiCad is not running", True

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        return calls

    def test_the_third_identical_failure_is_not_run(self, api, monkeypatch, failing):  # noqa: F811
        same = [[_call("schematic_open", f"c{i}", path="/a.kicad_sch")] for i in range(4)]
        model = _Scripted(*same)
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert len(failing) == 2
        assert "Not run" in model.results()[-1].content and "KiCad is not running" in model.results()[-1].content

    def test_other_arguments_are_run(self, api, monkeypatch, failing):  # noqa: F811
        model = _Scripted(*[[_call("schematic_open", f"c{i}", path=f"/{i}.kicad_sch")] for i in range(4)])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert len(failing) == 4

    def test_a_placed_draft_makes_calls_possible_again(self):
        guard = CallGuard()
        for _ in range(2):
            guard.record("pcb_run_drc", {"path": "a"}, "no board", True)
        assert guard.refusal("pcb_run_drc", {"path": "a"})
        guard.record("kicad_place", {"draft_id": "d"}, "{}", False)
        assert guard.refusal("pcb_run_drc", {"path": "a"}) is None


class TestChangedDesign:
    def test_the_model_is_told(self, api, monkeypatch, ran):  # noqa: F811
        sheet = Path(api._current_project_path) / "a.kicad_sch"
        now = {str(sheet): "1"}
        monkeypatch.setattr(api, "_design_files", lambda: list(now))
        monkeypatch.setattr("kiassist_utils.main.fingerprint", lambda path: now[path])
        _use(api, monkeypatch, _Scripted([_call("schematic_open", path=str(sheet))]))
        _wait_done(api, api.start_stream_message("read it")["stream_id"])

        _use(api, monkeypatch, model := _Scripted())
        _wait_done(api, api.start_stream_message("same")["stream_id"])
        assert _texts(model)[-1] == ("user", "same")
        now[str(sheet)] = "2"
        _wait_done(api, api.start_stream_message("changed")["stream_id"])
        assert "a.kicad_sch changed" in _texts(model)[-1][1]
        # The user does not see the note as a text of their own.
        assert api.get_active_session()["messages"][-2]["content"] == "changed"
