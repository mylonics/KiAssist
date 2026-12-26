"""Main KiAssist application module using pywebview."""

import asyncio
import atexit
import contextlib
import functools
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set
import webview

from .api_key import ApiKeyStore
from .attention import Attention
from .ai.agent_cli import AgentStatus, JsonProcess
from .ai.agents import AGENTS, AgentStatuses, describe_agent
from .ai.base import (
    EFFORT_LEVELS, AIImage, AIMessage, AIProvider, AIToolCall, AIToolResult, WebAnswer, key_was_rejected,
)
from .beside_api import BesideCalls
from .board_api import BoardCalls
from .call_guard import CallGuard
from .cancellation import Cancelled
from .chats_api import ENOUGH, ONLY_READS, SIDE_STEPS, ChatCalls, may_run_beside, told_beside
from .chat_tools import (
    ASK_USER_NAME, PROPOSE_PLAN_NAME, UPDATE_PLAN_NAME, ChatToolError, describe_answers, describe_plan_answer,
    make_plan, make_question, open_steps, update_plan,
)
from .library_api import LibraryCalls
from .local_llm import LocalModelManager
from .message_api import MessageCalls, for_model, read_images
from .kicad.board_button import SHOW_DOCK
from .kicad.design import fingerprint
from .kicad import router_install, selection as kicad_selection, setup as kicad_setup
from .kicad.drafts import Draft, drafts
from .kicad.kept import kept
from .kicad.session import KiCadError, running_editors
from .part_api import PartCalls
from .recent_projects import RecentProjectsStore, validate_kicad_project_path, find_file_in_dir
from .requirements_wizard import (
    get_default_questions,
    check_requirements_file,
    get_requirements_content,
    save_requirements_file,
    build_refine_prompt,
    build_synthesize_prompt,
    parse_refined_questions,
    parse_synthesized_docs,
    INITIAL_QUESTIONS_COUNT,
)
from .context.history import ConversationStore, whole_tool_calls
from .context.prompts import SystemPromptBuilder
from .context.requirements import RequirementsManager, ContextState
from .context.sent import SentChats, last_note
from .context.skills import list_skills
from .context.project_files import project_dir as project_folder, project_signature
from .context.tokens import ContextWindowManager, usage_to_tokens
from .context.tool_results import PAGE_TOOL_NAME
from .ai.llm_logger import llm_logger
from .config_keys import ConfigKeys
from .config_store import kiassist_home, load_config, project_store, update_config
from .events import EventHub
from .llama_engine import EngineManager
from . import tool_texts
from .runs import Run
from .server import DEFAULT_PORT, LocalServer, server_key
from .tool_catalog import (
    CHAT_TOOLS,
    LOAD_SKILL_NAME,
    LOAD_TOOLS_NAME,
    PLACE,
    answer_chat_tool,
    build_tool_list,
    visible_tools,
)
from .tool_policy import Access, CallReview, outside_read, path_problem, review
from .tool_runner import ToolRunner, run_round
from .waiting_api import WaitingCalls

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Provider metadata registry
# ---------------------------------------------------------------------------

_PROVIDER_REGISTRY: List[Dict[str, Any]] = [
    {
        "id": "gemini",
        "name": "Google Gemini",
        "models": [
            {"id": "gemini-4-carbon", "name": "Gemini 4 Carbon"},
            {"id": "gemini-helium", "name": "Gemini Helium"},
            {"id": "gemini-3.5-flash-lite", "name": "Gemini 3.5 Flash-Lite"},
        ],
        "default_model": "gemini-helium",
        "key_url": "https://aistudio.google.com/apikey",
        "key_prefix": "AIza",
        "key_min_length": 30,
    },
    {
        "id": "claude",
        "name": "Anthropic Claude",
        "models": [
            # Shortcuts that always mean the current model of each line; the
            # full list comes from the Models API (fetch_provider_models).
            {"id": "sonnet", "name": "Claude Sonnet 5.5"},
            {"id": "haiku", "name": "Claude Haiku 5.5"},
            {"id": "opus", "name": "Claude Opus 5.5"},
        ],
        "default_model": "sonnet",
        "key_url": "https://platform.claude.com/settings/keys",
        "key_prefix": "sk-ant-",
        "key_min_length": 30,
    },
    {
        # Claude Code and Codex are programs that the user has signed in to,
        # so that a subscription pays instead of an API key.
        "id": "claude-code",
        "name": "Claude Code",
        # Until the program has told which models there are.
        "models": [
            {"id": "sonnet", "name": "Claude Sonnet"},
            {"id": "haiku", "name": "Claude Haiku"},
            {"id": "opus", "name": "Claude Opus"},
        ],
        "default_model": "sonnet",
        "key_url": "",
        "key_prefix": "",
        "key_min_length": 0,
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "models": [
            {"id": "gpt-6.3-astra", "name": "GPT-6.3 Astra"},
            {"id": "gpt-6.2-sol", "name": "GPT-6.2 Sol"},
            {"id": "gpt-6-luna", "name": "GPT-6 Luna"},
        ],
        "default_model": "gpt-6.2-sol",
        "key_url": "https://platform.openai.com/api-keys",
        "key_prefix": "sk-",
        "key_min_length": 20,
    },
    {
        "id": "codex",
        "name": "Codex",
        "models": [{"id": "default", "name": "Codex default"}],
        "default_model": "default",
        "key_url": "",
        "key_prefix": "",
        "key_min_length": 0,
    },
    {
        "id": "local",
        "name": "Local Model",
        "models": [
            {"id": "llama3.2", "name": "Llama 3.2"},
            {"id": "llama3.1", "name": "Llama 3.1"},
            {"id": "mistral", "name": "Mistral"},
            {"id": "codellama", "name": "Code Llama"},
            {"id": "deepseek-r1", "name": "DeepSeek R1"},
            {"id": "qwen2.5-coder", "name": "Qwen 2.5 Coder"},
            {"id": "phi4", "name": "Phi-4"},
        ],
        "default_model": "llama3.2",
        # Local models require no remote key URL – the server runs locally.
        "key_url": "",
        "key_prefix": "",
        "key_min_length": 0,
    },
    {
        "id": "gemma4",
        "name": "Gemma 4 (Local)",
        "models": [
            {"id": "gemma4-e2b-q4_k_m", "name": "Gemma 4 E2B (Q4_K_M)"},
            {"id": "gemma4-e4b-q4_k_m", "name": "Gemma 4 E4B (Q4_K_M)"},
            {"id": "gemma4-26b-a4b-q4_k_m", "name": "Gemma 4 26B-A4B (Q4_K_M)"},
            {"id": "gemma4-31b-q4_k_m", "name": "Gemma 4 31B (Q4_K_M)"},
        ],
        "default_model": "gemma4-e2b-q4_k_m",
        # Gemma 4 runs entirely locally — no API key needed.
        "key_url": "",
        "key_prefix": "",
        "key_min_length": 0,
    },
]


#: Providers that answer only with an API key.
_NEED_A_KEY = {"claude", "openai", "gemini"}


def _rejected(provider_id: str) -> str:
    """Say in words that a provider does not accept the saved API key."""
    name = next(p["name"] for p in _PROVIDER_REGISTRY if p["id"] == provider_id)
    return f"{name} does not accept the saved API key. Enter it again."


#: Models of providers that tell only later which ones they have.
_LISTED_LATER = {
    "gemini": re.compile(r"gemini-"),
    "claude": re.compile(r"claude-"),
    "claude-code": re.compile(r"claude-|fable$"),
    "openai": re.compile(r"gpt-|chatgpt-|o\d"),
    "codex": re.compile(r"gpt-|codex-|o\d"),
}


def _current_model(provider_id: str, model: str) -> str:
    """Return the model that took the place of a saved one, or *model* itself."""
    if provider_id == "gemini":
        from .ai.gemini import resolve_model
    elif provider_id == "openai":
        from .ai.openai import resolve_model
    else:
        return model
    return resolve_model(model)


#: Providers whose models can put more or less work into a reply.
_EFFORT_KEYS = {
    "claude": ConfigKeys.CLAUDE_EFFORT,
    "claude-code": ConfigKeys.CLAUDE_CODE_EFFORT,
    "codex": ConfigKeys.CODEX_EFFORT,
}

#: Added for a provider that cannot load tools later.
_TOOLS_ARE_LOADED = "All tools are loaded from the start. There is no `load_tools`, whatever is said about it above."

#: About what a picture of a sheet costs with any provider.
_TOKENS_PER_IMAGE = 1_500


def _estimate_tokens(msg: AIMessage) -> int:
    """Rough token estimate (~4 chars/token) for history trimming."""
    size = len(msg.content or "")
    for tc in msg.tool_calls:
        size += len(tc.name) + len(json.dumps(tc.arguments, ensure_ascii=False, default=str))
    for tr in msg.tool_results:
        size += len(tr.content or "")
    images = len(msg.images) + sum(len(tr.images) for tr in msg.tool_results)
    return size // 4 + 4 + images * _TOKENS_PER_IMAGE


#: Marks history entries that are shown as part of the reply they belong to.
_INLINE: Dict[str, Any] = {"inline": True}

_STOP_HERE = (
    "[KiAssist, not the user] The user wants you to stop here. Do not call any more tools. "
    "Say in a few sentences what is done, what is left, and what state the design is in."
)


#: Tools that work out a change on a copy, in a KiCad of their own.
DRAFT_TOOLS = ("kicad_draft",)


def _as_messages(corrections: List[Dict[str, Any]]) -> List[AIMessage]:
    return [
        AIMessage(role="user", content=entry["text"], images=entry.get("images") or []) for entry in corrections
    ]


def _fingerprints(paths: Any) -> Dict[str, str]:
    found = {}
    for path in paths:
        try:
            found[path] = fingerprint(path)
        except (KiCadError, OSError) as exc:
            logger.debug("Could not look at %s: %s", path, exc)
    return found


def _pictures_of(tool: str, content: str, sees: bool) -> tuple[str, List[AIImage]]:
    """Return a tool's answer without its pictures, and the pictures for a model that sees.

    A draft always comes with one: a model that sees its own drawing notices
    texts on top of each other, which no check reports.
    """
    if tool in DRAFT_TOOLS:
        try:
            draft = drafts.get(json.loads(content)["data"]["draft_id"])
            return content, [AIImage(draft.pictures[0].for_model())] if sees and draft.pictures else []
        except (KiCadError, ValueError, KeyError, TypeError) as exc:
            logger.debug("No picture for the draft: %s", exc)
            return content, []
    if '"images"' not in content:
        return content, []
    try:
        answer = json.loads(content)
        urls = answer["data"].pop("images")
        images = read_images(urls)
    except (ValueError, KeyError, TypeError, AttributeError):
        return content, []
    if not sees:
        answer["data"]["note"] = "There are pictures, but this model cannot see them. The user does not get them either."
        images = []
    return json.dumps(answer, ensure_ascii=False), images


def _with_answer(content: str, placed: AIToolResult) -> str:
    """Return a tool's answer about a draft together with what came of placing it."""
    try:
        said = json.loads(placed.content)
    except ValueError:
        said = placed.content  # the user declined
    return json.dumps({**json.loads(content), "kicad_place": said}, ensure_ascii=False)


def _draft_in(content: str) -> Optional[Draft]:
    """Return the draft that a tool's answer is about, or ``None`` when the answer was too long and got cut."""
    try:
        return drafts.get(json.loads(content)["data"]["draft_id"])
    except (KiCadError, ValueError, KeyError, TypeError):
        return None


def _not_placed(content: str, draft: Draft) -> str:
    """Say first in the answer about *draft* that the design is as before, which models forget over the rest."""
    if reasons := draft.reasons_to_look():
        said = (
            f"The design has not changed, and the user has not seen this draft, because it has {' and '.join(reasons)}. "
            f"Make a corrected draft, or call kicad_place with {draft.id} if it is right as it is."
        )
    else:
        said = f"The design has not changed yet. Look at the draft, then call kicad_place with {draft.id}."
    return json.dumps({"not_placed": said, **json.loads(content)}, ensure_ascii=False)


async def _iterate_with_cancel(agen: Any, cancel: threading.Event, poll: float = 0.2):
    """Iterate an async generator, stopping promptly when *cancel* is set.

    Unlike checking the flag between chunks, this also interrupts long
    silent waits (a local model evaluating a large prompt), and it closes
    the provider's stream so the server stops generating.
    """
    it = agen.__aiter__()
    try:
        while not cancel.is_set():
            next_chunk = asyncio.ensure_future(it.__anext__())
            while True:
                done, _ = await asyncio.wait({next_chunk}, timeout=poll)
                if done:
                    break
                if cancel.is_set():
                    next_chunk.cancel()
                    with contextlib.suppress(BaseException):
                        await next_chunk
                    return
            try:
                chunk = next_chunk.result()
            except StopAsyncIteration:
                return
            yield chunk
    finally:
        with contextlib.suppress(Exception):
            await it.aclose()


