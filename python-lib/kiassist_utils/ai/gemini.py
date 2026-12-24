"""Google Gemini AI provider implementation.

Implements :class:`~kiassist_utils.ai.base.AIProvider` using the
``google-genai`` SDK (``google.genai``).  The provider supports:

* Multi-turn conversations via the native ``chat`` session API.
* MCP tool schemas converted to Gemini ``FunctionDeclaration`` objects.
* Synchronous and streaming response modes.

``model`` is a full model ID, or a shortcut that an older KiAssist saved.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Tuple

from google import genai
from google.genai import errors, types

from .base import (
    AIChunk,
    AIImage,
    AIMessage,
    AIProvider,
    AIResponse,
    AIToolCall,
    ToolSchema,
    WEB_SEARCH_PROMPT,
    WebAnswer,
)

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

_DEFAULT_MODEL = "gemini-helium"

#: Names that older versions of KiAssist saved, and models that Google has shut
#: down with what it names in their place.
#: See https://ai.google.dev/gemini-api/docs/deprecations
_MODEL_MAP: Dict[str, str] = {
    "3.1-pro": "gemini-3.1-pro-preview",
    "3-flash": "gemini-3-flash-preview",
    "3.1-flash-lite": "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite-preview": "gemini-3.5-flash-lite",
    "2.5-pro": "gemini-3.8-flash",
    "gemini-2.5-pro": "gemini-3.8-flash",
    "2.5-flash": "gemini-3.5-flash-lite",
    "gemini-2.5-flash": "gemini-3.5-flash-lite",
    "2.5-flash-lite": "gemini-2.5-flash-lite",
}

#: The same for every current model.
_CONTEXT_WINDOW = 1_048_576
_MAX_OUTPUT_TOKENS = 65_536


def resolve_model(model: str) -> str:
    """Return the full model ID for a saved name; other names pass through."""
    return _MODEL_MAP.get(model, model)


# ---------------------------------------------------------------------------
# Schema conversion helpers
# ---------------------------------------------------------------------------


def _mcp_schema_to_gemini(tool: ToolSchema) -> types.Tool:
    """Convert an MCP tool schema to a Gemini tool.

    The schema goes as it is: Gemini reads JSON Schema, and every conversion
    loses something, such as the type of an optional list or the allowed words.
    """
    return types.Tool(function_declarations=[types.FunctionDeclaration(
        name=tool["name"],
        description=tool.get("description", ""),
        parameters_json_schema=tool.get("inputSchema") or {"type": "object", "properties": {}},
    )])


@dataclass(frozen=True)
class GeminiContent:
    """A turn of the model as Gemini sent it, to go back unchanged.

    Its parts carry signatures of the model's reasoning.  Without them Gemini 3
    and newer refuse the request that brings the results of a tool.
    """

    parts: Tuple[types.Part, ...]


#: Google's stand-in for the signature of a call that has none, because another
#: model made it or because the history around it was shortened.
#: See https://ai.google.dev/gemini-api/docs/generate-content/thought-signatures
_NO_SIGNATURE = b"skip_thought_signature_validator"


def _messages_to_gemini(messages: List[AIMessage], model: str = "") -> List[types.Content]:
    """Convert messages to Gemini ``Content`` objects.

    ``system`` messages are left out; they go in ``system_instruction``.
    """
    names = {call.id: call.name for message in messages for call in message.tool_calls}
    signed = not model.startswith("gemini-2")
    own_ids = set()  # ids that Gemini gave itself, and wants to see again
    contents: List[types.Content] = []
    for message in messages:
        if message.role == "user":
            parts = [_image_part(image) for image in message.images]
            if message.content:
                parts.append(types.Part(text=message.content))
            role = "user"
        elif message.role == "assistant":
            role = "model"
            if isinstance(message.provider_content, GeminiContent):
                parts = list(message.provider_content.parts)
                own_ids.update(part.function_call.id for part in parts if part.function_call and part.function_call.id)
            else:
                parts = [types.Part(text=message.content)] if message.content else []
                parts += [
                    types.Part(
                        function_call=types.FunctionCall(name=call.name, args=call.arguments),
                        # Only the first of several calls has one.
                        thought_signature=_NO_SIGNATURE if signed and number == 0 else None,
                    )
                    for number, call in enumerate(message.tool_calls)
                ]
        elif message.role == "tool":
            role = "user"
            parts = [
                types.Part(function_response=types.FunctionResponse(
                    id=result.tool_call_id if result.tool_call_id in own_ids else None,
                    name=names.get(result.tool_call_id, result.tool_call_id),
                    response={"content": result.content, "is_error": result.is_error},
                ))
                for result in message.tool_results
            ]
            # Nothing may stand between the results of calls that were made together.
            parts += [_image_part(image) for result in message.tool_results for image in result.images]
        else:
            continue
        if parts:
            contents.append(types.Content(role=role, parts=parts))
    return contents


def _image_part(image: AIImage) -> types.Part:
    return types.Part(inline_data=types.Blob(data=image.data, mime_type=image.media_type))


def _parts_of(response: Any) -> List[Any]:
    try:
        return list(response.candidates[0].content.parts or [])
    except (AttributeError, IndexError, TypeError):
        return []


def _extract_tool_calls(parts: Sequence[Any]) -> List[AIToolCall]:
    """Return the tool calls in *parts*.  A call without an id gets one, so that two calls of a tool can be told apart."""
    calls = []
    for part in parts:
        if call := part.function_call:
            own_id = call.id if isinstance(call.id, str) else ""
            calls.append(AIToolCall(
                id=own_id or f"{call.name}_{uuid.uuid4().hex[:8]}", name=call.name, arguments=dict(call.args or {}),
            ))
    return calls


def _text_of(parts: Sequence[Any], thoughts: bool = False) -> str:
    """Return the text of the answer in *parts*, or with *thoughts* that of the reasoning."""
    return "".join(
        part.text for part in parts if isinstance(part.text, str) and (part.thought is True) == thoughts
    )


def _to_replay(parts: Sequence[Any]) -> Optional[GeminiContent]:
    """Return a turn to send back, with the text that was streamed in pieces put together."""
    kept: List[types.Part] = []
    for part in parts:
        if not isinstance(part, types.Part):
            return None
        plain = part.text is not None and not part.function_call and not part.thought_signature
        if plain and not part.text:
            continue
        last = kept[-1] if kept else None
        if plain and last and last.text and not last.thought_signature and bool(last.thought) == bool(part.thought):
            kept[-1] = types.Part(text=last.text + part.text, thought=part.thought)
        else:
            kept.append(part)
    return GeminiContent(tuple(kept)) if kept else None


def _usage_of(response: Any) -> Dict[str, int]:
    meta = getattr(response, "usage_metadata", None)
    if not meta:
        return {}

    def count(name: str) -> int:
        value = getattr(meta, name, 0)
        return value if isinstance(value, int) else 0

    usage = {
        "input_tokens": count("prompt_token_count"),
        "output_tokens": count("candidates_token_count") + count("thoughts_token_count"),
    }
    if cached := count("cached_content_token_count"):
        usage["cache_read_tokens"] = cached  # already part of the input
    return usage


def _stop_reason(response: Any) -> str:
    try:
        reason = response.candidates[0].finish_reason
    except (AttributeError, IndexError, TypeError):
        return ""
    return "max_tokens" if reason == types.FinishReason.MAX_TOKENS else ""


# ---------------------------------------------------------------------------
# Provider class
# ---------------------------------------------------------------------------


class GeminiProvider(AIProvider):
    """Gemini AI provider.

    Args:
        api_key: Google Gemini API key.
        model:   Full model ID, such as ``"gemini-helium"``.
    """

    def __init__(self, api_key: str, model: str = _DEFAULT_MODEL) -> None:
        self._api_key = api_key
        self._model_shortcut = model
        self._model_name = resolve_model(model)
        self._client = genai.Client(api_key=api_key)

    # ------------------------------------------------------------------
    # AIProvider interface
    # ------------------------------------------------------------------

    def get_context_window(self) -> int:
        return _CONTEXT_WINDOW

    def get_max_output_tokens(self) -> int:
        return _MAX_OUTPUT_TOKENS

    def supports_images(self) -> bool:
        return True

    def supports_tool_calling(self) -> bool:
        return True

    def chat(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AIResponse:
        """Send messages to Gemini and return an :class:`AIResponse`.

        Args:
            messages:      Conversation history.
            tools:         Optional MCP tool schemas.
            system_prompt: Optional system instruction override.

        Returns:
            :class:`AIResponse` with either text content or tool calls.

        Raises:
            Exception: On Gemini API errors.
        """
        contents = _messages_to_gemini(messages, self._model_name)

        # Build config
        config_kwargs: Dict[str, Any] = {}
        if system_prompt:
            config_kwargs["system_instruction"] = system_prompt
        if tools:
            config_kwargs["tools"] = [
                _mcp_schema_to_gemini(t) for t in tools
            ]

        config = types.GenerateContentConfig(**config_kwargs) if config_kwargs else None

        max_retries = 3
        retry_delay = 2.0

        for attempt in range(max_retries):
            try:
                if config is not None:
                    response = self._client.models.generate_content(
                        model=self._model_name,
                        contents=contents,
                        config=config,
                    )
                else:
                    response = self._client.models.generate_content(
                        model=self._model_name,
                        contents=contents,
                    )
                break  # Success
            except errors.APIError as exc:
                status = getattr(exc, "code", None) or getattr(exc, "status", None)
                retryable = status in (429, 503) or "503" in str(exc) or "429" in str(exc) or "UNAVAILABLE" in str(exc)
                if retryable and attempt < max_retries - 1:
                    time.sleep(retry_delay * (2 ** attempt))
                    continue
                raise Exception(f"Gemini API error: {exc}") from exc

        parts = _parts_of(response)
        return AIResponse(
            content=_text_of(parts), tool_calls=_extract_tool_calls(parts), usage=_usage_of(response),
            stop_reason=_stop_reason(response), provider_content=_to_replay(parts),
        )

    async def chat_stream(
        self,
        messages: List[AIMessage],
        tools: Optional[List[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[AIChunk]:
        """Stream a Gemini response token-by-token using the native async API.

        Uses ``client.aio.models.generate_content_stream()`` so iteration
        is non-blocking and does not stall the event loop.

        Args:
            messages:      Conversation history.
            tools:         Optional MCP tool schemas.
            system_prompt: Optional system instruction override.

        Yields:
            :class:`AIChunk` instances; the final chunk has ``is_final=True``.

        Raises:
            Exception: On Gemini API errors (both during setup and streaming).
        """
        contents = _messages_to_gemini(messages, self._model_name)

        config_kwargs: Dict[str, Any] = {}
        if system_prompt:
            config_kwargs["system_instruction"] = system_prompt
        if tools:
            config_kwargs["tools"] = [
                _mcp_schema_to_gemini(t) for t in tools
            ]

        config = types.GenerateContentConfig(**config_kwargs) if config_kwargs else None

        parts: List[Any] = []
        usage: Dict[str, int] = {}
        stop_reason = ""
        max_retries = 3
        retry_delay = 2.0  # seconds

        for attempt in range(max_retries):
            try:
                stream_kwargs: Dict[str, Any] = {
                    "model": self._model_name,
                    "contents": contents,
                }
                if config is not None:
                    stream_kwargs["config"] = config

                async for chunk in await self._client.aio.models.generate_content_stream(
                    **stream_kwargs
                ):
                    new = _parts_of(chunk)
                    parts += new
                    usage = _usage_of(chunk) or usage
                    stop_reason = _stop_reason(chunk) or stop_reason
                    yield AIChunk(text=_text_of(new), thinking=_text_of(new, thoughts=True))
                break  # Success — exit retry loop
            except errors.APIError as exc:
                status = getattr(exc, "code", None) or getattr(exc, "status", None)
                retryable = status in (429, 503) or "503" in str(exc) or "429" in str(exc) or "UNAVAILABLE" in str(exc)
                # What the user has read already must not come a second time.
                if retryable and attempt < max_retries - 1 and not parts:
                    await asyncio.sleep(retry_delay * (2 ** attempt))
                    continue
                raise Exception(f"Gemini API error: {exc}") from exc

        # Emit final sentinel
        yield AIChunk(
            text="",
            is_final=True,
            tool_calls=_extract_tool_calls(parts),
            usage=usage,
            stop_reason=stop_reason,
            provider_content=_to_replay(parts),
        )

    # ------------------------------------------------------------------
    # Google Search grounding
    # ------------------------------------------------------------------

    def search_web(self, query: str) -> Optional[WebAnswer]:
        found = self.search_grounded_query(query, WEB_SEARCH_PROMPT)
        return WebAnswer(found["response_text"], found["search_results"], found["usage"])

    def search_grounded_query(
        self,
        query: str,
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send *query* to Gemini with native Google Search grounding enabled.

        This uses ``types.Tool(google_search=types.GoogleSearch())`` to let
        Gemini automatically search Google and ground its response in live web
        results.  No external HTTP requests are made by this library – the
        search is handled natively by the Gemini API.

        Args:
            query:         The question or request to answer with web context.
            system_prompt: Optional system instruction override.

        Returns:
            Dictionary with:
            * ``response_text`` – The AI-synthesized answer.
            * ``search_results`` – List of ``{title, url}`` dicts extracted
              from ``groundingMetadata.groundingChunks``.
            * ``usage`` – Token usage dict.

        Raises:
            Exception: On Gemini API errors.
        """
        grounding_tool = types.Tool(google_search=types.GoogleSearch())
        config_kwargs: Dict[str, Any] = {"tools": [grounding_tool]}
        if system_prompt:
            config_kwargs["system_instruction"] = system_prompt
        config = types.GenerateContentConfig(**config_kwargs)

        max_retries = 3
        retry_delay = 2.0

        for attempt in range(max_retries):
            try:
                response = self._client.models.generate_content(
                    model=self._model_name,
                    contents=query,
                    config=config,
                )
                break
            except errors.APIError as exc:
                status = getattr(exc, "code", None) or getattr(exc, "status", None)
                retryable = (
                    status in (429, 503)
                    or "503" in str(exc)
                    or "429" in str(exc)
                    or "UNAVAILABLE" in str(exc)
                )
                if retryable and attempt < max_retries - 1:
                    time.sleep(retry_delay * (2 ** attempt))
                    continue
                raise Exception(f"Gemini API error: {exc}") from exc

        try:
            response_text = response.text or ""
        except (ValueError, AttributeError):
            response_text = ""

        # Extract grounding sources from groundingMetadata
        search_results: List[Dict[str, str]] = []
        try:
            metadata = response.candidates[0].grounding_metadata
            if metadata and hasattr(metadata, "grounding_chunks"):
                for chunk in metadata.grounding_chunks:
                    if hasattr(chunk, "web") and chunk.web:
                        entry: Dict[str, str] = {}
                        if getattr(chunk.web, "title", None):
                            entry["title"] = chunk.web.title
                        if getattr(chunk.web, "uri", None):
                            entry["url"] = chunk.web.uri
                        if entry.get("title") or entry.get("url"):
                            search_results.append(entry)
        except (AttributeError, IndexError, TypeError):
            pass

        return {
            "response_text": response_text,
            "search_results": search_results,
            "usage": _usage_of(response),
        }

    # ------------------------------------------------------------------
    # Legacy compatibility helpers (used by existing main.py code)
    # ------------------------------------------------------------------

    def send_message(self, message: str, model: Optional[str] = None) -> str:
        """Simple single-turn helper for backward compatibility.

        Args:
            message: User message text.
            model:   Optional model shortcut to override the instance model.

        Returns:
            Response text.
        """
        if model is not None and model != self._model_shortcut:
            provider = GeminiProvider(self._api_key, model)
            return provider.send_message(message)

        response = self.chat([AIMessage(role="user", content=message)])
        return response.content

    def send_message_stream(self, message: str, model: Optional[str] = None):
        """Simple single-turn streaming helper for backward compatibility.

        Yields text chunks synchronously.

        Args:
            message: User message text.
            model:   Optional model shortcut to override the instance model.
        """
        import asyncio

        if model is not None and model != self._model_shortcut:
            provider = GeminiProvider(self._api_key, model)
            yield from provider.send_message_stream(message)
            return

        async def _collect():
            chunks = []
            async for chunk in self.chat_stream(
                [AIMessage(role="user", content=message)]
            ):
                chunks.append(chunk)
            return chunks

        loop = asyncio.new_event_loop()
        try:
            chunks = loop.run_until_complete(_collect())
        finally:
            loop.close()

        for chunk in chunks:
            if chunk.text:
                yield chunk.text
