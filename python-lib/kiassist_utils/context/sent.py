"""Keeps what a chat sent before the same, so that nobody has to read it again.

A provider keeps what it has read for some minutes, from the start of a request
up to the first thing that is different.  The rest of that costs a fraction and
is quicker, and a local model works in the same way.  Two things would differ
with nearly every message:

* The system prompt, which comes first, has a summary of the project in it.  So
  a chat goes on with the prompt it has.  What is different in the project now
  goes with the user's message, see :func:`what_changed`.
* The history on disk leaves out the model's reasoning and the pictures of
  tools.  So messages are sent again exactly as they were.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ..ai.base import AIMessage, mark

#: No provider keeps what it has read for longer, so there is nothing to lose.
_KEPT_SECONDS = 60 * 60
_KEPT_CHATS = 4

_CHANGED = (
    "[KiAssist, not the user: the project is no longer as the summary in your instructions says. "
    "These lines are different now.]"
)
_RIGHT_AGAIN = (
    "[KiAssist, not the user: the summary of the project in your instructions is up to date. "
    "Earlier notes on how the project differs from it do not hold any more.]"
)

_HEADING = re.compile(r"#{1,6} ")
#: A net and its pins.
_LISTED = re.compile(r"- \*\*(.+?)\*\*: (.+)")


def _sections(prompt: str) -> Dict[str, List[str]]:
    """Return the lines under each heading.  A count at the end of a heading is left out."""
    sections: Dict[str, List[str]] = {}
    lines = sections.setdefault("", [])
    for line in prompt.splitlines():
        if _HEADING.match(line):
            lines = sections.setdefault(re.sub(r" \(\d+( [a-z]+)?\)$", "", line), [])
        elif line.strip() and line != "---":
            lines.append(line)
    return sections


def _differences(before: Sequence[str], after: Sequence[str]) -> List[str]:
    old, new = set(before), set(after)
    gone, come = [line for line in before if line not in new], [line for line in after if line not in old]
    # A net can have hundreds of pins, so only those that changed are named.
    nets = [{match[1]: match[2].split(", ") for line in lines if (match := _LISTED.fullmatch(line))} for lines in (gone, come)]
    both = [net for net in nets[1] if net in nets[0]]
    gone, come = [
        [line.strip() for line in lines if not ((match := _LISTED.fullmatch(line)) and match[1] in both)] for lines in (gone, come)
    ]
    said = [*(f"no longer: {line}" for line in gone), *(f"now: {line}" for line in come)]
    for net in both:
        was, is_ = nets[0][net], nets[1][net]
        if was[0].endswith(" pins") or is_[0].endswith(" pins"):
            # Of a large net the summary has the number and some of the pins, so one that is missing there can still be on it.
            said.append(f"{net}: now {is_[0] if is_[0].endswith(' pins') and is_[0] != was[0] else ', '.join(is_)}")
            continue
        parts = (("now with", [pin for pin in is_ if pin not in was]), ("now without", [pin for pin in was if pin not in is_]))
        said.append(f"{net}: " + "; ".join(f"{word} {', '.join(pins)}" for word, pins in parts if pins))
    return said


def what_changed(old: str, new: str) -> str:
    """Return what is different in a new system prompt, for the model.  Empty when nothing is."""
    if old == new:
        return ""
    before, after = _sections(old), _sections(new)
    text = _CHANGED
    for title in dict.fromkeys([*after, *before]):
        if lines := _differences(before.get(title, []), after.get(title, [])):
            text += "\n" + "\n".join([title, *lines] if title else lines)
    return "" if text == _CHANGED else text


def _notes(messages: Sequence[AIMessage]) -> List[str]:
    """Return the notes in *messages* since the summary was last up to date, that note included."""
    found: List[str] = []
    for message in messages:
        if message.role != "user":
            continue
        for start in (_CHANGED, _RIGHT_AGAIN):
            _, there, rest = message.content.rpartition(start)
            if there:
                found = [*found, start + rest] if start == _CHANGED else [start]
    return found


def last_note(messages: Sequence[AIMessage]) -> str:
    """Return the last that the model was told about the summary in its instructions."""
    return next(reversed(_notes(messages)), "")


@dataclass
class _Chat:
    system_prompt: str
    model: Tuple[str, str]
    messages: List[AIMessage]
    tokens: int
    used: float


class SentChats:
    """What the last chats sent.

    Args:
        clock: Returns the time in seconds.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._chats: Dict[str, _Chat] = {}
        self._lock = threading.Lock()

    def _of(self, session_id: str) -> Optional[_Chat]:
        with self._lock:
            chat = self._chats.get(session_id)
        return chat if chat and self._clock() - chat.used < _KEPT_SECONDS else None

    def system_prompt(self, session_id: str, now: str, messages: Sequence[AIMessage]) -> Tuple[str, str]:
        """Return the system prompt to send, and what to add to the user's message.

        Args:
            now:      The system prompt as it would be for a new chat.
            messages: The chat with the user's new message.
        """
        chat, notes = self._of(session_id), _notes(messages)
        prompt, changes = now, ""
        if chat is not None:
            changes = what_changed(chat.system_prompt, now)
            # Many notes are harder to follow than a new summary, and cost more in the end.
            if 2 * (sum(map(len, notes)) + len(changes)) <= len(chat.system_prompt):
                prompt = chat.system_prompt
            else:
                changes = ""
        told = notes[-1] if notes else ""
        note = changes or (_RIGHT_AGAIN if told else "")
        return prompt, "" if note == told else note

    def as_sent(
        self, session_id: str, model: Tuple[str, str], messages: List[AIMessage], context_window: int = 0,
    ) -> List[AIMessage]:
        """Return *messages*, those that *model* got before as it got them.

        That takes more room than what is on disk, so it ends when half of the
        context window is used.
        """
        chat = self._of(session_id)
        if chat is None or chat.model != model or 2 * chat.tokens > context_window > 0:
            return messages
        same = 0
        for sent, saved in zip(chat.messages, messages):
            if mark(sent) != mark(saved):
                break
            same += 1
        return [*chat.messages[:same], *messages[same:]]

    def keep(
        self, session_id: str, model: Tuple[str, str], system_prompt: str, messages: Sequence[AIMessage], tokens: int = 0,
    ) -> None:
        """Remember what was sent, with the reply.  *tokens* is the size of it all, if known."""
        with self._lock:
            self._chats.pop(session_id, None)
            self._chats[session_id] = _Chat(system_prompt, model, list(messages), tokens, self._clock())
            while len(self._chats) > _KEPT_CHATS:
                del self._chats[next(iter(self._chats))]