class KiAssistAPI(PartCalls, BoardCalls, LibraryCalls, WaitingCalls, BesideCalls, MessageCalls, ChatCalls):
    """The backend.  Windows call its public methods through :mod:`.server`."""

    #: Set by :func:`main`.  Without it there is no dock.
    server: Optional[LocalServer] = None
    _dev_url = ""

    # Config keys — centralised in config_keys.py, aliased here for brevity.
    _CFG_LAST_GEMMA_MODEL = ConfigKeys.LAST_GEMMA_MODEL
    _CFG_PROVIDER = ConfigKeys.PROVIDER
    _CFG_MODEL = ConfigKeys.MODEL
    _CFG_SECONDARY_PROVIDER = ConfigKeys.SECONDARY_PROVIDER
    _CFG_SECONDARY_MODEL = ConfigKeys.SECONDARY_MODEL
    _CFG_LAST_SYM_LIB = ConfigKeys.LAST_SYM_LIB
    _CFG_LAST_FP_LIB = ConfigKeys.LAST_FP_LIB
    _CFG_LAST_MODELS_DIR = ConfigKeys.LAST_MODELS_DIR
    _CFG_LLAMA_BACKEND = ConfigKeys.LLAMA_BACKEND
    _CFG_LOCAL_N_CTX = ConfigKeys.LOCAL_N_CTX
    _CFG_LOCAL_TOOLS = ConfigKeys.LOCAL_TOOLS_ENABLED

    # How long cached probe results stay fresh (seconds).
    _KICAD_CACHE_TTL = 10.0
    _LOCAL_MODELS_CACHE_TTL = 15.0

    def __init__(self):
        """Initialize the backend API."""
        self.api_key_store = ApiKeyStore()
        self.current_provider: Optional[AIProvider] = None
        self.current_provider_name: str = "gemma4"
        self.current_model: str = "gemma4-e2b-q4_k_m"
        # Secondary (lightweight/cheap) model used for simple tasks
        self.secondary_provider: Optional[AIProvider] = None
        self.secondary_provider_name: str = "gemma4"
        self.secondary_model: str = "gemma4-e2b-q4_k_m"
        self.recent_projects_store = RecentProjectsStore()
        self._engine = EngineManager(changed=self._providers_changed)
        self._local_model_manager = LocalModelManager(engine=self._engine, changed=self._providers_changed)
        self._local_model_manager.set_preferred_backend(
            self._get_config().get(self._CFG_LLAMA_BACKEND, "auto")
        )
        # Probe caches: (timestamp, value)
        self._kicad_cache: tuple = (0.0, [])
        self._local_models_cache: tuple = (0.0, None)
        self._local_probe_running = False
        # Model lists fetched from provider APIs (fetch_provider_models),
        # accepted by model validation alongside the static registry.
        self._fetched_models: Dict[str, List[Dict[str, str]]] = {}
        # Providers that answered that they do not accept the saved key.
        self._rejected_keys: Set[str] = set()
        self._agents = AgentStatuses(changed=self._providers_changed)
        self._shutdown_done = False
        self.current_session_id: Optional[str] = None
        self._current_project_path: Optional[str] = None
        # System prompt builder for injecting project/PCB context
        self._prompt_builder = SystemPromptBuilder()
        # Every tool the model can use, read from the MCP server once.
        self._tool_list: Optional[List[Dict[str, Any]]] = None
        self._tool_skills: tuple = ()  # the skills that list names
        # ContextWindowManager is provider-specific; cache one per
        # provider name so we don't pay for re-instantiation each turn.
        self._ctx_managers: Dict[str, "ContextWindowManager"] = {}
        # Project context caches (cleared on project switch / new session)
        self._raw_context_cache: Optional[str] = None
        self._synthesized_context_cache: Optional[str] = None
        # Tiny "always-on" project header (small enough to inject every turn)
        self._project_header_cache: Optional[str] = None
        # State of the project's files when the caches above were built
        self._project_signature: Optional[str] = None
        # Context lifecycle state (RequirementsManager-backed)
        self._requirements_manager: Optional[RequirementsManager] = None
        self._context_lifecycle: Dict[str, Any] = self._default_lifecycle_state()
        #: Tells the windows what happens.
        self.events = EventHub()
        # The latest reply, running or finished.  A reply that is being
        # stopped keeps its own Run, so it cannot touch the next one.
        # Guarded by ``events.lock``.
        self._run: Optional[Run] = None
        self._tool_runner = ToolRunner()
        self._start_design_calls()
        self._start_part_calls()
        self._start_library_calls()
        self._start_waiting_calls()
        self._start_chat_calls()
        self._attention = Attention(self.events, self._name_of_project, lambda: self.server is not None and self.server.looking)
        # Chat sessions in which the user allowed edits without asking.
        self._edits_allowed: set[str] = set()
        #: What the user let the assistant read: files outside the project, datasheets from unknown sites.
        self._reads_allowed: set[str] = set()
        # The designs as the model of each chat last saw them, by path.
        self._seen_designs: Dict[str, Dict[str, str]] = {}
        self._sent_chats = SentChats()
        # Persistent event loop for async streaming (avoids closing the loop
        # between calls which would destroy the genai client's async session)
        self._async_loop = asyncio.new_event_loop()
        self._async_thread = threading.Thread(
            target=self._async_loop.run_forever, daemon=True
        )
        self._async_thread.start()

        # Pre-built library index for fast symbol/footprint search
        from .importer.library_index import LibraryIndex
        self._library_index = LibraryIndex(defer_cache_load=True)
        # The UI selects a project within moments of starting, which needs
        # a (project-specific) scan anyway; wait briefly so startup does one
        # full library scan instead of two.
        self._index_build_started = False
        self._index_lock = threading.Lock()
        self._index_timer = threading.Timer(8.0, self._start_library_index)
        self._index_timer.daemon = True
        self._index_timer.start()

        # Restore persisted model selections from config
        self._restore_model_selections()

        # If no provider/model was explicitly persisted, pick a default
        # that's actually ready (cloud key configured / Ollama reachable
        # / a Gemma model already downloaded) instead of always shipping
        # the user into the Gemma onboarding flow.  See
        # ``_pick_default_provider``.
        try:
            self._pick_default_provider()
        except Exception:
            logger.exception("Failed to auto-pick a default provider")

        # Cache of the last system prompt + tool list actually sent to
        # the model.  Powers the "Show context sent" affordance and the
        # "Diff Project Context vs LLM Context" view in the right panel.
        self._last_system_prompt: str = ""
        self._last_tool_names: List[str] = []

        # Auto-start last Gemma server in background so it's ready by the
        # time the user sends a message.
        self._auto_start_last_server()

    def _start_library_index(self, rebuild: bool = False) -> None:
        """Start the background library scan (once), or rebuild it."""
        with self._index_lock:
            first = not self._index_build_started
            self._index_build_started = True
        if first:
            self._index_timer.cancel()
            self._library_index.build_async()
        elif rebuild:
            self._library_index.rebuild_async()

    # ------------------------------------------------------------------
    # Context lifecycle helpers
    # ------------------------------------------------------------------

    # Maximum number of question rounds before forcing finalization.
    _MAX_QUESTION_ROUNDS = 2

    @staticmethod
    def _default_lifecycle_state() -> Dict[str, Any]:
        """Return a fresh context-lifecycle state dict."""
        return {
            "state": "idle",
            "raw_context": "",
            "questions": [],
            "current_question_index": 0,
            "answers": [],
            "requirements": "",
            "synthesized_context": "",
            "error": "",
            "wizard_phase": False,
            "question_round": 0,
        }

    def _ensure_requirements_manager(self) -> Optional[RequirementsManager]:
        """Lazily create a :class:`RequirementsManager` for the active project."""
        if not self._current_project_path:
            return None
        if self._requirements_manager is None or str(
            self._requirements_manager.project_dir
        ) != self._project_dir:
            self._requirements_manager = RequirementsManager(self._current_project_path)
        return self._requirements_manager

    # ------------------------------------------------------------------
    # Config persistence helpers
    # ------------------------------------------------------------------

    def _get_config(self) -> Dict[str, Any]:
        """Load the full ``config.json`` dictionary (see :mod:`config_store`)."""
        return load_config()

    def _save_config_field(self, key: str, value: Any) -> None:
        """Persist a single key in ``config.json`` (atomic, thread-safe)."""
        try:
            update_config({key: value})
        except OSError:
            logger.warning("Failed to save config key %s", key, exc_info=True)

    def _restore_model_selections(self) -> None:
        """Restore provider/model selections from ``~/.kiassist/config.json``."""
        config = self._get_config()
        valid_ids = {p["id"] for p in _PROVIDER_REGISTRY}

        saved_provider = config.get(self._CFG_PROVIDER)
        saved_model = config.get(self._CFG_MODEL)
        if saved_provider and saved_provider in valid_ids:
            self.current_provider_name = saved_provider
            if saved_model:
                self.current_model = _current_model(saved_provider, saved_model)

        saved_sec_provider = config.get(self._CFG_SECONDARY_PROVIDER)
        saved_sec_model = config.get(self._CFG_SECONDARY_MODEL)
        if saved_sec_provider and saved_sec_provider in valid_ids:
            self.secondary_provider_name = saved_sec_provider
            if saved_sec_model:
                self.secondary_model = _current_model(saved_sec_provider, saved_sec_model)

        logger.info(
            "Restored model selections: primary=%s/%s, secondary=%s/%s",
            self.current_provider_name, self.current_model,
            self.secondary_provider_name, self.secondary_model,
        )

    def _providers_changed(self) -> None:
        """Tell every window, as each of them shows who answers and lets the user choose."""
        self.events.publish("providers")

    def _persist_model_selections(self) -> None:
        """Save current provider/model selections to config file."""
        try:
            update_config({
                self._CFG_PROVIDER: self.current_provider_name,
                self._CFG_MODEL: self.current_model,
                self._CFG_SECONDARY_PROVIDER: self.secondary_provider_name,
                self._CFG_SECONDARY_MODEL: self.secondary_model,
            })
        except OSError:
            logger.warning("Failed to persist model selections", exc_info=True)
        self._providers_changed()

    # ------------------------------------------------------------------
    # Local model settings
    # ------------------------------------------------------------------

    def _local_n_ctx(self) -> Optional[int]:
        """Configured llama-server context size (None = default, 0 = auto-fit)."""
        value = self._get_config().get(self._CFG_LOCAL_N_CTX)
        return value if isinstance(value, int) and value >= 0 else None

    def _local_tools_enabled(self) -> bool:
        return bool(self._get_config().get(self._CFG_LOCAL_TOOLS, True))

    # ------------------------------------------------------------------
    # Provider readiness helpers
    # ------------------------------------------------------------------

    def _provider_ready_reason(self, provider_id: str) -> Optional[str]:
        """Return ``None`` if *provider_id* is ready, else a human reason."""
        if provider_id == "gemma4":
            try:
                downloaded = self._local_model_manager.get_downloaded_models()
                if not downloaded:
                    return "No Gemma model downloaded."
            except Exception as exc:
                return f"Gemma model manager unavailable: {exc}"
            if self._engine.find_server_binary() is None:
                return "The llama.cpp inference engine is not installed."
            return None
        if provider_id == "local":
            try:
                detected = self._cached_local_models(blocking=False)
            except Exception as exc:
                return f"Local model server unavailable: {exc}"
            if not detected.get("success") or not detected.get("models"):
                base_url = self._get_local_base_url()
                err = detected.get("error") if isinstance(detected, dict) else None
                msg = err or f"Ollama server not reachable at {base_url}"
                return msg
            return None
        if provider_id in AGENTS:
            return self._agents.last(provider_id).problem or None
        # Cloud providers — need an API key.
        if not self.api_key_store.has_api_key(provider_id):
            entry = next(
                (p for p in _PROVIDER_REGISTRY if p["id"] == provider_id),
                None,
            )
            label = entry["name"] if entry else provider_id
            return f"No API key configured for {label}."
        if provider_id in self._rejected_keys:
            return _rejected(provider_id)
        return None

    def _key_was_tried(self, provider_id: str, error: Optional[BaseException] = None) -> None:
        """Keep if a provider accepts its API key, as far as an answer tells."""
        if provider_id not in _NEED_A_KEY or (error is not None and not key_was_rejected(error)):
            return
        before = provider_id in self._rejected_keys
        (self._rejected_keys.discard if error is None else self._rejected_keys.add)(provider_id)
        if before != (error is not None):
            self._providers_changed()

    def _validate_model_for_provider(
        self, provider_id: str, model: Optional[str]
    ) -> Optional[str]:
        """Return a canonical model id for *provider_id* / *model*.

        * If *model* is in the provider's static registry, return it.
        * If *model* matches a discovered local/Ollama model, return it.
        * If *model* is gone and has a successor, return that.
        * Otherwise return the provider's ``default_model``.

        Returns ``None`` when the provider id is unknown.
        """
        info = next(
            (p for p in _PROVIDER_REGISTRY if p["id"] == provider_id), None,
        )
        if info is None:
            return None
        valid = {m["id"] for m in info.get("models", [])}
        # Local models can be discovered at runtime via /v1/models.
        if provider_id == "local":
            try:
                detected = self._cached_local_models()
                if detected.get("success"):
                    for m in detected.get("models", []):
                        if isinstance(m, dict) and m.get("id"):
                            valid.add(m["id"])
            except Exception:
                pass
        elif provider_id == "gemma4":
            # Any known variant plus GGUFs the user dropped into the models
            # folder by hand.
            try:
                valid.update(m["id"] for m in self._local_model_manager.get_available_models())
            except Exception:
                pass
        # Models discovered through fetch_provider_models().
        valid.update(m["id"] for m in self._fetched_models.get(provider_id, []) if m.get("id"))
        if model and model in valid:
            return model
        if model:
            model = _current_model(provider_id, model)
        # A model picked from the fetched list in an earlier session.
        listed_later = _LISTED_LATER.get(provider_id)
        if model and listed_later and listed_later.match(model):
            return model
        if provider_id == "gemma4":
            try:
                downloaded = self._local_model_manager.get_downloaded_models()
                if downloaded:
                    return downloaded[0]["id"]
            except Exception:
                pass
        return info.get("default_model")

    def _cached_local_models(self, blocking: bool = True) -> Dict[str, Any]:
        """:meth:`get_local_models` with a short TTL cache.

        With ``blocking=False`` (used by ``get_providers``, which the UI
        calls often and waits on) a stale entry is returned immediately and
        refreshed in the background; before the first probe completes the
        server is reported as "checking".
        """
        stamp, value = self._local_models_cache
        fresh = value is not None and time.monotonic() - stamp < self._LOCAL_MODELS_CACHE_TTL
        if fresh:
            return value
        if not blocking:
            if not self._local_probe_running:
                self._local_probe_running = True

                def _refresh() -> None:
                    try:
                        result = self.get_local_models()
                        self._local_models_cache = (time.monotonic(), result)
                    finally:
                        self._local_probe_running = False

                threading.Thread(target=_refresh, daemon=True, name="local-probe").start()
            return value if value is not None else {
                "success": False, "models": [], "error": "Checking the local model server\u2026",
            }
        value = self.get_local_models()
        self._local_models_cache = (time.monotonic(), value)
        return value

    def _pick_default_provider(self) -> None:
        """Auto-select a ready provider on first run.

        Only acts when no ``provider`` field has been persisted to
        ``~/.kiassist/config.json``.  Tries the following in order and
        commits the first ready candidate:

        1. ``gemma4`` if any Gemma GGUF is already downloaded.
        2. The first cloud provider with a configured API key.
        3. ``local`` if an Ollama server is reachable.

        Claude Code and Codex are left to the user, who may have them for
        other work and not want KiAssist to use up their plan.

        Falls back to leaving the existing default in place (which
        triggers the Gemma onboarding flow in the UI).
        """
        config = self._get_config()
        if config.get(self._CFG_PROVIDER):
            return  # User has an explicit choice — respect it.

        # 1. Gemma if downloaded
        try:
            if self._local_model_manager.get_downloaded_models():
                self.current_provider_name = "gemma4"
                self.current_model = self._local_model_manager.get_downloaded_models()[0]["id"]
                logger.info("Auto-default: gemma4 / %s", self.current_model)
                return
        except Exception:
            pass

        # 2. Cloud provider with key
        for cand in ("gemini", "claude", "openai"):
            try:
                if self.api_key_store.has_api_key(cand):
                    info = next(p for p in _PROVIDER_REGISTRY if p["id"] == cand)
                    self.current_provider_name = cand
                    self.current_model = info["default_model"]
                    logger.info("Auto-default: %s / %s", cand, self.current_model)
                    return
            except Exception:
                continue

        # 3. Local Ollama server reachable
        try:
            detected = self._cached_local_models()
            if detected.get("success") and detected.get("models"):
                first = detected["models"][0]
                model_id = first.get("id") if isinstance(first, dict) else None
                if model_id:
                    self.current_provider_name = "local"
                    self.current_model = model_id
                    logger.info("Auto-default: local / %s", model_id)
                    return
        except Exception:
            pass
        # Otherwise leave the constructor defaults (gemma4 + onboarding).

    def _auto_start_last_server(self) -> None:
        """Auto-start the last-used Gemma server model in a background thread.

        Only starts if a model was previously recorded and is still downloaded.
        Runs in a daemon thread so it doesn't block the UI from loading.
        """
        config = self._get_config()
        last_model = config.get(self._CFG_LAST_GEMMA_MODEL)
        if not last_model:
            return

        # Check the model is still downloaded before starting
        variant = self._local_model_manager._find_variant(last_model)
        if not variant:
            return
        model_path = self._local_model_manager._models_dir / variant["filename"]
        if not model_path.is_file():
            return

        def _start():
            try:
                logger.info("Auto-starting last Gemma server model: %s", last_model)
                result = self._local_model_manager.start_server(last_model)
                if result.get("success"):
                    logger.info("Auto-started Gemma server for %s", last_model)
                else:
                    logger.warning(
                        "Auto-start Gemma server failed: %s",
                        result.get("error", "unknown"),
                    )
            except Exception:
                logger.exception("Auto-start Gemma server error")

        thread = threading.Thread(target=_start, daemon=True, name="gemma-auto-start")
        thread.start()
    
    def echo_message(self, message: str) -> str:
        """Echo a message (for testing).

        Args:
            message: The message to echo

        Returns:
            The echoed message
        """
        return f"Echo: {message}"

    def detect_kicad_instances(self):
        """Detect available KiCad instances.

        Returns:
            List of KiCad instances
        """
        return self._kicad_instances_cached(max_age=0)

    def _kicad_instances_cached(self, max_age: Optional[float] = None) -> List[Dict[str, Any]]:
        """Return detected KiCad instances, re-probing when older than *max_age*."""
        max_age = self._KICAD_CACHE_TTL if max_age is None else max_age
        stamp, value = self._kicad_cache
        if max_age > 0 and time.monotonic() - stamp < max_age:
            return value
        value = [editor.to_dict() for editor in running_editors()]
        self._kicad_cache = (time.monotonic(), value)
        return value

    @property
    def _project_dir(self) -> Optional[str]:
        """The folder of the current project, whether a file or the folder was chosen."""
        return str(project_folder(self._current_project_path)) if self._current_project_path else None

    def _name_of_project(self) -> str:
        return Path(self._current_project_path).stem if self._current_project_path else ""

    @staticmethod
    def _normalize_project_path(path: str) -> str:
        """Canonical project identity: the resolved project *directory*.

        KiCad's IPC reports the project directory while recent-project
        entries hold the ``.kicad_pro`` path; both must map to the same
        project so switching between them doesn't reset the session.
        """
        p = Path(path).expanduser()
        if p.suffix == ".kicad_pro" or p.is_file():
            p = p.parent
        try:
            p = p.resolve()
        except OSError:
            pass
        return os.path.normcase(str(p))

    # ------------------------------------------------------------------
    # Provider management
    # ------------------------------------------------------------------

    def get_providers(self) -> Dict[str, Any]:
        """Return available AI providers, their models, and configuration status.

        Returns:
            Dictionary with providers list, current provider and model, and
            secondary provider/model selection.
        """
        providers = []
        for info in _PROVIDER_REGISTRY:
            entry = dict(info)
            entry["models"] = list(info["models"])
            if info["id"] == "local":
                # Local models do not require an API key, so we report
                # has_key as True to indicate the provider is considered
                # configured for UI purposes. This does not imply the local
                # server is reachable. The base URL is returned so the
                # frontend can display/edit it.
                entry["has_key"] = True
                entry["base_url"] = self._get_local_base_url()
            elif info["id"] == "gemma4":
                # Gemma 4 runs locally — no API key needed.
                entry["has_key"] = True
                # Include server status so the frontend knows whether the
                # local inference server is running and which model is loaded.
                entry["server_status"] = self._local_model_manager.get_server_status()
                entry["engine_installed"] = self._engine.find_server_binary() is not None
                entry["models"] = self._gemma_model_choices()
            elif info["id"] in AGENTS:
                entry["has_key"] = True  # it needs none
                status = self._agents.last(info["id"])
                entry["agent"] = describe_agent(info["id"], status)
                entry["models"] = self._agent_models(info, status)
            else:
                entry["has_key"] = self.api_key_store.has_api_key(info["id"])
            if info["id"] in _EFFORT_KEYS:
                entry["effort"] = self._effort(info["id"]) or ""
                entry["effort_levels"] = (
                    self._agents.last(info["id"]).efforts if info["id"] in AGENTS else None
                ) or list(EFFORT_LEVELS)
            # Merge models discovered via fetch_provider_models().
            known = {m["id"] for m in entry["models"]}
            entry["models"] += [
                m for m in self._fetched_models.get(info["id"], []) if m["id"] not in known
            ]
            if info["id"] == "local" or info["id"] in _LISTED_LATER:
                entry["models"] = self._with_chosen(info["id"], entry["models"])
            # Surface a single-source-of-truth readiness flag so the UI
            # can stop juggling has_key / gemmaReady / serverStatus.
            reason = self._provider_ready_reason(info["id"])
            entry["ready"] = reason is None
            entry["not_ready_reason"] = reason or ""
            providers.append(entry)
        return {
            "success": True,
            "providers": providers,
            "current_provider": self.current_provider_name,
            "current_model": self.current_model,
            "secondary_provider": self.secondary_provider_name,
            "secondary_model": self.secondary_model,
        }

    def _agent_models(self, info: Dict[str, Any], status: AgentStatus) -> List[Dict[str, str]]:
        """Return the models of Claude Code or Codex, as far as they are known."""
        models = [dict(model) for model in info["models"]]
        if status.models:
            # "default" stays: it is what the program itself would use.
            models = [*(model for model in models if model["id"] == "default"), *status.models]
        return self._with_chosen(info["id"], models)

    def _with_chosen(self, provider_id: str, models: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """Add the models that are in use to a list that may not have them, as after a restart."""
        chosen = [
            model for provider, model in (
                (self.current_provider_name, self.current_model), (self.secondary_provider_name, self.secondary_model),
            ) if provider == provider_id
        ]
        known = {model["id"] for model in models}
        return models + [{"id": model, "name": model} for model in dict.fromkeys(chosen) if model not in known]

    def _gemma_model_choices(self) -> List[Dict[str, Any]]:
        """Model dropdown entries for gemma4: known variants + extra GGUFs."""
        choices = []
        try:
            for m in self._local_model_manager.get_available_models():
                name = m.get("name", m["id"])
                if not m.get("downloaded"):
                    name += " (not downloaded)"
                choices.append({"id": m["id"], "name": name, "downloaded": bool(m.get("downloaded"))})
        except Exception:  # noqa: BLE001
            logger.debug("Could not list Gemma models", exc_info=True)
        gemma = next(p for p in _PROVIDER_REGISTRY if p["id"] == "gemma4")
        return choices or [dict(m) for m in gemma["models"]]

    def set_provider(self, provider: str, model: str) -> dict:
        """Set the active AI provider and model.

        Args:
            provider: Provider ID (``gemini``, ``claude``, ``claude-code``,
                ``openai``, ``codex``, ``local`` or ``gemma4``).
            model: Model id.  If the model is not in the provider's registry,
                discovered local models or fetched model list, it is coerced
                to the provider's default and a ``warning`` is returned.

        The provider instance is created *before* the selection is committed,
        so a provider that fails to initialise leaves the previous selection
        untouched.  For ``gemma4`` no instance is created here; the local
        server is warmed up in the background instead of blocking the UI.

        Returns:
            Result dictionary with ``success`` flag, the ``provider`` /
            ``model`` actually applied, and an optional ``warning``.
        """
        valid_ids = {p["id"] for p in _PROVIDER_REGISTRY}
        if provider not in valid_ids:
            return {"success": False, "error": f"Unknown provider: {provider}"}

        canonical = self._validate_model_for_provider(provider, model)
        coerced_warning: Optional[str] = None
        if canonical is None:
            return {"success": False, "error": f"Unknown provider: {provider}"}
        if canonical != model:
            coerced_warning = (
                f"Model '{model}' is not available for {provider}; "
                f"using '{canonical}' instead."
            )
            model = canonical

        new_provider: Optional[AIProvider] = None
        if provider != "gemma4":
            try:
                new_provider = self._create_provider(provider, model)
            except Exception as exc:
                return {"success": False, "error": str(exc), "provider": provider, "model": model}

        self.current_provider_name = provider
        self.current_model = model
        self.current_provider = new_provider
        self._persist_model_selections()

        result: Dict[str, Any] = {"success": True, "provider": provider, "model": model}
        if provider == "gemma4":
            reason = self._provider_ready_reason("gemma4")
            if reason:
                result["warning"] = coerced_warning or reason
            else:
                self._warm_start_gemma(model)
                result["loading"] = True
                if coerced_warning:
                    result["warning"] = coerced_warning
        elif new_provider is None and provider != "local":
            result["warning"] = coerced_warning or (
                f"No API key configured for {provider}. Please add one via Settings."
            )
        elif warning := coerced_warning or (self._agents.now(provider).problem if provider in AGENTS else ""):
            result["warning"] = warning
        return result

    def _warm_start_gemma(self, model: str) -> None:
        """Start the llama-server for *model* in the background (no-op if running)."""
        status = self._local_model_manager.get_server_status()
        if status.get("running") and status.get("model_id") == model:
            return
        if status.get("state") == "starting" and status.get("starting_model_id") == model:
            return

        def _start() -> None:
            result = self._local_model_manager.start_server(model, n_ctx=self._local_n_ctx())
            if result.get("success"):
                self._save_config_field(self._CFG_LAST_GEMMA_MODEL, model)
            else:
                logger.warning("Gemma warm start failed: %s", result.get("error"))

        threading.Thread(target=_start, daemon=True, name="gemma-warm-start").start()

    def _gemma_provider(self, model: str, allow_start: bool = True,
                        accept_running: bool = False) -> AIProvider:
        """Return a provider bound to the llama-server serving *model*.

        Starts (or switches) the server when needed and *allow_start*.  With
        *accept_running*, any model already being served is used as-is —
        background tasks use this so they don't evict the chat model.
        """
        mgr = self._local_model_manager
        status = mgr.get_server_status()
        if accept_running and status.get("running"):
            model = status.get("model_id") or model
        if not (status.get("running") and status.get("model_id") == model):
            if not allow_start:
                raise RuntimeError("The local model server is not running.")
            started = mgr.start_server(model, n_ctx=self._local_n_ctx())
            if not started.get("success"):
                raise RuntimeError(started.get("error") or "Failed to start the local model server.")
            self._save_config_field(self._CFG_LAST_GEMMA_MODEL, model)
            status = mgr.get_server_status()
        from .ai.ollama import OllamaProvider  # needs the openai package
        return OllamaProvider(
            model=model,
            base_url=status["url"],
            context_window=status.get("n_ctx"),
            supports_tools=self._local_tools_enabled(),
        )

    def _create_provider(self, provider_name: str, model: str) -> Optional[AIProvider]:
        """Instantiate and return an :class:`AIProvider` for *provider_name*.

        Returns ``None`` when no API key is available for cloud providers.
        For ``gemma4`` this starts (or switches) the local llama-server when
        needed, which can take a while — never call it on the UI thread.
        """
        if provider_name == "local":
            base_url = self._get_local_base_url()
            try:
                from .ai.ollama import OllamaProvider  # optional dep
                return OllamaProvider(model=model, base_url=base_url)
            except ImportError as exc:
                raise ImportError(
                    "The 'openai' package is required to use local models. "
                    "Install it with: pip install openai"
                ) from exc

        if provider_name == "gemma4":
            try:
                return self._gemma_provider(model)
            except ImportError as exc:
                raise ImportError(
                    "The 'openai' package is required to use Gemma 4 local models. "
                    "Install it with: pip install openai"
                ) from exc

        if agent := AGENTS.get(provider_name):
            # If it is missing or signed out, the first request says so.
            return agent.provider(model, effort=self._effort(provider_name))

        api_key = self.api_key_store.get_api_key(provider_name)
        if not api_key:
            return None

        if provider_name == "gemini":
            try:
                from .ai.gemini import GeminiProvider  # optional dep
            except ImportError as exc:
                raise ImportError(
                    "The 'google-genai' package is required for Gemini. "
                    "Install with: pip install kiassist-utils[ai]"
                ) from exc
            return GeminiProvider(api_key, model)

        if provider_name == "claude":
            try:
                from .ai.claude import ClaudeProvider  # optional dep
            except ImportError as exc:
                raise ImportError(
                    "The 'anthropic' package is required for Claude. "
                    "Install with: pip install kiassist-utils[ai]"
                ) from exc
            return ClaudeProvider(api_key, model, effort=self._effort("claude"))

        if provider_name == "openai":
            try:
                from .ai.openai import OpenAIProvider  # optional dep
            except ImportError as exc:
                raise ImportError(
                    "The 'openai' package is required for OpenAI. "
                    "Install with: pip install kiassist-utils[ai]"
                ) from exc
            return OpenAIProvider(api_key, model)

        return None

    def _effort(self, provider: str) -> Optional[str]:
        """Return the saved effort level, or ``None`` for the model's default."""
        value = self._get_config().get(_EFFORT_KEYS[provider])
        return value if value in EFFORT_LEVELS else None

    def set_effort(self, provider: str, effort: Optional[str] = None) -> Dict[str, Any]:
        """Set how much work a model puts into each reply.

        Args:
            provider: ``"claude"``, ``"claude-code"`` or ``"codex"``.
            effort: ``"low"``, ``"medium"``, ``"high"``, ``"xhigh"`` or
                ``"max"``; empty or ``None`` for the model's default.
        """
        if provider not in _EFFORT_KEYS:
            return {"success": False, "error": f"{provider} has no effort setting."}
        if effort and effort not in EFFORT_LEVELS:
            return {"success": False, "error": f"Unknown effort level: {effort}"}
        update_config({_EFFORT_KEYS[provider]: effort or None})
        # Providers carry the setting; make the next request build new ones.
        if self.current_provider_name == provider:
            self.current_provider = None
        if self.secondary_provider_name == provider:
            self.secondary_provider = None
        self._providers_changed()
        return {"success": True, "effort": effort or ""}

    def get_step_limit(self) -> Dict[str, Any]:
        return {"success": True, "steps": self._step_limit(), "default": self._STEP_LIMIT}

    def set_step_limit(self, steps: Optional[int] = None) -> Dict[str, Any]:
        """Set how many steps a reply takes before it asks to go on; ``None`` for the default."""
        if steps is not None and not (isinstance(steps, int) and 1 <= steps <= 500):
            return {"success": False, "error": "Choose a number from 1 to 500."}
        update_config({ConfigKeys.STEP_LIMIT: steps})
        return {"success": True}

    def get_call_back(self) -> Dict[str, Any]:
        """Say if the system tells the user when the assistant needs them, see :mod:`.attention`."""
        return {"success": True, "on": self._attention.wanted}

    def set_call_back(self, on: bool) -> Dict[str, Any]:
        update_config({ConfigKeys.CALL_BACK: bool(on)})
        return {"success": True}

    def _get_local_base_url(self) -> str:
        """Return the configured local model server base URL.

        Delegates to :meth:`~kiassist_utils.api_key.ApiKeyStore.get_api_key`
        with provider ``"local"``.  The ``local`` provider is file-only
        (keyring intentionally skipped), so the lookup order is:

        1. ``LOCAL_BASE_URL`` environment variable.
        2. In-memory cache (populated by :meth:`set_local_base_url`).
        3. ``config.json`` (``local_base_url`` field).

        Falls back to the Ollama default ``http://localhost:11434/v1`` when
        none of the above sources yield a value.
        """
        stored = self.api_key_store.get_api_key("local")
        if stored:
            return stored
        return "http://localhost:11434/v1"

    def _get_or_create_provider(
        self, model: Optional[str] = None
    ) -> Optional[AIProvider]:
        """Return the current provider, creating or updating it as needed.

        When *model* differs from ``current_model`` a temporary provider for
        that model is returned without persisting the change.  ``gemma4``
        providers are rebuilt on every call because the server's port and
        context size can change between calls (restart, model switch).
        """
        effective_model = model if model is not None else self.current_model
        if self.current_provider_name == "gemma4":
            return self._create_provider("gemma4", effective_model)
        # Reuse cached provider when nothing changed
        if self.current_provider and effective_model == self.current_model:
            return self.current_provider
        provider = self._create_provider(self.current_provider_name, effective_model)
        if provider and model is None:
            self.current_provider = provider
            self.current_model = effective_model
        return provider

    def _get_or_create_secondary_provider(self) -> Optional[AIProvider]:
        """Return the cheap "secondary" provider, creating it on first use.

        The secondary provider is intended for low-priority background work
        (project-context synthesis, summarisation, classification) where the
        cost / latency of the primary model would be wasteful.  Falls back
        to the primary provider when no secondary is configured.  A local
        Gemma secondary reuses whatever model the server already has loaded
        rather than evicting the chat model.
        """
        if self.secondary_provider_name == "gemma4":
            try:
                return self._gemma_provider(self.secondary_model, accept_running=True)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Failed to create secondary Gemma provider: %s", exc)
                return None
        if self.secondary_provider is not None:
            return self.secondary_provider
        try:
            provider = self._create_provider(
                self.secondary_provider_name, self.secondary_model,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to create secondary provider: %s", exc)
            provider = None
        if provider is not None:
            self.secondary_provider = provider
        return provider

    def _send_to_ai(self, prompt: str, model: Optional[str] = None) -> str:
        """Send a single-turn prompt to the current AI provider.

        Args:
            prompt: Text to send.
            model: Optional model override.

        Returns:
            The text response from the AI.

        Raises:
            RuntimeError: When no provider is configured.
        """
        provider = self._get_or_create_provider(model)
        if not provider:
            raise RuntimeError(
                "No AI provider configured. Please add an API key via Settings."
            )
        msgs = [AIMessage(role="user", content=prompt)]

        log_id = llm_logger.start(
            provider=self.current_provider_name,
            model=model or self.current_model,
            messages=msgs,
            is_stream=False,
        )
        try:
            response = provider.chat(msgs)
            llm_logger.finish(
                log_id,
                response_text=response.content,
                usage=response.usage,
            )
            return response.content
        except Exception as exc:
            llm_logger.finish(log_id, error=str(exc))
            raise

    def _get_pending_requirements_questions(self) -> List[str]:
        """Return any RequirementsManager questions awaiting a user reply.

        When the manager is in ``QUERYING_USER`` state, returns the list
        of pending questions; otherwise returns ``[]``.  Errors are
        swallowed so the caller can use this from the system-prompt build
        path safely.
        """
        if not self._current_project_path:
            return []
        try:
            mgr = self._requirements_manager
            if mgr is None:
                return []
            req = mgr.load_or_create()
            if req.state == ContextState.QUERYING_USER and req.pending_questions:
                return list(req.pending_questions)
        except Exception:  # noqa: BLE001
            return []
        return []

    def _build_system_prompt(self) -> Optional[str]:
        """Build a system prompt including project/PCB context, as a new chat gets it.

        A chat goes on with the one it began with, see :mod:`.context.sent`.

        Returns:
            System prompt string, or ``None`` when no project context
            is available.
        """
        self._refresh_project_context()
        dynamic_parts: List[str] = []

        # Add KiCad instance info if available (cached: probing KiCad over
        # IPC costs several round-trips per instance).
        try:
            instances = self._kicad_instances_cached()
            if instances:
                editor_lines = []
                for inst in instances:
                    status_parts = []
                    if inst.get("pcb_open"):
                        status_parts.append("PCB editor open")
                    if inst.get("schematic_open"):
                        status_parts.append("Schematic editor open")
                    status = ", ".join(status_parts) if status_parts else "running"
                    editor_lines.append(
                        f"- {inst.get('display_name', 'KiCad')} ({status})"
                    )
                dynamic_parts.append(
                    "**Open KiCad editors:**\n" + "\n".join(editor_lines)
                )
        except Exception:
            pass

        if self._current_project_path:
            dynamic_parts.append(
                f"**Active project:** `{self._current_project_path}`"
            )

        # Two-tier context strategy:
        # - Always inject the small project header (a few hundred chars)
        #   so the model knows what project is loaded.
        # - Only inject the full synthesized context when the caller has
        #   explicitly requested it; otherwise the agent should call the
        #   ``project_get_context`` tool on demand.
        if self._project_header_cache:
            dynamic_parts.append(self._project_header_cache)
        elif self._synthesized_context_cache:
            # Fall back to the synthesized blob when no header is built yet.
            dynamic_parts.append(
                "## Synthesized Project Context\n\n" + self._synthesized_context_cache
            )

        # Phase 4 — when the RequirementsManager is in QUERYING_USER state,
        # surface its pending questions inline in the system prompt so the
        # agent asks them in chat instead of relying on the side-panel UI.
        try:
            req = self._get_pending_requirements_questions()
            if req:
                dynamic_parts.append(
                    "## Pending project clarification questions\n"
                    "Before suggesting design decisions, please ask the user "
                    "the following questions and incorporate their answers:\n"
                    + "\n".join(f"- {q}" for q in req)
                )
        except Exception:
            pass

        dynamic_context = "\n\n".join(dynamic_parts) if dynamic_parts else None

        return self._prompt_builder.build(
            project_path=self._current_project_path,
            dynamic_context=dynamic_context,
        ) or None

    # ------------------------------------------------------------------
    # Tool list
    # ------------------------------------------------------------------

    async def _fetch_mcp_tool_schemas_async(self) -> List[Dict[str, Any]]:
        """Fetch the full MCP tool list once (async)."""
        from .mcp_server import mcp as _mcp
        tools = await _mcp.list_tools()
        schemas: List[Dict[str, Any]] = []
        for t in tools:
            schemas.append({
                "name": t.name,
                "description": t.description or "",
                "inputSchema": t.inputSchema if isinstance(t.inputSchema, dict) else {},
            })
        return schemas

    def _get_tool_list(self) -> List[Dict[str, Any]]:
        """Return every tool of the chat (see :mod:`kiassist_utils.tool_catalog`).

        Empty when the MCP server could not be loaded; the next message tries
        again.
        """
        folder = self._project_folder()
        skills = tuple((skill.name, skill.description) for skill in list_skills(folder))
        if self._tool_list is None or skills != self._tool_skills:
            try:
                # Loads modules, which can take a while when much else goes on.
                schemas = asyncio.run_coroutine_threadsafe(
                    self._fetch_mcp_tool_schemas_async(), self._async_loop
                ).result(timeout=120)
            except Exception:  # noqa: BLE001 - the chat works without tools
                logger.exception("Could not read the tool list")
                return []
            self._tool_list, self._tool_skills = build_tool_list(schemas, folder), skills
        return self._tool_list

    def _project_folder(self) -> Optional[Path]:
        """Return the folder of the open project."""
        return project_folder(self._current_project_path) if self._current_project_path else None

    def _get_context_window_manager(
        self, provider: AIProvider
    ) -> Optional[ContextWindowManager]:
        """Return a cached :class:`ContextWindowManager` sized to *provider*.

        Falls back to ``None`` if the provider doesn't expose a context
        window (very old providers or stubbed test fakes).  In that case
        the caller skips token-aware trimming and relies on the simple
        ``_MAX_HISTORY_TURNS`` limit in ``_build_conversation_messages``.
        """
        try:
            window = provider.get_context_window()
        except Exception:
            return None
        if not window or window <= 0:
            return None
        # Cache key includes the model so model switches build a fresh
        # manager for the new window size.
        key = f"{self.current_provider_name}:{self.current_model}"
        mgr = self._ctx_managers.get(key)
        if mgr is None or mgr.context_window != window:
            mgr = ContextWindowManager.from_provider(provider)
            self._ctx_managers[key] = mgr
        return mgr

    def _build_conversation_messages(
        self,
        store: "ConversationStore",
        session_id: str,
        ctx_mgr: Optional["ContextWindowManager"] = None,
        reserve_tokens: int = 0,
    ) -> List[AIMessage]:
        """Build the message list for the model from the session history.

        The caller should already have persisted the latest user message.
        Returns the structured history (assistant tool calls and tool
        results included) so the agent keeps its working memory.

        * ``ui_only`` entries (error cards, notes) are skipped.
        * Tool calls and their results are kept or dropped as a unit and
          any orphans are removed (see :func:`.whole_tool_calls`).
        * With *ctx_mgr*, the oldest tool exchanges — then the oldest turns
          — are dropped until the history fits the context budget, which is
          the provider window times ``summarize_threshold`` minus
          *reserve_tokens* (system prompt + tool schemas).
        * At most ``_MAX_HISTORY_TURNS`` user turns are sent, and the
          history always starts at a user message.
        """
        history: List[AIMessage] = []
        try:
            for entry in store.load_session_entries(session_id):
                if entry.get("ui_only"):
                    continue
                msg = store.message_of(entry)
                if msg.role in ("user", "assistant") and not (msg.content or msg.tool_calls or msg.images):
                    continue
                if msg.role == "tool" and not msg.tool_results:
                    continue
                history.append(msg)
        except Exception as exc:
            logger.debug("Failed to load session history: %s", exc)

        # The saved token count of a reply is that of its whole request, so
        # it says nothing about the size of the message itself.
        _cost = _estimate_tokens

        history = whole_tool_calls(history)
        if not history:
            return history

        if ctx_mgr is not None:
            budget = int(ctx_mgr.context_window * ctx_mgr.summarize_threshold) - reserve_tokens
            budget = max(budget, 1024)
            total = sum(_cost(m) for m in history)
            while total > budget and len(history) > 1:
                # Drop tool exchanges (call + results, as a unit) first,
                # largest first — tool output is the bulkiest and the
                # cheapest to regenerate.
                exchanges = [
                    (i, _cost(history[i]) + _cost(history[i + 1]))
                    for i in range(len(history) - 1)
                    if history[i].role == "assistant" and history[i].tool_calls
                    and history[i + 1].role == "tool"
                ]
                if exchanges:
                    idx, _size = max(exchanges, key=lambda e: (e[1], -e[0]))
                    dropped = history[idx:idx + 2]
                    del history[idx:idx + 2]
                else:
                    # Otherwise drop the oldest turn, never the last message.
                    dropped = [history.pop(0)]
                total -= sum(_cost(m) for m in dropped)

        user_turns = [i for i, m in enumerate(history) if m.role == "user"]
        if len(user_turns) > self._MAX_HISTORY_TURNS:
            history = history[user_turns[-self._MAX_HISTORY_TURNS]:]
        # Start on a clean boundary: providers expect the first message to
        # come from the user.
        while history and history[0].role != "user":
            history = history[1:]
        return whole_tool_calls(history)

    # ------------------------------------------------------------------
    # Secondary (lightweight) model management
    # ------------------------------------------------------------------

    def get_model_config(self) -> Dict[str, Any]:
        """Return the current primary and secondary model configuration.

        The *primary* model is used for complex/high-quality tasks; the
        *secondary* model is used for simpler/cheaper tasks.

        Returns:
            Dictionary with ``primary`` and ``secondary`` model info.
        """
        return {
            "success": True,
            "primary": {
                "provider": self.current_provider_name,
                "model": self.current_model,
            },
            "secondary": {
                "provider": self.secondary_provider_name,
                "model": self.secondary_model,
            },
        }

    def set_secondary_model(self, provider: str, model: str) -> dict:
        """Set the secondary (lightweight/cheap) AI provider and model.

        Args:
            provider: Provider ID (``gemini``, ``claude``, ``claude-code``,
                      ``openai``, ``codex``, ``local`` or ``gemma4``).
            model:    Model shortcut string.  Validated and coerced to the
                      provider's ``default_model`` if unknown.

        Returns:
            Result dictionary with success status and optional warning.
        """
        valid_ids = {p["id"] for p in _PROVIDER_REGISTRY}
        if provider not in valid_ids:
            return {"success": False, "error": f"Unknown provider: {provider}"}

        canonical = self._validate_model_for_provider(provider, model)
        coerced_warning: Optional[str] = None
        if canonical is None:
            return {"success": False, "error": f"Unknown provider: {provider}"}
        if canonical != model:
            coerced_warning = (
                f"Secondary model '{model}' is not available for {provider}; "
                f"using '{canonical}' instead."
            )
            model = canonical

        new_provider: Optional[AIProvider] = None
        if provider != "gemma4":
            try:
                new_provider = self._create_provider(provider, model)
            except Exception as exc:
                return {"success": False, "error": str(exc)}

        self.secondary_provider_name = provider
        self.secondary_model = model
        self.secondary_provider = new_provider
        self._persist_model_selections()

        result: Dict[str, Any] = {"success": True, "provider": provider, "model": model}
        if provider == "gemma4":
            reason = self._provider_ready_reason("gemma4")
            if reason or coerced_warning:
                result["warning"] = coerced_warning or reason
        elif new_provider is None and provider != "local":
            result["warning"] = coerced_warning or (
                f"No API key configured for {provider}. Please add one via Settings."
            )
        elif warning := coerced_warning or (self._agents.now(provider).problem if provider in AGENTS else ""):
            result["warning"] = warning
        return result

    # ------------------------------------------------------------------
    # Local model management
    # ------------------------------------------------------------------

    def set_local_base_url(self, base_url: str) -> dict:
        """Set the base URL of the local OpenAI-compatible model server.

        This URL is persisted to ``~/.kiassist/config.json`` so it survives
        restarts.  Typical values:

        * Ollama default – ``http://localhost:11434/v1``
        * LM Studio default – ``http://localhost:1234/v1``

        Args:
            base_url: Full base URL including the ``/v1`` path suffix.

        Returns:
            Result dictionary with success status and optional warning.
        """
        if not base_url or not base_url.strip():
            return {"success": False, "error": "Base URL cannot be empty."}
        base_url = base_url.strip()
        try:
            success, warning = self.api_key_store.set_api_key(base_url, "local")
            # Invalidate cached local provider so the new URL is used next time
            self._local_models_cache = (0.0, None)
            if self.current_provider_name == "local":
                self.current_provider = None
            if self.secondary_provider_name == "local":
                self.secondary_provider = None
            self._providers_changed()
            result: Dict[str, Any] = {"success": success}
            if warning:
                result["warning"] = warning
            return result
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def get_local_models(self) -> Dict[str, Any]:
        """Detect models available on the local model server.

        Tries the OpenAI-compatible ``GET /v1/models`` endpoint first
        (works with both Ollama ≥0.1.24 and LM Studio).  If that fails,
        falls back to Ollama's native ``GET /api/tags`` endpoint.

        Returns an error dict (not an exception) if the server is unreachable
        so the caller can degrade gracefully.

        Returns:
            Dictionary with ``models`` list, ``base_url`` string, or an
            ``error`` string on failure.
        """
        import json as _json
        import urllib.request

        base_url = self._get_local_base_url()
        root_url = base_url.rstrip("/")

        # Quick TCP check first: on Windows a refused connection to
        # "localhost" stalls for seconds (IPv6 then IPv4, with retries),
        # and there are two HTTP probes below.
        try:
            import socket
            from urllib.parse import urlparse

            parsed = urlparse(root_url)
            host = parsed.hostname or "127.0.0.1"
            if host == "localhost":
                host = "127.0.0.1"
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            socket.create_connection((host, port), timeout=0.5).close()
        except OSError as exc:
            return {
                "success": False,
                "error": (
                    f"Could not reach local model server at {base_url}: {exc}. "
                    "Make sure Ollama or LM Studio is running."
                ),
                "models": [],
                "base_url": base_url,
            }

        # Ensure the /v1 suffix is present for the OpenAI-compat endpoint
        if not root_url.endswith("/v1"):
            v1_url = root_url + "/v1"
        else:
            v1_url = root_url
        openai_models_url = f"{v1_url}/models"

        # -- Attempt 1: OpenAI-compatible /v1/models (Ollama ≥0.1.24, LM Studio) --
        try:
            with urllib.request.urlopen(openai_models_url, timeout=5) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            raw_models = data.get("data", [])
            models = [
                {"id": m.get("id", ""), "name": m.get("id", "")}
                for m in raw_models
                if m.get("id")
            ]
            if models:
                return {"success": True, "models": models, "base_url": base_url}
        except Exception:
            pass  # fall through to Ollama-native endpoint

        # -- Attempt 2: Ollama-native /api/tags --
        # Strip /v1 suffix to reach the Ollama root
        if root_url.endswith("/v1"):
            ollama_root = root_url[:-3]
        else:
            ollama_root = root_url
        tags_url = f"{ollama_root}/api/tags"

        try:
            with urllib.request.urlopen(tags_url, timeout=5) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            raw_models = data.get("models", [])
            models = [
                {"id": m.get("name", ""), "name": m.get("name", "")}
                for m in raw_models
                if m.get("name")
            ]
            return {"success": True, "models": models, "base_url": base_url}
        except Exception as exc:
            return {
                "success": False,
                "error": (
                    f"Could not reach local model server at {base_url}: {exc}. "
                    "Make sure Ollama or LM Studio is running."
                ),
                "models": [],
                "base_url": base_url,
            }

    # ------------------------------------------------------------------
    # Gemma 4 local model management
    # ------------------------------------------------------------------

    def get_gemma_models(self) -> Dict[str, Any]:
        """Return available Gemma 4 model variants with download status.

        Each entry includes ``id``, ``name``, ``size_label``, ``description``,
        ``downloaded`` (bool), and ``path``.

        Returns:
            Dictionary with ``models`` list and server status.
        """
        try:
            models = self._local_model_manager.get_available_models()
            status = self._local_model_manager.get_server_status()
            return {
                "success": True,
                "models": models,
                "server_status": status,
            }
        except Exception as exc:
            return {"success": False, "error": str(exc), "models": []}

    def download_gemma_model(self, model_id: str) -> Dict[str, Any]:
        """Start downloading a Gemma 4 model variant.

        The download runs in the background.  Use :meth:`get_gemma_download_progress`
        to poll progress.

        Args:
            model_id: Variant ID (e.g. ``"gemma4-e4b-q4_k_m"``).

        Returns:
            Result dictionary.
        """
        try:
            return self._local_model_manager.download_model(model_id)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def cancel_gemma_download(self) -> Dict[str, Any]:
        """Cancel an in-progress Gemma 4 model download.

        Returns:
            Result dictionary.
        """
        return self._local_model_manager.cancel_download()

    def get_gemma_download_progress(self) -> Dict[str, Any]:
        """Poll the current download progress for Gemma 4 models.

        Returns:
            Dictionary with ``model_id``, ``percent``, ``downloaded_bytes``,
            ``total_bytes``, ``speed_bytes_per_sec``, ``eta_seconds``,
            ``status`` (``idle`` / ``downloading`` / ``completed`` / ``error``
            / ``cancelled``), and ``error`` string.
        """
        return self._local_model_manager.get_download_progress()

    def delete_gemma_model(self, model_id: str) -> Dict[str, Any]:
        """Delete a downloaded Gemma 4 model file.

        Args:
            model_id: The variant ID to delete.

        Returns:
            Result dictionary.
        """
        try:
            return self._local_model_manager.delete_model(model_id)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def start_gemma_server(
        self,
        model_id: str,
        n_ctx: Optional[int] = None,
        n_gpu_layers: Optional[int] = None,
        wait: bool = False,
    ) -> Dict[str, Any]:
        """Start the local llama-server for *model_id*.

        By default the server starts in the background and this returns
        immediately; poll :meth:`get_gemma_server_status` (``state`` is
        ``"starting"`` until the model is loaded, and ``last_error`` explains
        a failure).  Pass ``wait=True`` to block until ready.

        Args:
            model_id: Variant ID of the downloaded model to serve.
            n_ctx: Context size; ``None`` uses the configured setting.
            n_gpu_layers: GPU layers to offload; ``None`` lets llama.cpp fit.
            wait: Block until the server is ready (or failed).
        """
        if n_ctx is None:
            n_ctx = self._local_n_ctx()
        if n_gpu_layers is not None and n_gpu_layers < 0:
            n_gpu_layers = None
        mgr = self._local_model_manager

        def _start() -> Dict[str, Any]:
            try:
                result = mgr.start_server(model_id, n_ctx=n_ctx, n_gpu_layers=n_gpu_layers)
            except Exception as exc:  # noqa: BLE001
                logger.exception("start_gemma_server failed")
                result = {"success": False, "error": str(exc)}
            if result.get("success"):
                self._save_config_field(self._CFG_LAST_GEMMA_MODEL, model_id)
            return result

        if wait:
            return _start()
        # Fail fast on problems that don't need a model load to detect.
        if not mgr._find_variant(model_id):
            return {"success": False, "error": f"Unknown model: {model_id}"}
        if self._engine.find_server_binary() is None:
            return {
                "success": False,
                "code": "engine_missing",
                "error": "The llama.cpp inference engine is not installed.",
            }
        threading.Thread(target=_start, daemon=True, name="gemma-start").start()
        return {"success": True, "starting": True, "model_id": model_id}

    def stop_gemma_server(self) -> Dict[str, Any]:
        """Stop the local llama-server (including one adopted from a previous run)."""
        return self._local_model_manager.stop_server()

    def get_gemma_server_status(self) -> Dict[str, Any]:
        """Return the llama-server status.

        Keys: ``running``, ``state`` (``stopped``/``starting``/``running``),
        ``url``, ``model_id``, ``starting_model_id``, ``port``, ``n_ctx``,
        ``adopted``, ``last_error`` and ``stray`` (a foreign process on the
        default port).
        """
        return self._local_model_manager.get_server_status()

    def stop_stray_server(self) -> Dict[str, Any]:
        """Kill the foreign process occupying the default llama-server port.

        Only called after the user confirms in the UI — typically a server
        orphaned by an older KiAssist version.
        """
        return self._local_model_manager.stop_stray_server()

    # ------------------------------------------------------------------
    # llama.cpp engine (llama-server binary) management
    # ------------------------------------------------------------------

    def get_llama_engine_status(self) -> Dict[str, Any]:
        """Describe the installed llama.cpp engine, GPU and install progress."""
        try:
            backend = self._get_config().get(self._CFG_LLAMA_BACKEND, "auto")
            return {"success": True, **self._engine.status(backend)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": str(exc)}

    def install_llama_engine(self, backend: Optional[str] = None) -> Dict[str, Any]:
        """Download and install llama-server in the background.

        Args:
            backend: ``auto``, ``cpu``, ``vulkan``, ``cuda`` or ``metal``;
                ``None`` uses the saved preference.  The choice is saved.
        """
        if backend:
            self._save_config_field(self._CFG_LLAMA_BACKEND, backend)
        backend = backend or self._get_config().get(self._CFG_LLAMA_BACKEND, "auto")
        result = self._engine.install(backend)
        if result.get("success"):
            self._local_model_manager.set_preferred_backend(result["backend"])
        return result

    def get_llama_engine_install_progress(self) -> Dict[str, Any]:
        return self._engine.get_install_progress()

    def cancel_llama_engine_install(self) -> Dict[str, Any]:
        return self._engine.cancel_install()

    def get_local_model_settings(self) -> Dict[str, Any]:
        """Return settings for the built-in local model server."""
        return {
            "success": True,
            "backend": self._get_config().get(self._CFG_LLAMA_BACKEND, "auto"),
            "n_ctx": self._local_n_ctx(),
            "tools_enabled": self._local_tools_enabled(),
        }

    def set_local_model_settings(
        self,
        backend: Optional[str] = None,
        n_ctx: Optional[int] = None,
        tools_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Update local model settings.

        Args:
            backend: Preferred engine backend (takes effect on next start).
            n_ctx: Context size; ``0`` = let llama.cpp fit it to memory,
                a negative value resets to the default.  Restart the server
                to apply.
            tools_enabled: Offer MCP tools to local models.
        """
        updates: Dict[str, Any] = {}
        if backend is not None:
            if backend not in ("auto", "cpu", "vulkan", "cuda", "metal"):
                return {"success": False, "error": f"Unknown backend: {backend}"}
            updates[self._CFG_LLAMA_BACKEND] = backend
            self._local_model_manager.set_preferred_backend(backend)
        if n_ctx is not None:
            updates[self._CFG_LOCAL_N_CTX] = None if n_ctx < 0 else int(n_ctx)
        if tools_enabled is not None:
            updates[self._CFG_LOCAL_TOOLS] = bool(tools_enabled)
        try:
            update_config(updates)
        except OSError as exc:
            return {"success": False, "error": str(exc)}
        return self.get_local_model_settings()

    # ------------------------------------------------------------------
    # API key management
    # ------------------------------------------------------------------

    # Providers that run locally or have a sign-in of their own.
    _KEYLESS_PROVIDERS = frozenset({"local", "gemma4", *AGENTS})

    def check_api_key(self, provider: Optional[str] = None) -> bool:
        """Check if an API key is stored for *provider* (default: current provider).

        Local providers, Claude Code and Codex are always considered
        configured because they do not require an API key.

        Args:
            provider: Provider ID to check, or ``None`` to use the active provider.

        Returns:
            ``True`` if an API key exists (or the provider needs no key).
        """
        target = (provider or self.current_provider_name).lower().strip()
        if target in self._KEYLESS_PROVIDERS:
            logger.debug("check_api_key(%r) -> True (no key needed)", target)
            return True
        has_key = self.api_key_store.has_api_key(target)
        logger.debug("check_api_key(%r) -> %s", target, has_key)
        return has_key

    def get_api_key(self, provider: Optional[str] = None) -> Optional[str]:
        """Get the stored API key for *provider* (default: current provider).

        Local providers, Claude Code and Codex do not use API keys; this
        returns ``None`` for them without consulting the key store.

        Args:
            provider: Provider ID, or ``None`` to use the active provider.

        Returns:
            The API key or ``None``.
        """
        target = (provider or self.current_provider_name).lower().strip()
        if target in self._KEYLESS_PROVIDERS:
            return None
        return self.api_key_store.get_api_key(target)

    def set_api_key(self, api_key: str, provider: Optional[str] = None) -> dict:
        """Store *api_key* for *provider* (default: current provider).

        Also creates/refreshes the active provider instance when the stored
        key belongs to the currently selected provider.

        Args:
            api_key: The API key to store.
            provider: Provider ID, or ``None`` to use the active provider.

        Returns:
            Result dictionary with ``success`` status and optional ``warning``.
        """
        target = provider or self.current_provider_name
        try:
            logger.debug(
                "set_api_key(provider=%r, key_len=%d)",
                target,
                len(api_key) if api_key else 0,
            )
            success, warning = self.api_key_store.set_api_key(api_key, target)
            logger.debug("set_api_key result: success=%s, warning=%r", success, warning)

            self._rejected_keys.discard(target)
            # Drop cached providers built with the old key; they are
            # recreated lazily on next use.
            if target == self.current_provider_name:
                self.current_provider = None
            if target == self.secondary_provider_name:
                self.secondary_provider = None

            self._providers_changed()
            result: Dict[str, Any] = {"success": success}
            if warning:
                result["warning"] = warning
            return result
        except Exception as exc:
            logger.error("set_api_key failed: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc)}
    
    # ------------------------------------------------------------------
    # Chat / messaging
    # ------------------------------------------------------------------

    def send_message(self, message: str, model: Optional[str] = None) -> dict:
        """Send a message to the active AI provider and return a response.

        The user prompt and assistant response are persisted to the active
        ConversationStore so they appear in the sessions list.  The full
        conversation history from the current session is sent to the AI so it
        has context from prior turns.

        Args:
            message: The message to send.
            model: Optional model override (uses current model when omitted).

        Returns:
            Dictionary with ``response`` text or ``error``.
        """
        try:
            provider = self._get_or_create_provider(model)
            if not provider:
                return {
                    "success": False,
                    "error": "No AI provider configured. Please add an API key via Settings.",
                }

            store = self._get_session_store()
            if not self.current_session_id:
                self.current_session_id = store.new_session()

            # Persist the user message first
            user_msg = AIMessage(role="user", content=message)
            store.append(self.current_session_id, user_msg)

            # Build full conversation history + system prompt
            msgs = self._build_conversation_messages(store, self.current_session_id)
            system_prompt = self._build_system_prompt()

            log_id = llm_logger.start(
                provider=self.current_provider_name,
                model=model or self.current_model,
                messages=msgs,
                system_prompt=system_prompt,
                is_stream=False,
            )
            try:
                response = provider.chat(msgs, system_prompt=system_prompt)
                response_text = response.content
                llm_logger.finish(
                    log_id,
                    response_text=response_text,
                    usage=response.usage,
                )
            except Exception as exc:
                llm_logger.finish(log_id, error=str(exc))
                raise

            assistant_msg = AIMessage(role="assistant", content=response_text)
            store.append(self.current_session_id, assistant_msg)

            return {"success": True, "response": response_text}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Tool dispatch (MCP-backed)
    # ------------------------------------------------------------------

    # Maximum bytes retained in the streaming thinking buffer.  Some
    # reasoning models can emit unbounded chain-of-thought; we keep the
    # most recent ~64 KiB and prepend a truncation marker so the UI
    # still has context without blowing memory or RPC payload size.


    # User-friendly labels for the streaming "tool activity" indicator.
    # Falls back to "Running <name>…" for tools not listed here.
    async def _execute_mcp_tool(
        self, name: str, arguments: Dict[str, Any]
    ) -> tuple[str, bool]:
        """Dispatch a tool call to the in-process MCP server.

        Args:
            name: Tool name as registered with FastMCP.
            arguments: Parsed JSON arguments dict.

        Returns:
            Tuple of ``(content_string, is_error)``.  ``content_string`` is
            always JSON-encoded when the result is a dict / list, so the AI
            sees a stable, machine-parseable payload.
        """
        try:
            from .mcp_server import in_process_call
            result = await in_process_call(name, arguments)
        except Exception as exc:  # noqa: BLE001
            logger.warning("MCP tool %r failed: %s", name, exc, exc_info=True)
            return f"Tool execution error: {exc}", True

        # Detect MCP-style {status: error} payloads as failures so the
        # is_error flag is propagated to the model.
        is_error = False
        if isinstance(result, dict) and result.get("status") == "error":
            is_error = True

        if isinstance(result, str):
            return result, is_error
        try:
            return json.dumps(result, ensure_ascii=False), is_error
        except (TypeError, ValueError):
            return str(result), is_error

    #: Steps of a reply before it asks whether to go on, unless set otherwise.
    _STEP_LIMIT = 40
    _MAX_HISTORY_TURNS = 40

    def start_stream_message(
        self,
        message: str,
        model: Optional[str] = None,
        raw_mode: bool = False,
        replace_from_id: Optional[str] = None,
        selection: Optional[Dict[str, Any]] = None,
        images: Optional[List[str]] = None,
        shown: str = "",
        added: Optional[List[Dict[str, Any]]] = None,
        session_id: Optional[str] = None,
    ) -> dict:
        """Start streaming a response in the background.

        Returns quickly: the provider is prepared (including starting a
        local model server), the prompt is built and the model is streamed
        on a worker thread.  :attr:`events` tells how it goes.

        Only one stream runs at a time; a second call while a stream is
        active returns ``code="busy"`` (use :meth:`correct_stream` to add to
        it, :meth:`steer_stream` to interrupt, or :meth:`cancel_stream`).

        Args:
            message: The user message.
            model: Optional model override.
            raw_mode: Send only the bare message (no system prompt, history
                or tools).
            replace_from_id: History entry id to rewind to before sending —
                that entry and everything after it are deleted.  Used by
                regenerate / edit / retry so the model never sees the
                superseded turns.
            selection: What is selected in KiCad, as in the ``kicad`` event.
                The model gets it with the message.
            images: Pictures as ``data:`` URLs, for models that can see.
            shown: What the chat shows in place of *message*, when KiAssist
                wrote the message for a button that the user pressed.
            added: Files and findings that go with it: ``label`` for the chat
                and ``text`` for the model, as :meth:`add_file` returns them.
            session_id: The chat it goes to, in place of the one that is shown.

        Returns:
            ``{"success", "stream_id", "session_id", "user_message_id",
            "provider", "model"}`` or an error dict.
        """
        provider_name = self.current_provider_name
        effective_model = model or self.current_model
        base = {"provider": provider_name, "model": effective_model}

        # Cheap readiness checks only; anything slow happens on the worker.
        provider: Optional[AIProvider] = None
        try:
            if provider_name == "gemma4":
                reason = self._provider_ready_reason("gemma4")
                if reason:
                    return {"success": False, "error": reason, **base}
            elif provider_name != "local":
                provider = self._get_or_create_provider(model)
                if not provider:
                    return {
                        "success": False,
                        "error": "No AI provider configured. Please add an API key via Settings.",
                        **base,
                    }
            pictures = read_images(images, bool(provider and provider.supports_images()))
        except ValueError as exc:
            return {"success": False, "error": str(exc), **base}
        except Exception as exc:
            return {"success": False, "error": f"Stream error: {exc}", **base}

        run = Run(self.events, provider_name, effective_model, user_text=shown or message)
        run.replaces = replace_from_id
        run.images = list(images or [])
        run.sees = bool(provider and provider.supports_images())
        run.added = [one["label"] for one in added or []]
        written = message
        meta: Dict[str, Any] = {"asked": message} if shown else {}
        if not raw_mode:
            message = for_model(message, added or [], self._project_dir)
        if added:
            meta["added"] = added
        if selection and selection.get("items"):
            run.selection = meta["selection"] = kicad_selection.label(selection)
            message = f"{message}\n\n{kicad_selection.note(selection)}"
        if added or message != run.user_text:
            meta["display_text"] = shown or written
        with self.events.lock:
            if self._run is not None and not self._run.done:
                return {
                    "success": False,
                    "code": "busy",
                    "error": "A response is already being generated. Stop it first.",
                    **base,
                }
            self._run = run

        try:
            store = self._get_session_store()
            if not (session_id or self.current_session_id):
                self.current_session_id = store.new_session()
            run.session_id = session_id or self.current_session_id
            if replace_from_id:
                store.truncate_from(run.session_id, replace_from_id)
            plan = store.last_plan(run.session_id)
            run.plan = plan if open_steps(plan) else None
            run.user_entry_id = store.append(
                run.session_id, AIMessage(role="user", content=message, images=pictures), meta=meta,
            )
        except Exception as exc:
            run.error = f"Could not save the message: {exc}"
            run.finish()
            return {"success": False, "error": run.error, **base}

        run.started()
        thread = threading.Thread(
            target=self._stream_worker,
            args=(run, message, raw_mode, provider, store),
            daemon=True,
            name="chat-stream",
        )
        run.thread = thread
        thread.start()
        return {
            "success": True,
            "stream_id": run.stream_id,
            "session_id": run.session_id,
            "user_message_id": run.user_entry_id,
            **base,
        }

    def _stream_worker(
        self,
        run: Run,
        message: str,
        raw_mode: bool,
        provider: Optional[AIProvider],
        store: "ConversationStore",
    ) -> None:
        """Prepare the request, run the async stream, then finalise."""
        final_round_text = ""
        last_usage: Dict[str, int] = {}
        log_id: Optional[str] = None
        try:
            if provider is None:
                if run.provider == "gemma4":
                    status = self._local_model_manager.get_server_status()
                    if not (status.get("running") and status.get("model_id") == run.model):
                        run.set_activity("Loading the local model")
                provider = self._get_or_create_provider(run.model if run.model != self.current_model else None)
                if provider is None:
                    raise RuntimeError("No AI provider configured.")
                run.set_activity(None)
            run.sees = provider.supports_images()
            run.search_web = getattr(provider, "search_web", None)
            if run.cancel.is_set():
                return

            try:
                run.context_window = int(provider.get_context_window() or 0)
            except Exception:
                run.context_window = 0

            if raw_mode:
                msgs = [AIMessage(role="user", content=message)]
                system_prompt = None
                use_tools = False
                tool_schemas = None
            else:
                system_prompt = self._build_system_prompt()
                try:
                    use_tools = bool(provider.supports_tool_calling())
                except Exception:
                    use_tools = False
                tool_schemas = [
                    schema for schema in (self._get_tool_list() if use_tools else [])
                    if run.sees or schema["name"] != "kicad_picture"
                ] or None
                use_tools = tool_schemas is not None

                # Budget check: the system prompt + tool schemas must leave
                # room for the conversation.  Tools are dropped (with a
                # visible notice) before giving up.
                overhead_sys = len(system_prompt or "") // 4
                overhead_tools = sum(
                    len(json.dumps(t)) for t in visible_tools(tool_schemas or [], fixed=provider.fixed_tools)
                ) // 4
                window = run.context_window
                if window:
                    if overhead_sys > int(window * 0.85):
                        raise RuntimeError(
                            f"The system prompt needs ~{overhead_sys:,} tokens but the model's "
                            f"context window is only {window:,} tokens. Increase the context "
                            "size in Settings, under Assistant, or use a larger model."
                        )
                    if use_tools and overhead_sys + overhead_tools > int(window * 0.6):
                        needed = overhead_sys + overhead_tools
                        use_tools, tool_schemas, overhead_tools = False, None, 0
                        reason = (
                            f"The tool list (~{needed:,} tokens with the system prompt) does not fit the "
                            f"{window:,}-token context. Increase the context size in Settings, or use a "
                            "larger model."
                        )
                        step = run.start_tool("tools_disabled", "Tools are off for this message", {})
                        run.finish_tool(step, reason, reason, is_error=True)

                self._note_changed_design(run, store)
                before = [entry for entry in store.load_session_entries(run.session_id) if entry["id"] != run.user_entry_id]
                if beside := told_beside(before):
                    store.add_to_message(run.session_id, run.user_entry_id or "", beside)
                history = functools.partial(
                    self._build_conversation_messages, store, run.session_id,
                    ctx_mgr=self._get_context_window_manager(provider), reserve_tokens=overhead_sys + overhead_tools,
                )
                msgs = history()
                lasting_prompt, note = self._sent_chats.system_prompt(run.session_id, system_prompt or "", msgs)
                if note:
                    store.add_to_message(run.session_id, run.user_entry_id or "", note)
                    msgs = history()
                msgs = self._sent_chats.as_sent(run.session_id, (run.provider, run.model), msgs, run.context_window)
                about_tools = f"\n\n{_TOOLS_ARE_LOADED}" if use_tools and provider.fixed_tools else ""
                system_prompt = f"{lasting_prompt}{about_tools}".strip() or None

            log_id = llm_logger.start(
                provider=run.provider,
                model=run.model,
                messages=msgs,
                system_prompt=system_prompt,
                is_stream=True,
            )
            run.set_log_id(log_id)
            run.instructions, run.tools = system_prompt, tool_schemas

            # Cache what the model actually saw for the "context sent" view.
            self._last_system_prompt = system_prompt or ""
            self._last_tool_names = [
                t["name"] for t in visible_tools(tool_schemas or [], msgs, fixed=provider.fixed_tools)
            ]

            future = asyncio.run_coroutine_threadsafe(
                self._stream_async(
                    run, provider, msgs, system_prompt, tool_schemas, use_tools, store,
                ),
                self._async_loop,
            )
            final_round_text, last_usage = future.result()
            if not raw_mode:
                self._sent_chats.keep(
                    run.session_id, (run.provider, run.model), lasting_prompt, run.sent, usage_to_tokens(last_usage),
                )
            self._key_was_tried(run.provider)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            logger.warning("Stream failed: %s", exc, exc_info=True)
            run.error = str(exc)
            run.resets_at = getattr(exc, "resets_at", None)
            self._key_was_tried(run.provider, exc)
        finally:
            self._finalize_stream(run, store, final_round_text, last_usage, log_id)

    async def _stream_async(
        self,
        run: Run,
        provider: AIProvider,
        msgs: List[AIMessage],
        system_prompt: Optional[str],
        tool_schemas: Optional[List[Dict[str, Any]]],
        use_tools: bool,
        store: Optional["ConversationStore"],
    ) -> tuple:
        """Stream model output, running tools, until the model is done.

        After every step the model also gets what the user added meanwhile.
        With *store*, the steps are saved.

        Returns ``(final_round_text, last_usage)``.
        """
        ctx_mgr = self._get_context_window_manager(provider)
        if ctx_mgr is not None and run.side:
            ctx_mgr = ctx_mgr.beside()
        elif ctx_mgr is not None:
            ctx_mgr.reset()  # sizes from another chat do not apply
        guard = CallGuard()
        last_usage: Dict[str, int] = {}
        steps, limit = 0, SIDE_STEPS if run.side else self._step_limit()
        closing = False  # the next reply is the last one
        text_this_round = ""

        def add(message: AIMessage, meta: Optional[Dict[str, Any]] = None) -> None:
            msgs.append(message)
            if store is None:
                return
            try:
                store.append(run.session_id, message, meta=meta)
            except Exception as persist_exc:  # noqa: BLE001 - the reply goes on without it
                logger.warning("Could not save a step of the reply: %s", persist_exc)

        if tool_schemas and provider.fixed_tools:
            tool_schemas = visible_tools(tool_schemas, fixed=True)

        while True:
            run.sent = msgs
            accumulated_tool_calls: List[Any] = []
            text_this_round = ""
            saw_thinking = False
            writing: Optional[tool_texts.Writing] = None
            stop_reason = ""
            provider_content: Any = None
            if steps:
                # Keep earlier rounds visible; separate the next round.
                run.separate_text()
            tools = tool_schemas
            if tools and not provider.hides_deferred_tools:
                tools = visible_tools(tools, msgs)
            stream = provider.chat_stream(msgs, tools=tools, system_prompt=system_prompt)
            async for chunk in _iterate_with_cancel(stream, run.cancel):
                if getattr(chunk, "thinking", ""):
                    saw_thinking = True
                    run.add_thinking(chunk.thinking)
                if chunk.text:
                    if not text_this_round:
                        run.set_activity(None)
                    text_this_round += chunk.text
                    run.add_text(chunk.text)
                if chunk.calling:
                    writing = tool_texts.Writing(chunk.calling)
                    run.set_activity(tool_texts.running(chunk.calling))
                    if chunk.calling in DRAFT_TOOLS and not run.side:
                        # Writing the changes down takes the model a while, enough for KiCad to start.
                        kept.prepare()
                if chunk.arguments and writing is not None:
                    run.set_activity(writing.add(chunk.arguments), goes_on=True)
                if chunk.tool_calls:
                    accumulated_tool_calls = chunk.tool_calls
                stop_reason = chunk.stop_reason or stop_reason
                provider_content = chunk.provider_content or provider_content
                if chunk.usage:
                    last_usage = chunk.usage
                    run.set_usage(last_usage)

            run.set_activity(None)
            if run.cancel.is_set():
                break

            if not text_this_round and not accumulated_tool_calls and not saw_thinking and not steps:
                # The provider closed the stream without producing
                # anything; explain why instead of an empty bubble.
                raise RuntimeError(self._diagnose_empty_stream(run.provider))

            if closing:
                break
            steps += 1
            if not accumulated_tool_calls or not use_tools:
                if stop_reason in ("max_tokens", "model_context_window_exceeded"):
                    run.add_text(
                        "\n\n_The reply reached the model's length limit and is "
                        "incomplete. Ask me to continue._"
                    )
                    break
                if not (more := self._what_is_left(run)):
                    break
                if text_this_round:
                    add(AIMessage(role="assistant", content=text_this_round, provider_content=provider_content), _INLINE)
                for message in more:
                    add(message, _INLINE)
                continue

            add(AIMessage(
                role="assistant", content=text_this_round, tool_calls=accumulated_tool_calls,
                provider_content=provider_content,
            ))
            known = len(run.tool_history)
            add(AIMessage(role="tool", tool_results=await self._run_tool_calls(
                run, accumulated_tool_calls, ctx_mgr, guard,
            )))
            if corrections := run.take_corrections():
                guard.clear()
                for message in _as_messages(corrections):
                    add(message, _INLINE)

            if run.cancel.is_set():
                break

            if steps >= limit and run.side:
                closing = True
                add(AIMessage(role="user", content=ENOUGH))
            elif steps >= limit:
                answer = await self._wait_for_user(
                    run, run.ask_question, {"id": uuid.uuid4().hex, "kind": "budget", "steps": steps},
                )
                if run.cancel.is_set():
                    break
                if answer.get("decision") == "allow":
                    limit += self._step_limit()
                else:
                    closing = True
                    add(AIMessage(role="user", content=_STOP_HERE), _INLINE)

            # Record token usage and summarise older history when the
            # conversation nears the context limit.
            if ctx_mgr is not None:
                if last_usage:
                    ctx_mgr.track_usage(last_usage)
                if ctx_mgr.is_near_limit():
                    try:
                        run.set_activity("Summarising earlier messages")
                        note = last_note(msgs)
                        # Waits for the model, so it must not hold up the loop.
                        msgs = whole_tool_calls(
                            await asyncio.to_thread(ctx_mgr.maybe_summarize, msgs, provider)
                        )
                        if note and last_note(msgs) != note:
                            msgs.append(AIMessage(role="user", content=note))
                    except Exception as sum_exc:
                        logger.warning("Auto-summarise failed: %s", sum_exc)
                    finally:
                        run.set_activity(None)
            run.set_activity(tool_texts.considering(run.tool_history[known:]) or None)

        run.sent = msgs
        if text_this_round.strip():
            whole = not accumulated_tool_calls and stop_reason not in ("max_tokens", "model_context_window_exceeded")
            run.sent = [*msgs, AIMessage(
                role="assistant", content=text_this_round, provider_content=provider_content if whole else None,
            )]
        return text_this_round, last_usage

    def _step_limit(self) -> int:
        """Return how many steps a reply takes before it asks to go on."""
        try:
            return max(1, int(self._get_config().get(ConfigKeys.STEP_LIMIT) or self._STEP_LIMIT))
        except (TypeError, ValueError):
            return self._STEP_LIMIT

    def _what_is_left(self, run: Run) -> List[AIMessage]:
        """Return what the model still has to deal with when it wants to stop.

        That is what the user added meanwhile.  Otherwise it is reminded, once,
        of steps of the plan that are open, errors that its changes made, and a
        draft that never got to the user.
        """
        if corrections := run.take_corrections():
            return _as_messages(corrections)
        if not run.reminded:
            run.reminded = True
            if unfinished := self._unfinished(run):
                run.add_note(unfinished[0])
                return [AIMessage(role="user", content=unfinished[1])]
        return _as_messages(run.take_corrections(last_chance=True))

    @staticmethod
    def _unfinished(run: Run) -> Optional[tuple[str, str]]:
        """Return what is not finished: a line for the user, and the text for the model."""
        errors = drafts.errors_left(run.placed)
        steps = open_steps(run.plan) if run.plan_used else []
        waiting = drafts.not_placed(run.waiting.values())
        if not errors and not steps and not waiting:
            return None
        said, asked = [], ["[KiAssist, not the user] Before you stop:"]
        if waiting:
            said.append("a change is worked out, but it is not in the design")
            asked.append(
                "These drafts are not in the design, and the user has not seen them:\n"
                + "\n".join(f"- {draft.id}: {draft.summary}" for draft in waiting)
                + "\nPlace what is right with kicad_place, or make a corrected draft. If the design should stay as it is, "
                "say clearly that nothing was changed, and why."
            )
        if errors:
            said.append(f"{tool_texts.count(len(errors), 'new ERC error')} left")
            asked.append(
                "ERC still finds these errors that were not there before your changes:\n"
                + "\n".join(f"- {error}" for error in errors[:10])
                + "\nCorrect them, or tell the user why they have to stay."
            )
        if steps:
            said.append(f"{tool_texts.count(len(steps), 'step')} of the plan open")
            asked.append(
                "These steps of the plan are open:\n" + "\n".join(steps)
                + "\nGo on with them, or mark them as skipped and tell the user what stops you."
            )
        return f"Not finished: {', '.join(said)}", "\n\n".join(asked)

    def _note_changed_design(self, run: Run, store: "ConversationStore") -> None:
        """Tell the model with the user's message when the design is another one now."""
        known = self._seen_designs.get(run.session_id)
        if not known:
            return
        now = _fingerprints(known)
        changed = [Path(path).name for path in known if now.get(path) != known[path]]
        if changed:
            store.add_to_message(run.session_id, run.user_entry_id or "", (
                f"[KiAssist: {' and '.join(changed)} changed after your last reply. What you read before is outdated. "
                "Read again what you need.]"
            ))

    def _remember_designs(self, run: Run) -> None:
        """Remember the designs as the model knows them after this reply."""
        if any(step["name"].startswith(("schematic_", "pcb_", "kicad_")) for step in run.tool_history):
            self._seen_designs[run.session_id] = _fingerprints(self._design_files())

    # ------------------------------------------------------------------
    # Tool calls: checks, approval and execution
    # ------------------------------------------------------------------

    async def _run_tool_calls(
        self,
        run: Run,
        calls: List[AIToolCall],
        ctx_mgr: Optional["ContextWindowManager"],
        guard: CallGuard,
    ) -> List[AIToolResult]:
        """Check, approve and run one round of tool calls, see :func:`run_round`.

        Every call gets exactly one result, whatever happens, so that the
        history stays well-formed.  *guard* knows what was called before in
        this reply.
        """
        repeated = {tc.id: text for tc in calls if (text := guard.refusal(tc.name, tc.arguments))}
        refused = {**await self._check_tool_calls(run, [tc for tc in calls if tc.id not in repeated]), **repeated}
        going: List[str] = []  # what the calls that run now are doing
        # Several drafts in one step are there to be compared.
        one_draft = sum(tc.name in DRAFT_TOOLS for tc in calls) == 1

        async def run_one(tc: AIToolCall) -> AIToolResult:
            label = tool_texts.doing(tc.name, tc.arguments)
            step = run.start_tool(tc.name, label, tc.arguments)
            started = time.monotonic()
            loaded: List[str] = []
            images: List[AIImage] = []
            shows: Optional[Dict[str, Any]] = None
            if tc.id in refused:
                content, is_error = refused[tc.id], True
            elif run.cancel.is_set():
                content, is_error = "Cancelled by the user.", True
            else:
                going.append(label)
                run.set_activity(going[0])
                logger.info("Dispatching tool: %s", tc.name)
                if tc.name in (LOAD_TOOLS_NAME, LOAD_SKILL_NAME):
                    content, is_error, loaded = answer_chat_tool(tc.name, tc.arguments, self._project_folder())
                elif tc.name in (ASK_USER_NAME, PROPOSE_PLAN_NAME, UPDATE_PLAN_NAME):
                    content, is_error = await self._talk_to_user(run, tc)
                    guard.clear()  # the user may have done what was missing
                else:
                    content, is_error, images, shows = await self._run_tool(tc, run, ctx_mgr, functools.partial(run.tell_stage, step))
                going.remove(label)
                run.set_activity(going[0] if going else None)
                if not run.cancel.is_set():
                    guard.record(tc.name, tc.arguments, content, is_error)
            if tc.name == "kicad_place":
                draft_id = str(tc.arguments.get("draft_id", ""))
                # The user decided on this one, also when they declined it, and those before it are replaced by it.
                for draft in drafts.known([draft_id]):
                    run.waiting.pop(str(draft.design.root), None)
                if not is_error:
                    run.placed.append(draft_id)
            run.finish_tool(
                step, content, tool_texts.outcome(tc.name, content, is_error, tc.arguments), is_error,
                int((time.monotonic() - started) * 1000), shows,
            )
            wants_it = one_draft and not is_error and tc.name in DRAFT_TOOLS and tc.arguments.get(PLACE) is not False
            if wants_it and not run.side and not run.cancel.is_set() and (draft := _draft_in(content)) is not None:
                if self._ready_for_the_user(run, draft):
                    [placed] = await self._run_tool_calls(
                        run, [AIToolCall(uuid.uuid4().hex, "kicad_place", {"draft_id": draft.id})], ctx_mgr, guard,
                    )
                    content = _with_answer(content, placed)
                else:
                    run.waiting[str(draft.design.root)] = draft.id  # instead of the one it corrects
                    content = _not_placed(content, draft)
            return AIToolResult(tool_call_id=tc.id, content=content, is_error=is_error, tool_names=loaded, images=images)

        return await run_round(calls, lambda tc: tc.name, run_one)

    def _ready_for_the_user(self, run: Run, draft: Draft) -> bool:
        """Return if the user can decide on *draft* right away.

        That is when the model has nothing to look at again.  It would only
        ask for the same draft to be placed, and take some seconds for it.
        Where the user lets it change the design without being asked, it does
        look, as otherwise nobody would.
        """
        is_asked = draft.removes_parts or run.session_id not in self._edits_allowed
        return is_asked and not draft.needs_a_look

    async def _wait_for_user(self, run: Run, ask: Any, prompt: Dict[str, Any]) -> Dict[str, Any]:
        """Show *prompt* and return the user's answer, ``{}`` when they stop the reply."""
        run.set_activity(None)
        ask(prompt)
        while not run.cancel.is_set():
            if answer := await asyncio.to_thread(run.wait_for_answer, 0.2):
                return answer
        return {}

    async def _talk_to_user(self, run: Run, call: AIToolCall) -> tuple[str, bool]:
        """Answer the tools that ask the user something or show the plan."""
        try:
            if call.name == UPDATE_PLAN_NAME:
                run.plan_used = True
                run.set_plan(update_plan(run.plan, call.arguments))
                left = open_steps(run.plan)
                return ("Noted. Still open:\n" + "\n".join(left) if left else "Noted. The plan is finished."), False
            if call.name == ASK_USER_NAME:
                question = make_question(call.arguments)
                answer = await self._wait_for_user(run, run.ask_question, question)
                return describe_answers(question, answer.get("answers")), False
            plan = make_plan(call.arguments)
        except ChatToolError as exc:
            return str(exc), True
        answer = await self._wait_for_user(run, run.ask_question, {"id": plan["id"], "kind": "plan", "plan": plan})
        decision = answer.get("decision", "deny")
        if decision != "deny":
            run.plan_used = True
            run.set_plan({**plan, "agreed": True})
            if decision == "allow_edits":
                self._allow_edits(run.session_id, True)
        return describe_plan_answer(decision, answer.get("reason", "")), False

    def answer_question(self, stream_id: str, question_id: str, answer: Dict[str, Any]) -> Dict[str, Any]:
        """Answer what a run asks the user.

        Args:
            stream_id:   The stream that asked.
            question_id: ``id`` of the question.
            answer:      For questions ``{"answers": [text, ...]}``, with ``""`` for
                         a skipped one, or ``{"answers": None}`` to skip all.  For
                         a plan or the step limit ``{"decision", "reason"}``, where
                         ``decision`` is as in :meth:`respond_to_approval`.
        """
        run = self._run
        question = run.question if run is not None and run.stream_id == stream_id else None
        if question is None or question["id"] != question_id:
            return {"success": False, "error": "This question is no longer waiting for an answer."}
        answers, decision = answer.get("answers"), answer.get("decision")
        if question["kind"] == "question":
            if answers is not None and not isinstance(answers, list):
                return {"success": False, "error": "answers must be a list."}
            given: Dict[str, Any] = {"answered": True, "answers": answers}
        elif decision in ("allow", "allow_edits", "deny"):
            given = {"decision": decision, "reason": str(answer.get("reason") or "").strip()}
        else:
            return {"success": False, "error": f"Unknown decision: {decision}"}
        return {"success": run.answer(question_id, given)}

    async def _run_tool(
        self,
        call: AIToolCall,
        run: Run,
        ctx_mgr: Optional["ContextWindowManager"],
        progress: Callable[[str], None],
    ) -> tuple[str, bool, List[AIImage], Optional[Dict[str, Any]]]:
        """Run one approved call; returns text that fits the context, pictures, and what the user can open.

        *progress* gets what a slow tool is doing.
        """
        if call.name == PAGE_TOOL_NAME:
            if ctx_mgr is None:
                return "There are no further pages.", True, [], None
            try:
                page = ctx_mgr.pager.page(
                    str(call.arguments.get("result_id", "")),
                    str(call.arguments.get("path", "")),
                    int(call.arguments.get("offset") or 0),
                )
            except (TypeError, ValueError) as exc:
                return f"Invalid page request: {exc}", True, [], None
            return json.dumps(page, ensure_ascii=False, default=str), page["status"] == "error", [], None
        access = review(call.name, call.arguments).access
        arguments = {key: value for key, value in call.arguments.items() if call.name not in DRAFT_TOOLS or key != PLACE}
        execute = self._execute_mcp_tool
        if call.name == "web_search" and run.search_web is not None:
            execute = functools.partial(self._search_web, run.search_web, run.provider, run.model)
        content, is_error = await self._tool_runner.run(execute, call.name, arguments, access, run.cancel, progress)
        images: List[AIImage] = []
        shows: Optional[Dict[str, Any]] = None
        if not is_error:
            # Making a picture smaller takes a while, in which the user may press Stop.
            content, images = await asyncio.to_thread(_pictures_of, call.name, content, run.sees)
            shows = tool_texts.shows(call.name, content)
        if ctx_mgr is not None:
            content = ctx_mgr.fit_tool_result(content)
        return content, is_error, images, shows

    async def _search_web(
        self, search: Callable[[str], Optional[WebAnswer]], provider: str, model: str, name: str, arguments: Dict[str, Any],
    ) -> tuple[str, bool]:
        """Run ``web_search`` with the search of the model's own provider, if it has one.

        No other provider is asked, as the user chose who gets to see their questions.
        """
        from .web_page import ABOUT_TEXT

        query = str(arguments.get("query") or "").strip()
        answer: Optional[WebAnswer] = None
        if query:
            log_id = llm_logger.start(
                provider=provider, model=model, messages=[AIMessage("user", query)], is_stream=False,
            )
            try:
                answer = search(query)
            except Cancelled:
                llm_logger.finish(log_id, error="Stopped by the user.")
                raise
            except Exception as exc:  # noqa: BLE001 - each SDK has its own errors
                llm_logger.finish(log_id, error=str(exc))
                return json.dumps({"status": "error", "message": f"The web search did not work. {exc}"}), True
            llm_logger.finish(log_id, response_text=answer.text if answer else "", usage=answer.usage if answer else {})
        if answer is None:
            return await self._execute_mcp_tool(name, arguments)
        found = {"answer": answer.text, "sources": answer.sources[:10], "about_the_text": ABOUT_TEXT}
        return json.dumps({"status": "ok", "data": found}, ensure_ascii=False), False

    def _write_roots(self) -> List[Path]:
        """Folders and files that tools may change."""
        roots: List[Path] = []
        if self._current_project_path:
            roots.append(project_folder(self._current_project_path))
        # Libraries the user picked in the importer, by path or by nickname.
        config = self._get_config()
        for key, lib_type in (
            (self._CFG_LAST_SYM_LIB, "sym"),
            (self._CFG_LAST_FP_LIB, "fp"),
            (self._CFG_LAST_MODELS_DIR, ""),
        ):
            value = config.get(key)
            if not isinstance(value, str) or not value:
                continue
            if lib_type and not Path(value).is_absolute():
                value = self.importer_resolve_library_path(value, lib_type).get("path") or ""
            if value and Path(value).is_absolute():
                roots.append(Path(value))
        return roots

    async def _check_tool_calls(
        self, run: Run, calls: List[AIToolCall]
    ) -> Dict[str, str]:
        """Return the calls that must not run, with the reason for the model.

        Asks the user once for all changes of the round.
        """
        refused: Dict[str, str] = {}
        to_ask: List[tuple[AIToolCall, CallReview]] = []
        project = project_folder(self._current_project_path) if self._current_project_path else None
        if run.side:
            # Nobody is asked: the user has the running reply to answer.
            return {
                tc.id: tc.parse_error or ONLY_READS for tc in calls
                if tc.parse_error or not may_run_beside(tc, self._reads_allowed, project)
            }
        roots = self._write_roots()
        for tc in calls:
            if tc.parse_error:
                refused[tc.id] = tc.parse_error
                continue
            if tc.name in CHAT_TOOLS:
                continue
            call = review(tc.name, tc.arguments)
            if file := outside_read(tc.name, tc.arguments, project):
                call = CallReview(tc.name, Access.READ, f"Read {file}, which is not in the project", (), each_time=True)
            if call.access is Access.READ and call.each_time:
                if call.summary not in self._reads_allowed:
                    to_ask.append((tc, call))
            elif problem := path_problem(call, roots):
                refused[tc.id] = problem
            elif call.access is not Access.READ and (
                call.always_ask or run.session_id not in self._edits_allowed
            ):
                to_ask.append((tc, call))
        if to_ask and not run.cancel.is_set():
            decision, reason = await self._ask_for_approval(run, to_ask)
            if decision == "deny" and not run.cancel.is_set():
                for tc, _call in to_ask:
                    refused[tc.id] = tool_texts.declined(reason)
            elif decision != "deny":
                self._reads_allowed.update(call.summary for _tc, call in to_ask if call.access is Access.READ)
        return refused

    async def _ask_for_approval(
        self, run: Run, calls: List[tuple[AIToolCall, CallReview]]
    ) -> tuple[str, str]:
        """Show the changes in the chat and return the user's decision and reason."""
        approval = {
            "id": uuid.uuid4().hex,
            "changes": [
                {
                    "tool": tc.name,
                    "summary": call.summary,
                    "access": call.access.value,
                    "paths": list(call.paths),
                    "arguments": tc.arguments,
                    # The pictures come from get_draft(), once.
                    "draft": call.draft.to_dict() if call.draft else None,
                }
                for tc, call in calls
            ],
            # "Allow edits for this chat" is no use for changes that always ask.
            "can_allow_edits": any(not call.always_ask for _tc, call in calls),
        }
        answer = await self._wait_for_user(run, run.ask, approval)
        return answer.get("decision", "deny"), answer.get("reason", "")

    def respond_to_approval(
        self, stream_id: str, approval_id: str, decision: str, reason: str = "",
        comments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Answer the changes that a run waits for.

        Args:
            stream_id:   The stream that asked.
            approval_id: ``id`` of the approval.
            decision:    ``"allow"`` for these changes, ``"allow_edits"`` to
                         also allow later edits in this chat without asking
                         (deleting still asks), or ``"deny"``.
            reason:      What the user wants instead, for the model.
            comments:    What the user wrote on the pictures, each with the
                         ``title`` of the picture, ``x``, ``y`` and ``text``.
        """
        if decision not in ("allow", "allow_edits", "deny"):
            return {"success": False, "error": f"Unknown decision: {decision}"}
        with self.events.lock:
            run = self._run
            approval = run.approval if run is not None and run.stream_id == stream_id else None
            if approval is None or approval["id"] != approval_id:
                return {"success": False, "error": "This request is no longer waiting for an answer."}
            if decision != "deny":
                try:
                    for change in approval["changes"]:
                        if change["draft"] and change["draft"]["draft_id"] != change["arguments"]["draft_id"]:
                            drafts.replace(change["arguments"]["draft_id"], change["draft"]["draft_id"])
                except KiCadError as exc:
                    return {"success": False, "error": str(exc)}
            if comments and decision == "deny":
                draft_id = next(change["draft"]["draft_id"] for change in approval["changes"] if change["draft"])
                try:
                    reason = f"{reason.strip()}\n{drafts.describe_comments(draft_id, comments)}"
                except (KiCadError, KeyError, TypeError, ValueError) as exc:
                    return {"success": False, "error": f"The comments could not be read: {exc}"}
            run.answer(approval_id, {"decision": decision, "reason": reason.strip()})
            if decision == "allow_edits":
                self._allow_edits(run.session_id, True)
        return {"success": True}

    def skip_changes(
        self, stream_id: str, approval_id: str, draft_id: str, skip: List[int]
    ) -> Dict[str, Any]:
        """Leave single changes out of a draft that waits for approval.

        The draft is worked out again without them, and the question then shows
        that one.

        Args:
            stream_id, approval_id: The question.
            draft_id: The draft as the assistant made it (``arguments``).
            skip:     Numbers of the changes to leave out, from 0; ``[]`` for none.
        """
        run = self._run
        approval = run.approval if run is not None and run.stream_id == stream_id else None
        gone = {"success": False, "error": "This request is no longer waiting for an answer."}
        if approval is None or approval["id"] != approval_id:
            return gone
        try:
            original = drafts.get(draft_id)
            chosen = drafts.without(draft_id, skip) if skip else original
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
        changes = [
            {**change, "draft": chosen.to_dict(), "all_changes": original.sentences, "skipped": sorted(set(skip))}
            if change["draft"] and change["arguments"].get("draft_id") == draft_id else change
            for change in approval["changes"]
        ]
        return {"success": True} if run.update_approval({**approval, "changes": changes}) else gone

    def get_draft_before(self, draft_id: str) -> Dict[str, Any]:
        """Return pictures of the design without the changes of a draft."""
        try:
            return {"success": True, "pictures": [picture.to_dict() for picture in drafts.before_pictures(draft_id)]}
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}

    def get_draft(self, draft_id: str) -> Dict[str, Any]:
        """Return a draft, with pictures that have its changes marked."""
        try:
            return {"success": True, "draft": drafts.get(draft_id).to_dict(pictures=True)}
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}

    def undo_draft(self, draft_id: str) -> Dict[str, Any]:
        """Take a change back that the user allowed before."""
        try:
            result = drafts.undo(draft_id)
            self.events.publish("draft", draft_id=draft_id)
            return {"success": True, **result}
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}

    def set_edits_allowed(self, allowed: bool) -> Dict[str, Any]:
        """Allow or stop allowing edits without asking in the current chat."""
        session = self.current_session_id
        if session:
            self._allow_edits(session, allowed)
        return {"success": True, "edits_allowed": session in self._edits_allowed}

    def _allow_edits(self, session_id: str, allowed: bool) -> None:
        with self.events.lock:
            if allowed:
                self._edits_allowed.add(session_id)
            else:
                self._edits_allowed.discard(session_id)
            self.events.publish("edits_allowed", session_id=session_id, allowed=allowed)

    def _finalize_stream(
        self,
        run: Run,
        store: "ConversationStore",
        final_round_text: str,
        last_usage: Dict[str, int],
        log_id: Optional[str],
    ) -> None:
        """Persist the assistant turn and publish ``done`` atomically.

        This is the *only* place a stream's reply is saved, so cancelling
        or steering can never store it twice.
        """
        display_text = run.text
        error = run.error
        cancelled = run.cancel.is_set()

        meta: Dict[str, Any] = {
            "provider": run.provider,
            "model": run.model,
            "log_id": log_id,
        }
        if run.usage:
            meta["usage"] = run.usage
        if run.thinking:
            meta["thinking"] = run.thinking
        if run.tool_history:
            meta["tool_history"] = run.tool_history
        if any(part["type"] != "text" for part in run.parts):
            meta["parts"] = run.parts
        if display_text.strip() != (final_round_text or "").strip():
            meta["display_text"] = display_text
        if cancelled:
            meta["cancelled"] = True
        if error:
            meta["error"] = error
        if run.resets_at:
            meta["resets_at"] = run.resets_at
        if run.plan:
            meta["plan"] = run.plan
        meta["worked_ms"] = run.worked_ms

        entry_id: Optional[str] = None
        try:
            if (final_round_text or display_text).strip() or run.tool_history:
                content = final_round_text if final_round_text.strip() else ""
                if not content and not run.tool_history:
                    content = display_text
                entry_id = store.append(
                    run.session_id,
                    AIMessage(role="assistant", content=content),
                    token_count=usage_to_tokens(last_usage) if last_usage else 0,
                    meta=meta,
                )
            elif error:
                entry_id = store.append(
                    run.session_id, AIMessage(role="assistant", content=""),
                    meta=meta, ui_only=True,
                )
        except Exception as persist_exc:
            logger.warning("Failed to persist assistant response: %s", persist_exc)

        self._remember_designs(run)
        for left in run.give_back_corrections():
            with self.events.lock:
                self._let_wait(run.session_id, {
                    "text": left["shown"], "images": [image.data_url for image in left["images"]], "selection": left["selection"],
                    "added": left["added"],
                })
        run.finish(entry_id)

        if log_id:
            llm_logger.finish(
                log_id, response_text=display_text, usage=last_usage, error=error or "",
            )
        self._go_on(run)
        self._name_chat(run, store)

    def _diagnose_empty_stream(self, provider_name: str) -> str:
        """Explain a stream that ended without text, reasoning or tool calls.

        For the local ``gemma4`` provider the tail of the llama-server log
        is included, which usually names the real cause.
        """
        base = (
            "The model returned no text, no reasoning and no tool calls \u2014 "
            "the provider closed the stream without producing output."
        )
        if provider_name != "gemma4":
            return base
        try:
            tail = self._local_model_manager._read_server_stderr(max_lines=20)
        except Exception:
            tail = ""
        hint = (
            "\n\nTry a larger context size in Settings, under Assistant, or turn "
            "off tools for local models."
        )
        if "exceed" in tail and "context" in tail:
            return (
                "The local server rejected the request because the prompt is larger "
                "than its context window." + hint + "\n\nServer log:\n" + tail
            )
        if tail:
            return base + hint + "\n\nServer log (tail):\n" + tail
        return base + hint

    def cancel_stream(self, stream_id: Optional[str] = None) -> dict:
        """Stop the active stream; its partial reply is kept."""
        with self.events.lock:
            run = self._run
            if run is None or run.done or (stream_id and run.stream_id != stream_id):
                return {"success": True, "message": "No active stream."}
            run.cancel.set()
        return {"success": True}

    # ------------------------------------------------------------------
    # LLM interaction log
    # ------------------------------------------------------------------

    def get_llm_log(self, since_id: Optional[str] = None) -> Dict[str, Any]:
        """Return logged LLM interactions for debugging.

        Each entry captures the full context sent to and received from the AI
        provider: messages, system prompt, token usage, timing, etc.

        Args:
            since_id: If provided, only entries recorded *after* this ID are
                      returned (for incremental polling).

        Returns:
            Dictionary with ``entries`` list.
        """
        try:
            entries = llm_logger.get_entries(since_id=since_id)
            return {"success": True, "entries": entries}
        except Exception as exc:
            return {"success": False, "error": str(exc), "entries": []}

    def clear_llm_log(self) -> Dict[str, Any]:
        """Clear all logged LLM interactions.

        Returns:
            Dictionary with ``success`` status.
        """
        llm_logger.clear()
        return {"success": True}

    # ------------------------------------------------------------------
    # Context inspection (debug UX)
    # ------------------------------------------------------------------

    def get_last_llm_context(self) -> Dict[str, Any]:
        """Return the system prompt + tool list from the most recent LLM call.

        Used by the right-panel "Context" tab to diff what *the model
        actually saw* against what :class:`ProjectContextPanel` thinks
        the project context should be.

        Returns:
            Dict with ``system_prompt`` (str), ``tool_names`` (list[str])
            and ``project_path`` (str).
        """
        return {
            "success": True,
            "system_prompt": self._last_system_prompt or "",
            "tool_names": list(self._last_tool_names or []),
            "project_path": self._current_project_path or "",
        }

    def dry_run_message(
        self, message: str, model: Optional[str] = None
    ) -> Dict[str, Any]:
        """Build the exact payload that would be sent to the model, without sending it.

        Powers the "Show context sent" affordance in the chat — users
        can preview the system prompt, trimmed conversation history,
        and tool schema list that *would* accompany their next message.

        Args:
            message: The hypothetical user message.
            model: Optional model override (defaults to the active model).

        Returns:
            Dict with ``system_prompt`` (str), ``messages`` (list of
            ``{role, content}`` dicts including the new user turn),
            ``tool_names`` (list[str]) and ``provider``/``model``.
        """
        try:
            system_prompt = self._build_system_prompt() or ""
        except Exception as exc:
            system_prompt = f"<error building system prompt: {exc}>"

        message = for_model(message, project=self._project_dir)
        # Build the conversation history from the active session, then
        # append the hypothetical user message.
        msgs: List[Dict[str, Any]] = []
        try:
            if self.current_session_id:
                store = self._get_session_store()
                # Use the active provider's context window for trimming
                # (best-effort — fakes may not implement get_context_window).
                ctx_mgr = None
                try:
                    if self.current_provider is not None:
                        ctx_mgr = self._get_context_window_manager(
                            self.current_provider
                        )
                except Exception:
                    ctx_mgr = None
                history = self._build_conversation_messages(
                    store, self.current_session_id, ctx_mgr=ctx_mgr,
                )
                system_prompt, note = self._sent_chats.system_prompt(self.current_session_id, system_prompt, history)
                message = f"{message}\n\n{note}" if note else message
                for m in history:
                    msgs.append({
                        "role": getattr(m, "role", ""),
                        "content": getattr(m, "content", "") or "",
                    })
        except Exception as exc:
            logger.debug("dry_run_message: history load failed: %s", exc)
        msgs.append({"role": "user", "content": message})

        # Tool schemas that would be exposed.
        try:
            tool_names = [
                tool["name"] for tool in visible_tools(self._get_tool_list(), fixed=self.current_provider_name in AGENTS)
            ]
        except Exception:
            tool_names = []

        return {
            "success": True,
            "system_prompt": system_prompt,
            "messages": msgs,
            "tool_names": tool_names,
            "provider": self.current_provider_name,
            "model": model or self.current_model,
        }

    # ------------------------------------------------------------------
    # Provider model discovery (cloud)
    # ------------------------------------------------------------------

    def fetch_provider_models(self, provider: str) -> Dict[str, Any]:
        """Discover available models for *provider* from its remote API.

        Currently supports:

        * ``gemini``  — uses the google-genai client to list models.
        * ``openai``  — uses the OpenAI HTTP API (``GET /v1/models``).
        * ``local``   — delegates to :meth:`get_local_models`.
        * ``gemma4``  — returns the locally downloaded variants.
        * ``claude``  — uses the Anthropic Models API.
        * ``claude-code``, ``codex`` — ask the program, and check again if it
          is installed and signed in.

        Returns:
            Dict with ``models`` (list of ``{id, name}``) or an ``error``
            string on failure.  Never raises.
        """
        valid_ids = {p["id"] for p in _PROVIDER_REGISTRY}
        if provider not in valid_ids:
            return {"success": False, "error": f"Unknown provider: {provider}"}
        try:
            result = self._models_of(provider)
        except Exception as exc:
            self._key_was_tried(provider, exc)
            return {"success": False, "error": _rejected(provider) if key_was_rejected(exc) else str(exc)}
        if result["success"]:
            self._key_was_tried(provider)
        return result

    def _models_of(self, provider: str) -> Dict[str, Any]:
        """Ask *provider* for its models.  Raises what goes wrong on the way."""
        if provider == "local":
            result = self.get_local_models()
            self._local_models_cache = (time.monotonic(), result)
            return result
        if provider == "gemma4":
            gemma_models = [
                {"id": m["id"], "name": m.get("name", m["id"])}
                for m in self._local_model_manager.get_available_models()
                if m.get("downloaded")
            ]
            return {"success": True, "models": gemma_models}
        if provider in AGENTS:
            status = self._agents.now(provider, again=True)
            if status.problem:
                return {"success": False, "error": status.problem}
            info = next(p for p in _PROVIDER_REGISTRY if p["id"] == provider)
            return {"success": True, "models": self._agent_models(info, status)}
        if provider == "gemini":
            api_key = self.api_key_store.get_api_key("gemini")
            if not api_key:
                return {
                    "success": False,
                    "error": "No API key configured for Gemini.",
                }
            try:
                from google import genai  # type: ignore
            except ImportError as exc:
                return {
                    "success": False,
                    "error": f"google-genai not installed: {exc}",
                }
            client = genai.Client(api_key=api_key)
            gemini_models: List[Dict[str, str]] = []
            for m in client.models.list():
                # Skip embedding / image / TTS models.
                actions = getattr(m, "supported_actions", None) or []
                if actions and "generateContent" not in actions:
                    continue
                name = getattr(m, "name", "") or ""
                # Strip the "models/" prefix Gemini returns.
                mid = name.split("/")[-1] if name else ""
                if mid:
                    gemini_models.append({
                        "id": mid,
                        "name": getattr(m, "display_name", "") or mid,
                    })
            self._fetched_models["gemini"] = gemini_models
            return {"success": True, "models": gemini_models}
        if provider == "openai":
            api_key = self.api_key_store.get_api_key("openai")
            if not api_key:
                return {
                    "success": False,
                    "error": "No API key configured for OpenAI.",
                }
            import urllib.request
            import json as _json
            req = urllib.request.Request(
                "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            chat_prefixes = ("gpt-", "o1", "o3", "o4", "chatgpt-")
            openai_models = [
                {"id": m.get("id", ""), "name": m.get("id", "")}
                for m in data.get("data", [])
                if isinstance(m, dict) and str(m.get("id", "")).startswith(chat_prefixes)
                and not any(x in m["id"] for x in ("embedding", "tts", "whisper", "image", "audio", "realtime", "transcribe"))
            ]
            self._fetched_models["openai"] = openai_models
            return {"success": True, "models": openai_models}
        if provider == "claude":
            api_key = self.api_key_store.get_api_key("claude")
            if not api_key:
                return {"success": False, "error": "No API key configured for Claude."}
            from .ai.claude import list_models, resolve_model
            registry = next(p for p in _PROVIDER_REGISTRY if p["id"] == "claude")
            shortcuts = {resolve_model(m["id"]) for m in registry["models"]}
            fetched = [m for m in list_models(api_key) if m["id"] not in shortcuts]
            self._fetched_models["claude"] = fetched
            return {"success": True, "models": [*registry["models"], *fetched]}
        return {"success": False, "error": f"Unsupported provider: {provider}"}

    def correct_stream(
        self, message: str, selection: Optional[Dict[str, Any]] = None, images: Optional[List[str]] = None,
        added: Optional[List[Dict[str, Any]]] = None,
    ) -> dict:
        """Give the model a message while it works, without stopping it.

        It gets the message together with the results of the tools that run at
        the moment, or as soon as it wants to finish.

        Returns:
            ``correction_id``, or ``code="finished"`` when the reply is over.
            Then the message has to be sent as one of its own.
        """
        run = self._run
        text = for_model(message, added or [], self._project_dir)
        if selection and selection.get("items"):
            text = f"{text}\n\n{kicad_selection.note(selection)}"
        try:
            pictures = read_images(images, run is None or run.sees)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        correction = run.add_correction(text, message, images=pictures, selection=selection, added=added) if run is not None else None
        if correction is None:
            return {"success": False, "code": "finished", "error": "The reply is finished already."}
        return {"success": True, "correction_id": correction}

    def withdraw_correction(self, correction_id: str) -> dict:
        """Take back a message that the model has not got yet."""
        run = self._run
        return {"success": run is not None and run.withdraw_correction(correction_id)}

    def steer_stream(
        self, message: str, model: Optional[str] = None, selection: Optional[Dict[str, Any]] = None,
        added: Optional[List[Dict[str, Any]]] = None,
    ) -> dict:
        """Interrupt the active stream and continue with an extra user message.

        The running stream is cancelled and joined; it saves its own partial
        reply (exactly once).  A new stream then starts with *message*.

        Returns:
            The :meth:`start_stream_message` result, or an error dict.
        """
        try:
            if not self._stop_and_wait():
                return {
                    "success": False,
                    "error": "The current response is still stopping; try again in a moment.",
                }
            return self.start_stream_message(message, model, selection=selection, added=added)
        except Exception as exc:
            return {"success": False, "error": f"Steer error: {exc}"}

    def _stop_and_wait(self) -> bool:
        """Stop the running reply because something else follows.  False when it does not end."""
        run = self._run
        if run is None or run.done:
            return True
        run.followed = True
        run.cancel.set()
        if run.thread is not None:
            run.thread.join(timeout=20)
        return run.done

    def new_chat_session(self) -> dict:
        """Start an empty chat.  The previous one stays in the history.

        Returns:
            Dictionary with ``success`` status and the new session ID.
        """
        self._show_session(self._get_session_store().new_session())
        # Clear the prompt cache so the next message rebuilds context.  The
        # project context caches stay: they describe the project, not the
        # conversation, and nothing would rebuild them automatically.
        self._prompt_builder.clear_cache()
        return {"success": True}
    
    # ------------------------------------------------------------------
    # Project management
    # ------------------------------------------------------------------

    def set_project_path(self, path: str, stop: bool = False) -> dict:
        """Set the current active project path.

        A running reply reads and changes the project that is open, so it has
        to end first.

        Args:
            path: Path to the ``.kicad_pro`` project file or project directory.
            stop: Stop the running reply.

        Returns:
            Result dictionary with success status, or ``code="busy"`` while a
            reply runs.
        """
        try:
            p = Path(path)
            if not p.exists():
                return {"success": False, "error": f"Path does not exist: {path}"}

            new_path = str(p)

            # If the project hasn't changed (possibly spelled differently —
            # directory vs .kicad_pro, case, slashes), keep the session and
            # any in-progress context lifecycle.
            if self._current_project_path and (
                self._normalize_project_path(self._current_project_path)
                == self._normalize_project_path(new_path)
            ):
                return {"success": True, "changed": False}

            busy = {
                "success": False, "code": "busy",
                "error": "The assistant is still working on the open project. Stop it first.",
            }
            if stop and not self._stop_and_wait():
                return busy
            self.stop_side()
            with self.events.lock:
                if self._is_busy:
                    return busy
                self._current_project_path = new_path
            # Clear prompt cache so project context refreshes
            self._prompt_builder.clear_cache()
            # Clear cached project context
            self._raw_context_cache = None
            self._synthesized_context_cache = None
            self._project_header_cache = None
            # Reset context lifecycle state for the new project
            self._context_lifecycle = self._default_lifecycle_state()
            self._requirements_manager = None
            # Start a new session for the new project
            self.current_session_id = None
            self._forget_design()
            self.events.publish("project", path=new_path)
            self._tell_waiting()
            # Rebuild library index with new project dir
            self._library_index.set_project_dir(self._project_dir)
            self._start_library_index(rebuild=True)

            self._project_signature = None
            self._refresh_project_context()
            return {"success": True, "changed": True}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Project context helpers (Phase 4 — two-tier strategy)
    # ------------------------------------------------------------------

    def _refresh_project_context(self) -> None:
        """Rebuild the project context if the project's files have changed.

        Covers changes made by KiAssist and by the user in KiCad alike.  The
        header is cheap, so it is built at once; the raw context is rebuilt in
        the background and kept on disk.
        """
        project_path = self._current_project_path
        if not project_path:
            return
        try:
            signature = project_signature(project_path)
            if signature == self._project_signature:
                return
            self._project_signature = signature
            self._raw_context_cache = None
            self._synthesized_context_cache = None
            self._project_header_cache = self._build_project_header(project_path)
            threading.Thread(
                target=self._warm_raw_context_cache, args=(project_path,), daemon=True,
            ).start()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not refresh the project context: %s", exc)

    @staticmethod
    def _build_project_header(project_path: str) -> str:
        """Say which project is open.  Its parts, nets and notes come from the project context."""
        p = Path(project_path)
        project_dir = p.parent if p.is_file() else p
        name = p.stem if p.suffix == ".kicad_pro" else project_dir.name
        return "\n".join([
            "## Active Project",
            f"- **Name:** {name}",
            f"- **Path:** `{project_dir}`",
            "",
            "_The tools about a design take the path of the project and read all its sheets._",
        ])

    def _warm_raw_context_cache(self, project_path: str) -> None:
        """Background helper: build (or load) the raw project context.

        Persists to ``<project>/.kiassist/context.json`` keyed by an
        mtime-based signature so subsequent app launches reuse the cache
        when the project hasn't changed.  Silent on failure — the cache
        is purely an optimisation.
        """
        try:
            p = Path(project_path)
            project_dir = p.parent if p.is_file() else p
            cache_dir = project_dir / ".kiassist"
            cache_file = cache_dir / "context.json"
            sig = project_signature(project_path)

            # Load disk cache when signature matches.
            if cache_file.is_file():
                try:
                    import json as _json
                    cached = _json.loads(cache_file.read_text(encoding="utf-8"))
                    if cached.get("signature") == sig and cached.get("raw"):
                        self._raw_context_cache = cached["raw"]
                        if cached.get("synthesized"):
                            self._synthesized_context_cache = cached["synthesized"]
                        logger.debug(
                            "Loaded raw project context from disk cache."
                        )
                        return
                except Exception:  # noqa: BLE001
                    pass

            # Cache miss — build and persist.
            from .context.project_context import get_raw_context
            raw = get_raw_context(project_path)
            self._raw_context_cache = raw
            try:
                project_store(project_dir)
                import json as _json
                cache_file.write_text(
                    _json.dumps(
                        {"signature": sig, "raw": raw,
                         "synthesized": self._synthesized_context_cache},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except OSError as exc:
                logger.debug("Failed to persist context cache: %s", exc)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Background context warm failed: %s", exc)

    # ------------------------------------------------------------------
    # Project context (raw + LLM-synthesized)
    # ------------------------------------------------------------------

    def get_raw_project_context(self) -> Dict[str, Any]:
        """Build and return the raw project context for the active project.

        The raw context includes schematic/board file listing, hierarchical
        sheet references, a component BOM, and a netlist.

        Returns:
            Dictionary with ``context`` string or ``error``.
        """
        if not self._current_project_path:
            return {"success": False, "error": "No project selected."}

        try:
            from .context.project_context import get_raw_context
            ctx = get_raw_context(self._current_project_path)
            self._raw_context_cache = ctx
            return {"success": True, "context": ctx}
        except Exception as exc:
            logger.error("get_raw_project_context failed: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc)}

    def get_synthesized_project_context(self) -> Dict[str, Any]:
        """Use the LLM to synthesize a compact summary of the project context.

        First builds the raw context (if not cached), then sends it to the
        active AI provider for synthesis into a clean, structured summary.

        Returns:
            Dictionary with ``context`` string or ``error``.
        """
        if not self._current_project_path:
            return {"success": False, "error": "No project selected."}

        try:
            # Get or build raw context
            if self._raw_context_cache is None:
                from .context.project_context import get_raw_context
                self._raw_context_cache = get_raw_context(self._current_project_path)

            # Phase 4 — prefer the cheap "secondary" provider for synthesis;
            # fall back to the primary when no secondary is configured.
            # This is the single most impactful change for cost & latency
            # on this workload.
            provider = self._get_or_create_secondary_provider()
            provider_label = self.secondary_provider_name
            provider_model = self.secondary_model
            if not provider:
                provider = self._get_or_create_provider()
                provider_label = self.current_provider_name
                provider_model = self.current_model
            if not provider:
                return {
                    "success": False,
                    "error": "No AI provider configured. Please add an API key or start a local model.",
                }

            from .context.project_context import get_llm_synthesized_context
            from .ai.llm_logger import llm_logger
            from .ai.base import AIMessage

            log_id = llm_logger.start(
                provider=provider_label,
                model=provider_model,
                messages=[AIMessage(role="user", content="[Context synthesis request]")],
                system_prompt="[Context synthesis]",
                is_stream=False,
            )

            try:
                synthesized = get_llm_synthesized_context(
                    self._raw_context_cache, provider
                )
                llm_logger.finish(log_id, response_text=synthesized)
            except Exception as exc:
                llm_logger.finish(log_id, error=str(exc))
                raise

            self._synthesized_context_cache = synthesized
            return {"success": True, "context": synthesized}
        except Exception as exc:
            logger.error("get_synthesized_project_context failed: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc)}

    def get_cached_project_context(self) -> Dict[str, Any]:
        """Return any cached raw and synthesized context without re-computing.

        Returns:
            Dictionary with ``raw`` and ``synthesized`` strings (may be null).
        """
        return {
            "success": True,
            "raw": self._raw_context_cache,
            "synthesized": self._synthesized_context_cache,
        }

    def get_recent_projects(self) -> List[Dict[str, Any]]:
        """Get list of recently opened projects.
        
        Returns:
            List of recent project dictionaries
        """
        return self.recent_projects_store.get_recent_projects()
    
    def add_recent_project(self, project_path: str) -> dict:
        """Add a project to the recent projects list.
        
        Args:
            project_path: Path to the KiCad project file
            
        Returns:
            Result dictionary with success status
        """
        try:
            self.recent_projects_store.add_project(project_path)
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}
    
    def remove_recent_project(self, project_path: str) -> dict:
        """Remove a project from the recent projects list.
        
        Args:
            project_path: Path to the KiCad project file
            
        Returns:
            Result dictionary with success status
        """
        try:
            self.recent_projects_store.remove_project(project_path)
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}
    
    def validate_project_path(self, path: str) -> Dict[str, Any]:
        """Validate and get info about a KiCad project path.
        
        Args:
            path: Path to validate
            
        Returns:
            Dictionary with validation result and project info
        """
        return validate_kicad_project_path(path)
    
    def browse_for_project(self) -> Dict[str, Any]:
        """Open a file dialog to browse for a KiCad project.
        
        Returns:
            Dictionary with selected path and project info, or error
        """
        try:
            # Get all windows
            windows = webview.windows
            if not windows:
                return {"success": False, "error": "No window available"}
            
            window = windows[0]
            
            # Open file dialog for .kicad_pro files
            result = window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=('KiCad Project Files (*.kicad_pro)', 'All Files (*.*)')
            )
            
            if result and len(result) > 0:
                selected_path = result[0]
                validation = validate_kicad_project_path(selected_path)
                if validation.get('valid'):
                    return {
                        "success": True,
                        "path": selected_path,
                        **validation
                    }
                else:
                    return {
                        "success": False,
                        "error": validation.get('error', 'Invalid project')
                    }
            else:
                return {"success": False, "cancelled": True}
                
        except Exception as e:
            return {"success": False, "error": str(e)}
    
    def get_projects_list(self) -> Dict[str, Any]:
        """Get combined list of open and recent projects.
        
        Returns:
            Dictionary containing open_projects and recent_projects lists
        """
        try:
            # Get open KiCad instances (this is the UI's poller, so it
            # refreshes the cache the system-prompt builder reads).
            open_instances = self._kicad_instances_cached(max_age=0)

            # Get open project paths for comparison, and auto-add them to
            # recent projects (only when new — this runs every few seconds).
            all_recent = self.recent_projects_store.get_recent_projects()
            known = {
                self._normalize_project_path(r.get('path', ''))
                for r in all_recent if r.get('path')
            }
            open_paths = set()
            for instance in open_instances:
                project_path = instance.get('project_path', '')
                if project_path:
                    norm = self._normalize_project_path(project_path)
                    open_paths.add(norm)
                    if norm not in known:
                        self.recent_projects_store.add_project(project_path)
                        known.add(norm)
                        all_recent = self.recent_projects_store.get_recent_projects()

            # Get recent projects (excluding currently open ones)
            recent_projects = []
            for project in all_recent:
                project_path = project.get('path', '')
                if project_path:
                    normalized = self._normalize_project_path(project_path)
                    if normalized not in open_paths:
                        # Enrich with pcb_path/schematic_path from disk
                        if not project.get('pcb_path') or not project.get('schematic_path'):
                            project_dir = Path(project_path).parent if project_path.endswith('.kicad_pro') else Path(project_path)
                            proj_name = project.get('name', Path(project_path).stem)
                            if project_dir.is_dir():
                                if not project.get('pcb_path'):
                                    project['pcb_path'] = find_file_in_dir(project_dir, '.kicad_pcb', proj_name)
                                if not project.get('schematic_path'):
                                    project['schematic_path'] = find_file_in_dir(project_dir, '.kicad_sch', proj_name)
                        recent_projects.append(project)
            
            return {
                "success": True,
                "open_projects": open_instances,
                "recent_projects": recent_projects
            }
            
        except Exception as e:
            return {"success": False, "error": str(e), "open_projects": [], "recent_projects": []}
    
    # Requirements Wizard API methods

    # ------------------------------------------------------------------
    # Context Lifecycle API  (raw → questions → answers → requirements)
    # ------------------------------------------------------------------

    def start_context_lifecycle(self) -> Dict[str, Any]:
        """Start the context lifecycle.

        If ``requirements.md`` already exists the wizard questions are skipped
        and the lifecycle proceeds directly to LLM-based question generation
        with the raw context and existing requirements.

        Otherwise only the first two wizard questions (objectives & known parts)
        are presented so the LLM can refine the remaining questions quickly.

        Returns:
            Dictionary with lifecycle state or error.
        """
        if not self._current_project_path:
            return {"success": False, "error": "No project selected."}

        try:
            # Reset lifecycle state
            self._context_lifecycle = self._default_lifecycle_state()
            self._context_lifecycle["state"] = "extracting"

            # 1. Extract raw context
            from .context.project_context import get_raw_context
            raw_ctx = get_raw_context(self._current_project_path)
            self._raw_context_cache = raw_ctx
            self._context_lifecycle["raw_context"] = raw_ctx

            # 2. Check for existing requirements.md
            project_dir = project_folder(self._current_project_path)
            req_path = project_dir / "requirements.md"
            existing_req = ""
            if req_path.is_file():
                existing_req = req_path.read_text(encoding="utf-8")

            if existing_req.strip():
                # requirements.md exists — skip ALL user questions and go
                # straight to finalization with raw context + requirements.
                provider = self._get_or_create_provider()
                if not provider:
                    self._context_lifecycle["state"] = "idle"
                    return {
                        "success": False,
                        "error": "No AI provider configured. Add an API key or start a local model.",
                    }
                self._context_lifecycle["state"] = "generating"
                self._run_context_llm_stream(
                    "finalize", raw_ctx, existing_req, [], provider,
                )
                return {"success": True, **self._context_lifecycle}

            # 3. No requirements.md — present the first N wizard questions
            wizard_qs = get_default_questions()
            initial_qs = wizard_qs[:INITIAL_QUESTIONS_COUNT]
            self._context_lifecycle["questions"] = [
                {
                    "question": q["question"],
                    "suggestions": [],
                }
                for q in initial_qs
            ]
            self._context_lifecycle["current_question_index"] = 0
            self._context_lifecycle["state"] = "questioning"
            self._context_lifecycle["wizard_phase"] = True

            return {"success": True, **self._context_lifecycle}

        except Exception as exc:
            logger.error("start_context_lifecycle failed: %s", exc, exc_info=True)
            self._context_lifecycle["state"] = "idle"
            self._context_lifecycle["error"] = str(exc)
            return {"success": False, "error": str(exc)}

    def cancel_context_lifecycle(self) -> Dict[str, Any]:
        """Abandon the running context lifecycle (results are discarded)."""
        self._context_lifecycle["cancelled"] = True
        self._context_lifecycle = self._default_lifecycle_state()
        return {"success": True, **self._context_lifecycle}

    def get_context_lifecycle_state(self) -> Dict[str, Any]:
        """Return the current context lifecycle state.

        Returns:
            Dictionary with full lifecycle state.
        """
        return {"success": True, **self._context_lifecycle}

    def submit_context_answer(self, answer: str) -> Dict[str, Any]:
        """Submit an answer to the current pending question.

        If the answer is the literal ``"__SKIP__"`` sentinel the question is
        dropped entirely — it will not appear in the answers list sent to the
        LLM, so the model won't attempt to infer or re-ask it.

        If more questions remain, the next question index is advanced.
        When all questions have been answered the finalization is launched
        in the background (streaming) so the frontend can poll for updates.

        Args:
            answer: The user's answer text, or ``"__SKIP__"`` to skip.

        Returns:
            Updated lifecycle state.
        """
        lc = self._context_lifecycle
        if lc["state"] != "questioning":
            return {"success": False, "error": "Not in questioning state."}

        idx = lc["current_question_index"]
        questions = lc["questions"]
        if idx >= len(questions):
            return {"success": False, "error": "No more questions."}

        # Record answer — but skip entirely if the user chose to skip.
        is_skip = answer.strip() == "__SKIP__"
        if not is_skip:
            q_obj = questions[idx]
            q_text = q_obj["question"] if isinstance(q_obj, dict) else str(q_obj)
            lc["answers"].append({
                "question": q_text,
                "answer": answer,
            })
        lc["current_question_index"] = idx + 1

        # If more questions remain, just return updated state
        if lc["current_question_index"] < len(questions):
            return {"success": True, **lc}

        # ── All current questions answered ──────────────────────────────
        try:
            provider = self._get_or_create_provider()
            if not provider:
                return {
                    "success": False,
                    "error": "No AI provider configured.",
                }

            project_dir = project_folder(self._current_project_path)
            existing_req = ""
            req_path = project_dir / "requirements.md"
            if req_path.is_file():
                existing_req = req_path.read_text(encoding="utf-8")

            # Bump the question round counter
            lc["question_round"] = lc.get("question_round", 0) + 1

            if lc.get("wizard_phase"):
                # Initial wizard questions done — send answers + remaining
                # wizard questions to LLM for quick refinement (no raw context).
                lc["wizard_phase"] = False
                lc["state"] = "refining"  # signals LLM is refining Qs
                self._run_context_llm_stream(
                    "refine", "", "",
                    lc["answers"], provider,
                )
            elif lc["question_round"] >= self._MAX_QUESTION_ROUNDS:
                # Hit the question-round limit — force finalization now.
                logger.info(
                    "[ContextLifecycle] Reached max question rounds (%d) — "
                    "forcing finalization",
                    self._MAX_QUESTION_ROUNDS,
                )
                lc["state"] = "generating"
                self._run_context_llm_stream(
                    "finalize", lc["raw_context"], existing_req,
                    lc["answers"], provider,
                )
            else:
                # All (refined/LLM) questions done — launch finalization
                lc["state"] = "generating"
                self._run_context_llm_stream(
                    "finalize", lc["raw_context"], existing_req,
                    lc["answers"], provider,
                )

            return {"success": True, **self._context_lifecycle}

        except Exception as exc:
            logger.error("submit_context_answer finalise failed: %s", exc, exc_info=True)
            lc["state"] = "questioning"
            lc["error"] = str(exc)
            return {"success": False, "error": str(exc)}

    def _run_context_llm_stream(
        self,
        phase: str,
        raw_context: str,
        existing_requirements: str,
        answers: List[Dict[str, str]],
        provider: Any,
    ) -> None:
        """Run a context-lifecycle LLM call via streaming in the background.

        Args:
            phase: ``"refine"``, ``"questions"``, or ``"finalize"``.
            raw_context: Raw context text.
            existing_requirements: Existing requirements text.
            answers: List of Q&A dicts.
            provider: AI provider instance.
        """
        from .context.project_context import (
            build_context_questions_prompt,
            build_refine_questions_prompt,
            build_requirements_and_context_prompt,
        )

        if phase == "refine":
            prompt_data = build_refine_questions_prompt(answers)
        elif phase == "questions":
            prompt_data = build_context_questions_prompt(
                raw_context, existing_requirements,
                wizard_answers=answers or None,
            )
        elif phase == "finalize_force":
            # Force finalization — tell the LLM it MUST produce a result now.
            prompt_data = build_requirements_and_context_prompt(
                raw_context, existing_requirements, answers,
                force_complete=True,
            )
        else:
            prompt_data = build_requirements_and_context_prompt(
                raw_context, existing_requirements, answers,
            )

        messages = prompt_data["messages"]
        system_prompt = prompt_data["system_prompt"]

        log_id = llm_logger.start(
            provider=self.current_provider_name,
            model=self.current_model,
            messages=messages,
            system_prompt=system_prompt,
            is_stream=True,
        )

        lc = self._context_lifecycle
        captured_phase = phase
        captured_raw = raw_context
        captured_req = existing_requirements
        captured_answers = list(answers)

        async def _stream():
            accumulated = ""
            try:
                async for chunk in provider.chat_stream(
                    messages, system_prompt=system_prompt
                ):
                    if chunk.text:
                        accumulated += chunk.text
                        llm_logger.update_stream_response(log_id, accumulated)
            except Exception as exc:
                llm_logger.finish(log_id, error=str(exc))
                lc["state"] = "idle"
                lc["error"] = str(exc)
                return

            response_text = accumulated.strip()

            # Strip <think>...</think> reasoning blocks that models like
            # Gemma emit — these would break JSON parsing downstream.
            import re as _re
            response_text = _re.sub(
                r"<think>.*?</think>", "", response_text, flags=_re.DOTALL,
            ).strip()

            logger.info(
                "[ContextLifecycle] Stream complete for phase=%s, "
                "response length=%d, first 200 chars: %.200s",
                captured_phase, len(response_text), response_text,
            )

            llm_logger.finish(log_id, response_text=response_text)

            # Process the result — unless the lifecycle was restarted or
            # cancelled while this request was running.
            if lc is not self._context_lifecycle or lc.get("cancelled"):
                logger.info("[ContextLifecycle] Dropping stale %s result", captured_phase)
                return
            try:
                self._handle_context_llm_result(
                    captured_phase, response_text, captured_raw,
                    captured_req, captured_answers, provider,
                )
            except Exception as exc:
                logger.error(
                    "[ContextLifecycle] _handle_context_llm_result CRASHED: %s",
                    exc, exc_info=True,
                )
                lc["state"] = "idle"
                lc["error"] = f"Internal error: {exc}"

        def _run():
            try:
                future = asyncio.run_coroutine_threadsafe(_stream(), self._async_loop)
                future.result()  # block this thread until done
            except Exception as exc:
                logger.error(
                    "[ContextLifecycle] Background stream thread crashed: %s",
                    exc, exc_info=True,
                )
                lc["state"] = "idle"
                lc["error"] = f"Stream error: {exc}"

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

    def _handle_context_llm_result(
        self,
        phase: str,
        response_text: str,
        raw_context: str,
        existing_requirements: str,
        answers: List[Dict[str, str]],
        provider: Any,
    ) -> None:
        """Process completed LLM response for the context lifecycle."""
        from .context.project_context import (
            parse_context_questions_response,
            parse_requirements_and_context_response,
        )

        lc = self._context_lifecycle

        if phase == "refine":
            # LLM refined the remaining wizard questions based on initial
            # answers.  The response is the same JSON array format as the
            # questions phase.
            questions = parse_context_questions_response(response_text)
            logger.info(
                "[ContextLifecycle] Refined questions: %d returned",
                len(questions),
            )

            if not questions:
                # Refinement failed or returned nothing — fall through to
                # full LLM question generation with raw context.
                logger.info("[ContextLifecycle] No refined questions — falling back to full generation")
                project_dir = project_folder(self._current_project_path)
                existing_req = ""
                req_path = project_dir / "requirements.md"
                if req_path.is_file():
                    existing_req = req_path.read_text(encoding="utf-8")

                lc["state"] = "extracting"
                self._run_context_llm_stream(
                    "questions", lc["raw_context"], existing_req,
                    lc["answers"], provider,
                )
                return

            # Present refined questions to the user.  The next question is
            # the first new one; len(answers) would be wrong when the user
            # skipped a question (skips are not recorded as answers).
            first_new = len(lc["questions"])
            lc["state"] = "questioning"
            lc["questions"] = lc["questions"] + questions
            lc["current_question_index"] = first_new
            logger.info(
                "[ContextLifecycle] State set to 'questioning' with %d refined questions",
                len(questions),
            )
            return

        if phase == "questions":
            questions = parse_context_questions_response(response_text)
            logger.info(
                "[ContextLifecycle] Parsed %d questions from LLM response",
                len(questions),
            )
            for i, q in enumerate(questions):
                logger.info("  Q%d: %s", i + 1, q)

            if not questions:
                # No questions — go straight to finalization
                logger.info("[ContextLifecycle] No questions parsed — skipping to finalization")
                lc["state"] = "generating"
                self._run_context_llm_stream(
                    "finalize", raw_context, existing_requirements,
                    lc["answers"], provider,
                )
                return

            # Append LLM questions after any existing wizard questions and
            # set the index to point at the first new question.
            first_new = len(lc["questions"])
            lc["state"] = "questioning"
            lc["questions"] = lc["questions"] + questions
            lc["current_question_index"] = first_new
            logger.info(
                "[ContextLifecycle] State set to 'questioning' with %d questions",
                len(questions),
            )

            # Wire into RequirementsManager if available
            mgr = self._ensure_requirements_manager()
            if mgr:
                try:
                    req = mgr.start_raw_context_generation()
                    mgr.set_raw_context(req, raw_context)
                    mgr.set_auto_context(req, "", pending_questions=questions)
                except Exception:
                    pass  # non-critical persistence
            return

        # phase == "finalize" or "finalize_force"
        result = parse_requirements_and_context_response(response_text)

        if result.get("status") == "needs_more_info" and phase != "finalize_force":
            # Only allow more questions if we haven't hit the round limit.
            current_round = lc.get("question_round", 0)
            if current_round >= self._MAX_QUESTION_ROUNDS:
                logger.info(
                    "[ContextLifecycle] Finalize returned needs_more_info "
                    "but we're at round %d (max %d) — forcing done with "
                    "available info",
                    current_round,
                    self._MAX_QUESTION_ROUNDS,
                )
                # Re-run finalization with force_complete flag
                lc["state"] = "generating"
                self._run_context_llm_stream(
                    "finalize_force", lc["raw_context"],
                    existing_requirements, lc["answers"], provider,
                )
                return

            raw_qs = result.get("questions", [])
            # Wrap plain strings as question dicts for consistency
            new_questions = [
                q if isinstance(q, dict) else {"question": str(q), "suggestions": []}
                for q in raw_qs
            ]
            first_new = len(lc["questions"])
            lc["state"] = "questioning"
            lc["questions"] = lc["questions"] + new_questions
            lc["current_question_index"] = first_new
            return

        if result.get("status") == "error":
            lc["state"] = "idle"
            lc["error"] = result.get("error", "Unknown error")
            return

        # Done — store results
        lc["state"] = "done"
        lc["requirements"] = result.get("requirements", "")
        lc["synthesized_context"] = result.get("synthesized_context", "")
        lc["error"] = ""

        # Cache synthesized context for chat system-prompt injection
        self._synthesized_context_cache = lc["synthesized_context"]

        # Persist requirements.md if generated
        if lc["requirements"]:
            project_dir = project_folder(self._current_project_path)
            try:
                save_requirements_file(str(project_dir), lc["requirements"])
            except Exception as exc:
                logger.warning("Failed to save requirements.md: %s", exc)

        # Update RequirementsManager
        mgr = self._ensure_requirements_manager()
        if mgr:
            try:
                req = mgr.load_or_create()
                if req.state == ContextState.GENERATING_REQUIREMENTS:
                    mgr.set_auto_context(req, lc["synthesized_context"])
                elif req.state == ContextState.QUERYING_USER:
                    mgr.submit_user_answers(req, lc["requirements"])
                    mgr.mark_up_to_date(req)
            except Exception:
                pass  # non-critical persistence

    def get_wizard_questions(self) -> Dict[str, Any]:
        """Get the default wizard questions.
        
        Returns:
            Dictionary with questions list
        """
        try:
            questions = get_default_questions()
            return {
                "success": True,
                "questions": questions
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
    
    def check_requirements_file(self, project_dir: str) -> Dict[str, Any]:
        """Check if requirements.md exists in project directory.
        
        Args:
            project_dir: Path to the project directory
            
        Returns:
            Dictionary with exists status and paths
        """
        return check_requirements_file(project_dir)
    
    def get_requirements_content(self, project_dir: str) -> Dict[str, Any]:
        """Read requirements.md content from project directory.
        
        Args:
            project_dir: Path to the project directory
            
        Returns:
            Dictionary with file content or error
        """
        return get_requirements_content(project_dir)
    
    def save_requirements(self, project_dir: str, requirements_content: str, 
                         todo_content: Optional[str] = None) -> Dict[str, Any]:
        """Save requirements.md and todo.md to project directory.
        
        Args:
            project_dir: Path to the project directory
            requirements_content: Content for requirements.md
            todo_content: Optional content for todo.md
            
        Returns:
            Dictionary with success status and saved paths
        """
        return save_requirements_file(project_dir, requirements_content, todo_content)
    
    def refine_wizard_questions(self, initial_answers: Dict[str, str],
                               model: Optional[str] = None) -> Dict[str, Any]:
        """Send initial answers to LLM to refine remaining questions.

        Args:
            initial_answers: Dictionary of question_id to answer text.
            model: Optional model override.

        Returns:
            Dictionary with refined questions or error.
        """
        try:
            prompt = build_refine_prompt(initial_answers)
            response = self._send_to_ai(prompt, model)
            refined_questions = parse_refined_questions(response)
            return {"success": True, "questions": refined_questions}
        except Exception as exc:
            return {"success": False, "error": f"Error refining questions: {exc}"}

    def synthesize_requirements(self, questions: List[Dict[str, Any]],
                               answers: Dict[str, str],
                               project_name: str = "PCB Project",
                               model: Optional[str] = None) -> Dict[str, Any]:
        """Send all Q&A to LLM to synthesize requirements documents.

        Args:
            questions: List of question dictionaries.
            answers: Dictionary of question_id to answer text.
            project_name: Name of the project.
            model: Optional model override.

        Returns:
            Dictionary with requirements and todo content or error.
        """
        try:
            prompt = build_synthesize_prompt(questions, answers, project_name)
            response = self._send_to_ai(prompt, model)
            docs = parse_synthesized_docs(response)
            if docs['requirements'] or docs['todo']:
                return {
                    "success": True,
                    "requirements": docs['requirements'],
                    "todo": docs['todo'],
                }
            return {
                "success": False,
                "error": "Failed to parse LLM response into documents",
            }
        except Exception as exc:
            return {"success": False, "error": f"Error synthesizing requirements: {exc}"}
    
    # ------------------------------------------------------------------
    # Web component search
    # ------------------------------------------------------------------

    def web_search_components(
        self,
        query: str,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search the web for electronic components and return AI-synthesized recommendations.

        The active provider searches with what it has for that.  For a model
        on this computer DuckDuckGo is asked, and the model reads the results.

        Args:
            query: Natural-language description of the needed component (e.g.
                   ``"logic level converter 3.3V to 1.8-5V bidirectional"``).
            model: Optional model override.

        Returns:
            Dictionary with ``response`` (AI-synthesized Markdown text),
            ``search_results`` (web result list), ``grounding`` (who
            searched) and ``success`` flag.
        """
        query = (query or "").strip()
        if not query:
            return {"success": False, "error": "Query cannot be empty."}
        from .web_search import build_component_search_prompt, web_search

        log_id = ""
        try:
            provider = self._get_or_create_provider(model)
            if not provider:
                raise RuntimeError("No AI provider configured. Please add an API key or start a local model.")
            log_id = llm_logger.start(
                provider=self.current_provider_name, model=model or self.current_model,
                messages=[AIMessage(role="user", content=query)], is_stream=False,
            )
            answer = provider.search_web(
                f"{query}\n\nRecommend 2\u20134 parts that fit best. Give the key values of each and what speaks for and "
                "against it, in Markdown with the parts as headings."
            )
            grounding = self.current_provider_name
            if answer is None:
                results = web_search(f"{query} electronic component specifications")
                reply = provider.chat([AIMessage(role="user", content=build_component_search_prompt(query, results))])
                answer, grounding = WebAnswer(reply.content, results, reply.usage), "duckduckgo"
            llm_logger.finish(log_id, response_text=answer.text, usage=answer.usage)
        except Exception as exc:
            if log_id:
                llm_logger.finish(log_id, error=str(exc))
            logger.error("web_search_components failed: %s", exc, exc_info=True)
            return {"success": False, "error": str(exc)}
        return {
            "success": True, "response": answer.text, "search_results": answer.sources, "query": query,
            "grounding": grounding,
        }

    # ------------------------------------------------------------------
    # Libraries
    # ------------------------------------------------------------------

    def _libraries_changed(self) -> None:
        """Let a part that was just saved be found, and its library be chosen."""
        self._library_index.forget_libraries()
        self._start_library_index(rebuild=True)

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def _get_session_store(self, project_path: Optional[str] = None) -> ConversationStore:
        """Return the :class:`ConversationStore` for *project_path*.

        Falls back to the current project and then to the global store in
        the KiAssist home directory when no project is selected.
        """
        path = project_path or self._current_project_path
        if path:
            return ConversationStore(path)
        return ConversationStore.global_store()

    @staticmethod
    def _entry_for_ui(entry: Dict[str, Any], store: "ConversationStore") -> Optional[Dict[str, Any]]:
        """Convert a history entry into a chat bubble for the UI (or None).

        Tool-call and tool-result turns are not bubbles: their details are
        in the final assistant turn's ``tool_history`` metadata.
        """
        role = entry.get("role")
        meta = entry.get("meta") or {}
        if role == "tool" or meta.get("inline"):
            return None
        if role == "assistant" and entry.get("tool_calls") and not meta:
            return None
        text = meta.get("display_text") or ("" if meta.get("added") else entry.get("content")) or ""
        if role == "assistant" and not text and not meta:
            return None
        return {
            "id": entry.get("id"),
            "role": role,
            "content": text,
            "timestamp": entry.get("timestamp"),
            "meta": meta,
            "ui_only": bool(entry.get("ui_only")),
            "images": [url for image in entry.get("images") or [] if (url := store.image_url(image["file"]))],
        }

    def resume_session(
        self, session_id: str, project_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """Make *session_id* current and return its messages for display.

        Each message has ``id`` (history entry id, used for rewinding),
        ``role``, ``content``, ``timestamp``, ``meta`` (thinking, tool
        history, provider/model, usage, error), ``ui_only`` and ``images``
        (``data:`` URLs).

        Args:
            session_id: ID of the session to resume.
            project_path: Optional project path override.
        """
        try:
            store = self._get_session_store(project_path)
            messages = [
                m for m in (self._entry_for_ui(e, store) for e in store.load_session_entries(session_id))
                if m is not None
            ]
            self._show_session(session_id)
            return {
                "success": True,
                "session_id": session_id,
                "messages": messages,
                "edits_allowed": session_id in self._edits_allowed,
            }
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _show_session(self, session_id: Optional[str]) -> None:
        """Make *session_id* the chat that every window shows."""
        with self.events.lock:
            if session_id != self.current_session_id:
                self.current_session_id = session_id
                self.events.publish("session", session_id=session_id, **self._runs_here())

    def _runs_here(self) -> Dict[str, Any]:
        """Return the replies as the open chat shows them: its own, that of another chat, and the one beside it."""
        run, side, here = self._run, self._side, self.current_session_id
        return {
            "run": run.snapshot() if run is not None and run.session_id == here else None,
            "elsewhere": run.snapshot() if run is not None and run.session_id != here and not run.done else None,
            "side": side.snapshot() if side is not None and side.session_id == here and not side.done else None,
        }

    def window_state(self) -> Dict[str, Any]:
        """What a window needs to know before it follows :attr:`events`."""
        with self.events.lock:
            return {
                "type": "state",
                "project_path": self._current_project_path,
                "session_id": self.current_session_id,
                "edits_allowed": self.current_session_id in self._edits_allowed,
                **self._runs_here(),
                "review": self._design_review.snapshot(),
                "waiting": self._waiting_here(),
            }

    def get_active_session(self) -> Dict[str, Any]:
        """Return the session the chat should display.

        Uses the current session, or — after a restart or project switch —
        resumes the project's most recent session so the conversation shown
        in the UI is the one the model actually has.  Returns
        ``session_id=None`` and no messages when there is no history.
        """
        if not self.current_session_id:
            sessions = self.get_sessions().get("sessions") or []
            if not sessions:
                return {"success": True, "session_id": None, "messages": [],
                        "project_path": self._current_project_path}
            self.current_session_id = sessions[0]["session_id"]
        result = self.resume_session(self.current_session_id)
        result["project_path"] = self._current_project_path
        return result

    def rewind_session(self, message_id: str) -> Dict[str, Any]:
        """Delete history entry *message_id* and everything after it."""
        if not self.current_session_id:
            return {"success": False, "error": "No active session."}
        try:
            removed = self._get_session_store().truncate_from(self.current_session_id, message_id)
            return {"success": True, "removed": removed}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _format_session_export(self, session_id: str, project_path: Optional[str] = None) -> str:
        store = self._get_session_store(project_path)
        lines = []
        for entry in store.load_session_entries(session_id):
            if entry.get("ui_only"):
                continue
            meta = entry.get("meta") or {}
            text = meta.get("display_text") or ", ".join(one["label"] for one in meta.get("added") or []) or entry.get("content") or ""
            if entry.get("role") == "user" and text:
                lines.append(f"User: {text}\n")
            elif entry.get("role") == "assistant" and text:
                lines.append(f"Assistant: {text}\n")
        return "\n".join(lines)

    def export_session(
        self, session_id: str, project_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """Export a conversation session as plain text.

        Args:
            session_id: ID of the session to export.
            project_path: Optional project path override.

        Returns:
            Dictionary with ``content`` string.
        """
        try:
            return {"success": True, "content": self._format_session_export(session_id, project_path)}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def save_session_export(self, session_id: str) -> Dict[str, Any]:
        """Export *session_id* to a text file chosen in a native save dialog.

        pywebview blocks browser downloads by default, so the export has to
        be written from Python.
        """
        try:
            content = self._format_session_export(session_id)
            if not webview.windows:
                return {"success": False, "error": "No window available"}
            result = webview.windows[0].create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=f"kiassist-chat-{session_id[:8]}.txt",
                file_types=("Text files (*.txt)", "All files (*.*)"),
            )
            if not result:
                return {"success": False, "cancelled": True}
            target = result if isinstance(result, str) else result[0]
            Path(target).write_text(content, encoding="utf-8")
            return {"success": True, "path": target}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Dock
    # ------------------------------------------------------------------

    def get_kicad_setup(self) -> Dict[str, Any]:
        """Say what is missing before KiAssist works inside KiCad."""
        try:
            address = self.server.panel_address if self.server else ""
            return {"success": True, **kicad_setup.status(address)}
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            logger.exception("Could not check KiCad's settings")
            return {"success": False, "error": str(exc)}

    def set_up_kicad(self) -> Dict[str, Any]:
        """Turn on KiCad's API, and add the dock and its button to KiCad's editors."""
        if self.server is None:
            return {"success": False, "error": "KiAssist's local server is not running."}
        try:
            kicad_setup.apply(self.server.panel_address)
        except (KiCadError, OSError) as exc:
            return {"success": False, "error": str(exc)}
        return self.get_kicad_setup()

    def change_board_button(self, wanted: bool) -> Dict[str, Any]:
        """Add KiAssist's button to KiCad's PCB Editor, or take it away."""
        try:
            kicad_setup.change_button(bool(wanted))
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
        return self.get_kicad_setup()

    def get_router(self) -> Dict[str, Any]:
        """Say if the program that routes boards is installed, and what installing it means."""
        return {"success": True, **router_install.router_status()}

    def install_router(self) -> Dict[str, Any]:
        """Download it; the user has read what it is.  Takes a minute or two."""
        return self._change_router(router_install.install_router)

    def remove_router(self) -> Dict[str, Any]:
        return self._change_router(router_install.remove_router)

    def _change_router(self, change: Callable[[], Any]) -> Dict[str, Any]:
        try:
            change()
        except (KiCadError, OSError) as exc:
            return {**self.get_router(), "success": False, "error": str(exc)}
        return self.get_router()

    def open_dock(self, view: str = "") -> Dict[str, Any]:
        """Show the dock in a small window that stays above KiCad.

        Args:
            view: The page to show in it, such as ``board``; empty leaves the choice to the dock.
        """
        if self.server is None or not webview.windows:
            return {"success": False, "error": "KiAssist's window is not open."}
        if view not in _DOCK_VIEWS:
            return {"success": False, "error": f"The dock has no page {view!r}."}
        shown = self._open_window(_DOCK_TITLE, "window", view, width=400, height=820, min_size=(300, 400), on_top=True)
        if shown and view:
            self.events.publish("dock_view", view=view)
        return {"success": True}

    def open_review(self) -> Dict[str, Any]:
        """Show the changes that wait for an answer in a large window."""
        if self.server is None or not webview.windows:
            return {"success": False, "error": "KiAssist's window is not open."}
        self._open_window(_REVIEW_TITLE, "review", width=1360, height=860, min_size=(820, 520))
        return {"success": True}

    def close_review(self) -> Dict[str, Any]:
        """Close the window that :meth:`open_review` opened."""
        for window in [w for w in webview.windows if w.title == _REVIEW_TITLE]:
            window.destroy()
        return {"success": True}

    def _open_window(self, title: str, place: str, view: str = "", **options: Any) -> bool:
        """Show the window *title*; returns ``True`` if it was open already."""
        for window in webview.windows:
            if window.title == title:
                window.restore()
                window.show()
                return True
        page = self.server.page("dock.html", self._dev_url, place=place, **({"view": view} if view else {}))
        webview.create_window(title, page, **options)
        return False

    def open_main_window(self, settings: Optional[str] = None) -> Dict[str, Any]:
        """Bring the main window to the front.

        Args:
            settings: Show the settings of the assistant there, and those of this provider unless it is empty.
        """
        if not webview.windows:
            return {"success": False, "error": "KiAssist's window is not open."}
        webview.windows[0].restore()
        webview.windows[0].show()
        if settings is not None:
            self.events.publish("settings", provider=str(settings))
        return {"success": True}

    def shutdown(self) -> None:
        """Release everything the API owns: cancel the active stream, stop
        the local llama-server and stop the background asyncio loop.

        Called when the window closes (and via ``atexit``); tests call it to
        release threads.  Idempotent.
        """
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._index_timer.cancel()
        self._look_at_clock()  # not any more
        self.stop_side()
        # Stop any running reply first so it can be saved.
        run = self._run
        if run is not None and not run.done:
            run.followed = True
            run.cancel.set()
            if run.thread is not None:
                run.thread.join(timeout=5)
        if self.server is not None:
            self.server.stop()
        kept.close()
        # A thread that waits for one of these would keep the app from closing.
        JsonProcess.stop_all()
        # Stop the local model server so it doesn't outlive the app.
        try:
            self._local_model_manager.stop_server()
        except Exception:  # noqa: BLE001
            logger.debug("Error stopping llama-server during shutdown", exc_info=True)
        if self._async_loop.is_running():
            self._async_loop.call_soon_threadsafe(self._async_loop.stop)
        if self._async_thread.is_alive():
            self._async_thread.join(timeout=5)
            if self._async_thread.is_alive():
                logger.warning(
                    "KiAssistAPI background thread did not stop within the timeout; "
                    "it may still be running."
                )
        if not self._async_loop.is_closed():
            self._async_loop.close()


def get_frontend_path() -> Optional[Path]:
    """Return the built frontend directory (``dist``), or ``None``."""
    if getattr(sys, "frozen", False):
        dist_path = Path(sys._MEIPASS) / "dist"  # type: ignore[attr-defined]
    else:
        # python-lib/kiassist_utils/main.py -> repository root
        dist_path = Path(__file__).resolve().parent.parent.parent / "dist"
    logger.debug("Frontend dist: %s (exists=%s)", dist_path, dist_path.exists())
    return dist_path if (dist_path / "index.html").exists() else None


_MISSING_FRONTEND_HTML = """<!DOCTYPE html>
<html><head><title>KiAssist - Error</title></head>
<body style="font-family: sans-serif; padding: 2rem">
<h1>Frontend not found</h1>
<p>The frontend has not been built. From the repository root run:</p>
<pre>npm install
npm run build</pre>
<p>or start KiAssist with <code>start.bat</code> / <code>./start.sh</code>, which do this for you.</p>
</body></html>"""


_DOCK_TITLE = "KiAssist dock"
_DOCK_VIEWS = frozenset({"", "chat", "parts", "board", "check"})
_REVIEW_TITLE = "KiAssist review"


def create_window(server: LocalServer, dev_url: str = ""):
    """Create the main application window.

    Args:
        server:  The local server that serves the interface.
        dev_url: Load the interface from this Vite dev server instead.
    """
    common = dict(width=1100, height=750, min_size=(800, 500))
    if dev_url:
        logger.info("Dev mode: loading the Vite dev server at %s", dev_url)
        return webview.create_window("KiAssist (Dev)", server.page("", dev_url), **common)
    if get_frontend_path() is not None:
        return webview.create_window("KiAssist", server.page(), **common)
    logger.error("Frontend build not found; showing the build instructions page.")
    return webview.create_window("KiAssist", html=_MISSING_FRONTEND_HTML, **common)


def setup_logging(debug: bool = False) -> Path:
    """Log to ``<kiassist home>/logs/kiassist.log`` (rotating) and stderr.

    Returns the log file path.
    """
    from logging.handlers import RotatingFileHandler

    log_dir = kiassist_home() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "kiassist.log"
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    # A windowed (PyInstaller) build has no console: sys.stderr is None.
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        console.setLevel(logging.DEBUG if debug else logging.WARNING)
        root.addHandler(console)
    # Third-party libraries are noisy at INFO, and uvicorn logs the server key at DEBUG.
    for noisy in ("httpx", "httpcore", "urllib3", "openai", "anthropic", "google_genai", "uvicorn", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return log_file


def _acquire_single_instance_lock() -> Optional[Any]:
    """Return a lock handle, or ``None`` if another KiAssist is running.

    Two instances would fight over the local model server, config file and
    pywebview's fixed HTTP port.
    """
    lock_path = kiassist_home() / "kiassist.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def _show_running_dock(port: int) -> bool:
    """Ask a KiAssist that runs already to show its dock at the board.  Says if it did."""
    question = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/open_dock", data=b'["board"]',
        headers={"Authorization": f"Bearer {server_key()}", "Content-Type": "application/json"},
    )
    try:
        # Without the proxy that the system may have.
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(question, timeout=10) as answer:
            return bool(json.load(answer)["result"]["success"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.info("No KiAssist answered on port %d: %s", port, exc)
        return False


def main():
    """Main entry point for the application."""
    import argparse

    parser = argparse.ArgumentParser(description="KiAssist - KiCAD AI Assistant")
    parser.add_argument("--dev", action="store_true",
                        help="Load the UI from the Vite dev server for live reloading")
    parser.add_argument("--dev-url", default=os.environ.get("KIASSIST_DEV_URL", "http://localhost:1420"),
                        help="Vite dev server URL (default: %(default)s)")
    parser.add_argument("--debug", action="store_true",
                        help="Verbose logging and browser DevTools (right-click > Inspect)")
    parser.add_argument(SHOW_DOCK, action="store_true",
                        help="Show the dock at the board, in the KiAssist that runs already if there is one")
    args = parser.parse_args()
    port = int(os.environ.get("KIASSIST_PORT") or DEFAULT_PORT)
    if args.dock and _show_running_dock(port):
        return

    debug = args.debug or os.environ.get("KIASSIST_DEBUG") == "1"
    log_file = setup_logging(debug=debug)
    logger.info("KiAssist starting (dev=%s, debug=%s); log file: %s", args.dev, debug, log_file)

    instance_lock = _acquire_single_instance_lock()
    if instance_lock is None:
        logger.error("Another KiAssist instance is already running; exiting.")
        webview.create_window(
            "KiAssist",
            html="<body style='font-family:sans-serif;padding:2rem'><h2>KiAssist is already running.</h2>"
                 "<p>Close this window and switch to the open KiAssist window.</p></body>",
            width=460, height=200,
        )
        webview.start(private_mode=True)
        return

    # Reading KiCad's libraries for the first time takes half a minute of
    # computing.  By default every file access elsewhere would wait 5 ms for it.
    sys.setswitchinterval(0.0005)
    api = KiAssistAPI()
    atexit.register(api.shutdown)
    threading.Thread(target=api._get_tool_list, name="load-tools", daemon=True).start()
    dev_url = args.dev_url if args.dev else ""
    api._dev_url = dev_url
    api.server = LocalServer(
        api, get_frontend_path(), key=server_key(),
        port=port, dev_origin=dev_url,
    )
    api.server.start()
    threading.Thread(target=kicad_setup.refresh_button, name="board-button", daemon=True).start()

    window = create_window(api.server, dev_url)

    def close_everything() -> None:
        for other in list(webview.windows):
            if other is not window:
                other.destroy()
        api.shutdown()

    window.events.closed += close_everything
    if args.dock:
        api.open_dock("board")

    # private_mode=False keeps localStorage between sessions.
    storage_dir = str(kiassist_home() / "webview_data")
    try:
        webview.start(debug=debug, private_mode=False, storage_path=storage_dir)
    finally:
        api.shutdown()
        instance_lock.close()


if __name__ == "__main__":
    main()
