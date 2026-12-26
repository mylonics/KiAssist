"""Tests for KiAssistAPI in main.py.

Covers Phase 7.1 additions:
* Provider-agnostic AI interface (get_providers, set_provider)
* Multi-provider API key management (check_api_key, get_api_key, set_api_key with provider param)
* Session management (get_sessions, resume_session, export_session)
* Refactored send_message and start_stream_message
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from kiassist_utils import config_store
from kiassist_utils.ai.base import AIChunk, AIMessage, AIResponse
from kiassist_utils.config_keys import ConfigKeys
from kiassist_utils.context.history import ConversationStore
from kiassist_utils.kicad import router_install
from kiassist_utils.kicad.session import KiCadError

# ---------------------------------------------------------------------------
# Access the main module via sys.modules (avoids the __init__.py function
# shadowing issue where `kiassist_utils.main` resolves to the main()
# function rather than the module object).
# ---------------------------------------------------------------------------
import kiassist_utils
# Accessing KiAssistAPI via the package triggers the lazy-load of
# kiassist_utils.main, ensuring it is present in sys.modules below.
kiassist_utils.KiAssistAPI  # noqa: B018
_main_mod = sys.modules["kiassist_utils.main"]
KiAssistAPI = _main_mod.KiAssistAPI


# ---------------------------------------------------------------------------
# Minimal fake AIProvider for testing
# ---------------------------------------------------------------------------

class _FakeProvider:
    """Minimal fake that mimics AIProvider.chat() and chat_stream()."""

    fixed_tools = False

    def __init__(self, response_text: str = "Hello from AI"):
        self._response = response_text

    def supports_images(self) -> bool:
        return False

    def search_web(self, query):
        return None

    def chat(self, messages, tools=None, system_prompt=None) -> AIResponse:  # type: ignore[override]
        return AIResponse(content=self._response, tool_calls=[], usage={})

    async def chat_stream(self, messages, tools=None, system_prompt=None):  # type: ignore[override]
        words = self._response.split()
        for word in words:
            yield AIChunk(text=word + " ", is_final=False)
        yield AIChunk(text="", is_final=True, tool_calls=[], usage={})


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def api(tmp_path, monkeypatch):
    """Return a KiAssistAPI instance with mocked dependencies."""
    fake_keys: Dict[str, str] = {}

    def _has_key(provider=None):
        return (provider or "gemini") in fake_keys

    def _get_key(provider=None):
        return fake_keys.get(provider or "gemini")

    def _set_key(api_key, provider=None):
        fake_keys[provider or "gemini"] = api_key
        return (True, None)

    mock_store = MagicMock()
    mock_store.has_api_key.side_effect = _has_key
    mock_store.get_api_key.side_effect = _get_key
    mock_store.set_api_key.side_effect = _set_key

    mock_recent = MagicMock()
    mock_recent.get_recent_projects.return_value = []

    # Keep every per-user file (config, models, engine, logs, history) in a
    # temporary KiAssist home so tests never read or write ~/.kiassist.
    home = tmp_path / "kiassist-home"
    monkeypatch.setenv("KIASSIST_HOME", str(home))
    monkeypatch.delenv("KIASSIST_MODELS_DIR", raising=False)
    monkeypatch.delenv("KIASSIST_ENGINE_DIR", raising=False)
    monkeypatch.delenv("KIASSIST_LLAMA_SERVER", raising=False)

    # Patch at the module level using sys.modules reference
    monkeypatch.setattr(_main_mod, "ApiKeyStore", lambda: mock_store)
    monkeypatch.setattr(_main_mod, "RecentProjectsStore", lambda: mock_recent)
    # No background scan of the machine's KiCad libraries, and no probing
    # of a real Ollama server.
    from kiassist_utils.importer.library_index import LibraryIndex
    monkeypatch.setattr(LibraryIndex, "build_async", lambda self: None)
    monkeypatch.setattr(LibraryIndex, "rebuild_async", lambda self: None)
    monkeypatch.setattr(
        KiAssistAPI, "get_local_models",
        lambda self: {"success": False, "models": [], "error": "offline (test)"},
    )

    project = tmp_path / "project"
    project.mkdir()
    instance = KiAssistAPI()
    instance._current_project_path = str(project)
    yield instance
    instance.shutdown()


# ===========================================================================
# Tests: get_providers
# ===========================================================================

class TestGetProviders:
    def test_returns_three_providers(self, api):
        result = api.get_providers()
        assert result["success"] is True
        ids = [p["id"] for p in result["providers"]]
        assert "gemini" in ids
        assert "claude" in ids
        assert "openai" in ids
        assert "local" in ids

    def test_default_provider_is_gemma4(self, api):
        result = api.get_providers()
        assert result["current_provider"] == "gemma4"

    def test_each_provider_has_models(self, api):
        result = api.get_providers()
        for p in result["providers"]:
            assert len(p["models"]) > 0
            for m in p["models"]:
                assert "id" in m
                assert "name" in m

    def test_has_key_reflects_store(self, api):
        # No cloud keys configured yet; the others need none.
        result = api.get_providers()
        for p in result["providers"]:
            if p["id"] in ("local", "gemma4", "claude-code", "codex"):
                assert p["has_key"] is True
            else:
                assert p["has_key"] is False

    def test_has_key_true_after_set(self, api, monkeypatch):
        # Simulate key being set for gemini
        api.api_key_store.has_api_key.side_effect = lambda provider=None: (provider or "gemini") == "gemini"
        result = api.get_providers()
        gemini = next(p for p in result["providers"] if p["id"] == "gemini")
        assert gemini["has_key"] is True


# ===========================================================================
# Tests: set_provider
# ===========================================================================

class TestSetProvider:
    def test_set_valid_provider(self, api, monkeypatch):
        # No key for claude, so warning expected
        result = api.set_provider("claude", "sonnet")
        assert result["success"] is True
        assert api.current_provider_name == "claude"
        assert api.current_model == "sonnet"

    def test_set_invalid_provider(self, api):
        result = api.set_provider("foobar", "model-x")
        assert result["success"] is False
        assert "Unknown provider" in result["error"]

    def test_set_provider_with_key_creates_instance(self, api, monkeypatch):
        # Provide a fake key for gemini
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFakeKey" if (p or "gemini") == "gemini" else None

        fake_provider = _FakeProvider()
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda api_key, model: fake_provider)

        result = api.set_provider("gemini", "gemini-helium")
        assert result["success"] is True
        assert api.current_provider is fake_provider

    @pytest.mark.parametrize("provider, saved, now", [
        ("gemini", "3-flash", "gemini-3-flash-preview"),
        ("gemini", "3.1-flash-lite", "gemini-3.5-flash-lite"),
        ("openai", "gpt-4o", "gpt-6.2-sol"),
        ("openai", "gpt-6.1-sol", "gpt-6.1-sol"),
        ("claude", "claude-opus-5", "claude-opus-5"),
    ])
    def test_a_saved_model_is_still_there_after_an_update(self, api, provider, saved, now):
        config_store.update_config({ConfigKeys.PROVIDER: provider, ConfigKeys.MODEL: saved})
        api._restore_model_selections()
        assert api.current_model == now
        listed = next(entry for entry in api.get_providers()["providers"] if entry["id"] == provider)
        assert [model["id"] for model in listed["models"]].count(now) == 1
        assert api.set_provider(provider, saved)["model"] == now

    def test_every_window_hears_of_a_choice(self, api):
        """The dock and the main window both show the model, and either can change it."""
        heard: List[str] = []
        api.events.subscribe(lambda event: heard.append(event["type"]), dict)
        for change in (
            lambda: api.set_provider("openai", "gpt-6.2-sol"),
            lambda: api.set_secondary_model("openai", "gpt-6.2-sol"),
            lambda: api.set_effort("claude", "high"),
            lambda: api.set_api_key("a-key", "openai"),
            lambda: api.set_local_base_url("http://localhost:1234/v1"),
        ):
            heard.clear()
            assert change()["success"]
            assert heard == ["providers"]
        heard.clear()
        assert not api.set_provider("foobar", "model-x")["success"] and not heard

    def test_set_provider_no_key_returns_warning(self, api):
        result = api.set_provider("openai", "gpt-6.2-sol")
        assert result["success"] is True
        assert "warning" in result


# ===========================================================================
# Tests: check_api_key / get_api_key / set_api_key (multi-provider)
# ===========================================================================

class TestApiKeyManagement:
    def test_check_api_key_no_key(self, api):
        # Default provider is gemma4 (local), which always reports True
        assert api.check_api_key() is True
        # Cloud providers with no key should report False
        assert api.check_api_key("gemini") is False
        assert api.check_api_key("claude") is False

    def test_set_api_key_default_provider(self, api, monkeypatch):
        # Switch to gemini first since default is now gemma4 (local)
        api.current_provider_name = "gemini"
        fake_provider = _FakeProvider()
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake_provider)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake" if (p or "gemini") == "gemini" else None

        result = api.set_api_key("AIzaFakeKey")
        assert result["success"] is True
        # Called with current provider
        api.api_key_store.set_api_key.assert_called_once_with("AIzaFakeKey", "gemini")

    def test_a_new_key_is_tried(self, api, monkeypatch):
        """A provider that says 401 is not ready until another key is saved."""
        api.set_api_key("sk-wrong", "openai")
        refused = urllib.error.HTTPError("https://api.openai.com/v1/models", 401, "Unauthorized", {}, None)
        monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=refused))
        said = "OpenAI does not accept the saved API key. Enter it again."
        assert api.fetch_provider_models("openai") == {"success": False, "error": said}
        assert api._provider_ready_reason("openai") == said
        api.set_api_key("sk-right", "openai")
        assert api._provider_ready_reason("openai") is None

    def test_no_answer_is_not_taken_for_a_wrong_key(self, api, monkeypatch):
        api.set_api_key("sk-right", "openai")
        monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=urllib.error.URLError("offline")))
        assert "offline" in api.fetch_provider_models("openai")["error"]
        assert api._provider_ready_reason("openai") is None

    def test_set_api_key_explicit_provider(self, api, monkeypatch):
        result = api.set_api_key("sk-ant-fakekey", "claude")
        assert result["success"] is True
        api.api_key_store.set_api_key.assert_called_once_with("sk-ant-fakekey", "claude")

    def test_get_api_key_uses_current_provider(self, api):
        # Default provider is gemma4 (local), which always returns None
        assert api.get_api_key() is None
        # Explicitly requesting a cloud provider key should work
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaTest" if (p or "gemini") == "gemini" else None
        assert api.get_api_key("gemini") == "AIzaTest"

    def test_get_api_key_explicit_provider(self, api):
        api.api_key_store.get_api_key.side_effect = lambda p=None: {
            "gemini": "AIzaGemini",
            "claude": "sk-ant-Claude",
        }.get(p or "gemini")
        assert api.get_api_key("gemini") == "AIzaGemini"
        assert api.get_api_key("claude") == "sk-ant-Claude"

    def test_check_api_key_local_providers_always_true(self, api):
        """Local providers (local, gemma4) never need a key."""
        assert api.check_api_key("local") is True
        assert api.check_api_key("gemma4") is True

    def test_check_api_key_case_insensitive(self, api):
        """Provider names should be normalised before lookup."""
        assert api.check_api_key("Gemma4") is True
        assert api.check_api_key("LOCAL") is True
        assert api.check_api_key("GEMMA4") is True

    def test_get_api_key_local_providers_returns_none(self, api):
        """Local providers return None without touching the key store."""
        api.api_key_store.get_api_key.side_effect = Exception("should not be called")
        assert api.get_api_key("local") is None
        assert api.get_api_key("gemma4") is None

    def test_get_api_key_case_insensitive(self, api):
        """Mixed-case provider names should be normalised."""
        assert api.get_api_key("Gemma4") is None
        assert api.get_api_key("LOCAL") is None


# ===========================================================================
# Tests: send_message
# ===========================================================================

class TestSendMessage:
    def test_send_message_returns_response(self, api, monkeypatch):
        api.current_provider_name = "gemini"
        fake = _FakeProvider("Hello, PCB designer!")
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"

        result = api.send_message("What is a PCB?")
        assert result["success"] is True
        assert result["response"] == "Hello, PCB designer!"

    def test_send_message_no_key_returns_error(self, api):
        # Switch to a cloud provider with no key configured
        api.current_provider_name = "gemini"
        result = api.send_message("Hello")
        assert result["success"] is False
        assert "error" in result

    def test_send_message_provider_error_returns_error(self, api, monkeypatch):
        api.current_provider_name = "gemini"
        def _bad_chat(*a, **kw):
            raise RuntimeError("API timeout")

        fake = _FakeProvider()
        fake.chat = _bad_chat
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"

        result = api.send_message("Hello")
        assert result["success"] is False
        assert "API timeout" in result["error"]

    def test_send_message_persists_to_session(self, api, tmp_path, monkeypatch):
        """Messages should be appended to ConversationStore on success."""
        api.current_provider_name = "gemini"
        fake = _FakeProvider("AI response text")
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"
        api._current_project_path = str(tmp_path)

        api.send_message("User question")

        assert api.current_session_id is not None
        store = ConversationStore(tmp_path)
        msgs = store.load_session(api.current_session_id)
        roles = [m.role for m in msgs]
        contents = [m.content for m in msgs]
        assert roles == ["user", "assistant"]
        assert "User question" in contents
        assert "AI response text" in contents

    def test_send_message_reuses_existing_session(self, api, tmp_path, monkeypatch):
        """Subsequent calls should append to the same session."""
        api.current_provider_name = "gemini"
        fake = _FakeProvider("reply")
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"
        api._current_project_path = str(tmp_path)

        api.send_message("first")
        session_id_1 = api.current_session_id
        api.send_message("second")
        session_id_2 = api.current_session_id

        assert session_id_1 == session_id_2
        store = ConversationStore(tmp_path)
        msgs = store.load_session(session_id_1)
        assert len(msgs) == 4  # user+assistant x2


# ===========================================================================
# Tests: start_stream_message
# ===========================================================================

class TestStreaming:
    def test_stream_lifecycle(self, api, monkeypatch):
        api.current_provider_name = "gemini"
        fake = _FakeProvider("word1 word2 word3")
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"

        start_result = api.start_stream_message("Hello")
        assert start_result["success"] is True

        # Wait for streaming to complete
        deadline = time.time() + 5.0
        while time.time() < deadline:
            poll = api._run.snapshot()
            if poll["done"]:
                break
            time.sleep(0.05)

        assert poll["done"] is True
        assert poll["error"] is None
        assert "word1" in poll["text"]

    def test_stream_no_key_returns_error(self, api):
        # Switch to a cloud provider with no key
        api.current_provider_name = "gemini"
        result = api.start_stream_message("Hello")
        assert result["success"] is False
        assert "error" in result

    def test_stream_persists_user_message_immediately(self, api, tmp_path, monkeypatch):
        """User message is persisted before streaming starts."""
        api.current_provider_name = "gemini"
        fake = _FakeProvider("streamed response")
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"
        api._current_project_path = str(tmp_path)

        api.start_stream_message("Streaming question")
        assert api.current_session_id is not None

        # User message is written before streaming begins
        store = ConversationStore(tmp_path)
        msgs = store.load_session(api.current_session_id)
        assert any(m.role == "user" and "Streaming question" in m.content for m in msgs)

    def test_stream_persists_assistant_response_when_done(self, api, tmp_path, monkeypatch):
        """Assistant response is persisted after streaming completes."""
        api.current_provider_name = "gemini"
        fake = _FakeProvider("final answer here")
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake)
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFake"
        api._current_project_path = str(tmp_path)

        api.start_stream_message("Stream me")

        # Wait for streaming to complete
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if api._run.done:
                break
            time.sleep(0.05)

        store = ConversationStore(tmp_path)
        msgs = store.load_session(api.current_session_id)
        roles = [m.role for m in msgs]
        assert "assistant" in roles
        assistant_content = next(m.content for m in msgs if m.role == "assistant")
        assert "final answer" in assistant_content


# ===========================================================================
# Tests: session management
# ===========================================================================

class TestSessionManagement:
    def test_get_sessions_empty(self, api, tmp_path):
        api._current_project_path = str(tmp_path)
        result = api.get_sessions()
        assert result["success"] is True
        assert result["sessions"] == []

    def test_get_sessions_after_append(self, api, tmp_path):
        api._current_project_path = str(tmp_path)
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="hello"))

        result = api.get_sessions()
        assert result["success"] is True
        assert len(result["sessions"]) == 1
        assert result["sessions"][0]["session_id"] == sid

    def test_resume_session(self, api, tmp_path):
        api._current_project_path = str(tmp_path)
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="user msg"))
        store.append(sid, AIMessage(role="assistant", content="assistant reply"))

        result = api.resume_session(sid)
        assert result["success"] is True
        assert result["session_id"] == sid
        assert len(result["messages"]) == 2
        assert result["messages"][0]["role"] == "user"
        assert result["messages"][0]["content"] == "user msg"

    def test_resume_nonexistent_session_returns_empty(self, api, tmp_path):
        api._current_project_path = str(tmp_path)
        result = api.resume_session("nonexistentsid")
        assert result["success"] is True
        assert result["messages"] == []

    def test_export_session(self, api, tmp_path):
        api._current_project_path = str(tmp_path)
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="What is a KiCad footprint?"))
        store.append(sid, AIMessage(role="assistant", content="A footprint is a PCB land pattern."))

        result = api.export_session(sid)
        assert result["success"] is True
        assert "What is a KiCad footprint?" in result["content"]
        assert "A footprint is a PCB land pattern." in result["content"]

    def test_export_nonexistent_session_returns_empty(self, api, tmp_path):
        api._current_project_path = str(tmp_path)
        result = api.export_session("nope")
        assert result["success"] is True
        assert result["content"] == ""

    def test_get_sessions_with_explicit_path(self, api, tmp_path):
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="hi"))

        result = api.get_sessions(project_path=str(tmp_path))
        assert result["success"] is True
        assert len(result["sessions"]) == 1


# ===========================================================================
# Tests: set_project_path
# ===========================================================================

class TestSetProjectPath:
    def test_set_existing_path(self, api, tmp_path):
        result = api.set_project_path(str(tmp_path))
        assert result["success"] is True
        assert api._current_project_path == str(tmp_path)

    def test_set_nonexistent_path(self, api):
        result = api.set_project_path("/nonexistent/path/that/does/not/exist")
        assert result["success"] is False
        assert "error" in result


# ===========================================================================
# Tests: local provider and dual-model (primary/secondary) support
# ===========================================================================

class TestLocalProvider:
    """Tests for the 'local' (Ollama/LM Studio) provider integration."""

    def test_get_providers_includes_local(self, api):
        result = api.get_providers()
        assert result["success"] is True
        ids = [p["id"] for p in result["providers"]]
        assert "local" in ids

    def test_a_model_of_the_local_server_is_listed_after_a_restart(self, api):
        """Nobody has asked the server then which models it has."""
        api.current_provider_name, api.current_model = "local", "my-model"
        (local,) = [one for one in api.get_providers()["providers"] if one["id"] == "local"]
        assert local["models"][-1]["id"] == "my-model"

    def test_local_provider_has_key_always_true(self, api):
        result = api.get_providers()
        local = next(p for p in result["providers"] if p["id"] == "local")
        assert local["has_key"] is True

    def test_local_provider_has_base_url(self, api):
        result = api.get_providers()
        local = next(p for p in result["providers"] if p["id"] == "local")
        assert "base_url" in local
        assert local["base_url"].startswith("http")

    def test_set_local_base_url_persists(self, api, monkeypatch):
        new_url = "http://localhost:1234/v1"
        api.api_key_store.get_api_key.side_effect = lambda p=None: (
            new_url if p == "local" else None
        )
        result = api.set_local_base_url(new_url)
        assert result["success"] is True
        # The stored URL should be used for subsequent local providers
        api.api_key_store.set_api_key.assert_called_with(new_url, "local")

    def test_set_local_base_url_empty_string_fails(self, api):
        result = api.set_local_base_url("")
        assert result["success"] is False
        assert "empty" in result["error"].lower()

    def test_set_provider_local_creates_ollama_provider(self, api, monkeypatch):
        local_base_url = "http://127.0.0.1:11434/v1"
        api.api_key_store.get_api_key.side_effect = lambda p=None: (
            local_base_url if p == "local" else None
        )

        fake_ollama = _FakeProvider("local AI response")
        with patch("kiassist_utils.ai.ollama.OllamaProvider", autospec=True) as mock_ollama_cls:
            mock_ollama_cls.return_value = fake_ollama
            result = api.set_provider("local", "llama3.2")

        assert result["success"] is True
        assert api.current_provider_name == "local"
        mock_ollama_cls.assert_called_once()
        call_kwargs = mock_ollama_cls.call_args[1]
        assert call_kwargs.get("model") == "llama3.2"
        assert call_kwargs.get("base_url") == local_base_url

    def test_get_local_models_server_unreachable(self, api):
        """When Ollama is not running, get_local_models returns an error dict."""
        # Use a port that is almost certainly not listening
        api.api_key_store.get_api_key.side_effect = lambda p=None: (
            "http://127.0.0.1:19999/v1" if p == "local" else None
        )
        result = api.get_local_models()
        assert result["success"] is False
        assert "models" in result
        assert result["models"] == []
        assert "error" in result


class TestDualModelSupport:
    """Tests for secondary (lightweight) model selection."""

    def test_get_providers_includes_secondary_model_info(self, api):
        result = api.get_providers()
        assert "secondary_provider" in result
        assert "secondary_model" in result

    def test_secondary_model_defaults(self, api):
        result = api.get_providers()
        # Default secondary provider should be a valid provider ID
        valid_ids = {p["id"] for p in result["providers"]}
        assert result["secondary_provider"] in valid_ids

    def test_get_model_config_returns_primary_and_secondary(self, api):
        result = api.get_model_config()
        assert result["success"] is True
        assert "primary" in result
        assert "secondary" in result
        assert "provider" in result["primary"]
        assert "model" in result["primary"]
        assert "provider" in result["secondary"]
        assert "model" in result["secondary"]

    def test_set_secondary_model_valid(self, api):
        result = api.set_secondary_model("gemini", "gemini-3.5-flash-lite")
        assert result["success"] is True
        assert api.secondary_provider_name == "gemini"
        assert api.secondary_model == "gemini-3.5-flash-lite"

    def test_set_secondary_model_invalid_provider(self, api):
        result = api.set_secondary_model("unknown", "model-x")
        assert result["success"] is False
        assert "Unknown provider" in result["error"]

    def test_set_secondary_model_with_key_creates_instance(self, api, monkeypatch):
        api.api_key_store.get_api_key.side_effect = lambda p=None: (
            "AIzaFakeKey" if (p or "gemini") == "gemini" else None
        )
        fake_provider = _FakeProvider()
        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", lambda k, m: fake_provider)

        result = api.set_secondary_model("gemini", "gemini-3.5-flash-lite")
        assert result["success"] is True
        assert api.secondary_provider is fake_provider

    def test_set_secondary_model_no_key_returns_warning(self, api):
        result = api.set_secondary_model("openai", "gpt-6-luna")
        assert result["success"] is True
        assert "warning" in result

    def test_primary_and_secondary_can_be_different(self, api, monkeypatch):
        api.api_key_store.get_api_key.side_effect = lambda p=None: "AIzaFakeKey"
        fake1 = _FakeProvider("primary response")
        fake2 = _FakeProvider("secondary response")
        call_count = [0]

        def _make_gemini(key, model):
            call_count[0] += 1
            return fake1 if call_count[0] == 1 else fake2

        monkeypatch.setattr("kiassist_utils.ai.gemini.GeminiProvider", _make_gemini)
        api.set_provider("gemini", "gemini-4-carbon")
        api.set_secondary_model("gemini", "gemini-3.5-flash-lite")

        assert api.current_model == "gemini-4-carbon"
        assert api.secondary_model == "gemini-3.5-flash-lite"


class TestOllamaProvider:
    """Unit tests for OllamaProvider."""

    def _make_provider(self, model="llama3.2", base_url="http://localhost:11434/v1"):
        from kiassist_utils.ai.ollama import OllamaProvider
        from unittest.mock import patch
        with patch("kiassist_utils.ai.chat_completions._openai.OpenAI"), \
             patch("kiassist_utils.ai.chat_completions._openai.AsyncOpenAI"):
            return OllamaProvider(model=model, base_url=base_url)

    def test_provider_name(self):
        p = self._make_provider()
        assert p.provider_name == "OllamaProvider"

    def test_model_name(self):
        p = self._make_provider(model="mistral")
        assert p.model_name == "mistral"

    def test_base_url(self):
        p = self._make_provider(base_url="http://localhost:1234/v1")
        assert p.base_url == "http://localhost:1234/v1"

    def test_default_context_window(self):
        from kiassist_utils.ai.ollama import _DEFAULT_CONTEXT_WINDOW
        p = self._make_provider()
        assert p.get_context_window() == _DEFAULT_CONTEXT_WINDOW

    def test_default_max_output_tokens(self):
        from kiassist_utils.ai.ollama import _DEFAULT_MAX_OUTPUT_TOKENS
        p = self._make_provider()
        assert p.get_max_output_tokens() == _DEFAULT_MAX_OUTPUT_TOKENS

    def test_supports_tool_calling(self):
        p = self._make_provider()
        assert p.supports_tool_calling() is True

    def test_chat_delegates_to_openai_provider(self):
        from kiassist_utils.ai.ollama import OllamaProvider
        from kiassist_utils.ai.base import AIMessage, AIResponse
        from unittest.mock import MagicMock, patch
        with patch("kiassist_utils.ai.chat_completions._openai.OpenAI"), \
             patch("kiassist_utils.ai.chat_completions._openai.AsyncOpenAI"):
            p = OllamaProvider(model="llama3.2")

        fake_response = AIResponse(content="Hello from Ollama", tool_calls=[], usage={})
        p._delegate.chat = MagicMock(return_value=fake_response)

        result = p.chat([AIMessage(role="user", content="hi")])
        assert result.content == "Hello from Ollama"
        p._delegate.chat.assert_called_once()


# ===========================================================================
# Tests: web_search_components
# ===========================================================================


class TestWebSearchComponents:
    """Unit tests for KiAssistAPI.web_search_components()."""

    def _make_gemini_provider(self, grounding_text: str = "TXB0104 is ideal."):
        """Return a real GeminiProvider instance with search_grounded_query mocked."""
        from kiassist_utils.ai.gemini import GeminiProvider
        with patch("kiassist_utils.ai.gemini.genai.Client"):
            provider = GeminiProvider(api_key="fake", model="gemini-helium")
        provider.search_grounded_query = MagicMock(return_value={
            "response_text": grounding_text,
            "search_results": [{"title": "TXB0104", "url": "https://example.com"}],
            "usage": {"input_tokens": 50, "output_tokens": 100},
        })
        return provider

    def test_empty_query_returns_error(self, api):
        result = api.web_search_components("")
        assert result["success"] is False
        assert "empty" in result["error"].lower()

    def test_whitespace_only_query_returns_error(self, api):
        result = api.web_search_components("   ")
        assert result["success"] is False

    def test_no_provider_returns_error(self, api):
        """No provider configured → success: False with a helpful message."""
        result = api.web_search_components("logic level converter")
        assert result["success"] is False
        assert "error" in result

    def test_gemini_path_uses_grounding(self, api, monkeypatch):
        """When Gemini is active, search_grounded_query() is called."""
        provider = self._make_gemini_provider("TXB0104 is ideal.")
        monkeypatch.setattr(api, "_get_or_create_provider", lambda m=None: provider)

        result = api.web_search_components("logic level converter 3.3V")
        assert result["success"] is True
        assert result["grounding"] == api.current_provider_name
        assert "TXB0104" in result["response"]
        assert len(result["search_results"]) >= 1
        provider.search_grounded_query.assert_called_once()

    def test_duckduckgo_path_for_non_gemini(self, api, monkeypatch):
        """Non-Gemini provider falls back to DuckDuckGo scraping."""
        fake_ddg_results = [
            {"title": "BSS138", "url": "https://example.com/bss138", "snippet": "Level shifter"},
        ]
        monkeypatch.setattr(api, "_get_or_create_provider", lambda m=None: _FakeProvider("BSS138 works well."))
        # web_search is imported locally inside web_search_components; patch at source module
        with patch("kiassist_utils.web_search.web_search", return_value=fake_ddg_results):
            result = api.web_search_components("logic level converter")
        assert result["success"] is True
        assert result["grounding"] == "duckduckgo"
        assert result["search_results"] == fake_ddg_results
        assert "BSS138 works well." in result["response"]

    def test_query_is_stripped(self, api, monkeypatch):
        """Leading/trailing whitespace is stripped from the query in the result."""
        monkeypatch.setattr(api, "_get_or_create_provider", lambda m=None: _FakeProvider())
        with patch("kiassist_utils.web_search.web_search", return_value=[]):
            result = api.web_search_components("  level shifter  ")
        assert result["success"] is True
        assert result["query"] == "level shifter"

    def test_provider_exception_returns_error(self, api, monkeypatch):
        """If the provider raises an exception the method returns success:False."""
        bad_provider = _FakeProvider()
        bad_provider.chat = MagicMock(side_effect=RuntimeError("API timeout"))
        monkeypatch.setattr(api, "_get_or_create_provider", lambda m=None: bad_provider)
        with patch("kiassist_utils.web_search.web_search", return_value=[]):
            result = api.web_search_components("resistor")
        assert result["success"] is False
        assert "API timeout" in result["error"]

# Tests: shutdown
# ===========================================================================

class TestShutdown:
    def test_shutdown_stops_background_thread(self, api):
        """shutdown() should stop the background asyncio thread."""
        assert api._async_thread.is_alive(), "thread should be running before shutdown"
        api.shutdown()
        assert not api._async_thread.is_alive(), "thread should be stopped after shutdown"

    def test_shutdown_closes_event_loop(self, api):
        """shutdown() should close the event loop to release resources."""
        assert not api._async_loop.is_closed(), "loop should be open before shutdown"
        api.shutdown()
        assert api._async_loop.is_closed(), "loop should be closed after shutdown"

    def test_shutdown_idempotent(self, api):
        """Calling shutdown() more than once must not raise."""
        api.shutdown()
        api.shutdown()  # second call must be a no-op

    def test_api_fixture_does_not_leak_threads(self, api):
        """Ensure the fixture teardown stops threads (no accumulation)."""
        thread = api._async_thread
        api.shutdown()
        thread.join(timeout=2)
        assert not thread.is_alive()


class TestToolList:
    def test_every_mcp_tool_is_there_once(self, api):
        from kiassist_utils.tool_catalog import CHAT_TOOLS
        from kiassist_utils.tool_policy import RULES

        names = [tool["name"] for tool in api._get_tool_list()]
        assert len(names) == len(set(names))
        assert set(RULES) | set(CHAT_TOOLS) == set(names)

    def test_it_is_read_once(self, api):
        assert api._get_tool_list() is api._get_tool_list()

    def test_a_failure_is_not_remembered(self, api, monkeypatch):
        async def fail():
            raise RuntimeError("server is starting")

        monkeypatch.setattr(api, "_fetch_mcp_tool_schemas_async", fail)
        assert api._get_tool_list() == []
        monkeypatch.undo()
        assert api._get_tool_list()


# ===========================================================================
# Tests: ContextWindowManager wiring (Phase 3)
# ===========================================================================

class TestContextWindowManagerWiring:
    def test_returns_none_for_provider_without_window(self, api):
        # _FakeProvider doesn't implement get_context_window
        fake = _FakeProvider("hi")
        mgr = api._get_context_window_manager(fake)
        assert mgr is None

    def test_caches_manager_per_model(self, api):
        from kiassist_utils.ai.base import AIProvider

        class _SizedProvider:
            def get_context_window(self): return 32_768

        api.current_provider_name = "x"
        api.current_model = "y"
        m1 = api._get_context_window_manager(_SizedProvider())
        m2 = api._get_context_window_manager(_SizedProvider())
        assert m1 is m2
        assert m1.context_window == 32_768

    def test_rebuilds_manager_when_window_changes(self, api):
        api.current_provider_name = "x"
        api.current_model = "y"

        class _Provider1:
            def get_context_window(self): return 8000
        class _Provider2:
            def get_context_window(self): return 32_000

        m1 = api._get_context_window_manager(_Provider1())
        m2 = api._get_context_window_manager(_Provider2())
        assert m1 is not m2
        assert m2.context_window == 32_000


class TestConversationHistoryTokenAware:
    def test_history_replays_tool_calls_and_results(self, api, tmp_path):
        """`_build_conversation_messages` must NOT drop tool turns —
        Phase 3 critical regression test."""
        from kiassist_utils.context.history import ConversationStore
        from kiassist_utils.ai.base import AIMessage, AIToolCall, AIToolResult

        api._current_project_path = str(tmp_path)
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="add a resistor"))
        store.append(sid, AIMessage(
            role="assistant", content="",
            tool_calls=[AIToolCall(id="c1", name="schematic_add_symbol",
                                   arguments={"path": "x"})],
        ))
        store.append(sid, AIMessage(
            role="tool",
            tool_results=[AIToolResult(
                tool_call_id="c1", content='{"status":"ok"}', is_error=False,
            )],
        ))
        store.append(sid, AIMessage(role="assistant", content="Done."))

        msgs = api._build_conversation_messages(store, sid)
        roles = [m.role for m in msgs]
        # All four messages must replay, including the tool turn.
        assert roles == ["user", "assistant", "tool", "assistant"]
        # Tool calls and results round-trip intact.
        assert msgs[1].tool_calls and msgs[1].tool_calls[0].name == "schematic_add_symbol"
        assert msgs[2].tool_results and msgs[2].tool_results[0].tool_call_id == "c1"

    def test_token_aware_trim_drops_high_token_tool_results_first(
        self, api, tmp_path,
    ):
        from kiassist_utils.context.history import ConversationStore
        from kiassist_utils.context.tokens import ContextWindowManager
        from kiassist_utils.ai.base import AIMessage, AIToolCall, AIToolResult

        store = ConversationStore(tmp_path)
        sid = store.new_session()
        # Three tool turns of very different size (about 4 characters a token).
        store.append(sid, AIMessage(role="user", content="hi"), token_count=10)
        for cid, big_tokens in [("c1", 9000), ("c2", 100), ("c3", 9000)]:
            store.append(sid, AIMessage(
                role="assistant",
                tool_calls=[AIToolCall(id=cid, name="t", arguments={})],
            ), token_count=5)
            store.append(sid, AIMessage(
                role="tool",
                tool_results=[AIToolResult(
                    tool_call_id=cid, content="x" * 4 * big_tokens, is_error=False,
                )],
            ))
        store.append(sid, AIMessage(role="assistant", content="ok"), token_count=20)

        # Tiny window forces aggressive trim.
        ctx_mgr = ContextWindowManager(
            context_window=10_000, summarize_threshold=0.8,
        )
        result = api._build_conversation_messages(store, sid, ctx_mgr=ctx_mgr)
        # The two 9000-token tool results must be dropped first.  The
        # 100-token one and the assistant turns should remain.
        tool_turns = [m for m in result if m.role == "tool"]
        assert len(tool_turns) == 1
        assert tool_turns[0].tool_results[0].tool_call_id == "c2"


# ===========================================================================
# Tests: Phase 4 — project header + raw-context disk cache
# ===========================================================================

class TestProjectHeader:
    def test_header_includes_basic_fields(self, tmp_path, api):
        # Make a tiny mock project: a .kicad_pro and one schematic file.
        pro = tmp_path / "demo.kicad_pro"
        pro.write_text("{}", encoding="utf-8")
        (tmp_path / "demo.kicad_sch").write_text("(kicad_sch (version 20231120))", encoding="utf-8")

        header = api._build_project_header(str(pro))
        assert "Active Project" in header
        assert "demo" in header

    def test_notes_are_in_the_prompt_once(self, tmp_path, api):
        (tmp_path / "demo.kicad_pro").write_text("{}", encoding="utf-8")
        (tmp_path / "KIASSIST.md").write_text("Use JLC parts.", encoding="utf-8")
        api._current_project_path = str(tmp_path / "demo.kicad_pro")
        assert api._build_system_prompt().count("Use JLC parts.") == 1

    def test_prompt_follows_changes_to_the_design(self, tmp_path, api):
        (tmp_path / "demo.kicad_pro").write_text("{}", encoding="utf-8")
        api._current_project_path = str(tmp_path / "demo.kicad_pro")
        assert "new.kicad_sch" not in api._build_system_prompt()
        (tmp_path / "new.kicad_sch").write_text("(kicad_sch (version 20231120))")
        assert "new.kicad_sch" in api._build_system_prompt()


class TestRawContextDiskCache:
    def test_warm_writes_disk_cache(self, tmp_path, api):
        pro = tmp_path / "demo.kicad_pro"
        pro.write_text("{}", encoding="utf-8")
        api._warm_raw_context_cache(str(pro))
        cache_file = tmp_path / ".kiassist" / "context.json"
        assert cache_file.exists()
        import json
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        assert "signature" in cached and "raw" in cached
        assert api._raw_context_cache is not None

    def test_warm_reuses_disk_cache_on_match(self, tmp_path, api):
        pro = tmp_path / "demo.kicad_pro"
        pro.write_text("{}", encoding="utf-8")
        api._warm_raw_context_cache(str(pro))
        first_raw = api._raw_context_cache
        # Reset in-memory cache; the disk cache must repopulate it.
        api._raw_context_cache = None
        api._warm_raw_context_cache(str(pro))
        assert api._raw_context_cache == first_raw


class TestSecondaryProvider:
    def test_secondary_provider_lazy(self, api):
        # No-op: just verify the helper exists and returns None when
        # nothing is configured (or some provider when defaults work).
        result = api._get_or_create_secondary_provider()
        assert result is None or hasattr(result, "chat_stream")


class TestToolDispatch:
    """Calls the real MCP tools the way the chat does."""

    def _run(self, api, tool, /, **arguments):
        content, is_error = asyncio.run(api._execute_mcp_tool(tool, arguments))
        return json.loads(content), is_error

    def test_library_from_creation_to_reading(self, api, tmp_path):
        library = str(tmp_path / "mine.kicad_sym")
        for name, more in (
            ("symbol_lib_create_symbol", {
                "name": "REG", "pins": [{"number": "1", "name": "IN", "type": "power_in"}],
            }),
            ("symbol_lib_modify_symbol", {
                "name": "REG", "add_pins": [{"number": "2", "name": "OUT", "type": "power_out"}],
            }),
        ):
            result, is_error = self._run(api, name, path=library, **more)
            assert not is_error, result
        result, _ = self._run(api, "symbol_lib_get_symbol", path=library, name="REG")
        assert [pin["name"] for pin in result["data"]["pins"]] == ["IN", "OUT"]

    def test_error_of_a_tool_reaches_the_model(self, api):
        result, is_error = self._run(api, "schematic_open", path="/nonexistent/a.kicad_sch")
        assert is_error and result["status"] == "error"

    def test_unknown_tool(self, api):
        content, is_error = asyncio.run(api._execute_mcp_tool("no_such_tool", {}))
        assert is_error and "no_such_tool" in content


@pytest.mark.parametrize("chosen", ["", "board.kicad_pro"])
def test_project_libraries_are_found_by_folder_and_by_file(api, tmp_path, chosen):
    """KiCad reports a project's folder, the list of recent projects its file."""
    project = tmp_path / "board"
    project.mkdir()
    (project / "board.kicad_pro").write_text("{}")
    assert api.set_project_path(str(project / chosen))["success"]
    (project / "own.kicad_sym").write_text("(kicad_symbol_lib)")
    (project / "sym-lib-table").write_text(
        '(sym_lib_table (lib (name "own")(type "KiCad")(uri "${KIPRJMOD}/own.kicad_sym")(options "")(descr "")))'
    )
    assert "own" in [one["id"] for one in api.get_part_targets()["libraries"]]
    assert api._library_index._project_dir == str(project)


