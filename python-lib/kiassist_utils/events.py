"""What happens in KiAssist, told to every window as it happens.

The chat window, the dock and KiCad's panel all show the same conversation.
Each of them gets the current state once and then every event after it.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Tuple

logger = logging.getLogger(__name__)

Event = Dict[str, Any]
Listener = Callable[[Event], None]


class EventHub:
    """Passes events on to listeners, in one order for all of them.

    Whoever changes state that events describe holds :attr:`lock` while
    changing it and publishing, so that a new listener misses nothing and gets
    nothing twice.  Listeners run under the lock and must return at once.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._listeners: List[Listener] = []

    def publish(self, type: str, **data: Any) -> None:
        with self.lock:
            for listener in list(self._listeners):
                try:
                    listener({"type": type, **data})
                except Exception:  # noqa: BLE001 - a closing window must not stop a reply
                    logger.debug("An event listener failed", exc_info=True)

    def subscribe(self, listener: Listener, state: Callable[[], Event]) -> Tuple[Event, Callable[[], None]]:
        """Return the state now, and a function that ends the subscription.

        *listener* gets every event that is not part of that state yet.
        """
        with self.lock:
            now = state()
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self.lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return now, unsubscribe
