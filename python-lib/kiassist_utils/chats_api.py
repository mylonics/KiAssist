"""The chats of a project: the list with its search, their names, and a question beside a running reply.

Only one reply works on the design at a time.  While it does, the user can ask
something beside it.  That question goes to the same model with the same chat,
and its answer can read everything but change nothing, so the two never get in
each other's way.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence

from .ai.agents import AGENTS
from .ai.base import AIImage, AIMessage, AIProvider, AIToolCall
from .ai.llm_logger import llm_logger
from .cancellation import Cancelled
from .context.history import ConversationStore, whole_tool_calls
from .context.tool_results import PAGE_TOOL_NAME
from .kicad import selection as kicad_selection
from .message_api import for_model, read_images
from .runs import Run
from .tool_catalog import LOAD_SKILL_NAME, LOAD_TOOLS_NAME
from .tool_policy import outside_read, review, side_by_side

if TYPE_CHECKING:
    from .events import EventHub

logger = logging.getLogger(__name__)

#: A first message up to this length is a title already.
_SHORT = 40
_MAX_TITLE = 80
#: Models on this computer.  They answer one request at a time, and would have to read the whole chat again after it.
_LOCAL = ("gemma4", "local")

_NAME_IT = (
    "Write a title for the chat that begins with the message below: at most six words, in the language of the message, "
    "with the part or the circuit that it is about. Answer with the title alone, without quotation marks.\n\n"
    "<message>\n{text}\n</message>"
)

_ASIDE = (
    "[KiAssist, not the user] You go on with the task above in the background. Meanwhile the user asks something beside it. "
    "Answer only that, and briefly; your work on the task is not affected and does not see this. For the answer you can "
    "read the design and look things up, but not change or draft anything, and not ask back. If the user wants a change, "
    "tell them to send it to the running reply.\n\n{text}"
)
ONLY_READS = (
    "Beside a running reply, only reading in the project is possible. "
    "Answer with what you know, and say what is missing."
)
ENOUGH = "[KiAssist, not the user] Do not call any more tools. Answer with what you know."
#: Steps after which a side answer has to come to its end.
SIDE_STEPS = 15
#: Characters of an answer that the chat gets later.
_MAX_TOLD = 4_000


def _clean_title(text: str) -> str:
    """Return a title that a model wrote, or nothing when it wrote something else."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    title = text.splitlines()[0] if text else ""
    title = re.sub(r"^(#+\s*)?(title:\s*)?", "", title, flags=re.IGNORECASE).strip(" \"'“”„*`.")
    return title if len(title) <= _MAX_TITLE else ""


def may_run_beside(call: AIToolCall, allowed: Any, project: Optional[Path]) -> bool:
    """Say if a side answer may use a tool.  *allowed* has what the user let the assistant read before."""
    if call.name in (LOAD_TOOLS_NAME, LOAD_SKILL_NAME, PAGE_TOOL_NAME):
        return True
    if not side_by_side(call.name) or outside_read(call.name, call.arguments, project):
        return False
    asked = review(call.name, call.arguments)
    return not asked.each_time or asked.summary in allowed


def told_beside(entries: Sequence[Mapping[str, Any]]) -> str:
    """Return the side questions since the last message of the user, with their answers, for the model."""
    found: List[str] = []
    for entry in reversed(entries):
        meta = entry.get("meta") or {}
        if "beside" in meta:
            if entry.get("content") and not meta.get("error"):
                found.insert(0, f"The user asked: {meta['beside']}\nYou answered: {entry['content'][:_MAX_TOLD]}")
        elif entry.get("role") == "user" and not meta.get("inline"):
            break
    if not found:
        return ""
    return "\n\n".join(["[KiAssist, not the user] Beside your last reply you answered this:", *found])


def _so_far(run: Run) -> List[AIMessage]:
    """Return the chat with what the model did and wrote in the running reply."""
    messages = whole_tool_calls(list(run.sent))
    last = run.parts[-1] if run.parts else None
    if last and last["type"] == "text" and last["text"].strip() and messages and messages[-1].role != "assistant":
        messages.append(AIMessage("assistant", last["text"].strip()))  # it writes this at the moment
    return messages


