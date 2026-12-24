"""Stops a model that repeats a call which cannot succeed.

A model that gets the same error for the same call twice will not get another
answer the third time.  Small models in particular can spend a whole budget
that way.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: A call is refused after it failed this often with the same arguments.
MAX_SAME_FAILURES = 2

#: Tools that change the design, so that calls may work that failed before.
_CHANGES = frozenset({"kicad_place", "kicad_undo"})


class CallGuard:
    """What was called in one reply, and how it ended."""

    def __init__(self) -> None:
        self._failures: Dict[Tuple[str, str], List[str]] = {}

    @staticmethod
    def _key(name: str, arguments: Mapping[str, Any]) -> Tuple[str, str]:
        return name, json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)

    def refusal(self, name: str, arguments: Mapping[str, Any]) -> Optional[str]:
        """Return what to tell the model instead of calling again, if anything."""
        errors = self._failures.get(self._key(name, arguments), [])
        if len(errors) < MAX_SAME_FAILURES:
            return None
        return (
            f"Not run: this call failed {len(errors)} times with exactly these arguments, and it would again. "
            f"The last error was: {errors[-1]}\nChange the arguments, use another tool, or tell the user what stops you."
        )

    def record(self, name: str, arguments: Mapping[str, Any], content: str, is_error: bool) -> None:
        """Note how a call ended."""
        key = self._key(name, arguments)
        if is_error:
            self._failures.setdefault(key, []).append(content[:500])
            return
        self._failures.pop(key, None)
        if name in _CHANGES:
            self.clear()  # the design is another one now

    def clear(self) -> None:
        """Forget what failed: something changed, so it may work now."""
        self._failures.clear()
