"""Token counting and context-window management.

:class:`ContextWindowManager` knows how full the model's context window is and
summarises older messages when it gets close to the limit.

Every request carries the whole conversation again, so the size of the
conversation is the size of the *latest* request.  Adding requests up would
count the same messages over and over.

It also provides :meth:`~ContextWindowManager.fit_tool_result`, which shortens
large tool outputs to whole records; see
:mod:`kiassist_utils.context.tool_results`.

Example::

    from kiassist_utils.context.tokens import ContextWindowManager
    from kiassist_utils.ai.base import AIMessage

    manager = ContextWindowManager(
        context_window=128_000,
        summarize_threshold=0.8,
        result_max_chars=4_000,
        protected_tail=5,
    )

    # After each AI response, record reported usage:
    manager.track_usage({"input_tokens": 512, "output_tokens": 128})

    # Before each request, check and potentially summarise:
    messages = manager.maybe_summarize(messages, provider)
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any, Dict, List, Optional

from ..ai.base import AIMessage, AIProvider, AIResponse
from .tool_results import ToolResultPager

logger = logging.getLogger(__name__)

# Bounds for the largest tool result, in characters.  In between, a result may
# use about 3 % of the window (an eighth of its token count, in characters).
_MIN_RESULT_CHARS = 4_000
_MAX_RESULT_CHARS = 16_000

_SUMMARY_PROMPT = (
    "Below is the earlier part of a conversation between a user and an "
    "electronics design assistant working in KiCad. Write a summary that will "
    "replace it, so that the assistant can carry on without it. Keep: what the "
    "user asked for and any limits they set, decisions and the reasons for "
    "them, exact names and values (reference designators, part numbers, nets, "
    "file paths), what was changed and checked, and what is still open. "
    "Write only the summary."
)
_SUMMARY_HEADER = "[Summary of the earlier conversation, which is no longer shown]"


def usage_to_tokens(usage: Dict[str, int]) -> int:
    """Derive a single token count from a provider usage dict.

    Handles all three naming schemes used by supported providers:

    * ``total_tokens`` (preferred explicit total)
    * ``input_tokens`` / ``output_tokens`` (Anthropic / Gemini)
    * ``prompt_tokens`` / ``completion_tokens`` (OpenAI)

    When multiple schemes are present (but no explicit ``total_tokens``), the
    maximum candidate total is returned to avoid double-counting.

    Args:
        usage: Provider-reported usage dict from :attr:`AIResponse.usage`.

    Returns:
        Best-effort total token count.
    """
    if "total_tokens" in usage:
        return int(usage["total_tokens"])
    candidates: List[int] = []
    if "input_tokens" in usage or "output_tokens" in usage:
        candidates.append(
            int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
        )
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        candidates.append(
            int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))
        )
    return max(candidates, default=0)


class ContextWindowManager:
    """Tracks token usage and keeps conversations within the model's context window.

    Args:
        context_window:      Maximum tokens the model can process in total.
                             Obtained from :meth:`AIProvider.get_context_window`.
        summarize_threshold: Fraction of *context_window* at which
                             summarisation is triggered (default 0.8 = 80 %).
        result_max_chars:    Largest tool result, in characters, that is
                             shown in full.  Defaults to 4 000.
        protected_tail:      Number of most-recent messages that are never
                             included in the summarisation prompt (they are
                             appended after the summary).  Defaults to 5.
    """

    def __init__(
        self,
        context_window: int,
        summarize_threshold: float = 0.8,
        result_max_chars: int = 4_000,
        protected_tail: int = 5,
    ) -> None:
        if context_window <= 0:
            raise ValueError("context_window must be positive")
        if not 0.0 < summarize_threshold <= 1.0:
            raise ValueError("summarize_threshold must be in (0, 1]")
        if result_max_chars <= 0:
            raise ValueError("result_max_chars must be positive")
        if protected_tail < 0:
            raise ValueError("protected_tail must be >= 0")

        self._context_window = context_window
        self._summarize_threshold = summarize_threshold
        self._protected_tail = protected_tail
        self._current_tokens: int = 0
        self.pager = ToolResultPager(result_max_chars)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def from_provider(
        cls,
        provider: AIProvider,
        summarize_threshold: float = 0.8,
        result_max_chars: Optional[int] = None,
        protected_tail: int = 5,
    ) -> "ContextWindowManager":
        """Construct a manager sized to *provider*'s context window.

        Args:
            provider: An :class:`~kiassist_utils.ai.base.AIProvider` instance.
            summarize_threshold: See :class:`ContextWindowManager`.
            result_max_chars:    See :class:`ContextWindowManager`.  By default
                                 it grows with the context window.
            protected_tail:      See :class:`ContextWindowManager`.

        Returns:
            A configured :class:`ContextWindowManager`.
        """
        window = provider.get_context_window()
        if result_max_chars is None:
            result_max_chars = min(_MAX_RESULT_CHARS, max(_MIN_RESULT_CHARS, window // 8))
        return cls(
            context_window=window,
            summarize_threshold=summarize_threshold,
            result_max_chars=result_max_chars,
            protected_tail=protected_tail,
        )

    @property
    def current_tokens(self) -> int:
        """Size of the conversation as of the latest request."""
        return self._current_tokens

    @property
    def context_window(self) -> int:
        """Model's maximum context size in tokens."""
        return self._context_window

    @property
    def summarize_threshold(self) -> float:
        """Fraction of the context window at which auto-summary fires."""
        return self._summarize_threshold

    def track_usage(self, usage: Dict[str, int]) -> None:
        """Record the token usage the provider reported for the latest request.

        The *usage* dict may contain any of the provider-specific keys such as
        ``input_tokens``, ``output_tokens``, ``total_tokens``, ``prompt_tokens``,
        ``completion_tokens``, etc.  Its total replaces the previous one: the
        prompt already holds the whole conversation, and the reply becomes part
        of the next prompt.  A dict without any count is ignored.

        Args:
            usage: Token-usage dict from :attr:`AIResponse.usage`.
        """
        tokens = usage_to_tokens(usage)
        if tokens:
            self._current_tokens = tokens

    def reset(self) -> None:
        """Forget the last known size, e.g. when another conversation starts."""
        self._current_tokens = 0

    def is_near_limit(self) -> bool:
        """Return ``True`` if the conversation has reached the summarise threshold."""
        return self._current_tokens >= self._context_window * self._summarize_threshold

    def fit_tool_result(self, result: Any) -> str:
        """Return *result* as text, shortened to whole records when too large.

        Args:
            result: The tool's return value, or its text.
        """
        return self.pager.fit(result)

    def maybe_summarize(
        self,
        messages: List[AIMessage],
        provider: AIProvider,
    ) -> List[AIMessage]:
        """Summarise the conversation if it is close to the context limit.

        When :meth:`is_near_limit` returns ``True``, the messages older than
        ``protected_tail`` are replaced with a summary.  The new history starts
        with a user message, as providers require, and a tool call always stays
        together with its results.

        This waits for the provider; call it off the event loop.

        Args:
            messages: Current conversation history.
            provider: AI provider used to generate the summary.

        Returns:
            Updated message list (either the original or summarised version).
        """
        if not self.is_near_limit():
            return messages

        split = max(len(messages) - self._protected_tail, 0)
        while split > 0 and split < len(messages) and messages[split].role == "tool":
            split -= 1  # keep the call that these results answer
        head, tail = messages[:split], messages[split:]
        if not head:
            # Nothing to summarise — conversation is very short
            return messages

        logger.info(
            "Context window at %.0f%% (%d / %d tokens). Summarising %d messages.",
            100 * self._current_tokens / self._context_window,
            self._current_tokens,
            self._context_window,
            len(head),
        )

        # The old messages are sent as text rather than as turns: providers
        # reject tool calls in the history when no tools are offered.
        request = AIMessage(
            role="user",
            content=f"{_SUMMARY_PROMPT}\n\n<conversation>\n{_transcript(head)}\n</conversation>",
        )
        try:
            response: AIResponse = provider.chat([request])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Summarisation failed: %s — keeping original messages.", exc)
            return messages
        if not response.content.strip():
            logger.warning("Summarisation returned nothing — keeping original messages.")
            return messages

        self.reset()
        summary = f"{_SUMMARY_HEADER}\n{response.content.strip()}"
        # Reasoning kept by the provider refers to the messages just removed.
        rest = [replace(m, provider_content=None) if m.provider_content else m for m in tail]
        if rest and rest[0].role == "user":
            # Two user messages in a row are rejected by some local models.
            first = replace(rest[0], content=f"{summary}\n\n[Next message]\n{rest[0].content}")
            return [first] + rest[1:]
        return [AIMessage(role="user", content=summary)] + rest


def _transcript(messages: List[AIMessage]) -> str:
    """Write *messages* out as plain text for the summary request."""
    lines: List[str] = []
    for msg in messages:
        if msg.content:
            lines.append(f"{msg.role.upper()}: {msg.content}")
        for call in msg.tool_calls:
            arguments = json.dumps(call.arguments, ensure_ascii=False, default=str)
            lines.append(f"TOOL CALL {call.name}: {arguments}")
        for result in msg.tool_results:
            lines.append(f"TOOL {'ERROR' if result.is_error else 'RESULT'}: {result.content}")
    return "\n\n".join(lines)
