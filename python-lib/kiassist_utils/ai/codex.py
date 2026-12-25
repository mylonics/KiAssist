"""OpenAI's models through Codex, with the user's ChatGPT subscription.

Runs the ``codex`` program that the user has installed and signed in to, as an
app server: JSON-RPC over its standard input and output.  Codex is an agent
that can run commands on the computer by itself.  KiAssist asks it for an
isolated chat, which has neither these tools nor the user's instructions and
MCP servers: the model gets KiAssist's instructions and KiAssist's tools, and
nothing else.  See :mod:`kiassist_utils.ai.agent_cli` for how a reply with tool
calls works.
"""

from __future__ import annotations

import json
import queue
import re
import subprocess
from typing import Any, Dict, Iterator, List, Optional, Sequence

from .agent_cli import (
    START_SECONDS, AgentCliProvider, AgentProgram, AgentSession, AgentStatus, new_folder, run_once,
)
from .base import (
    EFFORT_LEVELS, AIChunk, AIImage, AIMessage, AIProviderError, AIToolCall, AIToolResult, ToolSchema,
    parse_tool_arguments,
)

CODEX = AgentProgram(
    name="Codex",
    command="codex",
    variable="KIASSIST_CODEX",
    install_url="https://developers.openai.com/codex/cli",
    sign_in="codex login",
    update="codex update",
)

#: The first version with isolated chats.  An older one would bring its own
#: tools, which change files without asking in KiAssist.
MIN_VERSION = (0, 179, 0)

#: What Codex sets for the programs that it runs itself.
_NOT_INHERITED = ("CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_CI")

#: Codex asks for several tools at once, but does not say which is the last.
#: They come within milliseconds of each other.
_QUIET_SECONDS = 0.3

_REASONS = {
    "usageLimitExceeded": "the usage limit of your plan is reached.",
    "contextWindowExceeded": "the chat is too long for this model. Start a new one.",
    "serverOverloaded": "the service is overloaded. Try again shortly.",
}


#: Codex has more, with names that mean nothing to users.
_PLANS = ("free", "go", "plus", "pro", "team", "business", "enterprise", "edu")


def _environment(path: str) -> Dict[str, str]:
    return CODEX.environment(path, {}, _NOT_INHERITED)


def _version(text: str) -> tuple[int, ...]:
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(part) for part in found.groups()) if found else ()


def _too_old() -> AIProviderError:
    return CODEX.outdated(f"version {'.'.join(map(str, MIN_VERSION))} or later")


