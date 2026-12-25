"""Keeps the curves of simulations, so that a chat can show them later too."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict

from .config_store import kiassist_home
from .kicad.session import KiCadError

#: Only the latest are kept.
_KEPT = 100


def _folder() -> Path:
    return kiassist_home() / "simulations"


def keep(simulation: Dict[str, Any]) -> str:
    """Save what :func:`~kiassist_utils.kicad.simulation.simulate` found; returns its id."""
    folder, id = _folder(), uuid.uuid4().hex[:12]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{id}.json").write_text(json.dumps(simulation, ensure_ascii=False), encoding="utf-8")
    saved = sorted(folder.glob("*.json"), key=lambda file: file.stat().st_mtime_ns)
    for file in saved[:-_KEPT]:
        file.unlink(missing_ok=True)
    return id


def get(id: str) -> Dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{12}", id):
        raise KiCadError(f"There is no simulation {id!r}.")
    try:
        return json.loads((_folder() / f"{id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KiCadError("The curves of this simulation are not kept any more. Ask the assistant to simulate it again.") from None
