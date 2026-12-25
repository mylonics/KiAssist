"""What goes with a message of the user besides its text: files, findings, and the skill it starts.

A file is kept with the project, where the tools can read it.  The model gets
the text of small files with the message, and otherwise where the file is.
"""

from __future__ import annotations

import base64
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence
from xml.etree import ElementTree

from .ai.base import AIImage
from .config_store import kiassist_home, project_store
from .context.skills import list_skills, read_skill
from .datasheets import find_datasheet
from .kicad.firmware_pins import is_firmware
from .kicad.session import KiCadError

_MAX_BYTES = 50_000_000
#: More of a file than this does not go into a message.
_MAX_CHARS = 40_000
#: Files beyond this number make room, the oldest first.
_KEPT = 100
#: A workbook is a compressed file.  This much of it is unpacked.
_MAX_UNPACKED = 30_000_000

_WORKBOOKS = (".xlsx", ".xlsm")
_CANNOT = (
    "KiAssist cannot read {name}. PDFs, pictures, parts lists as CSV or Excel files (.xlsx), and text files "
    "such as .ioc or C code can go with a message."
)
#: Files that another page of KiAssist takes.
_PART_FILES = (".zip", ".kicad_sym", ".kicad_mod", ".step", ".stp")

_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_MAX_IMAGES = 6
_MAX_IMAGE_BYTES = 5 * 1024 * 1024

#: A part or net that was picked in the message box, such as ``@U2``.
_PICKED = re.compile(r"(?<![^\s(])@([^\s@,;()]*[^\s@,;().:!?])")
_SKILL = re.compile(r"/([\w-]+)(?:\s+(.*))?", re.DOTALL)


def read_images(urls: Optional[Sequence[str]], sees: bool = True) -> List[AIImage]:
    """Return the pictures in ``data:`` URLs that a window sent.

    Raises:
        ValueError: They cannot be sent, for example as the model does not see.
    """
    images = []
    for url in urls or []:
        head, _, content = str(url).partition(",")
        media_type = head.removeprefix("data:").removesuffix(";base64")
        if media_type not in _IMAGE_TYPES or not head.endswith(";base64"):
            raise ValueError("Only PNG, JPEG, WebP and GIF pictures can be added.")
        try:
            data = base64.b64decode(content, validate=True)
        except ValueError:
            raise ValueError("A picture could not be read.") from None
        if len(data) > _MAX_IMAGE_BYTES:
            raise ValueError("A picture is too large. 5 MB is the limit.")
        images.append(AIImage(data, media_type))
    if len(images) > _MAX_IMAGES:
        raise ValueError(f"At most {_MAX_IMAGES} pictures fit into a message.")
    if images and not sees:
        raise ValueError("This model cannot see pictures. Choose another model or leave them out.")
    return images


def _folder(project: Optional[str]) -> Path:
    folder = (project_store(project) if project else kiassist_home()) / "files"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def is_added(path: Path) -> bool:
    """Say if the user added this file to a message while no project was open."""
    return path.resolve().is_relative_to((kiassist_home() / "files").resolve())


def _save(folder: Path, name: str, content: bytes) -> Path:
    name = re.sub(r"[^\w.\- ()+]", "_", Path(name.replace("\\", "/")).name).strip(". ")[-100:] or "file"
    path = folder / name
    number = 1
    while path.exists() and path.read_bytes() != content:
        number += 1
        path = folder / f"{Path(name).stem}-{number}{Path(name).suffix}"
    path.write_bytes(content)
    for old in sorted(folder.iterdir(), key=lambda file: file.stat().st_mtime_ns)[:-_KEPT]:
        old.unlink(missing_ok=True)
    return path