class CodexSession(AgentSession):
    """One chat with Codex."""

    def __init__(self, model: str, effort: Optional[str], tools: Sequence[ToolSchema], system_prompt: str) -> None:
        super().__init__(CODEX, model, effort, tools, system_prompt)
        self._thread = ""
        self._last_id = 0
        #: Codex's requests for a tool that wait for a result, by call id.
        self._requests: Dict[str, Any] = {}

    # -- sending -------------------------------------------------------

    def _call(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Make a request and return its result."""
        self._last_id += 1
        self._send({"id": self._last_id, "method": method, "params": params})
        while True:
            try:
                message = self._read(START_SECONDS)
            except queue.Empty:
                raise AIProviderError("Codex did not answer. Try again.") from None
            if message.get("id") == self._last_id and "method" not in message:
                if error := message.get("error"):
                    raise AIProviderError(f"Codex: {error.get('message') or method + ' failed.'}")
                return message.get("result") or {}
            self._refuse(message)

    def _refuse(self, message: Dict[str, Any]) -> None:
        """Answer a request of Codex that has no place in KiAssist, such as to run a command."""
        if "id" in message and "method" in message:
            self._send({"id": message["id"], "error": {"code": -32601, "message": "Not supported by KiAssist."}})

    def connect(self) -> Dict[str, Any]:
        """Start Codex and return what it knows about the account."""
        path = CODEX.find()
        if path is None:
            raise CODEX.missing()
        self._folder = new_folder()
        self._launch([path, "app-server"], _environment(path), self._folder)
        from .. import __version__
        self._call("initialize", {
            "clientInfo": {"name": "kiassist", "title": "KiAssist", "version": __version__},
            "capabilities": {"experimentalApi": True},
        })
        self._send({"method": "initialized"})
        return self._call("account/read", {})

    def models(self) -> List[Dict[str, Any]]:
        """Return the models that Codex offers to this account."""
        return [model for model in self._call("model/list", {}).get("data") or [] if not model.get("hidden")]

    def _begin(self, messages: Sequence[AIMessage]) -> None:
        account = self.connect()
        if account.get("requiresOpenaiAuth") and not account.get("account"):
            raise CODEX.signed_out()
        if self.effort:
            self._drop_unknown_effort()
        params: Dict[str, Any] = {
            "cwd": self._folder,
            "ephemeral": True,
            # There is nothing to run, so these are a second lock on the door.
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "environments": [],
            "isolatedDynamicTools": True,
            "baseInstructions": self._instructions() or "You are a helpful assistant.",
            "developerInstructions": "",
            "dynamicTools": [
                {
                    "type": "function",
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "inputSchema": tool.get("inputSchema") or {"type": "object", "properties": {}},
                }
                for tool in self.tools.values()
            ],
        }
        if self.model != "default":
            params["model"] = self.model
        thread = self._call("thread/start", params)
        if not thread.get("isolatedDynamicTools"):
            raise _too_old()
        self._thread = thread["thread"]["id"]

        earlier, last = (messages[:-1], messages[-1]) if messages[-1].role == "user" else (messages, None)
        if items := _history_items(earlier):
            self._call("thread/inject_items", {"threadId": self._thread, "items": items})
        if last:
            self._ask(last.content, last.images)
        else:
            self._ask("[KiAssist, not the user] Go on where you stopped.", [])

    def _drop_unknown_effort(self) -> None:
        """Use the default when the model does not have the chosen level."""
        for model in self.models():
            if model.get("id") == self.model or (self.model == "default" and model.get("isDefault")):
                if self.effort not in _efforts(model):
                    self.effort = None

    def _ask(self, text: str, images: Sequence[AIImage]) -> None:
        content: List[Dict[str, Any]] = [{"type": "image", "url": image.data_url} for image in images]
        if text.strip():
            content.append({"type": "text", "text": text})
        params: Dict[str, Any] = {"threadId": self._thread, "input": content, "summary": "auto"}
        if self.effort:
            params["effort"] = self.effort
        self._last_id += 1
        self._send({"id": self._last_id, "method": "turn/start", "params": params})

    def _answer(self, result: AIToolResult) -> None:
        items = [{"type": "inputText", "text": result.content}]
        items += [{"type": "inputImage", "imageUrl": image.data_url} for image in result.images]
        self._send({
            "id": self._requests.pop(result.tool_call_id),
            "result": {"success": not result.is_error, "contentItems": items},
        })

    # -- receiving -----------------------------------------------------

    def chunks(self) -> Iterator[AIChunk]:
        usage: Dict[str, int] = {}
        calls: List[AIToolCall] = []
        speaking = ""
        thought = False
        error: Dict[str, Any] = {}
        limits: Dict[str, Any] = {}
        while True:
            try:
                message = self._read(_QUIET_SECONDS if calls else None)
            except queue.Empty:
                self._wait_for(calls)
                yield AIChunk(is_final=True, tool_calls=calls, usage=usage, stop_reason="tool_use")
                return
            method, params = message.get("method"), message.get("params") or {}
            if method == "item/tool/call":
                call = _tool_call(params)
                self._requests[call.id] = message["id"]
                if answer := self._refusal(call):
                    self._answer(answer)
                else:
                    calls.append(call)
            elif "id" in message:
                if method:
                    self._refuse(message)
                elif message.get("id") == self._last_id and message.get("error"):
                    raise self._failure(message["error"])
            elif method == "item/agentMessage/delta":
                if text := params.get("delta"):
                    # Remarks between two steps are messages of their own.
                    separator = "\n\n" if speaking not in ("", params.get("itemId")) else ""
                    speaking = params.get("itemId") or speaking or "?"
                    yield AIChunk(text=separator + text)
            elif method == "item/reasoning/summaryPartAdded":
                if thought:
                    yield AIChunk(thinking="\n\n")
            elif method == "item/reasoning/summaryTextDelta":
                thought = True
                yield AIChunk(thinking=params.get("delta") or "")
            elif method == "thread/tokenUsage/updated":
                tokens = params.get("tokenUsage") or {}
                self.context_window = tokens.get("modelContextWindow") or self.context_window
                usage = _usage(tokens.get("last") or {})
            elif method == "account/rateLimits/updated":
                limits.update({name: value for name, value in (params.get("rateLimits") or {}).items() if value})
            elif method == "error":
                error = params.get("error") or {}
            elif method == "turn/completed":
                turn = params.get("turn") or {}
                if turn.get("status") != "completed":
                    problem = self._failure(turn.get("error") or error)
                    problem.resets_at = _resets_at(limits)
                    raise problem
                yield AIChunk(is_final=True, usage=usage, stop_reason="end_turn")
                return

    def _failure(self, error: Dict[str, Any]) -> AIProviderError:
        info = error.get("codexErrorInfo")
        # A plain word, or an object with the word as its only key.
        kind = info if isinstance(info, str) else next(iter(info), "") if isinstance(info, dict) else ""
        if kind == "unauthorized":
            return CODEX.signed_out()
        detail = str(error.get("message") or "")
        reason = _REASONS.get(kind)
        if reason and detail:
            return AIProviderError(f"Codex: {reason} {detail}")
        return AIProviderError(f"Codex: {reason or detail or 'the reply failed without a reason. Try again.'}")

    def _explain_end(self, errors: str) -> AIProviderError:
        return AIProviderError(f"Codex stopped unexpectedly. {errors}".strip())


def _resets_at(limits: Dict[str, Any]) -> Optional[float]:
    """Return when all the limits that are used up are over."""
    windows = [limits.get(name) for name in ("primary", "secondary")]
    return max((
        window["resetsAt"] for window in windows
        if isinstance(window, dict) and (window.get("usedPercent") or 0) >= 100 and window.get("resetsAt")
    ), default=None)


def _tool_call(params: Dict[str, Any]) -> AIToolCall:
    raw = params.get("arguments")
    arguments, problem = parse_tool_arguments(raw if isinstance(raw, str) else json.dumps(raw or {}))
    return AIToolCall(str(params["callId"]), str(params["tool"]), arguments, problem)


def _history_items(messages: Sequence[AIMessage]) -> List[Dict[str, Any]]:
    """Return *messages* as OpenAI's Responses API keeps them."""
    items: List[Dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            items += [
                {"type": "function_call_output", "call_id": result.tool_call_id, "output": result.content}
                for result in message.tool_results
            ]
            continue
        kind = "output_text" if message.role == "assistant" else "input_text"
        content: List[Dict[str, Any]] = [
            {"type": "input_image", "image_url": image.data_url} for image in message.images
        ]
        if message.content.strip():
            content.append({"type": kind, "text": message.content})
        if content:
            items.append({"type": "message", "role": message.role, "content": content})
        items += [
            {"type": "function_call", "call_id": call.id, "name": call.name, "arguments": json.dumps(call.arguments)}
            for call in message.tool_calls
        ]
    return items


def _usage(tokens: Dict[str, Any]) -> Dict[str, int]:
    usage = {"input_tokens": tokens.get("inputTokens") or 0, "output_tokens": tokens.get("outputTokens") or 0}
    if cached := tokens.get("cachedInputTokens"):
        usage["cache_read_tokens"] = cached  # already part of the input
    return usage


def _efforts(model: Dict[str, Any]) -> List[str]:
    levels = [level.get("reasoningEffort") for level in model.get("supportedReasoningEfforts") or []]
    return [level for level in EFFORT_LEVELS if level in levels]


class CodexProvider(AgentCliProvider):
    """OpenAI's models, answering through the user's Codex."""

    program = CODEX

    def _new_session(self, tools: Sequence[ToolSchema], system_prompt: str) -> CodexSession:
        return CodexSession(self._model_name, self._effort, tools, system_prompt)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def status() -> AgentStatus:
    """Return whether Codex can be used, and which models it has.

    This uses no tokens.
    """
    path = CODEX.find()
    if path is None:
        return AgentStatus(installed=False, problem=str(CODEX.missing()))
    try:
        _, text = run_once([path, "--version"], _environment(path))
    except (OSError, subprocess.SubprocessError) as exc:
        return AgentStatus(problem=f"Codex could not be started: {exc}")
    numbers = _version(text)
    version = ".".join(map(str, numbers))
    if numbers < MIN_VERSION:
        return AgentStatus(version=version, problem=str(_too_old()))
    session = CodexSession("default", None, [], "")
    try:
        answer = session.connect()
        if answer.get("requiresOpenaiAuth") and not answer.get("account"):
            return AgentStatus(version=version, problem=str(CODEX.signed_out()))
        offered = session.models()
    except AIProviderError as exc:
        return AgentStatus(version=version, problem=str(exc))
    finally:
        session.close()
    label, billed = _account(answer.get("account") or {})
    levels = {level for model in offered for level in _efforts(model)}
    return AgentStatus(
        version=version, account=label, billed_by_use=billed,
        models=[{"id": str(model["id"]), "name": str(model.get("displayName") or model["id"])} for model in offered],
        efforts=[level for level in EFFORT_LEVELS if level in levels],
    )


def _account(account: Dict[str, Any]) -> tuple[str, bool]:
    """Return who pays, and whether each request costs extra."""
    if account.get("type") == "chatgpt":
        plan = account.get("planType")
        return (f"ChatGPT {plan.title()} subscription" if plan in _PLANS else "ChatGPT account"), False
    if account.get("type") == "apiKey":
        return "OpenAI API key", True
    return "model provider set up in Codex", True