class TestReviewAndShow:
    @pytest.fixture
    def opened(self, api, tmp_path, monkeypatch):
        """The API with a project whose circuit has two parts."""
        from kiassist_utils.kicad.circuit import Circuit, Part, Pin

        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (tmp_path / name).write_text("")
        circuit = Circuit([
            Part("R1", pins=[Pin("R1", "1", net="/SDA"), Pin("R1", "2", net="+3V3")]),
            Part("U1", pins=[Pin("U1", "4", net="/SDA"), Pin("U1", "5", net="Net-(U1-FB)"), Pin("U1", "6")]),
        ])
        monkeypatch.setattr("kiassist_utils.design_api.read_circuit", lambda path: circuit)
        assert api.set_project_path(str(tmp_path))["success"]
        return api

    def test_names_to_click_on(self, api, opened):
        names = opened.get_design_names()
        assert names["parts"] == [
            {"reference": "R1", "value": "", "sheet": "/", "pins": 2}, {"reference": "U1", "value": "", "sheet": "/", "pins": 3},
        ]
        assert sorted((net["name"], net["pins"]) for net in names["nets"]) == [("+3V3", 1), ("/SDA", 2)]

    def test_no_project_is_open(self, api):
        assert not api.start_review()["success"] and not api.show_in_kicad(["R1"])["success"]
        assert api.get_design_names()["parts"] == [] and api.get_review()["review"]["path"] == ""

    def test_show_looks_in_the_schematic_first(self, opened, tmp_path, monkeypatch):
        from kiassist_utils.kicad.session import KiCadError

        asked = []

        def show(path, references, ids, nets):
            asked.append(Path(path).suffix)
            if path.endswith(".kicad_sch"):
                raise KiCadError("The schematic is not open.")
            return {"shown": 1}

        monkeypatch.setattr("kiassist_utils.design_api.kicad_editor.show", show)
        assert opened.show_in_kicad(["R1"]) == {"success": True, "shown": 1}
        assert opened.show_in_kicad(["R1"], board=False) == {"success": False, "error": "The schematic is not open."}
        assert asked == [".kicad_sch", ".kicad_pcb", ".kicad_sch"]

    def test_parts_list(self, opened, tmp_path, monkeypatch):
        from kiassist_utils.kicad.bom import bill_of_materials
        from kiassist_utils.kicad.circuit import Circuit, Part

        parts = [Part("R1", value="10k", lib_id="Device:R", fields={"LCSC": "C1"})]

        def read(path, boards, prices=False, cancel=None, progress=None):
            bom = bill_of_materials(Circuit(parts), boards)
            bom.has_offers = prices
            return bom

        written = []
        monkeypatch.setattr("kiassist_utils.design_api.read_bom", read)
        monkeypatch.setattr("kiassist_utils.design_api.to_csv", lambda bom, style: written.append(bom.has_offers) or "10k\r\n")
        assert opened.get_bom(5, True)["bom"]["lines"][0]["needed"] == 5
        assert opened.save_bom(5) == {"success": True, "path": str(tmp_path / "board-parts.csv")}
        assert (tmp_path / "board-parts.csv").read_bytes().endswith(b"10k\r\n")
        parts.append(Part("R2", value="1k", lib_id="Device:R"))
        assert opened.save_bom(5, "jlcpcb")["path"].endswith("board-parts-jlcpcb.csv")
        assert written == [True, False]  # prices of an older design are not used

    def test_order(self, opened, tmp_path, monkeypatch):
        from kiassist_utils.kicad.fabrication import NotReady
        from kiassist_utils.kicad.order_check import STANDARD_LIMITS, Gate, GateItem

        gate = Gate("board", "", [GateItem("x", "blocker", "Not routed.")], [], STANDARD_LIMITS[2], "11.0.0", "")

        def make(path, options):
            raise NotReady(gate, gate.blockers)

        monkeypatch.setattr("kiassist_utils.design_api.check_for_order", lambda path, bom: gate)
        monkeypatch.setattr("kiassist_utils.design_api.make_package", make)
        assert opened.check_order()["check"]["items"][0]["message"] == "Not routed."
        refused = opened.make_order_files()
        assert not refused["success"] and refused["check"]["items"][0]["id"] == "x"

    def test_only_folders_of_the_project_are_opened(self, opened, tmp_path, monkeypatch):
        started = []
        monkeypatch.setattr("kiassist_utils.design_api.subprocess.Popen", started.append)
        (tmp_path / "fabrication").mkdir()
        assert opened.open_order_folder(str(tmp_path / "fabrication"))["success"]
        assert not opened.open_order_folder(str(tmp_path.parent))["success"]
        assert not opened.open_order_folder(str(tmp_path / "board.kicad_pcb"))["success"]
        assert len(started) == 1 and started[0][-1] == str((tmp_path / "fabrication").resolve())

    def test_one_job_at_a_time_and_it_can_be_stopped(self, opened, monkeypatch):
        import threading

        from kiassist_utils.cancellation import Cancelled, is_cancelled

        started = threading.Event()

        def slow(path):
            started.set()
            while not is_cancelled():
                time.sleep(0.01)
            raise Cancelled("Stopped by the user.")

        monkeypatch.setattr("kiassist_utils.design_api.list_versions", slow)
        answers = []
        thread = threading.Thread(target=lambda: answers.append(opened.list_design_versions()))
        thread.start()
        assert started.wait(5)
        assert "still working" in opened.check_order()["error"]
        opened.cancel_design_job()
        thread.join(5)
        assert not answers[0]["success"] and answers[0]["cancelled"]

    def test_the_next_job_waits_for_one_that_was_stopped(self, opened, monkeypatch):
        """A new search must not be refused because the last one still waits for an answer."""
        import threading

        from kiassist_utils.cancellation import is_cancelled

        started, answered, order = threading.Event(), threading.Event(), []

        def slow(path):
            order.append("first")
            started.set()
            assert answered.wait(5) and is_cancelled()
            return []

        monkeypatch.setattr("kiassist_utils.design_api.list_versions", slow)
        monkeypatch.setattr("kiassist_utils.design_api.search_parts", lambda *_, **__: order.append("not wanted"))
        monkeypatch.setattr("kiassist_utils.design_api.check_for_order", lambda *_, **__: order.append("last") or 1 / 0)
        jobs = [threading.Thread(target=opened.list_design_versions), threading.Thread(target=lambda: opened.find_parts("X1"))]
        jobs[0].start()
        assert started.wait(5)
        opened.cancel_design_job()
        jobs[1].start()
        while len(opened._jobs) < 2:
            time.sleep(0.01)
        assert "still working" in opened.list_design_versions()["error"]
        opened.cancel_design_job()  # the waiting one, too
        answered.set()
        for job in jobs:
            job.join(5)
        with pytest.raises(ZeroDivisionError):
            opened.check_order()
        assert order == ["first", "last"] and not opened._jobs

    def test_parts_are_found_with_and_without_a_project(self, api, tmp_path, monkeypatch):
        from kiassist_utils.kicad.part_search import PartSearch
        from kiassist_utils.kicad.session import KiCadError

        asked = []

        def search(words, path, **more):
            asked.append((words, path, more["max_price"], more["quantity"], more["order"]))
            more["progress"]("Asking JLCPCB")
            if words == "nobody":
                raise KiCadError("JLCPCB did not answer. Try again later.")
            return PartSearch([words], more["quantity"])

        monkeypatch.setattr("kiassist_utils.design_api.search_parts", search)
        assert api.find_parts("LDO")["parts"]["searched"] == "LDO"
        for name in ("board.kicad_pro", "board.kicad_sch"):
            (tmp_path / name).write_text("")
        assert api.set_project_path(str(tmp_path))["success"]
        assert api.find_parts("LDO", 0.5, 10, "price")["success"]
        assert asked == [("LDO", "", None, 1, "common"), ("LDO", str(tmp_path / "board.kicad_sch"), 0.5, 10, "price")]
        assert api.find_parts("nobody") == {"success": False, "error": "JLCPCB did not answer. Try again later."}

    def test_supplies_pins_and_requirements(self, opened):
        from kiassist_utils.kicad.requirements_check import Requirements

        tree = opened.get_power_tree()
        assert [rail["net"] for rail in tree["tree"]["rails"]] == ["+3V3"]
        assert [part["reference"] for part in tree["parts"]] == ["U1"]
        assert opened.get_pinout("U1")["pins"][0]["net"] == "/SDA"
        assert not opened.get_pinout("U9")["success"]
        requirements = Requirements(opened._current_project_path)
        assert opened.get_requirements()["requirements"] == []
        assert not opened.remove_requirement("nope")["success"]
        assert requirements.load() == []

    def test_the_reviewer_stays_in_the_project(self, opened, tmp_path):
        schematic = str(tmp_path / "board.kicad_sch")
        sheet = str(tmp_path / "power.kicad_sch")
        assert opened._in_project({"path": sheet, "query": "U1"}) == {"path": sheet, "query": "U1"}
        for outside in ("/etc/passwd", str(tmp_path) + "2/a.kicad_sch", str(tmp_path / ".." / "a.kicad_sch")):
            assert opened._in_project({"path": outside}) == {"path": schematic}

    def test_review_needs_a_model_with_tools(self, opened, monkeypatch):
        provider = _FakeProvider()
        provider.supports_tool_calling = lambda: False
        monkeypatch.setattr(opened, "_get_or_create_provider", lambda model: provider)
        assert "can use tools" in opened.start_review(True)["error"]


class TestRouter:
    """The program that routes boards, in the settings."""

    def test_install_and_remove(self, api, monkeypatch):
        there = []
        monkeypatch.setattr(router_install, "install_router", lambda: there.append(1))
        monkeypatch.setattr(router_install, "remove_router", there.clear)
        monkeypatch.setattr(router_install, "find_router", lambda: there or None)
        before = api.get_router()
        assert before["success"] and not before["installed"] and before["licence"] == "MIT" and before["download_mb"] > 0
        assert api.install_router()["installed"] and not api.remove_router()["installed"]

    def test_it_says_why_it_did_not_work(self, api, monkeypatch):
        def fail():
            raise KiCadError("There is no internet.")

        monkeypatch.setattr(router_install, "install_router", fail)
        answer = api.install_router()
        assert (answer["success"], answer["error"], answer["installed"]) == (False, "There is no internet.", False)
