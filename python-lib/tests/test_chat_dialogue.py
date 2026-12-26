"""What the user and the model say to each other while a reply is running."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from pathlib import Path
from typing import Any, Dict

import pytest

from kiassist_utils import chat_tools, main as _main
from kiassist_utils.ai.base import AIImage
from kiassist_utils.call_guard import CallGuard
from kiassist_utils.config_keys import ConfigKeys
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.tool_policy import Access, CallReview
from tests.test_chat_streaming import _Provider, _store, _use, _wait_done, api  # noqa: F401
from tests.test_chat_tools import _add, _approval, _call, _Scripted, _shown, _wait_for, ran  # noqa: F401

#: One white pixel.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
)
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()

STEPS = {"title": "A 3.3 V supply", "steps": ["Add the regulator", "Add its capacitors"]}


def _question(api, stream_id: str) -> Dict[str, Any]:  # noqa: F811
    return _wait_for(lambda: _shown(api, stream_id)["question"])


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
        _wait_done(api, stream)
        assert [entry["text"] for entry in api.window_state()["waiting"]] == ["in short"]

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


    def test_comments_on_the_picture_are_part_of_it(self, api, monkeypatch, ran):  # noqa: F811
        monkeypatch.setattr(drafts, "describe_comments", lambda draft_id, comments: f"{draft_id}: {comments[0]['text']}")
        monkeypatch.setattr("kiassist_utils.main.review", lambda name, arguments: _review(name, _FakeDraft))
        model = _Scripted([_call("kicad_place", draft_id="d1")])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("add it")["stream_id"]
        comment = {"title": "/", "x": 1, "y": 2, "text": "too close"}
        api.respond_to_approval(stream, _approval(api, stream)["id"], "deny", "nearly", [comment])
        _wait_done(api, stream)
        assert "nearly\nd1: too close" in model.results()[0].content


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


class TestQuestions:
    ASKED = {"questions": [
        {"question": "Which supply?", "options": [{"label": "USB"}, "Battery"], "default": "USB"},
        {"question": "Which package?"},
    ]}

    def test_the_answers_go_to_the_model(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("ask_user", **self.ASKED)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        question = _question(api, stream)
        assert question["kind"] == "question"
        assert [option["label"] for option in question["questions"][0]["options"]] == ["USB", "Battery"]
        assert api.answer_question(stream, question["id"], {"answers": ["", "0402"]})["success"]
        done = _wait_done(api, stream)
        assert done["question"] is None and ran == []
        supply, package = json.loads(model.results()[0].content)["answers"]
        assert "USB" in supply["answer"] and "skipped" in supply["answer"]
        assert package["answer"] == "0402"

    def test_closing_the_card_is_an_answer(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("ask_user", **self.ASKED)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        api.answer_question(stream, _question(api, stream)["id"], {"answers": None})
        _wait_done(api, stream)
        assert "leaves this to you" in model.results()[0].content

    def test_stop_ends_the_question(self, api, monkeypatch, ran):  # noqa: F811
        _use(api, monkeypatch, _Scripted([_call("ask_user", **self.ASKED)]))
        stream = api.start_stream_message("go")["stream_id"]
        question = _question(api, stream)
        api.cancel_stream(stream)
        assert _wait_done(api, stream)["question"] is None
        assert not api.answer_question(stream, question["id"], {"answers": ["", ""]})["success"]

    def test_a_question_without_text_goes_back(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("ask_user", questions=[{"options": []}])])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert model.results()[0].is_error


class TestPlans:
    def _agree(self, api, stream: str, **answer: Any) -> None:  # noqa: F811
        api.answer_question(stream, _question(api, stream)["id"], {"decision": "allow", **answer})

    def test_agreed_plan_is_worked_through(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted(
            [_call("propose_plan", **STEPS)],
            [_call("update_plan", "c2", step=1, state="done"), _call("update_plan", "c3", step=2, state="done")],
        )
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        assert _question(api, stream)["plan"]["agreed"] is False
        self._agree(api, stream)
        done = _wait_done(api, stream)
        assert [step["state"] for step in done["plan"]["steps"]] == ["done", "done"]
        assert [step["result"] for step in done["tool_history"][1:]] == ["Step 1 done", "Step 2 done"]
        assert len(model.seen) == 3  # nothing is open, so no reminder

    def test_open_steps_are_brought_up_once(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("propose_plan", **STEPS)], [_call("update_plan", "c2", step=1, state="done")])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        self._agree(api, stream)
        done = _wait_done(api, stream)
        assert len(model.seen) == 4
        assert "2. Add its capacitors" in _texts(model)[-1][1]
        assert [part["text"] for part in done["parts"] if part["type"] == "note"] == ["Not finished: 1 step of the plan open"]

    def test_the_next_message_finds_the_open_plan(self, api, monkeypatch, ran):  # noqa: F811
        _use(api, monkeypatch, _Scripted([_call("propose_plan", **STEPS)]))
        stream = api.start_stream_message("go")["stream_id"]
        self._agree(api, stream)
        _wait_done(api, stream)
        model = _Scripted([_call("update_plan", step=1, state="doing")])
        _use(api, monkeypatch, model)
        done = _wait_done(api, api.start_stream_message("go on")["stream_id"])
        assert done["plan"]["steps"][0]["state"] == "doing"

    def test_wishes_for_the_plan_go_to_the_model(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("propose_plan", **STEPS)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        self._agree(api, stream, decision="deny", reason="a buck converter, not an LDO")
        done = _wait_done(api, stream)
        assert "a buck converter" in model.results()[0].content
        assert done["plan"] is None and len(model.seen) == 2

    def test_step_without_a_plan(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("update_plan", step=1, state="done")])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert model.results()[0].is_error

    def test_one_step_at_a_time(self):
        plan = {**chat_tools.make_plan(STEPS), "agreed": True}
        plan = chat_tools.update_plan(plan, {"step": 1, "state": "doing"})
        plan = chat_tools.update_plan(plan, {"step": 2, "state": "doing"})
        assert [step["state"] for step in plan["steps"]] == ["open", "doing"]


class TestBudget:
    def test_the_limit_can_be_set(self, api):
        assert api.set_step_limit(7)["success"] and api.get_step_limit()["steps"] == 7
        for wrong in (0, 501, "7"):
            assert not api.set_step_limit(wrong)["success"]
        assert api.set_step_limit(None)["success"]
        assert api.get_step_limit()["steps"] == api.get_step_limit()["default"]

    @pytest.fixture
    def long(self, api, monkeypatch, ran):  # noqa: F811
        api._save_config_field(ConfigKeys.STEP_LIMIT, 2)
        model = _Scripted(*[[_call("schematic_open", f"c{i}", path=f"/{i}.kicad_sch")] for i in range(3)])
        _use(api, monkeypatch, model)
        return model

    def test_it_goes_on_when_the_user_agrees(self, api, long, ran):  # noqa: F811
        stream = api.start_stream_message("go")["stream_id"]
        question = _question(api, stream)
        assert (question["kind"], question["steps"], len(ran)) == ("budget", 2, 2)
        api.answer_question(stream, question["id"], {"decision": "allow"})
        _wait_done(api, stream)
        assert len(ran) == 3

    def test_otherwise_it_says_what_is_left(self, api, long, ran):  # noqa: F811
        stream = api.start_stream_message("go")["stream_id"]
        question = _question(api, stream)
        long.rounds.clear()
        api.answer_question(stream, question["id"], {"decision": "deny"})
        done = _wait_done(api, stream)
        assert len(ran) == 2 and done["text"].strip() == "done"
        assert "stop here" in _texts(long)[-1][1]


class TestOpenErrors:
    def test_new_errors_are_brought_up(self, api, monkeypatch, ran):  # noqa: F811
        draft = type("Draft", (), {"new_errors": ["Pin 3 of U1 is not connected"]})
        monkeypatch.setattr(drafts, "errors_left", lambda ids: draft.new_errors if ids == ["d1"] else [])
        monkeypatch.setattr("kiassist_utils.main.review", _always_read)
        model = _Scripted([_call("kicad_place", draft_id="d1")])
        _use(api, monkeypatch, model)
        done = _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert "Pin 3 of U1 is not connected" in _texts(model)[-1][1]
        assert {"type": "note", "text": "Not finished: 1 new ERC error left"} in done["parts"]


class _FakeDraft:
    removes_parts = False

    @staticmethod
    def to_dict() -> Dict[str, Any]:
        return {"draft_id": "d1"}


def _review(name: str, draft: Any = None) -> CallReview:
    return CallReview(name, Access.WRITE if draft else Access.READ, "", (), draft=draft)


def _always_read(name: str, arguments: Dict[str, Any]) -> CallReview:
    return _review(name)


class TestPictures:
    def test_the_model_gets_what_the_user_adds(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted()
        model.sees = True
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("what is this?", images=[PNG_URL])["stream_id"]
        _wait_done(api, stream)
        assert model.seen[0][-1].images[0].data == PNG
        # And again with the next message, from the file.
        _wait_done(api, api.start_stream_message("and there?")["stream_id"])
        assert model.seen[-1][0].images[0].data == PNG
        assert api.get_active_session()["messages"][0]["images"] == [PNG_URL]

    def test_not_for_a_model_that_cannot_see(self, api, monkeypatch, ran):  # noqa: F811
        _use(api, monkeypatch, _Scripted())
        assert "cannot see" in api.start_stream_message("what is this?", images=[PNG_URL])["error"]

    @pytest.mark.parametrize("url", ["data:text/html;base64,AAAA", "https://example.com/a.png", "data:image/png;base64,?"])
    def test_other_files_are_refused(self, api, monkeypatch, ran, url):  # noqa: F811
        model = _Scripted()
        model.sees = True
        _use(api, monkeypatch, model)
        assert not api.start_stream_message("look", images=[url])["success"]

    @pytest.mark.parametrize("sees", [True, False])
    def test_pictures_of_a_tool(self, api, monkeypatch, sees):  # noqa: F811
        async def execute(name, arguments):
            return json.dumps({"status": "ok", "data": {"sheet": "/", "images": [PNG_URL]}}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        model = _Scripted([_call("schematic_open", path="/a.kicad_sch")])
        model.sees = sees
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("look")["stream_id"])
        (result,) = model.results()
        assert "base64" not in result.content
        assert [image.data for image in result.images] == ([PNG] if sees else [])
        assert sees or "cannot see" in result.content

    def test_the_chat_goes_on_while_a_picture_is_made(self, api, monkeypatch, ran):  # noqa: F811
        """Stop and the questions beside the chat need the loop that the reply runs on."""
        threads = []
        plain = _main._pictures_of

        def slow(*args):
            threads.append(threading.current_thread())
            return plain(*args)

        monkeypatch.setattr(_main, "_pictures_of", slow)
        _use(api, monkeypatch, _Scripted([_call("schematic_open", path="/a.kicad_sch")]))
        stream = api.start_stream_message("look")["stream_id"]
        reply = api._run.thread
        _wait_done(api, stream)
        assert len(threads) == 1 and threads[0] is not reply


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


def test_image_url_keeps_the_bytes():
    assert AIImage(PNG).data_url == PNG_URL