def _text_of(content: bytes) -> Optional[str]:
    """Return the text of a file, or ``None`` if it has none."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16", errors="replace")
    if b"\0" in content:
        return None
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def _cells(row: ElementTree.Element, words: Sequence[str]) -> List[str]:
    cells: List[str] = []
    for cell in row.iterfind("{*}c"):
        column = 0
        for letter in re.match(r"[A-Z]*", cell.get("r") or "")[0]:
            column = column * 26 + ord(letter) - 64
        cells += [""] * (column - 1 - len(cells))  # empty cells are left out
        value = cell.findtext("{*}v") or ""
        if cell.get("t") == "s":
            value = words[int(value)] if value.isdigit() and int(value) < len(words) else ""
        elif cell.get("t") == "inlineStr":
            value = "".join(cell.itertext())
        cells.append(" ".join(value.split()).replace("|", "/"))
    return cells


def _workbook_text(path: Path) -> str:
    """Return the tables of an Excel file as text."""
    with zipfile.ZipFile(path) as book:
        sizes = {entry.filename: entry.file_size for entry in book.infolist()}

        def read(name: str) -> ElementTree.Element:
            if sizes[name] > _MAX_UNPACKED:
                raise ValueError(name)
            return ElementTree.fromstring(book.read(name))

        words = []
        if "xl/sharedStrings.xml" in sizes:
            # A word in several colours is in several pieces.
            words = ["".join(text.text or "" for text in item.iter() if text.tag.endswith("}t")) for item in read("xl/sharedStrings.xml")]
        places = {link.get("Id"): link.get("Target", "") for link in read("xl/_rels/workbook.xml.rels")}
        tables = []
        for sheet in read("xl/workbook.xml").iterfind("{*}sheets/{*}sheet"):
            link = next((value for key, value in sheet.attrib.items() if key.endswith("}id")), "")
            target = places.get(link, "")
            name = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
            if name not in sizes:
                continue
            rows = [_cells(row, words) for row in read(name).iterfind("{*}sheetData/{*}row")]
            lines = [" | ".join(row).rstrip(" |") for row in rows if any(row)]
            if lines:
                tables.append("\n".join([f"Sheet {sheet.get('name')}:", *lines]))
        return "\n\n".join(tables)


def _with_content(about: str, text: str) -> str:
    cut = len(text) > _MAX_CHARS
    if cut:
        text = text[:_MAX_CHARS].rpartition("\n")[0] or text[:_MAX_CHARS]
        about += " It is too long for a message, so its end is missing below. Say so if that matters."
    fence = "`" * max(3, 1 + max(map(len, re.findall("`+", text)), default=0))
    return f"{about}\n{fence}\n{text.strip()}\n{fence}"


def _about(path: Path, name: str, project: Optional[str]) -> str:
    """Return what the model gets of a file."""
    kept = f"The user added the file `{name}`, kept as `{path}`."
    if path.suffix.lower() == ".pdf":
        sheet = find_datasheet(str(path), project)
        pages = f"{sheet.pages} page{'s' if sheet.pages != 1 else ''}"
        return (
            f"The user added the PDF `{name}` ({pages}{f', titled “{sheet.title}”' if sheet.title else ''}). "
            f"Read it with `datasheet_read`, source `{path}`."
        )
    if path.suffix.lower() in _WORKBOOKS:
        try:
            text = _workbook_text(path)
        except (zipfile.BadZipFile, KeyError, ValueError, ElementTree.ParseError):
            raise KiCadError(f"{name} could not be read. Save it as CSV and add that.") from None
        if not text:
            raise KiCadError(f"{name} is empty.")
        return _with_content(kept, text)
    text = _text_of(path.read_bytes())
    if text is None:
        raise KiCadError(_CANNOT.format(name=name))
    if is_firmware(path):
        kept += " `design_firmware_pins` compares its pins with the schematic."
    return _with_content(kept, text)


def for_model(message: str, added: Sequence[Mapping[str, Any]] = (), project: Optional[str] = None) -> str:
    """Return a message as the model gets it: with the names that were picked, what was added, and the skill."""
    text, skill = message, ""
    if (start := _SKILL.fullmatch(message.strip())) and (skill := read_skill(start[1], Path(project) if project else None) or ""):
        text = start[2] or "Do what this skill is for."
        skill = (
            f"[KiAssist, not the user] The user started the skill `{start[1]}` with this message. "
            f"Follow it. It is loaded, so you do not need `load_skill` for it.\n\n{skill}"
        )
    text = _PICKED.sub(r"`\1`", text)
    return "\n\n".join(filter(None, (text, *(str(one.get("text") or "") for one in added), skill)))


class MessageCalls:
    """The calls of the message box."""

    _project_dir: Optional[str]

    def add_file(self, name: str, data: str) -> Dict[str, Any]:
        """Keep a file that goes with a message.

        Args:
            name: As the user calls it.
            data: Its content as a ``data:`` URL.

        Returns:
            ``added``, to be given to ``start_stream_message``.
        """
        suffix = Path(name).suffix.lower()
        if suffix in _PART_FILES:
            return {"success": False, "error": f"{name} belongs to a part. Drop it on the page Parts, which saves it for KiCad."}
        path: Optional[Path] = None
        try:
            content = base64.b64decode(data.partition(",")[2])
            if not content:
                raise KiCadError(f"{name} is empty.")
            if len(content) > _MAX_BYTES:
                raise KiCadError(f"{name} is too large. 50 MB is the limit.")
            path = _save(_folder(self._project_dir), name, content)
            return {"success": True, "added": {"kind": "file", "label": name, "text": _about(path, name, self._project_dir)}}
        except (KiCadError, OSError, ValueError) as exc:
            if path is not None:
                path.unlink(missing_ok=True)
            return {"success": False, "error": str(exc)}

    def get_skills(self) -> Dict[str, Any]:
        """Return the recipes that a message can start."""
        folder = Path(self._project_dir) if self._project_dir else None
        return {"success": True, "skills": [
            {"name": skill.name, "description": skill.description, "source": skill.source} for skill in list_skills(folder)
        ]}
