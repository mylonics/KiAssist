"""The providers that answer through a program of the user, and if they are ready."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple, Type

from . import claude_code, codex
from .agent_cli import AgentCliProvider, AgentProgram, AgentStatus

logger = logging.getLogger(__name__)

#: How long a status is good for, in seconds.  Somebody who was told to sign in
#: does it now and comes back; one that works goes on working.
_FRESH_READY = 300.0
_FRESH_PROBLEM = 5.0


@dataclass(frozen=True)
class Agent:
    provider: Type[AgentCliProvider]
    look: Callable[[], AgentStatus]

    @property
    def program(self) -> AgentProgram:
        return self.provider.program


#: By the id that the provider has in the settings.
AGENTS: Dict[str, Agent] = {
    "claude-code": Agent(claude_code.ClaudeCodeProvider, claude_code.status),
    "codex": Agent(codex.CodexProvider, codex.status),
}


class AgentStatuses:
    """Knows which of the programs can be used.

    Looking takes up to a second, so windows get what was found last while a
    thread looks again.  *changed* is called when it finds something new.
    """

    def __init__(self, changed: Callable[[], None]) -> None:
        self._changed = changed
        self._known: Dict[str, Tuple[float, AgentStatus]] = {}
        self._looking: set[str] = set()
        self._lock = threading.Lock()

    def last(self, provider_id: str) -> AgentStatus:
        """Return what is known, without waiting."""
        known = self._fresh(provider_id)
        if known is not None:
            return known
        with self._lock:
            stale = self._known.get(provider_id)
            start = provider_id not in self._looking
            self._looking.add(provider_id)
        if start:
            threading.Thread(target=self._look_again, args=(provider_id,), daemon=True, name="agent-status").start()
        if stale is not None:
            return stale[1]
        return AgentStatus(problem=f"Checking {AGENTS[provider_id].program.name}\u2026", checking=True)

    def now(self, provider_id: str, again: bool = False) -> AgentStatus:
        """Return the status and wait for it if need be.  With *again*, look in any case."""
        known = None if again else self._fresh(provider_id)
        return known or self._look(provider_id)

    def _fresh(self, provider_id: str) -> Optional[AgentStatus]:
        with self._lock:
            stamp, status = self._known.get(provider_id, (0.0, None))
        if status is None:
            return None
        limit = _FRESH_PROBLEM if status.problem else _FRESH_READY
        return status if time.monotonic() - stamp < limit else None

    def _look(self, provider_id: str) -> AgentStatus:
        try:
            status = AGENTS[provider_id].look()
        except Exception as exc:  # noqa: BLE001 - the settings have to open in any case
            logger.warning("Could not look at %s: %s", provider_id, exc, exc_info=True)
            status = AgentStatus(problem=f"{AGENTS[provider_id].program.name} could not be checked: {exc}")
        with self._lock:
            _, before = self._known.get(provider_id, (0.0, None))
            self._known[provider_id] = (time.monotonic(), status)
        if before != status:
            self._changed()
        return status

    def _look_again(self, provider_id: str) -> None:
        try:
            self._look(provider_id)
        finally:
            with self._lock:
                self._looking.discard(provider_id)


def describe_agent(provider_id: str, status: AgentStatus) -> Dict[str, Any]:
    """Return what the settings show about a program."""
    program = AGENTS[provider_id].program
    return {
        "program": program.name,
        "installed": status.installed,
        "checking": status.checking,
        "version": status.version,
        "account": status.account,
        "billed_by_use": status.billed_by_use,
        "install_url": program.install_url,
        "sign_in": program.sign_in,
    }
