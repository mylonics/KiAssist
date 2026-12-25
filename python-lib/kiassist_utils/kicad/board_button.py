"""KiAssist's button in the toolbar of KiCad's PCB Editor.

The PCB Editor has no panel for a page such as the Schematic Editor's Remote
Symbols.  But KiCad shows a button for every program that a ``plugin.json`` in
its folder for plugins names, and runs it when the button is pressed.  This
one shows KiAssist's dock.

KiCad reads that folder each time its PCB Editor opens, so it may run while the
button is added.  It shows only buttons that have a picture.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Dict

from .session import KiCadError

#: Of the plugin.  KiCad wants a name of at least three parts.
IDENTIFIER = "io.github.mylonics.kiassist"
#: What :func:`kiassist_utils.main.main` is started with.
SHOW_DOCK = "--dock"

_PICTURES = ("button-24.png", "button-48.png")
_DATA = Path(__file__).parent / "data"


def _folder(plugins: Path) -> Path:
    return plugins / IDENTIFIER


def _script() -> str:
    return "dock.cmd" if sys.platform == "win32" else "dock.sh"


def _start() -> bytes:
    """Return the program that KiCad runs: it starts this KiAssist and does not wait for it.

    KiCad's environment is made for the Python in KiCad.
    """
    source = Path(__file__).resolve().parents[2]
    packed = bool(getattr(sys, "frozen", False))
    if sys.platform == "win32":
        lines = ["@echo off", 'set "PYTHONHOME="', f'set "PYTHONPATH={"" if packed else source}"']
        module = "" if packed else " -m kiassist_utils.main"
        lines.append(f'start "" "{sys.executable}"{module} {SHOW_DOCK}')
        # The shell reads it in the letters of the computer's region.
        return "\r\n".join([*lines, ""]).replace("%", "%%").encode("oem")

    def quoted(path: object) -> str:
        return "'" + str(path).replace("'", "'\\''") + "'"

    lines = ["#!/bin/sh", "unset PYTHONHOME PYTHONPATH"]
    if not packed:
        lines.append(f"export PYTHONPATH={quoted(source)}")
    module = "" if packed else " -m kiassist_utils.main"
    lines.append(f"{quoted(sys.executable)}{module} {SHOW_DOCK} >/dev/null 2>&1 &")
    return "\n".join([*lines, ""]).encode()


def _files() -> Dict[str, bytes]:
    description = {
        "$schema": "https://go.kicad.org/api/schemas/v1",
        "identifier": IDENTIFIER,
        "name": "KiAssist",
        "description": "Shows KiAssist's dock beside the board",
        "runtime": {"type": "exec"},
        "actions": [{
            "identifier": "dock",
            "name": "KiAssist",
            "description": "Show KiAssist's dock: what the board misses, other footprints, and the assistant",
            "show-button": True,
            "scopes": ["pcb"],
            "entrypoint": _script(),
            "icons-light": list(_PICTURES),
            "icons-dark": list(_PICTURES),
        }],
    }
    return {
        **{name: (_DATA / name).read_bytes() for name in _PICTURES},
        _script(): _start(),
        "plugin.json": (json.dumps(description, indent=2) + "\n").encode(),
    }


def is_added(plugins: Path) -> bool:
    """Say if KiCad has the button, for this KiAssist or for one that was somewhere else."""
    return (_folder(plugins) / "plugin.json").is_file()


def add(plugins: Path) -> None:
    """Put the button into KiCad's folder for *plugins*, or bring it up to date.

    Raises:
        KiCadError: The files cannot be written.
    """
    folder = _folder(plugins)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name, content in _files().items():
            file = folder / name
            if not file.is_file() or file.read_bytes() != content:
                file.write_bytes(content)
        (folder / _script()).chmod(0o755)
    except (OSError, UnicodeError) as exc:
        raise KiCadError(f"The button could not be added to KiCad's folder {folder}: {exc}") from exc


def remove(plugins: Path) -> None:
    """Take the button away."""
    if is_added(plugins):
        shutil.rmtree(_folder(plugins), ignore_errors=True)
