"""Claude through Claude Code, with the user's Claude subscription.

Runs the ``claude`` program that the user has installed and signed in to.  Its
own tools, settings and memory stay out of it: the model gets KiAssist's
instructions and KiAssist's tools, and nothing else.

The program is used as the Claude Agent SDK uses it: messages in JSON over its
standard input and output.  KiAssist's tools are an MCP server that lives on
this side of the connection.  See :mod:`kiassist_utils.ai.agent_cli` for how a
reply with tool calls works.
"""

from __future__ import annotations

import json
import queue
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

from ..cancellation import Cancelled, is_cancelled
from .agent_cli import (
    START_SECONDS, AgentCliProvider, AgentProgram, AgentSession, AgentStatus, JsonProcess, new_folder, run_once,
)
from .base import (
    EFFORT_LEVELS, WEB_SEARCH_PROMPT, AIChunk, AIImage, AIMessage, AIProviderError, AIToolCall, AIToolResult, ToolSchema,
    WebAnswer, parse_tool_arguments, transcript,
)

CLAUDE_CODE = AgentProgram(
    name="Claude Code",
    command="claude",
    variable="KIASSIST_CLAUDE",
    install_url="https://code.claude.com/docs/en/setup",
    sign_in="claude auth login",
    update="claude update",
)

_SERVER = "kiassist"
_PREFIX = f"mcp__{_SERVER}__"

#: What Claude Code sets for the programs that it runs itself.  KiAssist may be
#: one of them, and the new process is none of that chat's business.
_NOT_INHERITED = (
    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_TASK_LIST_ID", "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_PID", "CLAUDE_EFFORT",
)

_ENVIRONMENT = {
    # Tools keep the names that KiAssist's instructions use.
    "CLAUDE_AGENT_SDK_MCP_NO_PREFIX": "1",
    # A tool can wait for the user's approval for as long as they need.
    "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",
    "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "0",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    # Otherwise the model gets the first 4096 characters of what a tool does, which is not even half of the
    # changes that kicad_draft knows, and has to guess the others.  Needs Claude Code 2.1.280 or later.
    "CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH": "100000",
    # The model is told what KiAssist knows, not what is on the computer.
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "ENABLE_TOOL_SEARCH": "false",
}

#: The arguments that every use has in common.
_COMMON_ARGUMENTS = (
    "-p", "--input-format=stream-json", "--output-format=stream-json", "--verbose", "--safe-mode", "--strict-mcp-config",
    "--no-session-persistence",
)
_ARGUMENTS = (*_COMMON_ARGUMENTS, "--include-partial-messages", "--tools=")

_SEARCH_SECONDS = 180.0


def _environment(path: str) -> Dict[str, str]:
    return CLAUDE_CODE.environment(path, _ENVIRONMENT, _NOT_INHERITED)


def _image_block(image: AIImage) -> Dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": image.media_type, "data": image.base64}}


