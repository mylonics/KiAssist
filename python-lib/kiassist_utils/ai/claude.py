"""Anthropic Claude AI provider implementation.

Implements :class:`~kiassist_utils.ai.base.AIProvider` using the
``anthropic`` Python SDK.  The provider supports:

* Multi-turn conversations with MCP tools, streaming and non-streaming.
* Adaptive thinking, with a readable summary streamed to the UI, and an
  effort setting.
* Prompt caching of the tool list, the system prompt and the conversation.
* Reading model names and limits from the Models API.

Model shortcuts (``model`` parameter):

====================  =========================================
Shortcut              Actual model ID
====================  =========================================
``opus``              ``claude-opus-5-5``
``sonnet``            ``claude-sonnet-5-5``
``haiku``             ``claude-haiku-5-5``
``fable``             ``claude-fable-5-2``
====================  =========================================

The ``anthropic`` package is an optional dependency.  Creating a provider
without it installed raises :class:`ImportError` with a helpful message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import AbstractSet, Any, AsyncIterator, Dict, List, Optional, Tuple

from .base import (
    EFFORT_LEVELS,
    AIChunk,
    AIImage,
    AIMessage,
    AIProvider,
    AIProviderError,
    AIResponse,
    AIToolCall,
    ToolSchema,
    UNREADABLE_ARGUMENTS,
    WEB_SEARCH_PROMPT,
    WebAnswer,
    parse_tool_arguments,
)

try:
    import anthropic as _anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    import types as _types
    _anthropic = _types.ModuleType("anthropic")
    _anthropic.Anthropic = None  # type: ignore[attr-defined]
    _anthropic.AsyncAnthropic = None  # type: ignore[attr-defined]
    _ANTHROPIC_AVAILABLE = False

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

_MODEL_MAP: Dict[str, str] = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-5-5",
    "fable": "claude-fable-5-2",
    # Shortcuts saved by older versions of KiAssist.
    "opus-4": "claude-opus-5-5",
    "sonnet-4": "claude-sonnet-5-5",
}

_DEFAULT_MODEL = "sonnet"


def resolve_model(model: str) -> str:
    """Return the full model ID for a shortcut; other names pass through."""
    return _MODEL_MAP.get(model, model)


@dataclass(frozen=True)
class ModelSpec:
    """What a Claude model accepts, used to build valid requests."""

    context_window: int = 200_000
    max_output: int = 32_000
    adaptive_thinking: bool = False
    efforts: Tuple[str, ...] = ()
    default_effort: str = "medium"


#: Used for a model the Models API could not describe.  It asks for nothing
#: that an older or newer model might reject.
_UNKNOWN_MODEL = ModelSpec()

#: Current models, so that no lookup is needed for the usual choices.
_CURRENT = ModelSpec(1_000_000, 128_000, adaptive_thinking=True, efforts=EFFORT_LEVELS)
_SPECS: Dict[str, ModelSpec] = {
    "claude-opus-5-5": _CURRENT,
    "claude-sonnet-5-5": _CURRENT,
    "claude-haiku-5-5": _CURRENT,
    "claude-fable-5-2": ModelSpec(
        1_000_000, 128_000, adaptive_thinking=True, efforts=EFFORT_LEVELS, default_effort="high",
    ),
}

#: Models whose safety classifiers can decline a request, and for which the
#: API can continue on another model by itself.
_SERVER_FALLBACK_MODELS = frozenset({
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
})
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"

#: How often a search that the API has paused is taken up again.
_MAX_RESUMES = 5

_STREAM_MAX_TOKENS = 64_000
_CHAT_MAX_TOKENS = 16_000  # larger non-streaming requests can time out


def _supported(node: Any, *path: str) -> bool:
    """Read a ``supported`` flag from a Models API capability tree."""
    for key in path:
        node = getattr(node, key, None)
    return getattr(node, "supported", None) is True


def _spec_from_model_info(info: Any) -> ModelSpec:
    """Convert a Models API entry to a :class:`ModelSpec`."""
    caps = getattr(info, "capabilities", None)

    def _limit(name: str, default: int) -> int:
        value = getattr(info, name, None)
        return value if isinstance(value, int) and value > 0 else default

    known = _SPECS.get(getattr(info, "id", ""), _UNKNOWN_MODEL)
    return ModelSpec(
        context_window=_limit("max_input_tokens", known.context_window),
        max_output=_limit("max_tokens", known.max_output),
        adaptive_thinking=_supported(caps, "thinking", "types", "adaptive"),
        efforts=tuple(level for level in EFFORT_LEVELS if _supported(caps, "effort", level)),
        default_effort=known.default_effort,
    )


def list_models(api_key: str) -> List[Dict[str, str]]:
    """Return the Claude models this API key can use, newest first.

    Raises:
        AIProviderError: When the request fails.
    """
    client = _anthropic.Anthropic(api_key=api_key, timeout=15.0)
    models: List[Dict[str, str]] = []
    try:
        for info in client.models.list():
            if getattr(info, "lifecycle", "") == "retired":
                continue
            _SPECS[info.id] = _spec_from_model_info(info)
            models.append({"id": info.id, "name": info.display_name})
    except _anthropic.AnthropicError as exc:
        raise _provider_error(exc) from exc
    return models


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def _provider_error(exc: Exception) -> AIProviderError:
    """Turn an SDK exception into a message the user can act on."""
    detail = getattr(exc, "message", None) or str(exc)
    if isinstance(exc, _anthropic.AuthenticationError):
        text = "the API key was rejected. Check the Claude key in Settings."
    elif isinstance(exc, _anthropic.PermissionDeniedError):
        text = f"this API key is not allowed to do that. {detail}"
    elif isinstance(exc, _anthropic.NotFoundError):
        text = f"the model is not available to this API key. {detail}"
    elif isinstance(exc, _anthropic.RateLimitError):
        text = "the rate limit was reached. Wait a moment and try again."
    elif isinstance(exc, _anthropic.APITimeoutError):
        text = "the request timed out. Try again."
    elif isinstance(exc, _anthropic.APIConnectionError):
        text = "could not reach the Claude API. Check the network connection."
    elif isinstance(exc, _anthropic.APIStatusError) and exc.status_code >= 500:
        text = "the service is overloaded or unavailable. Try again shortly."
    else:
        text = detail
    return AIProviderError(f"Claude API error: {text}")


def _refusal_error(message: Any) -> AIProviderError:
    details = getattr(message, "stop_details", None)
    explanation = getattr(details, "explanation", None)
    category = getattr(details, "category", None)
    text = "Claude declined this request"
    if isinstance(category, str) and category:
        text += f" (category: {category})"
    text += "."
    if isinstance(explanation, str) and explanation:
        text += f" {explanation}"
    return AIProviderError(text)


# ---------------------------------------------------------------------------
# Conversion helpers
# ---------------------------------------------------------------------------


def _mcp_schema_to_claude(tool: ToolSchema) -> Dict[str, Any]:
    """Convert an MCP tool schema to an Anthropic ``ToolParam`` dict.

    Args:
        tool: MCP-style tool schema.

    Returns:
        Dict compatible with ``anthropic.types.ToolParam``.
    """
    converted: Dict[str, Any] = {
        "name": tool["name"],
        "description": tool.get("description", ""),
        "input_schema": tool.get("inputSchema", {"type": "object", "properties": {}}),
    }
    if tool.get("deferred"):
        converted["defer_loading"] = True
    return converted


def _messages_to_claude(
    messages: List[AIMessage], tool_names: AbstractSet[str] = frozenset()
) -> List[Dict[str, Any]]:
    """Convert :class:`AIMessage` list to Anthropic ``MessageParam`` list.

    System messages are filtered out (handled via the ``system`` parameter).
    An assistant turn that still carries Claude's own content is sent back
    exactly as it was received, which keeps its thinking blocks valid.

    Args:
        messages:   Ordered conversation turns.
        tool_names: Tools of the request.  A result that loads some of them
                    refers to them, and the API then shows them to Claude.

    Returns:
        List of message dicts accepted by the Anthropic client.
    """
    result: List[Dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            continue

        if msg.role == "user":
            if msg.images:
                text = [{"type": "text", "text": msg.content}] if msg.content.strip() else []
                result.append({"role": "user", "content": [*map(_image_block, msg.images), *text]})
            elif msg.content.strip():
                result.append({"role": "user", "content": msg.content})

        elif msg.role == "assistant":
            if isinstance(msg.provider_content, ClaudeContent):
                result.append({"role": "assistant", "content": list(msg.provider_content.blocks)})
                continue
            content: List[Dict[str, Any]] = []
            if msg.content.strip():
                content.append({"type": "text", "text": msg.content})
            for tc in msg.tool_calls:
                content.append({
                    "type": "tool_use",
                    "id": tc.id,
                    "name": tc.name,
                    "input": tc.arguments,
                })
            if content:
                result.append({"role": "assistant", "content": content})

        elif msg.role == "tool":
            # Tool results are sent as a user message with tool_result blocks
            content = []
            for tr in msg.tool_results:
                references = [
                    {"type": "tool_reference", "tool_name": name}
                    for name in tr.tool_names if name in tool_names
                ]
                pictures = [{"type": "text", "text": tr.content}, *map(_image_block, tr.images)] if tr.images else None
                content.append({
                    "type": "tool_result",
                    "tool_use_id": tr.tool_call_id,
                    "content": references or pictures or tr.content,
                    "is_error": tr.is_error,
                })
            if content:
                result.append({"role": "user", "content": content})

    return result


def _image_block(image: AIImage) -> Dict[str, Any]:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": image.media_type, "data": image.base64},
    }


@dataclass(frozen=True)
class ClaudeContent:
    """An assistant turn's content blocks, kept to be sent back unchanged."""

    blocks: Tuple[Any, ...]


