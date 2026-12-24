"""Helpers for tests that draw schematics with symbols from KiCad's own libraries."""

from __future__ import annotations

import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence

import pytest

from kiassist_utils.kicad.cli import MIN_API_VERSION, find_kicad_cli
from kiassist_utils.kicad.design import write_copy
from kiassist_utils.kicad.drafts import Draft
from kiassist_utils.kicad.editor import create_project
from kiassist_utils.kicad.session import windowless

#: Looked up once, before conftest.py hides it.
_KICAD = find_kicad_cli(MIN_API_VERSION)


def libraries() -> Path:
    """Return the folder with KiCad's own libraries and templates."""
    if _KICAD is None:
        pytest.skip("KiCad 11 is not installed")
    root = _KICAD.path.parents[1]
    for folder in (root / "SharedSupport", root / "share" / "kicad"):
        if (folder / "symbols").is_dir():
            return folder
    return pytest.skip("KiCad's libraries are not installed")


def write_settings(home: Path, symbols: Sequence[str], footprints: Sequence[str]) -> Path:
    """Write settings for KiCad to *home* that list only these libraries."""
    share = libraries()
    folder = home / ".".join(str(part) for part in _KICAD.version[:2])
    folder.mkdir()
    (folder / "kicad_common.json").write_text("{}", encoding="utf-8")  # KiCad was opened before
    for file, tag, kind, suffix, names in (
        ("sym-lib-table", "sym_lib_table", "symbols", ".kicad_sym", symbols),
        ("fp-lib-table", "fp_lib_table", "footprints", ".pretty", footprints),
    ):
        rows = "".join(
            f'(lib (name "{name}") (type "KiCad") (uri "{(share / kind / (name + suffix)).as_posix()}") '
            '(options "") (descr ""))'
            for name in names
        )
        (folder / file).write_text(f"({tag} (version 7) {rows})", encoding="utf-8")
    return home


def empty_schematic(folder: Path) -> Path:
    create_project(folder, "empty")
    return folder / "empty.kicad_sch"


@contextmanager
def opened(draft: Draft) -> Iterator[Any]:
    """Open the schematic a draft leads to."""
    with tempfile.TemporaryDirectory() as folder:
        with windowless(write_copy(draft.design, draft.after, Path(folder).resolve())) as kicad:
            yield kicad.get_schematic()


def part(name: str, lib_id: str, value: str = "", **more: Any) -> Dict[str, Any]:
    return {"name": name, "lib_id": lib_id, **({"value": value} if value else {}), **more}


def net(*pins: str, name: str = "") -> Dict[str, Any]:
    return {"pins": list(pins), **({"net": name} if name else {})}


def block(parts: List[Dict[str, Any]], *connections: Dict[str, Any], **more: Any) -> Dict[str, Any]:
    return {"action": "add_block", "parts": parts, "connections": list(connections), **more}