class ClaudeCodeSession(AgentSession):
    """One chat with Claude Code."""

    def __init__(self, model: str, effort: Optional[str], tools: Sequence[ToolSchema], system_prompt: str) -> None:
        super().__init__(CLAUDE_CODE, model, effort, tools, system_prompt)
        #: Results that Claude Code has not asked for yet, by call id.
        self._results: Dict[str, AIToolResult] = {}
        #: Calls that it has asked for, before their result was there.
        self._requests: Dict[str, Dict[str, Any]] = {}
        #: Calls of this round in the order in which it will ask for them.
        self._expected: List[str] = []

    # -- sending -------------------------------------------------------

    def connect(self) -> Dict[str, Any]:
        """Start Claude Code and return what it tells about itself."""
        path = CLAUDE_CODE.find()
        if path is None:
            raise CLAUDE_CODE.missing()
        folder = new_folder()
        servers = {"mcpServers": {_SERVER: {"type": "sdk", "name": _SERVER}} if self.tools else {}}
        config = Path(folder, "tools.json")
        config.write_text(json.dumps(servers), encoding="utf-8")
        command = [path, *_ARGUMENTS, f"--mcp-config={config}", f"--allowedTools=mcp__{_SERVER}",
                   "--thinking-display=summarized"]
        if instructions := self._instructions():
            # In a file, as it is too long for a command line on Windows.
            prompt = Path(folder, "instructions.md")
            prompt.write_text(instructions, encoding="utf-8")
            command.append(f"--system-prompt-file={prompt}")
        else:
            command.append("--system-prompt=")
        if self.model != "default":
            command.append(f"--model={self.model}")
        if self.effort:
            command.append(f"--effort={self.effort}")
        self._launch(command, _environment(path), folder)

        request_id = "kiassist"
        self._send({
            "type": "control_request", "request_id": request_id, "request": {"subtype": "initialize", "hooks": None},
        })
        while True:
            try:
                message = self._read(START_SECONDS)
            except queue.Empty:
                raise AIProviderError("Claude Code did not answer. Try again.") from None
            if message.get("type") == "control_request":
                self._serve(message)
            elif message.get("type") == "control_response":
                response = message.get("response") or {}
                if response.get("request_id") != request_id:
                    continue
                if response.get("subtype") != "success":
                    raise AIProviderError(f"Claude Code: {response.get('error') or 'could not be started.'}")
                return response.get("response") or {}

    def _begin(self, messages: Sequence[AIMessage]) -> None:
        self.connect()
        # Only messages of the user can be sent, so a chat that began
        # elsewhere goes in as text.
        earlier, last = (messages[:-1], messages[-1]) if messages[-1].role == "user" else (messages, None)
        text = last.content if last else ""
        if earlier:
            text = (
                f"<conversation>\n{transcript(earlier)}\n</conversation>\n\n"
                "[KiAssist, not the user] This conversation was going on before you joined. "
                "You are the assistant in it. "
                + (f"The user's next message is:\n\n{text}" if last else "Go on where it stops.")
            )
        self._ask(text, [image for message in messages for image in message.images])

    def _ask(self, text: str, images: Sequence[AIImage]) -> None:
        if text.lstrip().startswith("/"):  # such as a net, which Claude Code would take for one of its commands
            text = f"The user wrote:\n\n{text}"
        content: Any = text
        if images:
            content = [*map(_image_block, images), *([{"type": "text", "text": text}] if text.strip() else [])]
        self._send({"type": "user", "message": {"role": "user", "content": content}})

    def _answer(self, result: AIToolResult) -> None:
        if request := self._requests.pop(result.tool_call_id, None):
            content: List[Dict[str, Any]] = [{"type": "text", "text": result.content}]
            content += [{"type": "image", "data": i.base64, "mimeType": i.media_type} for i in result.images]
            self._reply_to(request, {"content": content, "isError": result.is_error})
        else:
            # It runs one tool after the other and has not come to this one.
            self._results[result.tool_call_id] = result

    # -- the tools, as an MCP server -----------------------------------

    def _reply_to(self, message: Dict[str, Any], result: Dict[str, Any]) -> None:
        self._send({"type": "control_response", "response": {
            "subtype": "success", "request_id": message["request_id"],
            "response": {"mcp_response": {
                "jsonrpc": "2.0", "id": message["request"]["message"].get("id"), "result": result,
            }},
        }})

    def _serve(self, message: Dict[str, Any]) -> None:
        """Answer a request of Claude Code."""
        request = message.get("request") or {}
        if request.get("subtype") != "mcp_message":
            self._send({"type": "control_response", "response": {
                "subtype": "error", "request_id": message.get("request_id"), "error": "Not supported by KiAssist.",
            }})
            return
        rpc = request.get("message") or {}
        method, params = rpc.get("method"), rpc.get("params") or {}
        if method == "initialize":
            self._reply_to(message, {
                "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": _SERVER, "version": "1"},
            })
        elif method == "tools/list":
            self._reply_to(message, {"tools": [self._tool(tool) for tool in self.tools.values()]})
        elif method == "tools/call":
            call_id = (params.get("_meta") or {}).get("claudecode/toolUseId") or next(iter(self._expected), "")
            if call_id in self._expected:
                self._expected.remove(call_id)
            self._requests[call_id] = message
            if result := self._results.pop(call_id, None):
                self._answer(result)
        else:  # a ping, or something it only tells
            self._reply_to(message, {})

    @staticmethod
    def _tool(tool: ToolSchema) -> Dict[str, Any]:
        return {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "inputSchema": tool.get("inputSchema") or {"type": "object", "properties": {}},
            # KiAssist has already shortened what is too long.
            "_meta": {"anthropic/alwaysLoad": True, "anthropic/maxResultSizeChars": 500_000},
        }

    # -- receiving -----------------------------------------------------

    def chunks(self) -> Iterator[AIChunk]:
        said_something = thought = False
        model = stop_reason = ""
        usage: Dict[str, Any] = {}
        names: Dict[str, str] = {}
        inputs: Dict[str, str] = {}
        current = ""
        resets_at: Optional[float] = None
        while True:
            message = self._read()
            kind = message.get("type")
            # The event comes once.  After that, each reply that is refused says it again.
            if limit := message.get("rate_limit_info") or (message.get("api_error_params") or {}).get("rate_limit_info"):
                resets_at = limit.get("resetsAt") if limit.get("status") == "rejected" else None
            if kind == "control_request":
                self._serve(message)
            elif kind == "result":
                self._learn_limits(message, model)
                text = str(message.get("result") or "")
                if problem := _failure(message):
                    problem.resets_at = resets_at
                    raise problem
                if text and not said_something:
                    yield AIChunk(text=text)
                yield AIChunk(is_final=True, usage=_usage(usage), stop_reason=stop_reason)
                return
            elif kind == "stream_event":
                event = message.get("event") or {}
                what = event.get("type")
                if what == "message_start":
                    # Also comes when a request is repeated.
                    names, inputs, current = {}, {}, ""
                    started = event.get("message") or {}
                    model, usage = str(started.get("model") or ""), dict(started.get("usage") or {})
                elif what == "content_block_start":
                    block = event.get("content_block") or {}
                    current = ""
                    if block.get("type") == "tool_use":
                        current = block["id"]
                        names[current], inputs[current] = str(block["name"]).removeprefix(_PREFIX), ""
                        yield AIChunk(calling=names[current])
                    elif block.get("type") == "thinking":
                        if thought:
                            yield AIChunk(thinking="\n\n")
                        thought = True
                elif what == "content_block_delta":
                    delta = event.get("delta") or {}
                    if text := delta.get("text"):
                        said_something = True
                        yield AIChunk(text=text)
                    elif text := delta.get("thinking"):
                        yield AIChunk(thinking=text)
                    elif current and delta.get("type") == "input_json_delta":
                        piece = delta.get("partial_json") or ""
                        inputs[current] += piece
                        if piece:
                            yield AIChunk(arguments=piece)
                elif what == "message_delta":
                    stop_reason = str((event.get("delta") or {}).get("stop_reason") or stop_reason)
                    usage.update({name: n for name, n in (event.get("usage") or {}).items() if n is not None})
                elif what == "message_stop" and names:
                    calls = [AIToolCall(id_, name, *parse_tool_arguments(inputs[id_])) for id_, name in names.items()]
                    if stop_reason in ("max_tokens", "model_context_window_exceeded"):
                        calls[-1].parse_error = (
                            "This call was cut off by the output limit, so it was not run. "
                            "Send it again with less data, or split it into several calls."
                        )
                    self._expected = [call.id for call in calls if call.id not in self._requests]
                    refused = {call.id: answer for call in calls if (answer := self._refusal(call))}
                    for answer in refused.values():
                        self._answer(answer)
                    names = {}
                    if calls := [call for call in calls if call.id not in refused]:
                        self._wait_for(calls)
                        yield AIChunk(is_final=True, tool_calls=calls, usage=_usage(usage), stop_reason=stop_reason)
                        return

    def _learn_limits(self, result: Dict[str, Any], model: str) -> None:
        for name, use in (result.get("modelUsage") or {}).items():
            # The name can have an ending such as [1m].
            if model and name.startswith(model) and isinstance(use.get("contextWindow"), int):
                self.context_window = use["contextWindow"]

    def _explain_end(self, errors: str) -> AIProviderError:
        return _explain_end(errors)


