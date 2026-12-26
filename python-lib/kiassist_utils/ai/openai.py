"""OpenAI's models, through the Responses API.

The Responses API and not Chat Completions, because the current models take
tools only here (GPT-6 Luna without reasoning aside).  Nothing is stored at
OpenAI: every request brings the whole conversation, and the model's reasoning
comes back encrypted and goes along with the results of its tools.

The ``openai`` package is an optional dependency.  Making a provider without it
raises :class:`ImportError` with a helpful message.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Tuple

from .base import (
    AIChunk,
    AIImage,
    AIMessage,
    AIProvider,
    AIProviderError,
    AIResponse,
    AIToolCall,
    ToolSchema,
    WEB_SEARCH_PROMPT,
    WebAnswer,
    parse_tool_arguments,
)
from .chat_completions import _OPENAI_AVAILABLE, _openai

_DEFAULT_MODEL = "gpt-6.2-sol"

#: Models that older versions of KiAssist offered, and that OpenAI has shut
#: down or shuts down on 2027-01-14.  Each becomes the current model that costs
#: about the same.  See https://developers.openai.com/api/docs/deprecations
_MODEL_MAP: Dict[str, str] = {
    "gpt-4o": "gpt-6.2-sol",
    "gpt-4o-mini": "gpt-6-luna",
    "o3": "gpt-6.2-sol",
    "o3-mini": "gpt-6-luna",
    "o1": "gpt-6.2-sol",
}

#: Context window and longest reply by the beginning of a model's name.
_LIMITS: Tuple[Tuple[str, int, int], ...] = (
    (r"gpt-(5\.6|6)", 1_050_000, 128_000),
    (r"gpt-5", 400_000, 128_000),
    (r"gpt-4\.1", 1_000_000, 32_768),
    (r"o\d", 200_000, 100_000),
)
_UNKNOWN_LIMITS = (128_000, 16_384)


def resolve_model(model: str) -> str:
    """Return the current model for one that is gone; other names pass through."""
    return _MODEL_MAP.get(model, model)


@dataclass(frozen=True)
class OpenAIContent:
    """A turn of the model as OpenAI sent it, to go back unchanged."""

    items: Tuple[Dict[str, Any], ...]


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


def _mcp_schema_to_openai(tool: ToolSchema) -> Dict[str, Any]:
    return {
        "type": "function",
        "name": tool["name"],
        "description": tool.get("description", ""),
        "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
        # Otherwise OpenAI makes every argument required.
        "strict": False,
    }


def _content(text: str, images: Sequence[AIImage]) -> Any:
    if not images:
        return text
    return [
        *([{"type": "input_text", "text": text}] if text else []),
        *({"type": "input_image", "image_url": image.data_url, "detail": "auto"} for image in images),
    ]


def _messages_to_openai(messages: Sequence[AIMessage]) -> List[Dict[str, Any]]:
    """Convert messages to the items of a request."""
    items: List[Dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            items.append({"role": "developer", "content": message.content})
        elif message.role == "user":
            items.append({"role": "user", "content": _content(message.content, message.images)})
        elif message.role == "assistant":
            if isinstance(message.provider_content, OpenAIContent):
                items += message.provider_content.items
                continue
            if message.content:
                items.append({"role": "assistant", "content": message.content})
            items += [
                {"type": "function_call", "call_id": call.id, "name": call.name, "arguments": json.dumps(call.arguments)}
                for call in message.tool_calls
            ]
        elif message.role == "tool":
            items += [
                {"type": "function_call_output", "call_id": result.tool_call_id, "output": _content(result.content, result.images)}
                for result in message.tool_results
            ]
    return items


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------


def _read_reply(response: Any) -> AIResponse:
    """Convert a finished response.

    Raises:
        AIProviderError: OpenAI could not finish it.
    """
    if response.status == "failed":
        raise AIProviderError(f"OpenAI: {getattr(response.error, 'message', '') or 'the reply failed. Try again.'}")
    texts: List[str] = []
    calls: List[AIToolCall] = []
    for item in response.output:
        if item.type == "message":
            texts += [part.text if part.type == "output_text" else part.refusal for part in item.content]
        elif item.type == "function_call":
            arguments, problem = parse_tool_arguments(item.arguments)
            calls.append(AIToolCall(id=item.call_id, name=item.name, arguments=arguments, parse_error=problem))
    reason = getattr(response.incomplete_details, "reason", "") if response.status == "incomplete" else ""
    usage: Dict[str, int] = {}
    if response.usage:
        usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
        if cached := response.usage.input_tokens_details.cached_tokens:
            usage["cache_read_tokens"] = cached  # already part of the input
    return AIResponse(
        content="".join(texts), tool_calls=calls, usage=usage,
        stop_reason="max_tokens" if reason == "max_output_tokens" else reason,
        provider_content=OpenAIContent(tuple(
            {key: value for key, value in item.to_dict(mode="json").items() if value is not None}
            for item in response.output
        )),
    )


# ---------------------------------------------------------------------------
# Provider class
# ---------------------------------------------------------------------------


class OpenAIProvider(AIProvider):
    """A model of OpenAI.

    Args:
        api_key: OpenAI API key.
        model:   Full model ID.

    Raises:
        ImportError: If the ``openai`` package is not installed.
    """

    def __init__(self, api_key: str, model: str = _DEFAULT_MODEL) -> None:
        # Both conditions must be true: flag not set AND stub not patched.
        # The `and` allows tests to bypass this guard by patching _openai.OpenAI.
        if not _OPENAI_AVAILABLE and _openai.OpenAI is None:
            raise ImportError(
                "The 'openai' package is required for OpenAIProvider. Install it with: pip install 'kiassist-utils[ai]'"
            )
        self._model_shortcut = model
        self._model_name = resolve_model(model)
        self._client = _openai.OpenAI(api_key=api_key)
        self._async_client = _openai.AsyncOpenAI(api_key=api_key)

    # ------------------------------------------------------------------
    # AIProvider interface
    # ------------------------------------------------------------------

    def _limits(self) -> Tuple[int, int]:
        return next((limits for name, *limits in _LIMITS if re.match(name, self._model_name)), _UNKNOWN_LIMITS)

    def get_context_window(self) -> int:
        return self._limits()[0]

    def get_max_output_tokens(self) -> int:
        return self._limits()[1]

    def supports_images(self) -> bool:
        return self._model_name not in ("gpt-3.5-turbo", "gpt-4")

    def supports_tool_calling(self) -> bool:
        return True

    def _request(
        self, messages: Sequence[AIMessage], tools: Optional[Sequence[ToolSchema]], system_prompt: Optional[str],
    ) -> Dict[str, Any]:
        request: Dict[str, Any] = {"model": self._model_name, "input": _messages_to_openai(messages), "store": False}
        if system_prompt:
            request["instructions"] = system_prompt
        if tools:
            request["tools"] = [_mcp_schema_to_openai(tool) for tool in tools]
        return request

    def chat(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AIResponse:
        """Send messages and return the whole reply.

        Raises:
            AIProviderError: On errors of the API.
        """
        try:
            response = self._client.responses.create(**self._request(messages, tools, system_prompt))
        except Exception as exc:
            raise AIProviderError(f"OpenAI: {exc}") from exc
        return _read_reply(response)

    async def chat_stream(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[AIChunk]:
        """Send messages and yield the reply as it comes; the last chunk has ``is_final=True``.

        Raises:
            AIProviderError: On errors of the API.
        """
        response: Any = None
        try:
            async with await self._async_client.responses.create(
                **self._request(messages, tools, system_prompt), stream=True,
            ) as stream:
                async for event in stream:
                    if event.type in ("response.output_text.delta", "response.refusal.delta"):
                        yield AIChunk(text=event.delta)
                    elif event.type in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                        yield AIChunk(thinking=event.delta)
                    elif event.type == "response.output_item.added" and event.item.type == "function_call":
                        yield AIChunk(calling=event.item.name)
                    elif event.type == "response.function_call_arguments.delta":
                        yield AIChunk(arguments=event.delta)
                    elif event.type in ("response.completed", "response.incomplete", "response.failed"):
                        response = event.response
                    elif event.type == "error":
                        raise AIProviderError(f"OpenAI: {event.message}")
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(f"OpenAI: {exc}") from exc
        if response is None:
            raise AIProviderError("OpenAI: the connection ended before the reply was finished. Try again.")
        reply = _read_reply(response)
        yield AIChunk(
            is_final=True, tool_calls=reply.tool_calls, usage=reply.usage, stop_reason=reply.stop_reason,
            provider_content=reply.provider_content,
        )

    def search_web(self, query: str) -> Optional[WebAnswer]:
        request = self._request([AIMessage("user", query)], None, WEB_SEARCH_PROMPT)
        try:
            response = self._client.responses.create(**request, tools=[{"type": "web_search"}])
        except Exception as exc:
            raise AIProviderError(f"OpenAI: {exc}") from exc
        reply = _read_reply(response)
        cited = [
            note for item in response.output if item.type == "message" for part in item.content
            for note in getattr(part, "annotations", None) or [] if note.type == "url_citation"
        ]
        return WebAnswer(reply.content, [{"title": note.title, "url": note.url} for note in cited], reply.usage)