class ChatCalls:
    """The calls about the chats of a project."""

    events: "EventHub"
    current_session_id: Optional[str]
    current_provider_name: str
    secondary_provider_name: str
    secondary_model: str
    _project_dir: Optional[str]
    _run: Optional[Run]
    _waiting: List[Dict[str, Any]]
    _edits_allowed: set
    _reads_allowed: set
    _async_loop: asyncio.AbstractEventLoop
    _get_session_store: Callable[..., ConversationStore]
    _get_or_create_provider: Callable[..., Optional[AIProvider]]
    _get_or_create_secondary_provider: Callable[[], Optional[AIProvider]]
    _create_provider: Callable[[str, str], Optional[AIProvider]]
    _gemma_provider: Callable[..., AIProvider]
    _show_session: Callable[[Optional[str]], None]
    _stream_async: Callable[..., Any]
    _tell_waiting: Callable[[], None]

    def _start_chat_calls(self) -> None:
        #: The latest question beside a reply.  Guarded by ``events.lock``.
        self._side: Optional[Run] = None
        #: Chats that a model was asked to name.
        self._naming: set = set()

    # -------------------------------------------------------------- the list

    def get_sessions(self, project_path: Optional[str] = None, words: str = "") -> Dict[str, Any]:
        """Return a list of conversation sessions, most recent first.

        Args:
            project_path: Path to the project directory or ``.kicad_pro`` file.
                          Defaults to the current project (or the global store).
            words:        Return only the chats in which all of these words are.

        Returns:
            Dictionary with ``sessions`` list, see
            :meth:`.ConversationStore.list_sessions`, and the
            ``current_session_id``.
        """
        try:
            sessions = self._get_session_store(project_path).list_sessions(words)
            return {
                "success": True,
                "sessions": sorted(sessions, key=lambda x: x.get("last_at") or "", reverse=True),
                "current_session_id": self.current_session_id,
            }
        except Exception as exc:  # noqa: BLE001 - the window shows it
            return {"success": False, "error": str(exc), "sessions": []}

    def rename_chat(self, session_id: str, title: str) -> Dict[str, Any]:
        """Give a chat a name.  Without one it goes by its first message again."""
        try:
            self._get_session_store().set_title(session_id, " ".join(title.split())[:_MAX_TITLE])
        except OSError as exc:
            return {"success": False, "error": f"The name could not be saved: {exc}"}
        self.events.publish("chats")
        return {"success": True}

    def delete_chat(self, session_id: str) -> Dict[str, Any]:
        """Delete a chat with its pictures.  Your design stays as it is."""
        with self.events.lock:
            if any(run and not run.done and run.session_id == session_id for run in (self._run, self._side)):
                return {"success": False, "code": "busy", "error": "The assistant is still working in this chat. Stop it first."}
            store = self._get_session_store()
            try:
                store.delete_session(session_id)
            except OSError as exc:
                return {"success": False, "error": f"The chat could not be deleted: {exc}"}
            self._edits_allowed.discard(session_id)
            left = [entry for entry in self._waiting if entry["session_id"] != session_id or entry["apart"]]
            if len(left) != len(self._waiting):
                self._waiting = left
                self._tell_waiting()
            if session_id == self.current_session_id:
                self._show_session(store.new_session())
            self.events.publish("chats")
        return {"success": True}

    # ------------------------------------------------------------- the names

    def _name_chat(self, run: Run, store: ConversationStore) -> None:
        """Let the model for small tasks find a title for a chat, if its first message is no title."""
        if run.error or run.cancelled or run.provider in _LOCAL or run.session_id in self._naming:
            return
        chat = next((one for one in store.list_sessions() if one["session_id"] == run.session_id), None)
        if chat is None or chat["named"] or len(chat.get("title", "")) <= _SHORT:
            return
        self._naming.add(run.session_id)
        threading.Thread(target=self._find_title, args=(run.session_id, store), daemon=True, name="chat-title").start()

    def _find_title(self, session_id: str, store: ConversationStore) -> None:
        first = next((message for message in store.load_session(session_id) if message.role == "user" and message.content), None)
        if first is None:
            return
        messages = [AIMessage("user", _NAME_IT.format(text=first.content[:2_000]))]
        log_id = ""
        try:
            provider, who, model = self._for_titles()
            if provider is None:
                return
            log_id = llm_logger.start(provider=who, model=model, messages=messages, is_stream=False)
            answer = provider.chat(messages)
            llm_logger.finish(log_id, response_text=answer.content, usage=answer.usage)
            if (title := _clean_title(answer.content)) and store.set_title(session_id, title, by_user=False):
                self.events.publish("chats")
        except Exception as exc:  # noqa: BLE001 - the first message does as well
            logger.info("No title was found for a chat: %s", exc)
            if log_id:
                llm_logger.finish(log_id, error=str(exc))

    def _for_titles(self) -> tuple:
        """Return who finds titles, with the names of the provider and its model.

        That is the model for small tasks.  A local one is not started for this;
        then the model of the chat does it, which has the message already.
        """
        if self.secondary_provider_name == "gemma4":
            try:
                provider = self._gemma_provider(self.secondary_model, allow_start=False, accept_running=True)
                return provider, self.secondary_provider_name, self.secondary_model
            except Exception as exc:  # noqa: BLE001 - it is not installed or does not run
                logger.debug("The local model does not run: %s", exc)
        elif provider := self._get_or_create_secondary_provider():
            return provider, self.secondary_provider_name, self.secondary_model
        return self._get_or_create_provider(), self.current_provider_name, self.current_model

    # --------------------------------------------- a question beside the reply

    def ask_side(
        self, message: str, selection: Optional[Dict[str, Any]] = None, images: Optional[List[str]] = None,
        added: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Answer a question while a reply runs.  The answer reads the design and changes nothing.

        Arguments are as for ``start_stream_message``.

        Returns:
            ``stream_id``, or ``code="finished"`` when no reply runs any more.
            Then the message can be sent as usual.
        """
        text = for_model(message, added or [], self._project_dir)
        if selection and selection.get("items"):
            text = f"{text}\n\n{kicad_selection.note(selection)}"
        with self.events.lock:
            run = self._run
            if run is None or run.done:
                return {"success": False, "code": "finished", "error": "The reply is finished already."}
            if self._side is not None and not self._side.done:
                return {"success": False, "code": "busy", "error": "The question before is still being answered."}
            try:
                pictures = read_images(images, run.sees)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            side = Run(self.events, run.provider, run.model, user_text=message)
            side.side = True
            side.session_id = run.session_id
            side.images = list(images or [])
            side.added = [one["label"] for one in added or []]
            if selection and selection.get("items"):
                side.selection = kicad_selection.label(selection)
            self._side = side
            side.started()
        side.thread = threading.Thread(
            target=self._answer_beside, args=(side, run, text, pictures, self._get_session_store()), daemon=True, name="chat-side",
        )
        side.thread.start()
        return {"success": True, "stream_id": side.stream_id}

    def stop_side(self) -> Dict[str, Any]:
        """Stop the answer beside the reply.  What it wrote so far is kept."""
        with self.events.lock:
            if self._side is not None and not self._side.done:
                self._side.cancel.set()
        return {"success": True}

    def _answer_beside(
        self, side: Run, run: Run, text: str, pictures: List[AIImage], store: ConversationStore,
    ) -> None:
        provider: Optional[AIProvider] = None
        try:
            # Its own, as a program that answers waits in the other one for the results of its tools.
            provider = self._create_provider(side.provider, side.model)
            if provider is None:
                raise RuntimeError("No AI provider configured.")
            while not run.sent and not run.done and not side.cancel.wait(0.05):
                pass  # the reply is still being prepared
            if not run.sent and not side.cancel.is_set():
                raise RuntimeError("The reply ended before it began. Send your question as a message.")
            if not side.cancel.is_set():
                side.sees, side.search_web = run.sees, getattr(provider, "search_web", None)
                side.context_window = run.context_window
                messages = [*_so_far(run), AIMessage("user", _ASIDE.format(text="\n\n".join(filter(None, (
                    told_beside(store.load_session_entries(side.session_id)), text,
                )))), images=pictures)]
                side.set_log_id(llm_logger.start(
                    provider=side.provider, model=side.model, messages=messages, system_prompt=run.instructions, is_stream=True,
                ))
                asyncio.run_coroutine_threadsafe(self._stream_async(
                    side, provider, messages, run.instructions, run.tools, run.tools is not None, None,
                ), self._async_loop).result()
        except (Cancelled, asyncio.CancelledError):
            pass
        except Exception as exc:  # noqa: BLE001 - the panel shows it
            logger.warning("The side question failed: %s", exc, exc_info=True)
            side.error = str(exc)
        finally:
            if side.provider in AGENTS and provider is not None:
                provider.close()
            self._keep_side(side, store)

    def _keep_side(self, side: Run, store: ConversationStore) -> None:
        """Save the answer with the chat, for the user to find it again."""
        meta: Dict[str, Any] = {
            "beside": side.user_text or ", ".join(side.added) or "Picture", "provider": side.provider, "model": side.model,
            "log_id": side.log_id, "worked_ms": side.worked_ms,
        }
        if side.thinking:
            meta["thinking"] = side.thinking
        if side.tool_history:
            meta.update(tool_history=side.tool_history, parts=side.parts)
        if side.cancel.is_set():
            meta["cancelled"] = True
        if side.error:
            meta["error"] = side.error
        saved: Optional[str] = None
        try:
            if side.text.strip() or side.error:
                saved = store.append(side.session_id, AIMessage("assistant", side.text.strip()), meta=meta, ui_only=True)
        except OSError as exc:
            logger.warning("The side answer could not be saved: %s", exc)
        side.finish(saved)
        if side.log_id:
            llm_logger.finish(side.log_id, response_text=side.text, usage=side.usage, error=side.error or "")
