"""Runs tasks through the chat of the app, without its window.

The model, its key and the settings of a local server come from the user's
KiAssist.  Everything else is made for the run and removed again, so that
nothing of the user's changes, and a result does not depend on their settings.
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import threading
import time
import types
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

from kiassist_utils.ai.agents import AGENTS
from kiassist_utils.api_key import ApiKeyStore
from kiassist_utils.config_keys import ConfigKeys
from kiassist_utils.config_store import kiassist_home, load_config, update_config

from .projects import Starts, edit_meanwhile, read_state, sandbox
from .scoring import Outcome
from .tasks import Task

#: Settings of the user's that belong to the model.
_MODEL_SETTINGS = (
    ConfigKeys.CLAUDE_EFFORT, ConfigKeys.CLAUDE_CODE_EFFORT, ConfigKeys.CODEX_EFFORT,
    ConfigKeys.LLAMA_BACKEND, ConfigKeys.LOCAL_N_CTX, ConfigKeys.LOCAL_TOOLS_ENABLED,
)
_KEY_VARIABLES = {"claude": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY"}
_KEYLESS = ("local", "gemma4", *AGENTS)
_POLL_S = 0.05
_END_S = 10.0


class CannotRun(Exception):
    """The tasks cannot be run; the text says what to do about it."""


class Model(NamedTuple):
    provider: str
    name: str

    def __str__(self) -> str:
        return f"{self.provider}/{self.name}"


@dataclass(frozen=True)
class Price:
    """Dollars for a million tokens."""

    input: float
    output: float
    #: For input that the provider had in its cache; without it that counts in full.
    cached: Optional[float] = None

    def of(self, tokens: Dict[str, int]) -> float:
        cached = tokens.get("cache_read_tokens", 0) if self.cached is not None else 0
        total = (tokens.get("input_tokens", 0) - cached) * self.input + cached * (self.cached or 0)
        return round((total + tokens.get("output_tokens", 0) * self.output) / 1e6, 4)


@dataclass
class Result:
    """One run of one task."""

    task: str
    passed: bool
    reasons: List[str]
    #: Requests to the model, and the tools it called.
    steps: int = 0
    tool_calls: int = 0
    failed_calls: int = 0
    #: How often the user had to agree to a change or a plan.
    approvals: int = 0
    tokens: Dict[str, int] = field(default_factory=dict)
    cost: Optional[float] = None
    seconds: float = 0.0
    reply: str = ""
    questions: List[str] = field(default_factory=list)
    calls: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------- the app


def _import_app() -> Any:
    """Return ``kiassist_utils.main``, also where there is no library for windows."""
    if "webview" not in sys.modules and importlib.util.find_spec("webview") is None:
        sys.modules["webview"] = types.ModuleType("webview")
    import kiassist_utils

    kiassist_utils.KiAssistAPI  # noqa: B018 - loads the module
    return sys.modules["kiassist_utils.main"]


def choose_model(wanted: str, keys: ApiKeyStore) -> Model:
    """Return the model to use: *wanted*, or the one chosen in KiAssist.

    Raises:
        CannotRun: There is no such model, or its key is missing.
    """
    config = load_config()
    providers = _import_app()._PROVIDER_REGISTRY
    names = [provider["id"] for provider in providers]
    provider, _, name = wanted.partition("/")
    if name and provider in names:
        model = Model(provider, name)
    elif wanted:
        having = [entry["id"] for entry in providers if any(known["id"] == wanted for known in entry["models"])]
        if wanted.startswith("claude-"):
            having = ["claude"]
        if not having:
            raise CannotRun(
                f"The model {wanted!r} is not known. Write it with its provider, like claude/sonnet or "
                f"local/llama3.2. The providers are {', '.join(names)}."
            )
        model = Model(having[0], wanted)
    elif config.get(ConfigKeys.PROVIDER) in names and config.get(ConfigKeys.MODEL):
        model = Model(config[ConfigKeys.PROVIDER], config[ConfigKeys.MODEL])
    else:
        having = [entry for entry in providers if entry["id"] in _KEY_VARIABLES and keys.has_api_key(entry["id"])]
        if not having:
            raise CannotRun(
                "No model is set up. Add an API key or a local model in KiAssist's settings, or set "
                f"{', '.join(_KEY_VARIABLES.values())}. Then choose a model with --model, like claude/sonnet."
            )
        model = Model(having[0]["id"], having[0]["default_model"])

    if model.provider not in _KEYLESS and not keys.has_api_key(model.provider):
        raise CannotRun(
            f"There is no API key for {model}. Add one in KiAssist's settings or set "
            f"{_KEY_VARIABLES[model.provider]}, or choose another model with --model."
        )
    return model


@contextmanager
def open_app(model: Model, keys: ApiKeyStore) -> Iterator[Any]:
    """Yield the app with *model*, in the sandbox that is open.

    *keys* has read the key from the user's settings before the sandbox was
    opened, and is the only place that it is in: it is never written to a file.
    """
    others = set(threading.enumerate())
    app = _import_app().KiAssistAPI()
    app.api_key_store = keys
    app.current_provider_name, app.current_model = model
    app.secondary_provider_name, app.secondary_model = model
    app.current_provider = app.secondary_provider = None
    try:
        if model.provider == "local":
            app._cached_local_models()  # looks for the server and waits for it
        elif model.provider in AGENTS:
            app._agents.now(model.provider)  # the same for Claude Code and Codex
        if reason := app._provider_ready_reason(model.provider):
            raise CannotRun(
                f"{reason} Set it up in KiAssist's settings, or choose another model with --model, like claude/sonnet."
            )
        yield app
    finally:
        app.shutdown()
        # What it still does in the background would write into folders that are gone by then.
        deadline = time.monotonic() + _END_S
        for thread in set(threading.enumerate()) - others:
            thread.join(max(deadline - time.monotonic(), 0))


@contextmanager
def model_sandbox(model: Model) -> Iterator[Path]:
    """Open the sandbox with the user's settings for models, and their local models."""
    config, home = load_config(), kiassist_home()
    folders = {"KIASSIST_MODELS_DIR": home / "models", "KIASSIST_ENGINE_DIR": home / "llama.cpp"}
    added = {name: str(folder) for name, folder in folders.items() if not os.environ.get(name)}
    with sandbox() as folder:
        update_config({
            **{key: config[key] for key in _MODEL_SETTINGS if key in config},
            ConfigKeys.PROVIDER: model.provider, ConfigKeys.MODEL: model.name,
        })
        os.environ.update(added)
        try:
            yield folder
        finally:
            for name in added:
                os.environ.pop(name, None)


