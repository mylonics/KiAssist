"""Get KiCad ready for KiAssist: turn on its API, and add the dock and the button of the PCB Editor.

The first two are settings that KiCad keeps in its own files.  KiCad writes
these files when it closes, so they can only be changed while it is not running.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from . import board_button
from .cli import MIN_API_VERSION, find_kicad_cli
from .session import KiCadError, editor_sockets, running_editors

logger = logging.getLogger(__name__)

_PROGRAMS = {"kicad", "eeschema", "pcbnew"}
_COMMON = "kicad_common.json"
_SCHEMATIC = "eeschema.json"


def _settings_dir() -> Optional[Path]:
    """Return the settings folder of the installed KiCad, once it exists."""
    from ..kicad_parser.library import _kicad_config_dir

    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        return None
    folder = _kicad_config_dir().parent / f"{cli.version[0]}.{cli.version[1]}"
    return folder if (folder / _COMMON).is_file() else None


def plugins_dir() -> Optional[Path]:
    """Return the folder in which the installed KiCad looks for the user's plugins."""
    from ..kicad_parser.library import kicad_documents_dir

    cli = find_kicad_cli(MIN_API_VERSION)
    return kicad_documents_dir().with_name(f"{cli.version[0]}.{cli.version[1]}") / "plugins" if cli else None


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("Could not read %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: Dict[str, Any]) -> None:
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.write("\n")
        os.chmod(name, path.stat().st_mode & 0o777)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _section(data: Dict[str, Any], key: str) -> Dict[str, Any]:
    value = data.setdefault(key, {})
    if not isinstance(value, dict):
        raise KiCadError(f"KiCad's settings have an unexpected {key!r} section.")
    return value


def kicad_is_running() -> bool:
    """Say if any KiCad window is open, whether its API is on or not."""
    if any(True for _ in running_editors(timeout_ms=1_000)):
        return True
    try:
        if sys.platform == "win32":
            listing = subprocess.run(
                ["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).stdout
            names = {line.split('","')[0].strip('"').lower().removesuffix(".exe") for line in listing.splitlines()}
        else:
            listing = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=10).stdout
            names = {line.strip().rsplit("/", 1)[-1] for line in listing.splitlines()}
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not list the running programs: %s", exc)
        return bool(editor_sockets())
    return bool(names & _PROGRAMS)


def _provider_id(address: str) -> str:
    """The id KiCad itself gives to a provider at *address*."""
    return "provider-" + hashlib.sha256(address.rstrip("/").lower().encode()).hexdigest()[:12]


def library_prefix(remote: Dict[str, Any]) -> str:
    """Return how the names of the libraries begin that KiCad's panel makes, by its settings *remote*.

    KiCad's own choice is "remote".  As long as the panel is not set up for
    anything, KiAssist gives them its name instead, see :func:`apply`.
    """
    chosen = str(remote.get("library_prefix") or "").strip() or "remote"
    return "kiassist" if chosen == "remote" and not remote.get("providers") else chosen


def status(panel_address: str) -> Dict[str, Any]:
    """Say what is missing before KiAssist can work in an open KiCad."""
    cli = find_kicad_cli()
    folder = _settings_dir()
    common = _read(folder / _COMMON) if folder else {}
    schematic = _read(folder / _SCHEMATIC) if folder else {}
    providers = (schematic.get("remote_symbols") or {}).get("providers") or []
    plugins = plugins_dir()
    return {
        "kicad_version": cli.version_text if cli else "",
        "can_edit": bool(cli and cli.supports_api),
        "opened_once": bool(schematic),
        "running": kicad_is_running(),
        "api_on": bool((common.get("api") or {}).get("enable_server")),
        "dock_added": any(
            str(entry.get("metadata_url", "")).rstrip("/").lower() == panel_address.lower() for entry in providers
        ),
        "button_added": bool(plugins and board_button.is_added(plugins)),
        "panel_address": panel_address,
    }


def apply(panel_address: str) -> None:
    """Turn on KiCad's API, and add the dock to the Schematic Editor and its button to the PCB Editor.

    Raises:
        KiCadError: KiCad is running, not installed, or was never opened.
    """
    folder = _settings_dir()
    if folder is None or not (folder / _SCHEMATIC).is_file():
        raise KiCadError("Open KiCad 11 and its Schematic Editor once, then close them and try again.")
    if kicad_is_running():
        raise KiCadError("Close KiCad first. It would overwrite the settings when it closes.")

    common = _read(folder / _COMMON)
    schematic = _read(folder / _SCHEMATIC)
    if not common or not schematic:
        raise KiCadError("KiCad's settings could not be read.")
    _section(common, "api")["enable_server"] = True

    remote = _section(schematic, "remote_symbols")
    provider = _provider_id(panel_address)
    others = [
        entry for entry in remote.get("providers") or []
        # An older address of KiAssist would only show an error.
        if entry.get("display_name_override") != "KiAssist" and entry.get("provider_id") != provider
    ]
    if not others:
        remote["library_prefix"] = library_prefix({**remote, "providers": []})
    remote["providers"] = [*others, {
        "provider_id": provider,
        "metadata_url": panel_address,
        "display_name_override": "KiAssist",
        "last_account_label": "",
        "last_auth_status": "signed_out",
    }]
    remote["last_used_provider_id"] = provider
    _section(schematic, "aui")["remote_symbol_show"] = True
    _write(folder / _COMMON, common)
    _write(folder / _SCHEMATIC, schematic)
    change_button(True)


def change_button(wanted: bool) -> None:
    """Add the button to the PCB Editor, or take it away.  KiCad may be running."""
    plugins = plugins_dir()
    if plugins is None:
        raise KiCadError("The button needs KiCad 11.")
    if wanted:
        board_button.add(plugins)
    else:
        board_button.remove(plugins)


def refresh_button() -> None:
    """Let a button that is there start the KiAssist that runs now."""
    plugins = plugins_dir()
    try:
        if plugins and board_button.is_added(plugins):
            board_button.add(plugins)
    except KiCadError as exc:
        logger.warning("%s", exc)
