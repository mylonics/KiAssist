"""One reply of the model: its text, its tool calls and what it waits for.

The user can add to the task while the model works.  Such a correction reaches
the model with the next tool results, so nothing that was done is lost.

A run publishes an event for everything that happens to it.  A window can
start from :meth:`Run.snapshot` and follow the events from there.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional

from .events import EventHub

#: Reasoning beyond this is not kept.
MAX_THINKING_CHARS = 64 * 1024
#: Characters of a tool's answer that a window gets.
SUMMARY_CHARS = 200


def _labels(correction: Mapping[str, Any]) -> List[str]:
    return [one["label"] for one in correction.get("added") or []]


class Run:
    """The state of one reply.  Safe to use from several threads."""

    def __init__(self, events: EventHub, provider: str, model: str, user_text: str = "") -> None:
        self._events = events
        self.stream_id = uuid.uuid4().hex
        self.session_id = ""
        self.provider = provider
        self.model = model
        self.user_text = user_text
        #: What was selected in KiCad, in a few words.
        self.selection = ""
        #: History entry from which on this run replaced everything.
        self.replaces: Optional[str] = None
        #: Set to stop the reply.
        self.cancel = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.text = ""
        self.thinking = ""
        #: Text, tool calls and corrections in the order they came.
        self.parts: List[Dict[str, Any]] = []
        self.tool_history: List[Dict[str, Any]] = []
        #: When each of them began.
        self._tool_began: List[float] = []
        self.activity: Optional[str] = None
        self.approval: Optional[Dict[str, Any]] = None
        #: Questions of the model that wait for :meth:`answer`.
        self.question: Optional[Dict[str, Any]] = None
        #: The plan of the chat, see :mod:`.chat_tools`.
        self.plan: Optional[Dict[str, Any]] = None
        #: What the user added and the model has not got yet.
        self._corrections: List[Dict[str, Any]] = []
        self._closed = False
        self.usage: Dict[str, int] = {}
        self.context_window = 0
        self.log_id: Optional[str] = None
        self.user_entry_id: Optional[str] = None
        self.assistant_entry_id: Optional[str] = None
        self.error: Optional[str] = None
        #: When the limit that stopped the reply is over, in seconds since 1970.
        self.resets_at: Optional[float] = None
        self.cancelled = False
        #: It was stopped for something else, so nothing that waits for its end is sent.
        self.followed = False
        self.done = False
        #: Pictures the user sent, as ``data:`` URLs.
        self.images: List[str] = []
        #: What else was sent with the message, by its label.
        self.added: List[str] = []
        #: The model can look at pictures.
        self.sees = False
        #: The chat as the model has it.  It grows with every step.
        self.sent: List[Any] = []
        #: What the model got besides the chat: its instructions and its tools.
        self.instructions: Optional[str] = None
        self.tools: Optional[List[Any]] = None
        #: It answers a question beside another reply, and only reads.
        self.side = False
        #: The search that the model's provider has for the web.
        self.search_web: Optional[Callable[[str], Any]] = None
        #: Drafts that were placed, by their ids.
        self.placed: List[str] = []
        #: The last draft for each design that is meant to be placed, but was neither placed nor declined yet.
        self.waiting: Dict[str, str] = {}
        #: The model works on a plan in this reply, and was reminded of open ends.
        self.plan_used = False
        self.reminded = False
        self._in_thinking = False
        self._activity_since = 0.0
        self._answer: Any = None
        self._answered = threading.Event()
        self._began = time.monotonic()
        self._ended: Optional[float] = None
        #: Since when it waits for the user, and how long it did before.
        self._asked_at: Optional[float] = None
        self._waited = 0.0

    # ------------------------------------------------------------ watching

    def snapshot(self) -> Dict[str, Any]:
        """Everything a window needs to show this run."""
        with self._events.lock:
            return {
                "stream_id": self.stream_id,
                "session_id": self.session_id,
                "side": self.side,
                "provider": self.provider,
                "model": self.model,
                "user_text": self.user_text,
                "selection": self.selection,
                "images": self.images,
                "added": self.added,
                "replaces": self.replaces,
                "user_message_id": self.user_entry_id,
                "assistant_message_id": self.assistant_entry_id,
                "text": self.text,
                "thinking": self.thinking,
                "parts": [dict(part) for part in self.parts],
                "tool_history": [self._shown_step(index) for index in range(len(self.tool_history))],
                "activity": self.activity,
                "activity_ms": int((time.monotonic() - self._activity_since) * 1000) if self.activity else 0,
                "approval": self.approval,
                "question": self.question,
                "plan": self.plan,
                "corrections": self._shown_corrections(),
                "usage": dict(self.usage),
                "context_window": self.context_window,
                "log_id": self.log_id,
                "worked_ms": self.worked_ms,
                "error": self.error,
                "resets_at": self.resets_at,
                "cancelled": self.cancelled,
                "done": self.done,
            }

    @property
    def worked_ms(self) -> int:
        """How long the reply took, without the time it waited for the user."""
        with self._events.lock:
            now = self._ended or time.monotonic()
            waiting = now - self._asked_at if self._asked_at is not None else 0.0
            return int((now - self._began - self._waited - waiting) * 1000)

    def _publish(self, type: str, **data: Any) -> None:
        self._events.publish(type, stream_id=self.stream_id, **data)

    # ---------------------------------------------------------------- text

    def started(self) -> None:
        """Tell the windows about this run, once its session is known."""
        with self._events.lock:
            self._events.publish("run_started", run=self.snapshot())

    def add_text(self, text: str) -> None:
        """Add to the reply.  Text in ``<think>`` tags counts as reasoning."""
        with self._events.lock:
            while text:
                tag = "</think>" if self._in_thinking else "<think>"
                before, found, text = text.partition(tag)
                if self._in_thinking:
                    self.add_thinking(before)
                else:
                    self._add_answer(before)
                if found:
                    self._in_thinking = not self._in_thinking

    def _add_answer(self, text: str) -> None:
        if not text:
            return
        self.text += text
        if self.parts and self.parts[-1]["type"] == "text":
            self.parts[-1]["text"] += text
        else:
            self.parts.append({"type": "text", "text": text})
        self._publish("text", text=text)

    def add_thinking(self, text: str) -> None:
        with self._events.lock:
            room = MAX_THINKING_CHARS - len(self.thinking)
            if room <= 0 or not text:
                return
            if len(text) > room:
                text = text[:room] + "\n[\u2026reasoning truncated\u2026]"
            self.thinking += text
            self._publish("thinking", text=text)

    def separate_text(self) -> None:
        """Start a new paragraph after tool calls."""
        with self._events.lock:
            if self.text and not self.text.endswith("\n\n"):
                self._add_answer("\n\n")

    def add_note(self, text: str) -> None:
        """Show a line that is from KiAssist itself, not from the model."""
        with self._events.lock:
            self.parts.append({"type": "note", "text": text})
            self._publish("part", part=dict(self.parts[-1]))

    # --------------------------------------------------------------- tools

    def set_activity(self, label: Optional[str], goes_on: bool = False) -> None:
        """Say what is going on besides writing, or that nothing is.

        With *goes_on* it is what was going on already, in other words.
        """
        with self._events.lock:
            if label == self.activity:
                return
            self.activity = label
            if not goes_on:
                self._activity_since = time.monotonic()
            self._publish("activity", label=label, ms=int((time.monotonic() - self._activity_since) * 1000))

    def start_tool(self, name: str, label: str, arguments: Mapping[str, Any]) -> int:
        """Show a tool call; returns its number for :meth:`tell_stage` and :meth:`finish_tool`."""
        with self._events.lock:
            index = len(self.tool_history)
            step = {
                "name": name, "label": label, "arguments": dict(arguments), "running": True,
                "duration_ms": 0, "is_error": False, "result": "", "content_summary": "",
            }
            self.tool_history.append(step)
            self._tool_began.append(time.monotonic())
            self.parts.append({"type": "tool", "index": index})
            self._publish("tool", index=index, step=self._shown_step(index))
            return index

    def tell_stage(self, index: int, stage: str) -> None:
        """Say what a running tool call is doing right now."""
        with self._events.lock:
            step = self.tool_history[index]
            # A tool that was stopped can go on for a moment after its step has ended.
            if not step["running"] or step.get("stage", "") == stage:
                return
            step["stage"] = stage
            self._publish("tool", index=index, step=self._shown_step(index))

    def _shown_step(self, index: int) -> Dict[str, Any]:
        """Return a step for a window.  One that runs says for how long it does."""
        step = dict(self.tool_history[index])
        if step["running"]:
            step["duration_ms"] = int((time.monotonic() - self._tool_began[index]) * 1000)
        return step

    def finish_tool(
        self, index: int, content: str, result: str, is_error: bool, duration_ms: int = 0,
        shows: Optional[Dict[str, Any]] = None,
    ) -> None:
        """End a tool call.  *shows* names what the user can open, see :func:`.tool_texts.shows`."""
        with self._events.lock:
            step = self.tool_history[index]
            step.pop("stage", None)
            if shows:
                step["shows"] = shows
            step.update(
                running=False, duration_ms=duration_ms, is_error=is_error, result=result,
                content_summary=content if len(content) <= SUMMARY_CHARS else content[:SUMMARY_CHARS] + "\u2026",
            )
            self._publish("tool", index=index, step=dict(step))

    # --------------------------------------------------------- corrections

    def _shown_corrections(self) -> List[Dict[str, Any]]:
        return [
            {"id": entry["id"], "text": entry["shown"], "added": _labels(entry)} for entry in self._corrections
        ]

    def add_correction(self, text: str, shown: str, **more: Any) -> Optional[str]:
        """Take a message for the model's next step; returns its id.

        ``None`` means that there is no next step: the reply is finished, or
        about to be, and the message has to be sent as one of its own.
        """
        with self._events.lock:
            if self._closed or self.done or self.cancel.is_set():
                return None
            entry = {"id": uuid.uuid4().hex, "text": text, "shown": shown, **more}
            self._corrections.append(entry)
            self._publish("corrections", corrections=self._shown_corrections())
            return entry["id"]

    def withdraw_correction(self, correction_id: str) -> bool:
        """Take a correction back.  False when the model has it already."""
        with self._events.lock:
            left = [entry for entry in self._corrections if entry["id"] != correction_id]
            if len(left) == len(self._corrections):
                return False
            self._corrections = left
            self._publish("corrections", corrections=self._shown_corrections())
            return True

    def take_corrections(self, last_chance: bool = False) -> List[Dict[str, Any]]:
        """Return the corrections for the model and show them where they came in.

        With *last_chance* and none waiting, no more are taken from here on.
        """
        with self._events.lock:
            taken, self._corrections = self._corrections, []
            if last_chance and not taken:
                self._closed = True
            for entry in taken:
                self.parts.append({"type": "user", "text": entry["shown"], "added": _labels(entry)})
                self._publish("part", part=dict(self.parts[-1]))
            if taken:
                self._publish("corrections", corrections=[])
            return taken

    def give_back_corrections(self) -> List[Dict[str, Any]]:
        """Return what the model did not get before the reply ended.  No more are taken."""
        with self._events.lock:
            self._closed = True
            left, self._corrections = self._corrections, []
            if left:
                self._publish("corrections", corrections=[])
            return left

    def set_plan(self, plan: Optional[Dict[str, Any]]) -> None:
        with self._events.lock:
            self.plan = plan
            self._publish("plan", plan=plan)

    # ----------------------------------------------- questions to the user

    def ask(self, approval: Dict[str, Any]) -> None:
        """Show changes that wait for :meth:`answer`."""
        self._wait_for("approval", approval)

    def ask_question(self, question: Dict[str, Any]) -> None:
        """Show questions that wait for :meth:`answer`."""
        self._wait_for("question", question)

    def _wait_for(self, kind: str, prompt: Dict[str, Any]) -> None:
        with self._events.lock:
            self._answer = None
            self._answered.clear()
            self._asked_at = time.monotonic()
            setattr(self, kind, prompt)
            self._publish(kind, **{kind: prompt})

    def update_approval(self, approval: Dict[str, Any]) -> bool:
        """Show other changes in the same question.  False when it is gone."""
        with self._events.lock:
            if self.approval is None or self.approval["id"] != approval["id"]:
                return False
            self.approval = approval
            self._publish("approval", approval=approval)
            return True

    def answer(self, prompt_id: str, answer: Any) -> bool:
        """Take the user's answer.  False when that is not asked any more."""
        with self._events.lock:
            for kind in ("approval", "question"):
                prompt = getattr(self, kind)
                if prompt is not None and prompt["id"] == prompt_id:
                    self._answer = answer
                    self._waited += time.monotonic() - (self._asked_at or time.monotonic())
                    self._asked_at = None
                    setattr(self, kind, None)
                    self._publish(kind, **{kind: None})
                    self._answered.set()
                    return True
            return False

    def wait_for_answer(self, timeout: float) -> Any:
        """Return the answer, or ``None`` when there is none yet."""
        return self._answer if self._answered.wait(timeout) else None

    # ----------------------------------------------------------- the ending

    def set_usage(self, usage: Mapping[str, int]) -> None:
        with self._events.lock:
            self.usage = dict(usage)
            self._publish("usage", usage=self.usage, context_window=self.context_window)

    def set_log_id(self, log_id: Optional[str]) -> None:
        with self._events.lock:
            self.log_id = log_id
            self._publish("log", log_id=log_id)

    def finish(self, assistant_entry_id: Optional[str] = None) -> None:
        """Mark the run as over.  Nothing changes after this."""
        with self._events.lock:
            self.activity = None
            self.approval = None
            self.question = None
            self.assistant_entry_id = assistant_entry_id
            self.cancelled = self.cancel.is_set()
            self._ended = time.monotonic()
            self.done = True
            self._events.publish("run_finished", run=self.snapshot())
