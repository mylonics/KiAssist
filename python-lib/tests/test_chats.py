"""The list of chats, their names, several chats at once, and a question beside a running reply."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from kiassist_utils import chats_api
from kiassist_utils.ai.base import AIChunk, AIImage, AIMessage, AIResponse, AIToolCall, AIToolResult
from kiassist_utils.chats_api import ONLY_READS, _clean_title, may_run_beside, told_beside
from kiassist_utils.context.history import ConversationStore

from .test_chat_streaming import _Provider, _store, _use, _wait_done, api  # noqa: F401 - a fixture
from .test_waiting import _asked, _until, running  # noqa: F401 - a fixture

LONG = "The buck converter for 3.3 V gets warm. Look at U2 and its inductor and say what you would change first."


class _Chatty(_Provider):
    """Uses tools: a list of rounds, each with its text and its calls.  Remembers what it was sent.

    The gate holds up a round without calls.
    """

    def __init__(self, *rounds, gate=None, title="Warm buck converter"):
        super().__init__(gate=gate)
        self.rounds, self.title = list(rounds), title
        self.sent, self.titles = [], []

    def supports_tool_calling(self):
        return True

    def chat(self, messages, tools=None, system_prompt=None):
        self.titles.append(messages[-1].content)
        return AIResponse(content=self.title)

    async def chat_stream(self, messages, tools=None, system_prompt=None):
        self.sent.append((list(messages), tools, system_prompt))
        text, calls = self.rounds.pop(0) if self.rounds else ("done", [])
        yield AIChunk(text=text)
        if self.gate is not None and not calls:
            while not self.gate.is_set():
                await asyncio.sleep(0.02)
        yield AIChunk(is_final=True, tool_calls=[AIToolCall(f"{name}-{len(self.sent)}", name, args) for name, args in calls])


class TestList:
    @pytest.fixture
    def store(self, tmp_path):
        store = ConversationStore(tmp_path)
        for sid, asked, answered, meta in (
            ("a", "Is U1 the right regulator?", "Yes, the LDO gives 3.3 V at up to one Ampere, which is enough.", {}),
            ("b", "Draw a crystal\nfor the MCU", "", {"error": "quota exceeded"}),
            ("c", "Explain this", "The board mea", {"cancelled": True}),
        ):
            store.append(sid, AIMessage("user", f"{asked}\n\n[selected: R99]"), meta={"display_text": asked})
            store.append(sid, AIMessage("tool", tool_results=[AIToolResult("1", "secretword")]))
            store.append(sid, AIMessage("assistant", answered), meta=meta)
        return store

    def test_states(self, store):
        assert [(one["title"], one["ended"], one["named"]) for one in store.list_sessions()] == [
            ("Is U1 the right regulator?", "", False), ("Draw a crystal\nfor the MCU", "failed", False), ("Explain this", "stopped", False)]
        store.append("b", AIMessage("user", "again"))
        assert store.list_sessions()[1]["ended"] == ""

    def test_search(self, store):
        def found(words):
            return [(one["session_id"], one["found"]) for one in store.list_sessions(words)]

        assert found("REGULATOR u1") == [("a", "")]
        assert found("ampere") == [("a", "…the LDO gives 3.3 V at up to one Ampere, which is enough.")]
        assert found("u1 ampere")[0][0] == "a" and found("u1 crystal") == []
        # What only the model got is not what the user looks for.
        assert found("secretword") == found("R99") == []
        store.set_title("c", "Tour of the board")
        assert found("tour measures") == [] and found("tour explain") == [("c", "Explain this")]

    def test_names(self, store):
        assert store.set_title("a", "Regulator", by_user=False)
        assert store.list_sessions()[0]["title"] == "Regulator" and store.list_sessions()[0]["named"]
        store.set_title("a", "My regulator")
        assert not store.set_title("a", "Regulator", by_user=False)
        store.set_title("a", "")
        assert store.list_sessions()[0]["title"] == "Is U1 the right regulator?"

    def test_a_deleted_chat_leaves_nothing(self, store, tmp_path):
        store.set_title("a", "One")
        store.set_title("b", "Two")
        store.append("a", AIMessage("user", "this", images=[AIImage(b"picture", "image/png")]))
        store.delete_session("a")
        assert [one["title"] for one in store.list_sessions()] == ["Two", "Explain this"]
        assert store._titles() == {"b": "Two"} and not list((tmp_path / ".kiassist" / "images").iterdir())

    def test_a_broken_file_of_names(self, store, tmp_path):
        (tmp_path / ".kiassist" / "titles.json").write_text("[1")
        assert len(store.list_sessions()) == 3
        store.set_title("a", "Fine")
        assert store.list_sessions()[0]["title"] == "Fine"


class TestChats:
    def test_rename_and_delete(self, api, monkeypatch):  # noqa: F811
        _use(api, monkeypatch, _Provider("ok"))
        api.start_stream_message("first")
        _wait_done(api)
        chat = api.current_session_id
        told = []
        api.events.subscribe(lambda event: told.append(event["type"]), dict)
        assert api.rename_chat(chat, "  The  first one ")["success"]
        assert api.get_sessions()["sessions"][0]["title"] == "The first one"
        api.send_later({"text": "later"}, time.time() + 900)
        assert api.delete_chat(chat)["success"]
        assert api.get_sessions()["sessions"] == [] and api.window_state()["waiting"] == []
        assert api.current_session_id != chat and api.get_active_session()["messages"] == []
        assert told.count("chats") == 2 and "session" in told

    def test_a_chat_with_a_reply_stays(self, api, running):  # noqa: F811
        start, gate = running
        assert api.delete_chat(start["session_id"])["code"] == "busy"
        gate.set()
        _wait_done(api)
        assert api.delete_chat(start["session_id"])["success"]

    def test_another_chat_can_be_read_while_a_reply_runs(self, api, running):  # noqa: F811
        start, gate = running
        api.new_chat_session()
        state = api.window_state()
        assert state["run"] is None and state["elsewhere"]["stream_id"] == start["stream_id"]
        seen = []
        api.events.subscribe(lambda event: seen.append(event) if event["type"] == "session" else None, dict)
        api.resume_session(start["session_id"])
        assert seen[-1]["run"]["stream_id"] == start["stream_id"] and seen[-1]["elsewhere"] is None
        gate.set()
        _wait_done(api)
        api.new_chat_session()
        assert api.window_state()["elsewhere"] is None

    def test_a_message_waits_for_the_reply_in_another_chat(self, api, running):  # noqa: F811
        start, gate = running
        api.new_chat_session()
        other = api.current_session_id
        assert api.start_stream_message("now")["code"] == "busy"
        api.send_later({"text": "second"})
        third = api._get_session_store().new_session()
        api._show_session(third)
        gate.set()
        _until(lambda: _asked(api, other) == ["second"] and api._run.done)
        # The user goes on reading where they are.
        assert api.current_session_id == third and _asked(api, start["session_id"]) == ["first"]

    def test_what_a_stop_left_behind_waits_for_the_user(self, api, running):  # noqa: F811
        start, gate = running
        api.send_later({"text": "second"})
        api.cancel_stream(start["stream_id"])
        _wait_done(api)
        api.new_chat_session()
        gate.set()
        api.start_stream_message("something else")
        _wait_done(api)
        time.sleep(0.1)
        assert _asked(api) == ["something else"] and [entry["text"] for entry in api.window_state()["waiting"]] == ["second"]


class TestTitles:
    @pytest.mark.parametrize("written, title", [
        ("Warm buck converter", "Warm buck converter"), ('"Warm buck converter."\n\nBecause …', "Warm buck converter"),
        ("<think>What is it?\nHm.</think>\nTitle: **Warm buck**", "Warm buck"), ("## Wärme am Wandler", "Wärme am Wandler"),
        ("", ""), ("I cannot write a title for this chat as I do not know anything about the circuit that you mean.", ""),
    ])
    def test_only_a_title_is_one(self, written, title):
        assert _clean_title(written) == title

    @pytest.fixture
    def named(self, api, monkeypatch):  # noqa: F811
        """Say something and return the title that the chat gets."""
        def say(text, provider):
            _use(api, monkeypatch, provider)
            api.start_stream_message(text)
            _wait_done(api)
            time.sleep(0.15)
            return api.get_sessions()["sessions"][0]["title"]
        return say

    def test_a_long_message_gets_one(self, api, named):  # noqa: F811
        provider = _Chatty()
        assert named(LONG, provider) == "Warm buck converter"
        assert LONG in provider.titles[0]
        assert named("and now?", provider) == "Warm buck converter" and len(provider.titles) == 1

    def test_a_short_message_is_one(self, named):
        provider = _Chatty()
        assert named("Explain this schematic", provider) == "Explain this schematic" and not provider.titles

    def test_nothing_leaves_a_computer_that_answers_itself(self, api, monkeypatch):  # noqa: F811
        monkeypatch.setattr(api, "_for_titles", lambda: pytest.fail("a model was asked"))
        monkeypatch.setattr(api, "_get_or_create_provider", lambda model=None: _Provider("ok"))
        api.current_provider_name = "local"
        api.start_stream_message(LONG)
        _wait_done(api)
        assert not api._naming

    def test_the_model_for_small_tasks_does_it(self, api, named, monkeypatch):  # noqa: F811
        small, large = _Chatty(title="From the small one"), _Chatty()
        monkeypatch.setattr(api, "secondary_provider_name", "openai")
        monkeypatch.setattr(api, "_get_or_create_secondary_provider", lambda: small)
        assert named(LONG, large) == "From the small one" and not large.titles

    def test_a_model_without_an_answer(self, named):
        class Broken(_Chatty):
            def chat(self, *args, **more):
                raise RuntimeError("quota")
        assert named(LONG, Broken()) == LONG[:79] + "…"


@pytest.fixture
def beside(api, monkeypatch):  # noqa: F811
    """A reply that has run a tool and writes now, and who answers beside it."""
    gate = threading.Event()
    main = _Chatty(("I look it up.", [("load_skill", {"name": "check-design"})]), ("The inductor", []), gate=gate)
    side = _Chatty(("It is L1.", []))
    monkeypatch.setattr(api, "_get_or_create_provider", lambda model=None: main)
    monkeypatch.setattr(api, "_create_provider", lambda name, model: side)
    start = api.start_stream_message("first")
    _until(lambda: api._run.done or api._run.text.endswith("The inductor"))
    assert not api._run.done
    yield start, gate, side
    gate.set()


def _answered(api):  # noqa: F811
    return _until(lambda: api._side.done and api._side.snapshot())


class TestBeside:
    def test_it_knows_the_chat_and_the_reply_goes_on(self, api, beside):  # noqa: F811
        start, gate, side = beside
        assert api.ask_side("which one is it?")["stream_id"] != start["stream_id"]
        answer = _answered(api)
        assert (answer["text"], answer["side"], answer["error"]) == ("It is L1.", True, None)
        [(messages, tools, instructions)] = side.sent
        assert [message.role for message in messages] == ["user", "assistant", "tool", "assistant", "user"]
        assert messages[3].content == "The inductor" and messages[-1].content.endswith("which one is it?")
        # The same request as that of the reply, so the provider has read most of it already.
        assert instructions == api._run.instructions == "system" and tools
        assert not api._run.done and api._run.text.endswith("The inductor")
        gate.set()
        assert _wait_done(api)["error"] is None

    def test_it_stays_in_the_chat_and_is_told_later(self, api, beside):  # noqa: F811
        _start, gate, side = beside
        api.ask_side("which one is it?")
        _answered(api)
        gate.set()
        _wait_done(api)
        [saved] = [one for one in api.get_active_session()["messages"] if "beside" in one["meta"]]
        assert (saved["meta"]["beside"], saved["content"], saved["ui_only"]) == ("which one is it?", "It is L1.", True)
        store = _store(api)
        assert "It is L1." not in str(api._build_conversation_messages(store, api.current_session_id))
        api.start_stream_message("then change it")
        _wait_done(api)
        asked = _asked(api)[-1]
        assert asked.startswith("then change it") and "The user asked: which one is it?\nYou answered: It is L1." in asked
        api.start_stream_message("thanks")
        _wait_done(api)
        assert "It is L1." not in _asked(api)[-1]
        assert store.list_sessions()[0]["question_count"] == 3 and store.list_sessions("L1.")[0]["found"] == "It is L1."

    def test_a_second_question_knows_the_first(self, api, beside):  # noqa: F811
        *_, side = beside
        for question in ("which one is it?", "and its value?"):
            assert api.ask_side(question)["success"]
            _answered(api)
        assert "You answered: It is L1." in side.sent[1][0][-1].content

    def test_one_at_a_time(self, api, beside):  # noqa: F811
        *_, side = beside
        side.gate = threading.Event()
        assert api.ask_side("one")["success"]
        assert api.ask_side("two")["code"] == "busy"
        assert api.window_state()["side"]["user_text"] == "one"
        assert api.delete_chat(api.current_session_id)["code"] == "busy"
        api.stop_side()
        assert _answered(api)["cancelled"] and not api._run.done
        assert api.window_state()["side"] is None

    def test_it_changes_nothing(self, api, beside, monkeypatch):  # noqa: F811
        *_, side = beside
        ran = []

        async def tool(name, arguments):
            ran.append(name)
            return "{}", False
        monkeypatch.setattr(api, "_execute_mcp_tool", tool)
        api._allow_edits(api.current_session_id, True)
        side.rounds = [("", [("kicad_draft", {}), ("schematic_open", {"path": "a"}), ("ask_user", {"questions": []}),
                             ("footprint_create", {"name": "x"}), ("update_plan", {})]), ("It is L1.", [])]
        api.ask_side("make it larger")
        assert _answered(api)["text"].endswith("It is L1.")
        assert ran == ["schematic_open"]
        results = side.sent[1][0][-1].tool_results
        assert [result.content == ONLY_READS for result in results] == [True, False, True, True, True]
        assert api._run.approval is None and api._run.question is None

    def test_it_comes_to_an_end(self, api, beside, monkeypatch):  # noqa: F811
        *_, side = beside
        monkeypatch.setattr("kiassist_utils.main.SIDE_STEPS", 2)
        side.rounds = [("", [("load_skill", {"name": str(number)})]) for number in range(9)]
        api.ask_side("read everything")
        assert _answered(api)["question"] is None and len(side.sent) == 3
        assert side.sent[-1][0][-1].content == chats_api.ENOUGH

    def test_an_error_is_shown(self, api, beside, monkeypatch):  # noqa: F811
        def none(name, model):
            raise RuntimeError("no key")
        monkeypatch.setattr(api, "_create_provider", none)
        api.ask_side("which?")
        assert _answered(api)["error"] == "no key" and not api._run.done

    def test_without_a_reply_it_is_a_message(self, api):  # noqa: F811
        assert api.ask_side("which?")["code"] == "finished"

    def test_which_tools(self, tmp_path):
        private = tmp_path / "private.pdf"
        private.write_bytes(b"%PDF")
        tmp_path = tmp_path / "project"
        tmp_path.mkdir()

        def may(name, allowed=(), **arguments):
            return may_run_beside(AIToolCall("1", name, arguments), allowed, tmp_path)

        assert may("design_check") and may("datasheet_read", source="https://www.ti.com/a.pdf")
        assert not may("kicad_place", draft_id="1") and not may("kicad_draft") and not may("kicad_show")
        assert not may("unheard_of") and not may("datasheet_read", source=str(private))
        site = {"source": "https://somewhere.example/a.pdf", "unknown_site": True}
        from kiassist_utils.tool_policy import review
        assert not may("datasheet_read", **site) and may("datasheet_read", (review("datasheet_read", site).summary,), **site)

    def test_a_correction_does_not_hide_an_answer(self):
        beside = {"role": "assistant", "content": "L1", "meta": {"beside": "which?"}}
        user = {"role": "user", "content": "x"}
        assert "You answered: L1" in told_beside([user, beside, {**user, "meta": {"inline": True}}])
        assert told_beside([beside, user]) == ""
