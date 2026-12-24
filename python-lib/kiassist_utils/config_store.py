"""Thread-safe, atomic access to KiAssist's per-user data directory.

Everything KiAssist stores per user lives under :func:`kiassist_home`
(``~/.kiassist`` unless the ``KIASSIST_HOME`` environment variable points
elsewhere — used by the test-suite and for portable installs):

* ``config.json`` — settings, persisted selections, file-fallback API keys
* ``models/`` — downloaded GGUF models
* ``llama.cpp/`` — the llama-server engine
* ``logs/`` — application and llama-server logs

What belongs to a project is in ``.kiassist`` next to it (:func:`project_store`).

``config.json`` is shared by several components (the API key store, the
main API, the importer), often from different pywebview worker threads.
All writes go through :func:`update_config`, which serialises
read-modify-write cycles behind one process-wide lock and replaces the file
atomically so a crash can never leave truncated JSON behind.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Union

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()

CONFIG_FILE_NAME = "config.json"


def kiassist_home() -> Path:
    """Return the per-user KiAssist data directory (not created)."""
    override = os.environ.get("KIASSIST_HOME")
    return Path(override) if override else Path.home() / ".kiassist"


_GITIGNORE = """\
# KiAssist's chats and caches stay on this computer.
# What was decided about the design is worth sharing.
*
!.gitignore
!review.json
!requirements_checks.json
!part_checks.json
!blocks/
!blocks/*.json
!skills/
!skills/**
"""


#: What earlier versions wrote.
_OLD_GITIGNORES = ("# KiAssist chat history and caches\n*\n", _GITIGNORE.replace("!part_checks.json\n", ""))


def keep_private(folder: Path) -> None:
    """Keep chats and caches in *folder* out of the user's version control."""
    file = folder / ".gitignore"
    try:
        if not file.is_file() or file.read_text(encoding="utf-8") in _OLD_GITIGNORES:
            file.write_text(_GITIGNORE, encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not write %s: %s", file, exc)


def project_store(project_dir: Union[str, "os.PathLike[str]"]) -> Path:
    """Return the folder for KiAssist's data about a project, and create it."""
    folder = Path(project_dir) / ".kiassist"
    folder.mkdir(parents=True, exist_ok=True)
    keep_private(folder)
    return folder


def config_path() -> Path:
    return kiassist_home() / CONFIG_FILE_NAME


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """Return the config dictionary (empty when missing or unreadable)."""
    path = path or config_path()
    with _LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("Could not read %s: %s", path, exc)
            return {}
    return data if isinstance(data, dict) else {}


def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o600)  # may hold file-fallback API keys
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def update_config(
    updates: Union[Dict[str, Any], Callable[[Dict[str, Any]], None]],
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Apply *updates* (a dict to merge, or a mutating callable) atomically.

    Returns the new configuration.  Raises ``OSError`` if it cannot be
    written, so callers can report the failure.
    """
    path = path or config_path()
    with _LOCK:
        config = load_config(path)
        if callable(updates):
            updates(config)
        else:
            config.update(updates)
        _atomic_write(path, config)
        return config


def delete_config_keys(keys: Iterable[str], path: Optional[Path] = None) -> None:
    keys = list(keys)

    def _drop(cfg: Dict[str, Any]) -> None:
        for key in keys:
            cfg.pop(key, None)

    update_config(_drop, path)