def _block_type(block: Any) -> str:
    return getattr(block, "type", "") or ""


def _content_to_replay(blocks: List[Any]) -> List[Any]:
    """Return the blocks of a finished turn that may be sent back.

    When the API moved to another model part-way through the turn, a
    ``fallback`` block marks the spot.  Thinking and tool calls from the model
    that stopped are not valid after it; text is.
    """
    boundary = max(
        (i for i, block in enumerate(blocks) if _block_type(block) == "fallback"), default=-1
    )
    return [
        block for i, block in enumerate(blocks)
        if i >= boundary or _block_type(block) in ("text", "fallback")
    ]


def _extract_text(blocks: List[Any]) -> str:
    """Concatenate the text blocks of a response."""
    return "".join(block.text for block in blocks if _block_type(block) == "text")


def _extract_tool_calls(blocks: List[Any]) -> List[AIToolCall]:
    """Extract tool calls whose input the API has already parsed."""
    return [
        AIToolCall(id=block.id, name=block.name, arguments=dict(block.input) if block.input else {})
        for block in blocks
        if _block_type(block) == "tool_use"
    ]


def _mark_cut_off_call(calls: List[AIToolCall], stop_reason: str) -> None:
    """Stop a call from running when the output limit may have cut it short.

    A shortened input can still be valid JSON, so the stop reason is the only
    reliable sign.
    """
    if calls and stop_reason in ("max_tokens", "model_context_window_exceeded"):
        calls[-1].parse_error = (
            "This call was cut off by the output limit, so it was not run. "
            "Send it again with less data, or split it into several calls."
        )