# ------------------------------------------------------------ counting


class _Meter:
    """A provider that counts the requests and tokens which go through it."""

    def __init__(self, provider: Any, tally: Dict[str, int]) -> None:
        self._provider, self._tally = provider, tally

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    def _count(self, usage: Dict[str, int]) -> None:
        for kind, tokens in usage.items():
            self._tally[kind] = self._tally.get(kind, 0) + tokens

    async def chat_stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        usage: Dict[str, int] = {}
        self._tally["steps"] = self._tally.get("steps", 0) + 1
        try:
            async for chunk in self._provider.chat_stream(*args, **kwargs):
                usage = chunk.usage or usage  # the last one is for the whole request
                yield chunk
        finally:
            self._count(usage)

    def chat(self, *args: Any, **kwargs: Any) -> Any:
        response = self._provider.chat(*args, **kwargs)
        self._count(response.usage)
        return response


def _measure(app: Any) -> Dict[str, int]:
    """Count what *app* sends to its model from here on; returns the counts, which go on."""
    tally: Dict[str, int] = {}
    create = app._create_provider

    def measured(name: str, model: str) -> Any:
        provider = create(name, model)
        return _Meter(provider, tally) if provider is not None else None

    app._create_provider = measured
    return tally


# ------------------------------------------------------------- running


def _answer(app: Any, run: Any, task: Task, asked: List[str], agreed: Set[str]) -> None:
    """Agree to changes and plans, and answer questions as the task says."""
    if approval := run.approval:
        agreed.add(approval["id"])
        app.respond_to_approval(run.stream_id, approval["id"], "allow")
    elif question := run.question:
        if question["kind"] == "question":
            texts = [entry["question"] for entry in question["questions"]]
            asked += texts
            answer: Dict[str, Any] = {"answers": [
                next((said for pattern, said in task.answers.items() if re.search(pattern, text, re.IGNORECASE)), "")
                for text in texts
            ]}
        else:  # a plan is fine, but going on past the usual number of steps is not
            answer = {"decision": "allow" if question["kind"] == "plan" else "deny"}
            agreed.add(question["id"])
        app.answer_question(run.stream_id, question["id"], answer)


