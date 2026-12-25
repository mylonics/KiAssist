"""Messages that wait: for the end of the running reply, or for a time.

They wait here and not in the window that wrote them.  KiCad puts its panel to
sleep while it is hidden, and a window can be closed.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from .events import EventHub
    from .runs import Run

#: The computer may sleep meanwhile, which stops a timer but not the time.
_LOOK_AT_LEAST_EVERY = 30.0
_LOOK_AT_MOST_EVERY = 5.0


class WaitingCalls:
    """The calls about messages that are sent later."""

    events: "EventHub"
    current_session_id: Optional[str]
    _run: "Optional[Run]"
    _project_dir: Optional[str]
    _shutdown_done: bool

    def _start_waiting_calls(self) -> None:
        #: The messages of all projects, in order.  Guarded by ``events.lock``.
        self._waiting: List[Dict[str, Any]] = []
        self._clock: Optional[threading.Timer] = None

    def _waiting_here(self) -> List[Dict[str, Any]]:
        """Return the messages of the open project, as windows show them."""
        return [
            {key: value for key, value in entry.items() if key != "project"}
            for entry in self._waiting if entry["project"] == self._project_dir
        ]

    def _tell_waiting(self) -> None:
        with self.events.lock:
            self.events.publish("waiting", waiting=self._waiting_here())

    @property
    def _is_busy(self) -> bool:
        return self._run is not None and not self._run.done

    def _let_wait(
        self, session_id: Optional[str], draft: Dict[str, Any], at: Optional[float] = None, queued: bool = False,
    ) -> str:
        """Keep a message.  One that is *queued* only waits for its turn, also behind a reply in another chat."""
        entry = {
            "id": uuid.uuid4().hex, "project": self._project_dir, "session_id": session_id,
            "text": str(draft.get("text") or ""), "images": list(draft.get("images") or []), "added": list(draft.get("added") or []),
            "selection": draft.get("selection"), "shown": str(draft.get("shown") or ""),
            "replaces": draft.get("replaces"), "apart": bool(draft.get("apart")), "at": at, "problem": "",
            "queued": queued,
        }
        self._waiting.append(entry)
        self._tell_waiting()
        return entry["id"]

    def send_later(self, draft: Dict[str, Any], at: Optional[float] = None) -> Dict[str, Any]:
        """Send a message once the running reply is finished, or at a time.  With neither, it is sent now.

        Args:
            draft: ``text``, and what there is of ``images``, ``added``,
                   ``selection``, ``shown`` and ``replaces``, as for
                   ``start_stream_message``.
                   With ``apart`` it gets a chat of its own.
            at:    Seconds since 1970.  KiAssist has to run then.
        """
        with self.events.lock:
            busy = self._is_busy
            # A button that is pressed twice asks once.
            same = next((entry for entry in self._waiting_here() if draft.get("apart") and entry["text"] == draft.get("text")), None)
            waiting_id = same["id"] if same else self._let_wait(
                self.current_session_id, draft, at, queued=busy and at is None,
            )
        if at is not None:
            self._look_at_clock()
        elif not busy:
            return self.send_waiting(waiting_id)
        return {"success": True}

    def drop_waiting(self, waiting_id: str) -> Dict[str, Any]:
        """Do not send a message that waits."""
        with self.events.lock:
            left = [entry for entry in self._waiting if entry["id"] != waiting_id]
            if len(left) == len(self._waiting):
                return {"success": False, "error": "This message does not wait any more."}
            self._waiting = left
            self._tell_waiting()
        return {"success": True}

    def send_waiting(self, waiting_id: str) -> Dict[str, Any]:
        """Send a message that waits now, and show its chat.  If that fails, it goes on waiting and says why."""
        return self._send_waiting(waiting_id, show=True)

    def _send_waiting(self, waiting_id: str, show: bool) -> Dict[str, Any]:
        with self.events.lock:
            if self._is_busy:
                return {"success": False, "code": "busy", "error": "A response is already being generated. Stop it first."}
            entry = next((entry for entry in self._waiting if entry["id"] == waiting_id), None)
            if entry is None:
                return {"success": False, "error": "This message does not wait any more."}
            place = self._waiting.index(entry)
            self._waiting.remove(entry)
        session_id = self._get_session_store().new_session() if entry["apart"] else entry["session_id"]
        if show and session_id:
            self._show_session(session_id)
        result = self.start_stream_message(
            entry["text"], replace_from_id=entry["replaces"], selection=entry["selection"], images=entry["images"],
            shown=entry["shown"], added=entry["added"], session_id=session_id,
        )
        with self.events.lock:
            if not result["success"]:
                if result.get("code") != "busy":
                    entry.update(at=None, problem=result["error"])
                self._waiting.insert(place, entry)
            self._tell_waiting()
        return result

    def _go_on(self, run: "Run") -> None:
        """*run* is over: send what waited for that."""
        with self.events.lock:
            waiting = [entry for entry in self._waiting if entry["project"] == self._project_dir and entry["at"] is None]
            same_chat = [entry for entry in waiting if not entry["apart"] and entry["session_id"] == run.session_id]
            # After an error the next one would most likely fail as well.  After a stop
            # the user may see it differently, so what was meant for this chat waits for them.
            if run.followed or run.error or (run.cancelled and same_chat):
                if not run.followed:
                    for entry in same_chat:
                        entry["queued"] = False
                return
            following = same_chat or [entry for entry in waiting if entry["apart"] or entry["queued"]]
            # Who reads or writes in another chat stays there.
            show = run.session_id == self.current_session_id
        if following:
            self._send_waiting(following[0]["id"], show)

    def _look_at_clock(self) -> None:
        """Send what is due, and look again as long as something waits for its time."""
        with self.events.lock:
            if self._clock is not None:
                self._clock.cancel()
                self._clock = None
            timed = [entry for entry in self._waiting if entry["at"] is not None]
            if not timed or self._shutdown_done:
                return
            now = time.time()
            left = min(entry["at"] for entry in timed) - now
            self._clock = threading.Timer(min(max(left, _LOOK_AT_MOST_EVERY), _LOOK_AT_LEAST_EVERY), self._look_at_clock)
            self._clock.daemon = True
            self._clock.start()
            due = [entry for entry in timed if entry["at"] <= now and entry["project"] == self._project_dir]
        if due:
            self._send_waiting(due[0]["id"], show=False)