def _usage_dict(usage: Any) -> Dict[str, int]:
    """Convert a usage object, counting cached input as input.

    The API's ``input_tokens`` leaves out the cached part of the prompt, which
    would make a long conversation look almost empty.
    """
    def _n(name: str) -> int:
        value = getattr(usage, name, 0)
        return value if isinstance(value, int) else 0

    if not usage:
        return {}
    cache_read, cache_write = _n("cache_read_input_tokens"), _n("cache_creation_input_tokens")
    result = {
        "input_tokens": _n("input_tokens") + cache_read + cache_write,
        "output_tokens": _n("output_tokens"),
    }
    if cache_read:
        result["cache_read_tokens"] = cache_read
    if cache_write:
        result["cache_write_tokens"] = cache_write
    return result


def _read_search(blocks: List[Any], usage: Dict[str, int]) -> WebAnswer:
    """Return the answer in *blocks*, which also have the searches and what was said before them."""
    pages: List[Any] = []
    texts: List[Any] = []
    problem = ""
    for block in blocks:
        if block.type == "text":
            texts.append(block)
        elif block.type not in ("thinking", "redacted_thinking"):
            texts = []
        if block.type == "web_search_tool_result":
            if isinstance(block.content, list):
                pages += block.content
            else:
                problem = getattr(block.content, "error_code", "") or "unknown error"
    text = "".join(block.text for block in texts)
    if not text.strip():
        raise AIProviderError(f"Claude's web search did not work{f' ({problem})' if problem else ''}. Try again.")
    cited = [note for block in texts for note in block.citations or [] if note.type == "web_search_result_location"]
    sources = {page.url: page.title or page.url for page in cited or pages}
    return WebAnswer(text, [{"title": title, "url": url} for url, title in sources.items()], usage)