def _converse(
    app: Any, task: Task, prompt: str, asked: List[str], agreed: Set[str], limit_s: float,
) -> Tuple[Any, bool]:
    """Send *prompt* and wait for the reply; also says if it took too long."""
    started = time.monotonic()
    answer = app.start_stream_message(prompt)
    if not answer["success"]:
        raise CannotRun(f"The model did not start: {answer['error']}")
    run, late = app._run, False
    while not run.done:
        if not late and time.monotonic() - started > limit_s:
            late = True
            app.cancel_stream(run.stream_id)
        _answer(app, run, task, asked, agreed)
        time.sleep(_POLL_S)
    if run.error and not run.tool_history and not run.text:
        # It will be the same with the next task.
        raise CannotRun(f"The model gave no answer: {run.error}")
    return run, late


def run_task(app: Any, task: Task, starts: Starts, tally: Dict[str, int], limit_s: float) -> Result:
    """Let the assistant work on *task* and score what comes out."""
    before = starts.state(task.start)
    project = starts.copy(starts.project(task.start))
    opened = app.set_project_path(str(project))
    if not opened["success"]:
        raise CannotRun(f"The project of {task.name} could not be opened: {opened['error']}")
    app.new_chat_session()

    tally.clear()
    asked: List[str] = []
    agreed: Set[str] = set()
    history: List[Dict[str, Any]] = []
    seconds = 0.0
    if task.earlier:
        started = time.monotonic()
        history += _converse(app, task, task.earlier, asked, agreed, limit_s)[0].tool_history
        seconds = time.monotonic() - started
        edit_meanwhile(project, task.meanwhile, starts.new_folder())
        before = read_state(project)
    started = time.monotonic()
    run, late = _converse(app, task, task.prompt, asked, agreed, limit_s)
    history += run.tool_history
    seconds += time.monotonic() - started

    reasons = [f"It was not finished after {limit_s:g} seconds."] if late else []
    if run.error:
        reasons.append(f"The reply broke off: {run.error}")
    reasons += task.score(Outcome(before, read_state(project), run.text, asked))
    counted = dict(tally)
    return Result(
        task=task.name, passed=not reasons, reasons=reasons, steps=counted.pop("steps", 0),
        tool_calls=len(history), failed_calls=sum(step["is_error"] for step in history),
        approvals=len(agreed), tokens=counted, seconds=round(seconds, 1), reply=run.text, questions=asked,
        calls=[
            {name: step[name] for name in ("name", "arguments", "is_error", "result", "content_summary", "duration_ms")}
            for step in history
        ],
    )


def run_tasks(
    tasks: Sequence[Task], wanted: str = "", repeat: int = 1, limit_s: float = 600, price: Optional[Price] = None,
    begin: Callable[[Model], None] = lambda model: None, show: Callable[[Result], None] = lambda result: None,
) -> List[Result]:
    """Run each task *repeat* times.

    Args:
        tasks:   What to run.
        wanted:  The model, like ``claude/sonnet``; empty for the one chosen in KiAssist.
        limit_s: Seconds after which a task is stopped.
        price:   To work out the cost.
        begin:   Called with the model before the first task.
        show:    Called with each result as it comes.

    Raises:
        CannotRun: No model is set up, or it does not answer.
    """
    keys = ApiKeyStore()
    model = choose_model(wanted, keys)
    if model.provider in (*_KEY_VARIABLES, "local"):
        keys.get_api_key(model.provider)  # from the user's settings, before the sandbox hides them
    results = []
    with model_sandbox(model) as folder, open_app(model, keys) as app:
        begin(model)
        tally, starts = _measure(app), Starts(folder)
        for task in tasks:
            for _ in range(repeat):
                result = run_task(app, task, starts, tally, limit_s)
                result.cost = price.of(result.tokens) if price else None
                results.append(result)
                show(result)
    return results