def _failure(message: Dict[str, Any]) -> Optional[AIProviderError]:
    """Return what went wrong when *message*, the last one of a turn, says that something did."""
    if not message.get("is_error") and message.get("subtype") == "success":
        return None
    text = str(message.get("result") or "") or "; ".join(map(str, message.get("errors") or []))
    lowered = text.lower()
    if "/login" in lowered or "not logged in" in lowered or "failed to authenticate" in lowered:
        return CLAUDE_CODE.signed_out()
    return AIProviderError(f"Claude Code: {text or 'the reply failed without a reason. Try again.'}")


def _explain_end(errors: str) -> AIProviderError:
    if "unknown option" in errors:
        return CLAUDE_CODE.outdated()
    return AIProviderError(f"Claude Code stopped unexpectedly. {errors}".strip())


def _usage(usage: Dict[str, Any]) -> Dict[str, int]:
    """Return token counts, with cached input counted as input."""
    def count(name: str) -> int:
        value = usage.get(name)
        return value if isinstance(value, int) else 0

    if not usage:
        return {}
    read, write = count("cache_read_input_tokens"), count("cache_creation_input_tokens")
    counts = {"input_tokens": count("input_tokens") + read + write, "output_tokens": count("output_tokens")}
    if read:
        counts["cache_read_tokens"] = read
    if write:
        counts["cache_write_tokens"] = write
    return counts