# ---------------------------------------------------------------------------
# Provider class
# ---------------------------------------------------------------------------


class ClaudeProvider(AIProvider):
    """Anthropic Claude AI provider.

    Args:
        api_key: Anthropic API key.
        model:   Model shortcut or full model ID.
        effort:  How much work Claude puts into a reply (one of
                 :data:`~kiassist_utils.ai.base.EFFORT_LEVELS`).  ``None`` uses the model's default;
                 a level the model lacks is ignored.

    Raises:
        ImportError: If the ``anthropic`` package is not installed.
    """

    # Loading a tool then keeps the cached prompt and Claude's reasoning valid,
    # which a changed tool list does not.
    hides_deferred_tools = True

    def __init__(
        self,
        api_key: str,
        model: str = _DEFAULT_MODEL,
        effort: Optional[str] = None,
    ) -> None:
        # Both conditions must be true: flag not set AND stub not patched.
        # The `and` allows tests to bypass this guard by patching _anthropic.Anthropic.
        if not _ANTHROPIC_AVAILABLE and _anthropic.Anthropic is None:
            raise ImportError(
                "The 'anthropic' package is required for ClaudeProvider. "
                "Install it with: pip install 'kiassist-utils[ai]'"
            )
        self._api_key = api_key
        self._model_shortcut = model
        self._model_name = resolve_model(model)
        self._effort = effort
        self._client = _anthropic.Anthropic(api_key=api_key)
        self._async_client = _anthropic.AsyncAnthropic(api_key=api_key)

    # ------------------------------------------------------------------
    # AIProvider interface
    # ------------------------------------------------------------------

    def get_context_window(self) -> int:
        return self._spec().context_window

    def get_max_output_tokens(self) -> int:
        return self._spec().max_output

    def supports_images(self) -> bool:
        return True

    def supports_tool_calling(self) -> bool:
        return True

    @property
    def effort(self) -> str:
        """The effort level requests are sent with (``""`` if not supported)."""
        spec = self._spec()
        if not spec.efforts:
            return ""
        return self._effort if self._effort in spec.efforts else spec.default_effort

    def _spec(self) -> ModelSpec:
        """Return the model's limits, asking the Models API the first time."""
        spec = _SPECS.get(self._model_name)
        if spec is None:
            try:
                spec = _spec_from_model_info(self._client.models.retrieve(self._model_name))
            except Exception as exc:  # noqa: BLE001 - the request itself will report it
                logger.warning("Could not read the limits of %s: %s", self._model_name, exc)
                spec = _UNKNOWN_MODEL
            _SPECS[self._model_name] = spec
        return spec

    def _request(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]],
        system_prompt: Optional[str],
        *,
        streaming: bool,
    ) -> Dict[str, Any]:
        """Build the keyword arguments shared by both request modes."""
        spec = self._spec()
        ephemeral = {"type": "ephemeral"}
        # A prompt may fill 80 % of the window before it is summarised, so the
        # reply must fit in what is left.
        max_tokens = min(
            _STREAM_MAX_TOKENS if streaming else _CHAT_MAX_TOKENS,
            spec.max_output,
            spec.context_window // 6,
        )
        kwargs: Dict[str, Any] = {
            "model": self._model_name,
            "max_tokens": max_tokens,
            "messages": _messages_to_claude(messages, {t["name"] for t in tools or ()}),
            # Caches the conversation up to its last block.
            "cache_control": ephemeral,
        }
        betas: List[str] = []

        if tools:
            converted = [_mcp_schema_to_claude(t) for t in tools]
            if streaming:
                # Large inputs arrive as they are written.  The API then no
                # longer checks them, so they are parsed strictly below.
                for tool in converted:
                    tool["eager_input_streaming"] = True
            # Tools that are loaded later are not part of the cached prompt.
            loaded = [tool for tool in converted if not tool.get("defer_loading")]
            (loaded or converted)[-1]["cache_control"] = ephemeral
            kwargs["tools"] = converted

        if system_prompt:
            kwargs["system"] = [
                {"type": "text", "text": system_prompt, "cache_control": ephemeral}
            ]

        if spec.adaptive_thinking:
            kwargs["thinking"] = {
                "type": "adaptive",
                "display": "summarized",
                # Reasoning is only valid in the conversation that produced
                # it.  If history was edited, go on without it.
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            }
            betas.append(_THINKING_BINDING_BETA)
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}
        if self._model_name in _SERVER_FALLBACK_MODELS:
            kwargs["fallbacks"] = "default"
            betas.append(_FALLBACK_BETA)
        if betas:
            kwargs["betas"] = betas
        return kwargs

    def chat(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AIResponse:
        """Send messages to Claude and return an :class:`AIResponse`.

        Args:
            messages:      Conversation history.
            tools:         Optional MCP tool schemas.
            system_prompt: Optional system instruction.

        Returns:
            :class:`AIResponse` with text content and/or tool calls.

        Raises:
            AIProviderError: On API errors, or when Claude declines.
        """
        kwargs = self._request(messages, tools, system_prompt, streaming=False)
        try:
            response = self._client.beta.messages.create(**kwargs)
        except _anthropic.AnthropicError as exc:
            raise _provider_error(exc) from exc

        stop_reason = str(response.stop_reason or "")
        if stop_reason == "refusal":
            raise _refusal_error(response)

        blocks = _content_to_replay(list(response.content))
        tool_calls = _extract_tool_calls(blocks)
        _mark_cut_off_call(tool_calls, stop_reason)
        return AIResponse(
            content=_extract_text(blocks),
            tool_calls=tool_calls,
            usage=_usage_dict(response.usage),
            stop_reason=stop_reason,
            provider_content=ClaudeContent(tuple(blocks)),
        )

    def search_web(self, query: str) -> Optional[WebAnswer]:
        """Search with Anthropic's web search, which runs on their side."""
        spec = self._spec()
        kwargs = self._request([AIMessage("user", query)], None, WEB_SEARCH_PROMPT, streaming=False)
        # The newer one reads only what matters of each page, and comes with the models that think adaptively.
        version = "web_search_20260318" if spec.adaptive_thinking else "web_search_20250305"
        kwargs["tools"] = [{"type": version, "name": "web_search", "max_uses": 5}]
        if "low" in spec.efforts:
            kwargs["output_config"] = {"effort": "low"}
        blocks: List[Any] = []
        usage: Dict[str, int] = {}
        for _ in range(_MAX_RESUMES + 1):
            try:
                response = self._client.beta.messages.create(**kwargs)
            except _anthropic.AnthropicError as exc:
                raise _provider_error(exc) from exc
            blocks += response.content
            for name, count in _usage_dict(response.usage).items():
                usage[name] = usage.get(name, 0) + count
            if response.stop_reason != "pause_turn":
                break
            kwargs["messages"] = [*kwargs["messages"], {"role": "assistant", "content": response.content}]
            if response.container:
                kwargs["container"] = response.container.id
        if response.stop_reason == "refusal":
            raise _refusal_error(response)
        return _read_search(blocks, usage)

    async def chat_stream(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[AIChunk]:
        """Stream a Claude response using the native async client.

        Args:
            messages:      Conversation history.
            tools:         Optional MCP tool schemas.
            system_prompt: Optional system instruction.

        Yields:
            :class:`AIChunk`; final chunk has ``is_final=True``.

        Raises:
            AIProviderError: On API errors, or when Claude declines.
        """
        kwargs = self._request(messages, tools, system_prompt, streaming=True)

        # Tool input exactly as streamed, by call id, in arrival order.
        raw_inputs: Dict[str, str] = {}
        names: Dict[str, str] = {}
        current_call: Optional[str] = None
        unreadable_call: Optional[str] = None
        seen_thinking = False
        final: Any = None

        try:
            async with self._async_client.beta.messages.stream(**kwargs) as stream:
                try:
                    async for event in stream:
                        kind = getattr(event, "type", None)
                        if kind == "content_block_start":
                            block = event.content_block
                            current_call = None
                            if _block_type(block) == "tool_use":
                                current_call = block.id
                                names[block.id] = block.name
                                raw_inputs[block.id] = ""
                                yield AIChunk(calling=block.name)
                            elif _block_type(block) == "thinking":
                                if seen_thinking:
                                    yield AIChunk(thinking="\n\n")
                                seen_thinking = True
                            elif _block_type(block) == "fallback":
                                # Calls made by the model that stopped are void.
                                names.clear()
                                raw_inputs.clear()
                        elif kind == "content_block_delta":
                            delta = event.delta
                            delta_type = getattr(delta, "type", None)
                            if delta_type == "text_delta":
                                yield AIChunk(text=delta.text)
                            elif delta_type == "thinking_delta":
                                yield AIChunk(thinking=delta.thinking)
                            elif delta_type == "input_json_delta" and current_call:
                                raw_inputs[current_call] += delta.partial_json
                                yield AIChunk(arguments=delta.partial_json)
                    final = await stream.get_final_message()
                except ValueError as exc:
                    # The SDK could not make sense of a tool input at all, and
                    # raised before handing over the text it choked on.
                    if current_call is None:
                        raise AIProviderError(f"Claude API error: unreadable reply ({exc})") from exc
                    logger.warning("Claude sent an unreadable tool input: %s", exc)
                    unreadable_call = current_call
        except _anthropic.AnthropicError as exc:
            raise _provider_error(exc) from exc

        stop_reason = str(getattr(final, "stop_reason", "") or "")
        if stop_reason == "refusal":
            raise _refusal_error(final)

        tool_calls: List[AIToolCall] = []
        for call_id, raw in raw_inputs.items():
            arguments, parse_error = parse_tool_arguments(raw)
            if call_id == unreadable_call:
                arguments, parse_error = {}, UNREADABLE_ARGUMENTS
            tool_calls.append(AIToolCall(call_id, names[call_id], arguments, parse_error))
        _mark_cut_off_call(tool_calls, stop_reason)

        yield AIChunk(
            is_final=True,
            tool_calls=tool_calls,
            usage=_usage_dict(getattr(final, "usage", None)),
            stop_reason=stop_reason,
            provider_content=(
                ClaudeContent(tuple(_content_to_replay(list(final.content)))) if final else None
            ),
        )
