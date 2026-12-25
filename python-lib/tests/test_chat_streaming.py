"""Chat workflow tests: stream lifecycle, steer/cancel, history rewind,
session hydration, provider selection and project identity."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from typing import Dict
from unittest.mock import MagicMock

import pytest

import kiassist_utils
from kiassist_utils.ai.base import AIChunk, AIMessage, AIResponse, AIToolCall, AIToolResult
from kiassist_utils.context.history import ConversationStore

kiassist_utils.KiAssistAPI  # noqa: B018 - trigger lazy import
_main = sys.modules["kiassist_utils.main"]
KiAssistAPI = _main.KiAssistAPI


class _Provider:
    """Scriptable fake provider."""

    hides_deferred_tools = False
    fixed_tools = False
    sees = False

    def __init__(self, text="alpha beta gamma", delay=0.0, thinking="", tool_calls=None, gate=None):
        self.text = text
        self.delay = delay
        self.thinking = thinking
        self.tool_calls = tool_calls
        self.gate = gate  # threading.Event the stream waits on before the first chunk
        self.calls = 0

    def get_context_window(self):
        return 100_000

    def supports_tool_calling(self):
        return False

    def supports_images(self):
        return self.sees

    def chat(self, messages, tools=None, system_prompt=None):
        return AIResponse(content=self.text)

    async def chat_stream(self, messages, tools=None, system_prompt=None):
        self.calls += 1
        if self.gate is not None:
            while not self.gate.is_set():
                await asyncio.sleep(0.02)
        if self.thinking:
            yield AIChunk(thinking=self.thinking)
        for word in self.text.split():
            if self.delay:
                await asyncio.sleep(self.delay)
            yield AIChunk(text=word + " ")
        yield AIChunk(is_final=True, tool_calls=self.tool_calls or [], usage={"input_tokens": 3})


@pytest.fixture
def api(tmp_path, monkeypatch):
    keys: Dict[str, str] = {"gemini": "AIzaFake"}
    store = MagicMock()
    store.has_api_key.side_effect = lambda p=None: (p or "gemini") in keys
    store.get_api_key.side_effect = lambda p=None: keys.get(p or "gemini")
    monkeypatch.setattr(_main, "ApiKeyStore", lambda: store)
    recent = MagicMock()
    recent.get_recent_projects.return_value = []
    monkeypatch.setattr(_main, "RecentProjectsStore", lambda: recent)
    from kiassist_utils.importer.library_index import LibraryIndex
    monkeypatch.setattr(LibraryIndex, "build_async", lambda self: None)
    monkeypatch.setattr(LibraryIndex, "rebuild_async", lambda self: None)
    monkeypatch.setattr(KiAssistAPI, "get_local_models", lambda self: {"success": False, "models": []})
    monkeypatch.setattr(KiAssistAPI, "_build_system_prompt", lambda self: "system")
    project = tmp_path / "proj"
    project.mkdir()
    instance = KiAssistAPI()
    instance._current_project_path = str(project)
    instance.current_provider_name = "gemini"
    instance.current_model = "gemini-helium"
    yield instance
    instance.shutdown()


def _use(api, monkeypatch, provider):
    monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: provider)
    api.current_provider = None


def _wait_done(api, stream_id=None, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if (run := api._run) and run.done and stream_id in (None, run.stream_id):
            return run.snapshot()
        time.sleep(0.02)
    raise AssertionError("stream did not finish")


def _store(api):
    return ConversationStore(api._current_project_path)


class TestStreamLifecycle:
    def test_reply_and_reasoning(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("one two three", thinking="hmm"))
        start = api.start_stream_message("hi")
        run = _wait_done(api, start["stream_id"])
        assert run["text"] == "one two three "
        assert run["thinking"] == "hmm"

    def test_windows_follow_a_reply_from_any_point(self, api, monkeypatch):
        gate = threading.Event()
        _use(api, monkeypatch, _Provider("one two three", thinking="hmm", gate=gate))
        early, late = [], []
        state, _ = api.events.subscribe(early.append, api.window_state)
        assert state["run"] is None
        start = api.start_stream_message("hi")
        joined, stop = api.events.subscribe(late.append, api.window_state)
        assert joined["run"]["stream_id"] == start["stream_id"] and joined["run"]["user_text"] == "hi"
        gate.set()
        _wait_done(api, start["stream_id"])
        assert early[0]["type"] == "run_started" and early[-1]["type"] == "run_finished"
        for events in (early, late):
            assert "".join(e["text"] for e in events if e["type"] == "text") == "one two three "
            assert events[-1]["run"]["done"] and events[-1]["run"]["assistant_message_id"]
        stop()
        count = len(late)
        api.new_chat_session()
        assert len(late) == count and early[-1] == {
            "type": "session", "session_id": api.current_session_id, "run": None, "elsewhere": None, "side": None,
        }
        assert api.get_active_session()["messages"] == []  # the new chat, not the one before

    def test_selection_goes_to_the_model_but_not_into_the_bubble(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("ok"))
        selected = {"file": "/p/a.kicad_sch", "sheet": "/Power/", "kind": "schematic", "count": 1, "items": [
            {"kind": "symbol", "id": "1", "reference": "C11", "value": "100nF"}]}
        start = api.start_stream_message("add 10 uF next to this", selection=selected)
        assert _wait_done(api, start["stream_id"])["selection"] == "C11"
        sent = _store(api).load_session(api.current_session_id)[0].content
        assert "C11 (100nF)" in sent and "/Power/" in sent
        shown = api.get_active_session()["messages"][0]
        assert shown["content"] == "add 10 uF next to this" and shown["meta"]["selection"] == "C11"

    def test_a_request_from_a_button_is_shown_in_short(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("ok"))
        selected = {"file": "/p/a.kicad_sch", "sheet": "/", "kind": "schematic", "count": 1, "items": [
            {"kind": "symbol", "id": "1", "reference": "C11", "value": "100nF"}]}
        asked = "ERC reports: pin 3 of U1 is not connected. Draft a change that fixes it."
        start = api.start_stream_message(asked, selection=selected, shown="Fix as a draft: pin not connected")
        assert _wait_done(api, start["stream_id"])["user_text"] == "Fix as a draft: pin not connected"
        assert _store(api).load_session(api.current_session_id)[0].content.startswith(asked)
        message = api.get_active_session()["messages"][0]
        assert message["content"] == "Fix as a draft: pin not connected"
        assert (message["meta"]["asked"], message["meta"]["selection"]) == (asked, "C11")

    def test_a_key_that_is_not_accepted_is_remembered(self, api, monkeypatch):
        class Refused(_Provider):
            async def chat_stream(self, *a, **k):
                raise RuntimeError("400 INVALID_ARGUMENT. API key not valid. Please pass a valid API key.")
                yield  # pragma: no cover

        events = []
        api.events.subscribe(events.append, api.window_state)
        _use(api, monkeypatch, Refused("x"))
        _wait_done(api, api.start_stream_message("hi")["stream_id"])
        assert "does not accept the saved API key" in api._provider_ready_reason("gemini")
        assert [event["type"] for event in events].count("providers") == 1
        # Another try with the same key can work, and then the key is fine.
        _use(api, monkeypatch, _Provider("ok"))
        _wait_done(api, api.start_stream_message("hi")["stream_id"])
        assert api._provider_ready_reason("gemini") is None

    def test_another_error_says_nothing_about_the_key(self, api, monkeypatch):
        class Busy(_Provider):
            async def chat_stream(self, *a, **k):
                raise RuntimeError("quota exceeded")
                yield  # pragma: no cover

        _use(api, monkeypatch, Busy("x"))
        _wait_done(api, api.start_stream_message("hi")["stream_id"])
        assert api._provider_ready_reason("gemini") is None

    def test_second_start_while_streaming_is_rejected(self, api, monkeypatch):
        gate = threading.Event()
        _use(api, monkeypatch, _Provider("slow", gate=gate))
        first = api.start_stream_message("one")
        second = api.start_stream_message("two")
        assert second["success"] is False
        assert second["code"] == "busy"
        gate.set()
        _wait_done(api, first["stream_id"])
        user_turns = [m for m in _store(api).load_session(api.current_session_id) if m.role == "user"]
        assert [m.content for m in user_turns] == ["one"]

    def test_assistant_turn_persisted_once_with_meta(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("final answer", thinking="plan"))
        start = api.start_stream_message("q")
        poll = _wait_done(api, start["stream_id"])
        entries = _store(api).load_session_entries(api.current_session_id)
        assistants = [e for e in entries if e["role"] == "assistant"]
        assert len(assistants) == 1
        assert assistants[0]["id"] == poll["assistant_message_id"]
        assert assistants[0]["meta"]["thinking"] == "plan"
        assert assistants[0]["meta"]["provider"] == "gemini"

    def test_error_is_persisted_as_ui_only_and_not_sent_to_model(self, api, monkeypatch):
        class Boom(_Provider):
            async def chat_stream(self, *a, **k):
                raise RuntimeError("quota exceeded")
                yield  # pragma: no cover

        _use(api, monkeypatch, Boom())
        start = api.start_stream_message("q")
        poll = _wait_done(api, start["stream_id"])
        assert "quota exceeded" in poll["error"]
        entries = _store(api).load_session_entries(api.current_session_id)
        err = [e for e in entries if e["role"] == "assistant"]
        assert err and err[0]["ui_only"]
        assert "quota" in err[0]["meta"]["error"]
        msgs = api._build_conversation_messages(_store(api), api.current_session_id)
        assert all(m.role == "user" for m in msgs)


class TestCancelAndSteer:
    def test_cancel_interrupts_a_silent_wait(self, api, monkeypatch):
        gate = threading.Event()  # never set: the model "thinks" forever
        _use(api, monkeypatch, _Provider("never", gate=gate))
        start = api.start_stream_message("q")
        time.sleep(0.1)
        api.cancel_stream(start["stream_id"])
        poll = _wait_done(api, start["stream_id"], timeout=3)
        assert poll["cancelled"] is True
        assert poll["error"] is None

    def test_steer_saves_partial_reply_exactly_once(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("w1 w2 w3 w4 w5 w6 w7 w8 w9 w10", delay=0.05))
        first = api.start_stream_message("first question")
        time.sleep(0.2)  # some words streamed
        _use(api, monkeypatch, _Provider("steered reply"))
        steer = api.steer_stream("actually, do this")
        assert steer["success"] is True
        assert steer["stream_id"] != first["stream_id"]
        _wait_done(api, steer["stream_id"])
        assert api.cancel_stream(first["stream_id"])["message"] == "No active stream."

        msgs = _store(api).load_session(api.current_session_id)
        assert [m.role for m in msgs] == ["user", "assistant", "user", "assistant"]
        assert msgs[1].content.startswith("w1")  # partial reply, saved once
        assert msgs[3].content.strip() == "steered reply"


class TestRewindAndSessions:
    def test_regenerate_rewinds_history(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("first reply"))
        start = api.start_stream_message("question")
        _wait_done(api, start["stream_id"])

        _use(api, monkeypatch, _Provider("second reply"))
        again = api.start_stream_message("question", replace_from_id=start["user_message_id"])
        _wait_done(api, again["stream_id"])
        msgs = _store(api).load_session(api.current_session_id)
        assert [(m.role, m.content.strip()) for m in msgs] == [
            ("user", "question"), ("assistant", "second reply"),
        ]

    def test_active_session_resumes_latest_after_restart(self, api, monkeypatch):
        _use(api, monkeypatch, _Provider("hello there"))
        start = api.start_stream_message("hi")
        _wait_done(api, start["stream_id"])
        sid = api.current_session_id

        api.current_session_id = None  # simulate an app restart
        active = api.get_active_session()
        assert active["session_id"] == sid
        assert [m["role"] for m in active["messages"]] == ["user", "assistant"]
        assert active["messages"][1]["meta"]["provider"] == "gemini"

    def test_tool_turns_fold_into_final_bubble(self, api):
        store = _store(api)
        sid = store.new_session()
        api.current_session_id = sid
        store.append(sid, AIMessage(role="user", content="add R1"))
        store.append(sid, AIMessage(role="assistant", tool_calls=[AIToolCall(id="c", name="t", arguments={})]))
        store.append(sid, AIMessage(role="tool", tool_results=[AIToolResult(tool_call_id="c", content="ok")]))
        store.append(sid, AIMessage(role="assistant", content="Done"), meta={"tool_history": [{"name": "t"}]})
        messages = api.resume_session(sid)["messages"]
        assert [(m["role"], m["content"]) for m in messages] == [("user", "add R1"), ("assistant", "Done")]
        assert messages[1]["meta"]["tool_history"] == [{"name": "t"}]


class TestProviderSelection:
    def test_gemma_selection_does_not_block(self, api, monkeypatch):
        started = threading.Event()

        def slow_start(model_id, n_ctx=None, n_gpu_layers=None):
            started.set()
            time.sleep(1)
            return {"success": False, "error": "x"}

        monkeypatch.setattr(api, "_provider_ready_reason", lambda pid: None)
        monkeypatch.setattr(api._local_model_manager, "start_server", slow_start)
        t0 = time.monotonic()
        result = api.set_provider("gemma4", "gemma4-e2b-q4_k_m")
        assert time.monotonic() - t0 < 0.5
        assert result["success"] is True
        assert result.get("loading") is True
        assert started.wait(1)

    def test_failed_provider_creation_keeps_previous_selection(self, api, monkeypatch):
        def boom(*a):
            raise RuntimeError("bad key format")

        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", boom)
        api.current_provider_name = "openai"
        api.current_model = "gpt-6.2-sol"
        result = api.set_provider("gemini", "gemini-helium")
        assert result["success"] is False
        assert (api.current_provider_name, api.current_model) == ("openai", "gpt-6.2-sol")

    def test_fetched_and_manual_models_are_accepted(self, api):
        api._fetched_models["gemini"] = [{"id": "gemini-2.5-pro", "name": "Gemini 2.5 Pro"}]
        assert api._validate_model_for_provider("gemini", "gemini-2.5-pro") == "gemini-2.5-pro"
        models_dir = api._local_model_manager.models_dir
        (models_dir / "my-custom-model.gguf").write_bytes(b"x")
        assert api._validate_model_for_provider("gemma4", "my-custom-model") == "my-custom-model"

    def test_gemma_default_prefers_a_downloaded_variant(self, api):
        models_dir = api._local_model_manager.models_dir
        (models_dir / "google_gemma-4-E4B-it-Q4_K_M.gguf").write_bytes(b"x")
        assert api._validate_model_for_provider("gemma4", "not-a-model") == "gemma4-e4b-q4_k_m"


class TestProjectIdentity:
    def test_directory_and_kicad_pro_are_the_same_project(self, api, tmp_path):
        proj = tmp_path / "board"
        proj.mkdir()
        pro = proj / "board.kicad_pro"
        pro.write_text("{}", encoding="utf-8")
        assert api.set_project_path(str(pro))["changed"] is True
        api.current_session_id = "keep-me"
        again = api.set_project_path(str(proj))
        assert again == {"success": True, "changed": False}
        assert api.current_session_id == "keep-me"
