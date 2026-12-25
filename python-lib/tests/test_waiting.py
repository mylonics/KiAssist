"""Messages that wait, replies and their project, and calling the user back."""

from __future__ import annotations

import threading
import time

import pytest

from kiassist_utils import attention, waiting_api
from kiassist_utils.ai.base import AIProviderError
from kiassist_utils.attention import Attention
from kiassist_utils.config_keys import ConfigKeys
from kiassist_utils.config_store import update_config
from kiassist_utils.events import EventHub
from kiassist_utils.runs import Run

from .test_chat_streaming import _Provider, _store, _use, _wait_done, api  # noqa: F401 - a fixture


def _until(condition, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if result := condition():
            return result
        time.sleep(0.02)
    raise AssertionError("it did not happen")


def _asked(api, session_id=None):  # noqa: F811
    """What the user asked in a chat, as the model has it."""
    messages = _store(api).load_session(session_id or api.current_session_id)
    return [message.content for message in messages if message.role == "user"]


@pytest.fixture
def running(api, monkeypatch):  # noqa: F811
    """A reply that goes on until its gate is opened."""
    gate = threading.Event()
    _use(api, monkeypatch, _Provider("fine", gate=gate))
    start = api.start_stream_message("first")
    yield start, gate
    gate.set()


class _Failing(_Provider):
    def __init__(self, error):
        super().__init__()
        self.error = error

    async def chat_stream(self, *args, **kwargs):
        raise self.error
        yield  # pragma: no cover


class TestWaiting:
    def test_it_is_sent_after_the_reply_although_no_window_is_there(self, api, running):  # noqa: F811
        start, gate = running
        assert api.send_later({"text": "second"})["success"]
        assert [entry["text"] for entry in api.window_state()["waiting"]] == ["second"]
        gate.set()
        _until(lambda: _asked(api) == ["first", "second"] and api._run.done)
        assert api.window_state()["waiting"] == [] and api.current_session_id == start["session_id"]

    def test_without_a_reply_it_is_sent_at_once(self, api, monkeypatch):  # noqa: F811
        _use(api, monkeypatch, _Provider("ok"))
        assert api.send_later({"text": "now"})["stream_id"]
        _wait_done(api)
        assert _asked(api) == ["now"]

    def test_a_request_from_a_button_gets_its_own_chat_once(self, api, running):  # noqa: F811
        start, gate = running
        for _ in range(2):
            api.send_later({"text": "ERC says …", "shown": "Fix as a draft", "apart": True})
        assert len(api.window_state()["waiting"]) == 1
        gate.set()
        _until(lambda: api.current_session_id != start["session_id"] and _asked(api) == ["ERC says …"])
        assert _asked(api, start["session_id"]) == ["first"]

    def test_the_selection_and_the_pictures_go_along(self, api, running):  # noqa: F811
        _start, gate = running
        selected = {"file": "/p/a.kicad_sch", "sheet": "/", "kind": "schematic", "count": 1, "items": [
            {"kind": "symbol", "id": "1", "reference": "C11", "value": "100nF"}]}
        api.send_later({"text": "why this?", "selection": selected})
        gate.set()
        _until(lambda: "C11" in _asked(api)[-1])

    def test_a_stop_leaves_it_to_the_user(self, api, running):  # noqa: F811
        start, _gate = running
        api.send_later({"text": "second"})
        api.send_later({"text": "third", "apart": True})
        api.correct_stream("not heard any more")
        api.cancel_stream(start["stream_id"])
        assert _wait_done(api)["corrections"] == []
        time.sleep(0.1)
        waiting = api.window_state()["waiting"]
        assert [entry["text"] for entry in waiting] == ["second", "third", "not heard any more"]
        assert _asked(api) == ["first"]
        assert api.drop_waiting(waiting[0]["id"])["success"] and not api.drop_waiting(waiting[0]["id"])["success"]

    def test_after_a_stop_a_request_apart_goes_on(self, api, running):  # noqa: F811
        start, gate = running
        api.send_later({"text": "third", "apart": True})
        api.cancel_stream(start["stream_id"])
        _until(lambda: api.current_session_id != start["session_id"])
        gate.set()
        _until(lambda: _asked(api) == ["third"])

    def test_steering_comes_before_what_waits(self, api, running):  # noqa: F811
        _start, gate = running
        api.send_later({"text": "second"})

        steered = api.steer_stream("rather this")
        assert steered["success"]
        gate.set()
        _until(lambda: _asked(api) == ["first", "rather this", "second"])

    def test_an_error_holds_everything(self, api, monkeypatch):  # noqa: F811
        gate = threading.Event()

        class Breaks(_Provider):
            async def chat_stream(self, *args, **kwargs):
                while not gate.is_set():
                    time.sleep(0.01)
                raise RuntimeError("quota exceeded")
                yield  # pragma: no cover

        _use(api, monkeypatch, Breaks())
        api.start_stream_message("first")
        api.send_later({"text": "second"})
        gate.set()
        _wait_done(api)
        time.sleep(0.1)
        [entry] = api.window_state()["waiting"]
        # It can be sent by hand, and says why that does not work.
        monkeypatch.setattr(api, "_get_or_create_provider", lambda model=None: None)
        assert not api.send_waiting(entry["id"])["success"]
        [entry] = api.window_state()["waiting"]
        assert "No AI provider" in entry["problem"]
        monkeypatch.undo()
        _use(api, monkeypatch, _Provider("ok"))
        assert api.send_waiting(entry["id"])["success"]
        _until(lambda: _asked(api) == ["first", "second"])

    def test_it_is_sent_when_its_time_has_come(self, api, monkeypatch):  # noqa: F811
        _use(api, monkeypatch, _Provider("ok"))
        monkeypatch.setattr(waiting_api, "_LOOK_AT_MOST_EVERY", 0.05)
        api.send_later({"text": "go on"}, time.time() + 0.3)
        assert api._run is None and api.window_state()["waiting"][0]["at"]
        _until(lambda: api._run and _asked(api) == ["go on"])
        assert api.window_state()["waiting"] == []

    def test_a_late_time_does_not_interrupt(self, api, running, monkeypatch):  # noqa: F811
        _start, gate = running
        monkeypatch.setattr(waiting_api, "_LOOK_AT_MOST_EVERY", 0.05)
        api.send_later({"text": "go on"}, time.time() - 1)
        time.sleep(0.2)
        assert _asked(api) == ["first"] and len(api.window_state()["waiting"]) == 1
        gate.set()
        _until(lambda: _asked(api) == ["first", "go on"])

    def test_nothing_is_sent_after_the_end(self, api, running):  # noqa: F811
        api.send_later({"text": "second"})
        api.shutdown()
        assert api._clock is None and _asked(api) == ["first"]


class TestProject:
    @pytest.fixture
    def other(self, tmp_path):
        (tmp_path / "other").mkdir()
        return str(tmp_path / "other")

    def test_a_reply_keeps_its_project(self, api, running, other):  # noqa: F811
        """Otherwise it would change files of the one that is opened."""
        start, gate = running
        mine = api._current_project_path
        refused = api.set_project_path(other)
        assert refused["code"] == "busy" and api._current_project_path == mine
        assert api.window_state()["run"]["stream_id"] == start["stream_id"]
        gate.set()
        _wait_done(api)
        assert api.set_project_path(other)["changed"]

    def test_it_can_be_stopped_for_another_one(self, api, running, other):  # noqa: F811
        start, _gate = running
        mine = api._current_project_path
        api.send_later({"text": "second"})
        assert api.set_project_path(other, True)["changed"]
        assert api._run.stream_id == start["stream_id"] and api._run.cancelled
        assert api.window_state()["waiting"] == []
        # What waited belongs to the project, and is there again with it.
        api.set_project_path(mine)
        assert [entry["text"] for entry in api.window_state()["waiting"]] == ["second"]


class TestLimit:
    def test_the_chat_knows_when_it_is_over(self, api, monkeypatch):  # noqa: F811
        problem = AIProviderError("You've hit your limit")
        problem.resets_at = 2_000_000_000
        _use(api, monkeypatch, _Failing(problem))
        assert _wait_done(api, api.start_stream_message("hi")["stream_id"])["resets_at"] == 2_000_000_000
        assert api.get_active_session()["messages"][-1]["meta"]["resets_at"] == 2_000_000_000


def test_the_time_a_reply_waits_for_the_user_is_not_work():
    run = Run(EventHub(), "p", "m")
    run.ask({"id": "a"})
    time.sleep(0.2)
    assert run.worked_ms < 100
    run.answer("a", {"decision": "allow"})
    time.sleep(0.05)
    run.finish()
    worked = run.worked_ms
    time.sleep(0.05)
    assert 40 <= worked < 150 and run.worked_ms == worked
    assert run.snapshot()["worked_ms"] == worked


class TestAttention:
    @pytest.fixture
    def calls(self, monkeypatch):
        monkeypatch.setattr(attention, "_PATIENCE", 0.05)
        events, calls = EventHub(), []
        calls_from = type("Calls", (), {"events": events, "looking": False, "made": calls})
        calls_from.attention = Attention(
            events, lambda: "sensor-board", lambda: calls_from.looking, lambda title, text: calls.append((title, text)),
        )
        run = Run(events, "p", "m", user_text="Add a buck converter")
        calls_from.run = run
        run.started()
        return calls_from

    def test_a_change_that_waits(self, calls):
        calls.run.ask({"id": "a"})
        _until(lambda: calls.made)
        assert calls.made == [("A change waits for your answer", "sensor-board: Add a buck converter")]

    @pytest.mark.parametrize("kind, title", [
        ("question", "The assistant has a question"), ("plan", "A plan waits for your answer"),
        ("budget", "The assistant asks if it should go on"),
    ])
    def test_a_question(self, calls, kind, title):
        calls.run.ask_question({"id": "q", "kind": kind})
        assert _until(lambda: calls.made)[0][0] == title

    def test_not_while_the_user_looks_or_has_answered(self, calls):
        calls.looking = True
        calls.run.ask({"id": "a"})
        time.sleep(0.1)
        calls.looking = False
        calls.run.ask({"id": "b"})
        calls.run.answer("b", {})
        time.sleep(0.1)
        assert calls.made == []

    def test_a_question_beside_the_reply_changes_nothing(self, calls, monkeypatch):
        monkeypatch.setattr(attention, "_LONG_MS", 0)
        calls.run.ask({"id": "a"})
        side = Run(calls.events, "p", "m", user_text="What is R1 for?")
        side.side = True
        side.started()
        side.finish()
        _until(lambda: calls.made)
        time.sleep(0.1)
        assert calls.made == [("A change waits for your answer", "sensor-board: Add a buck converter")]

    def test_another_chat_can_be_opened(self, calls):
        calls.run.ask({"id": "a"})
        calls.attention._follow({"type": "session", "session_id": "other", "run": None, "elsewhere": calls.run.snapshot(), "side": None})
        _until(lambda: calls.made)

    def test_it_can_be_turned_off(self, calls):
        assert calls.attention.wanted
        update_config({ConfigKeys.CALL_BACK: False})
        calls.run.ask({"id": "a"})
        time.sleep(0.1)
        assert calls.made == []

    def test_only_long_replies_are_worth_it(self, calls, monkeypatch):
        calls.run.finish()
        time.sleep(0.1)
        assert calls.made == []
        monkeypatch.setattr(attention, "_LONG_MS", 0)
        for error in (None, "broken"):
            run = Run(calls.events, "p", "m", user_text="Route it")
            run.started()
            run.error = error
            run.finish()
            _until(lambda: len(calls.made) == (2 if error else 1))
        assert [title for title, _ in calls.made] == ["The reply is finished", "The reply stopped with a problem"]

    def test_not_when_another_reply_follows(self, calls, monkeypatch):
        monkeypatch.setattr(attention, "_LONG_MS", 0)
        calls.run.finish()
        Run(calls.events, "p", "m", user_text="next").started()
        time.sleep(0.1)
        assert calls.made == []

    def test_a_long_check(self, calls, monkeypatch):
        monkeypatch.setattr(attention, "_LONG_MS", 0)
        for running, finished in ((True, False), (True, False), (False, True), (False, True)):
            calls.events.publish("review", review={"running": running, "finished": finished})
        _until(lambda: calls.made)
        time.sleep(0.1)
        assert calls.made == [("The check of the design is finished", "sensor-board")]
