"""Lets KiCad read a changed library before it replaces the user's file."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from .cli import find_kicad_cli, run_kicad_cli
from .session import KiCadError


def _loads(file: Path, suffix: str) -> bool:
    cli = find_kicad_cli()
    with tempfile.TemporaryDirectory(prefix="kiassist-library-", ignore_cleanup_errors=True) as folder:
        if suffix == ".kicad_mod":  # KiCad only takes a folder of footprints
            source, target = Path(folder) / "in.pretty", Path(folder) / "out.pretty"
            source.mkdir()
            shutil.copyfile(file, source / "footprint.kicad_mod")
            command = "fp"
        else:
            source, target = Path(folder) / "in.kicad_sym", Path(folder) / "out.kicad_sym"
            shutil.copyfile(file, source)
            command = "sym"
        code, _, _ = run_kicad_cli(cli.path, [command, "upgrade", "--force", "-o", str(target), str(source)])
        return code == 0


def kicad_loads(library: str | os.PathLike) -> Optional[bool]:
    """Say if KiCad can load a symbol library, a footprint, or a folder of footprints; ``None`` without KiCad."""
    library, cli = Path(library), find_kicad_cli()
    if cli is None:
        return None
    if library.suffix != ".pretty":
        return library.suffix not in (".kicad_sym", ".kicad_mod") or _loads(library, library.suffix)
    with tempfile.TemporaryDirectory(prefix="kiassist-library-", ignore_cleanup_errors=True) as folder:
        code, _, _ = run_kicad_cli(cli.path, ["fp", "upgrade", "--force", "-o", str(Path(folder) / "out.pretty"), str(library)])
        return code == 0


def check_library(file: str | os.PathLike, original: str | os.PathLike) -> None:
    """Raise :class:`KiCadError` when KiCad cannot load *file*.

    *original* is the file it is about to replace.  Without KiCad there is
    nothing to check with, and nothing happens.
    """
    original = Path(original)
    cli = find_kicad_cli()
    if cli is None or original.suffix not in (".kicad_sym", ".kicad_mod") or _loads(Path(file), original.suffix):
        return
    problem = f"KiCad {cli.version_text} cannot load the result, so {original.name} was left as it was."
    if original.exists() and not _loads(original, original.suffix):
        problem += " KiCad cannot load that file either. The library analyzer may be able to repair it."
    raise KiCadError(problem)
