"""Detect changes to a KiCad project's files."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterator

#: Files that describe the design, plus the project notes.
_TRACKED_SUFFIXES = (".kicad_pro", ".kicad_sch", ".kicad_pcb", ".kicad_dru", ".kicad_sym", ".kicad_mod")
_TRACKED_NAMES = ("KIASSIST.md", "sym-lib-table", "fp-lib-table")
_SKIPPED_DIRS = ("node_modules", "__pycache__")


def project_dir(project_path: str | os.PathLike) -> Path:
    """Return the folder of a project given its folder or ``.kicad_pro`` file."""
    path = Path(project_path)
    return path.parent if path.is_file() or path.suffix == ".kicad_pro" else path


def _tracked_files(root: Path) -> Iterator[Path]:
    for folder, dirs, files in os.walk(root):
        # KiCad's own backups and tool folders are copies, not the design.
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and not d.endswith("-backups") and d not in _SKIPPED_DIRS
        )
        for name in sorted(files):
            if name.endswith(_TRACKED_SUFFIXES) or name in _TRACKED_NAMES:
                yield Path(folder, name)


def project_signature(project_path: str | os.PathLike) -> str:
    """Return a value that changes whenever a file of the project changes."""
    root = project_dir(project_path)
    digest = hashlib.sha256()
    for path in _tracked_files(root):
        try:
            info = path.stat()
        except OSError:
            continue
        digest.update(f"{path.relative_to(root)}:{info.st_mtime_ns}:{info.st_size}\n".encode())
    return digest.hexdigest()