class ClaudeCodeProvider(AgentCliProvider):
    """Claude, answering through the user's Claude Code."""

    program = CLAUDE_CODE

    def _new_session(self, tools: Sequence[ToolSchema], system_prompt: str) -> ClaudeCodeSession:
        return ClaudeCodeSession(self._model_name, self._effort, tools, system_prompt)

    def search_web(self, query: str) -> Optional[WebAnswer]:
        """Search with the tool that Claude Code has for it, in a chat of its own."""
        path = CLAUDE_CODE.find()
        if path is None:
            raise CLAUDE_CODE.missing()
        command = [path, *_COMMON_ARGUMENTS, "--tools=WebSearch", "--allowedTools=WebSearch",
                   "--effort=low", f"--system-prompt={WEB_SEARCH_PROMPT}"]
        if self._model_name != "default":
            command.append(f"--model={self._model_name}")
        try:
            process = JsonProcess(command, _environment(path), new_folder())
        except OSError as exc:
            raise AIProviderError(f"Claude Code could not be started: {exc}") from exc
        pages: Dict[str, str] = {}
        try:
            process.send({"type": "user", "message": {"role": "user", "content": query}})
            deadline = time.monotonic() + _SEARCH_SECONDS
            while time.monotonic() < deadline:
                if is_cancelled():
                    raise Cancelled("Stopped by the user.")
                try:
                    message = process.read(0.2)
                except queue.Empty:
                    continue
                if message is None:
                    raise _explain_end(process.errors())
                if message.get("type") == "user":
                    pages.update(_found_pages(message))
                elif message.get("type") == "result":
                    if problem := _failure(message):
                        raise problem
                    sources = [{"title": title, "url": url} for url, title in pages.items()]
                    return WebAnswer(str(message.get("result") or ""), sources, _usage(message.get("usage") or {}))
            raise AIProviderError("Claude Code took too long to search. Try again.")
        finally:
            process.stop()


def _found_pages(message: Dict[str, Any]) -> Dict[str, str]:
    """Return the pages in the result of a search, as title by address."""
    content = (message.get("message") or {}).get("content")
    pages: Dict[str, str] = {}
    for block in content if isinstance(content, list) else []:
        text = block.get("content") if isinstance(block, dict) else None
        _, found, rest = text.partition("Links: ") if isinstance(text, str) else ("", "", "")
        if not found:
            continue
        try:
            links, _ = json.JSONDecoder().raw_decode(rest)
            pages.update({link["url"]: " ".join(str(link["title"]).split()) for link in links})
        except (ValueError, KeyError, TypeError):
            continue  # the answer names its pages as well
    return pages


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def status() -> AgentStatus:
    """Return whether Claude Code can be used, and which models it has.

    This uses no tokens.
    """
    path = CLAUDE_CODE.find()
    if path is None:
        return AgentStatus(installed=False, problem=str(CLAUDE_CODE.missing()))
    env = _environment(path)
    try:
        _, version = run_once([path, "--version"], env)
        _, answer = run_once([path, "auth", "status"], env)
    except (OSError, subprocess.SubprocessError) as exc:
        return AgentStatus(problem=f"Claude Code could not be started: {exc}")
    version = version.split()[0] if version.split() else ""
    try:
        account = json.loads(answer)
    except ValueError:
        return AgentStatus(version=version, problem=str(CLAUDE_CODE.outdated()))
    if not account.get("loggedIn"):
        return AgentStatus(version=version, problem=str(CLAUDE_CODE.signed_out()))
    try:
        models, efforts = _models()
    except AIProviderError as exc:
        return AgentStatus(version=version, problem=str(exc))
    label, billed = _account(account)
    return AgentStatus(version=version, account=label, billed_by_use=billed, models=models, efforts=efforts)


def _account(account: Dict[str, Any]) -> tuple[str, bool]:
    """Return who pays, and whether each request costs extra."""
    method = account.get("authMethod")
    if method in ("claude.ai", "oauth_token"):
        plan = str(account.get("subscriptionType") or "").replace("_", " ").title()
        return (f"Claude {plan} subscription" if plan else "Claude account"), False
    if method == "third_party":
        return "cloud provider set up in Claude Code", True
    source = account.get("apiKeySource")
    return (f"API key from {source}" if source else "API key"), True


def _models() -> tuple[List[Dict[str, str]], List[str]]:
    """Ask Claude Code for the models and effort levels it offers."""
    session = ClaudeCodeSession("default", None, [], "")
    try:
        info = session.connect()
    finally:
        session.close()
    models = [
        {"id": str(model["value"]), "name": f"Claude {model.get('displayName') or model['value']}"}
        for model in info.get("models") or [] if model.get("value") not in (None, "default")
    ]
    levels = {level for model in info.get("models") or [] for level in model.get("supportedEffortLevels") or []}
    return models, [level for level in EFFORT_LEVELS if level in levels]
