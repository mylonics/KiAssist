"""Compare a symbol and its footprint with the pin table of the datasheet.

A symbol with two pins swapped passes every other check: ERC and DRC only know
the symbol.  Somebody has to read the datasheet.  A model copies the pin table
of the right package out of it, and everything after that is done here: each
copied row has to be on the page it is said to be from, and then the numbers,
the names and the measures are compared.

What was compared is kept with the project, with a fingerprint of the symbol and
the footprint, so that the check before an order can say what nobody compared.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from ..config_store import project_store
from ..importer.pin_pads import _expand as expand_stacked_pins
from ..kicad_parser.footprint import Footprint
from ..kicad_parser.library import LibraryDiscovery
from ..kicad_parser.models import Position
from ..kicad_parser.symbol_lib import SymbolLibrary
from .circuit import Part, reference_key
from .session import KiCadError

__all__ = ["PartChecks", "Subject", "compare_with_datasheet", "subject_of_drawing", "subject_of_library", "subject_of_part"]

logger = logging.getLogger(__name__)

#: Returns the text of a page of the datasheet.
PageReader = Callable[[int], str]


@dataclass(frozen=True)
class Pad:
    number: str
    x: float
    y: float
    width: float
    height: float


@dataclass
class Subject:
    """A symbol with its footprint."""

    name: str  #: a reference such as ``U1``, or the name of the symbol
    symbol: str
    footprint: str
    pins: Dict[str, str]  #: the name of each pin, by its number
    pads: List[Pad]
    is_chip: bool = True

    @property
    def fingerprint(self) -> str:
        """Changes when a pin or a pad does."""
        pads = sorted((pad.number, round(pad.x, 3), round(pad.y, 3), round(pad.width, 3), round(pad.height, 3)) for pad in self.pads)
        return hashlib.sha256(json.dumps([sorted(self.pins.items()), pads]).encode()).hexdigest()[:16]


# ------------------------------------------------------------ what to check


def subject_of_part(part: Part, project_dir: str | os.PathLike) -> Subject:
    """Return the symbol as it is in the schematic, with its footprint from the library."""
    pins = {number: pin.name for pin in part.pins for number in expand_stacked_pins(pin.number)}
    return Subject(
        part.reference, part.lib_id, part.footprint, pins, _pads(part.footprint, project_dir), part.prefix in ("U", "IC"),
    )


def subject_of_drawing(name: str, pins: Dict[str, str], footprint: str, project_dir: str | os.PathLike | None) -> Subject:
    """Return a symbol that is in no library yet, with a footprint of the libraries."""
    return Subject(name, name, footprint, pins, _pads(footprint, project_dir))


def subject_of_library(symbol: str, footprint: str, project_dir: str | os.PathLike | None) -> Subject:
    """Return a symbol and a footprint of the libraries, each given as ``LIBRARY:NAME``."""
    library, _, name = symbol.partition(":")
    path = LibraryDiscovery(project_dir).resolve_symbol_library(library) if name else None
    if path is None:
        raise KiCadError(f"There is no symbol library {library!r}. Give the symbol as LIBRARY:NAME.")
    known = SymbolLibrary.load_only(path, name)
    found = known.find_by_name(name)
    if found is not None and found.extends:
        found = known.find_by_name(found.extends)
    if found is None:
        raise KiCadError(f"The library {library} has no symbol {name}.")
    pins = {number: pin.name.strip("~") for pin in found.pins() for number in expand_stacked_pins(pin.number)}
    return Subject(name, symbol, footprint, pins, _pads(footprint, project_dir))


def _pads(footprint: str, project_dir: str | os.PathLike | None) -> List[Pad]:
    """Return the numbered pads of a footprint in the libraries; none if it is not there."""
    library, _, name = footprint.partition(":")
    folder = LibraryDiscovery(project_dir).resolve_footprint_library(library) if name else None
    file = folder / f"{name}.kicad_mod" if folder else None
    if file is None or not file.is_file():
        return []
    try:
        pads = Footprint.load(file).pads
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", file, exc)
        return []
    found = []
    for pad in pads:
        width, height = pad.size
        if round((pad.position.angle or 0) / 90) % 2:
            width, height = height, width
        if pad.number and pad.type != "np_thru_hole":
            found.append(Pad(pad.number, pad.position.x, pad.position.y, width, height))
    return found


# ------------------------------------------------------------------- names

#: Names that makers and symbols use for the same thing.
_SAME = [
    {"GND", "VSS", "GROUND", "0V", "EP", "EPAD", "PAD", "DAP", "TP", "THERMALPAD", "EXPOSEDPAD", "PWRPAD", "POWERPAD"},
    {"IN", "VIN", "VI", "INPUT"}, {"OUT", "VOUT", "VO", "OUTPUT"}, {"VCC", "VDD", "V+", "VS", "VS+", "VSUPPLY", "VSUP"},
    {"VEE", "V-", "VS-"}, {"EN", "ENABLE", "ON"}, {"FB", "ADJ", "VFB", "VADJ", "FEEDBACK"},
    {"NC", "NOCONNECT", "NOTCONNECTED", "DNC", "DONOTCONNECT", "NOCONNECTION"},
    {"RST", "RESET", "NRST", "NRESET", "RSTN", "RESETN", "RSTB", "RESETB"},
    {"BOOT", "BST", "CB", "CBOOT", "BS", "BOOTSTRAP", "VBST"}, {"SW", "LX", "PH", "PHASE", "VSW"},
    {"G", "GATE"}, {"S", "SOURCE"}, {"D", "DRAIN"}, {"B", "BASE"}, {"C", "COLLECTOR"}, {"E", "EMITTER"},
    {"A", "ANODE"}, {"K", "CATHODE", "KATHODE"}, {"TX", "TXD"}, {"RX", "RXD"}, {"COMP", "COMPENSATION"},
    *({"GND", ground} for ground in ("AGND", "PGND", "DGND", "SGND", "GNDA", "GNDP", "GNDD")),
    {"PG", "PGOOD", "POWERGOOD"}, {"SS", "SOFTSTART"}, {"DP", "D+"}, {"DM", "DN", "D-"},
]
_GROUND_PAD = {"EP", "EPAD", "PAD", "DAP", "TP", "THERMALPAD", "EXPOSEDPAD", "PWRPAD", "POWERPAD", "THERMAL", "EXPOSED"}


def _plain(name: str) -> str:
    """Return a name without its bar, spaces and the like: ``RESET`` for ``~{RESET}``."""
    name = name.upper().replace("\u2212", "-").replace("\u2013", "-")
    name = re.sub(r"^\+(?=\w)(.+)$", r"\1+", name)  # +IN
    name = re.sub(r"^-(?=\w)(.+)$", r"\1-", name)
    return re.sub(r"[^A-Z0-9+\-]", "", name)


def _names(name: str) -> Set[str]:
    """Return every name in a text such as ``PA9/USART1_TX (boot)``.

    Spaces do not separate names: ``OUT A`` is not ``OUT B``.
    """
    found = {_plain(name), *(_plain(part) for part in re.split(r"[/,;()]", name))}
    return {part for part in found if part.strip("+-")} or found - {""}


def _same(one: str, other: str) -> bool:
    return bool(_names(one) & _names(other))


def _alike(one: str, other: str) -> bool:
    """Say if the names are different words for one thing."""
    a, b = _names(one), _names(other)
    if any(a & group and b & group for group in _SAME):
        return True
    # The symbol of an op-amp only says + and -, the datasheet 1IN+ or IN1-.
    for bare, full in ((_plain(one), b), (_plain(other), a)):
        if bare in ("+", "-") and any(name.endswith(bare) or re.search(re.escape(bare) + r"\w?$", name) for name in full):
            return True
    return False


# -------------------------------------------------------------- comparing


@dataclass
class _Report:
    """What the comparison found."""

    wrong: List[str] = field(default_factory=list)
    unclear: List[str] = field(default_factory=list)
    not_compared: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    same: int = 0


def compare_with_datasheet(
    subject: Subject, rows: Sequence[Mapping[str, Any]], pages: Sequence[int], read_page: PageReader,
    package: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare *subject* with the pins that were copied from the datasheet.

    Args:
        rows:      One for each line of the pin table: ``pin`` (a number, or
                   several as ``"4, 7-9"``) and ``name``.  ``symbol_name`` says
                   that the symbol uses another name for the same function.
        pages:     Where the table is.
        read_page: Returns the text of a page.
        package:   Measures of the package or its land pattern in mm:
                   ``pitch``, ``rows_x``, ``rows_y`` (middle to middle),
                   ``exposed_pad`` as ``[width, height]``, and ``page``.

    Returns:
        ``result`` is ``"matches"``, ``"differs"`` or ``"unclear"``.
    """
    if not subject.pins:
        raise KiCadError(f"The symbol of {subject.name} has no pins.")
    wanted = _read_rows(rows)
    texts = {page: read_page(page) for page in dict.fromkeys(pages)}
    if not texts:
        raise KiCadError("Say on which pages the pin table is.")
    report = _Report()
    proven = _on_the_pages(wanted, texts, report)
    wanted = _with_exposed_pad(wanted, subject, report)
    if proven:
        _compare_pins(subject, wanted, report)
    _compare_pads(subject, wanted, report)
    if package:
        _compare_measures(subject, package, texts, read_page, report)
    if subject.is_chip:
        _check_direction(subject, report)
    return {
        "part": subject.name, "symbol": subject.symbol, "footprint": subject.footprint,
        "result": "differs" if report.wrong else "unclear" if report.unclear or not proven else "matches",
        "pins_in_datasheet": len(wanted), "pins_that_match": report.same, "wrong": report.wrong, "unclear": report.unclear,
        "not_compared": report.not_compared, "notes": report.notes, "pages": sorted(texts),
    }


@dataclass(frozen=True)
class _Wanted:
    """A pin as the datasheet has it."""

    number: str
    name: str
    symbol_name: str = ""


def _read_rows(rows: Sequence[Mapping[str, Any]]) -> Dict[str, _Wanted]:
    if isinstance(rows, (str, Mapping)) or not rows:
        raise KiCadError('Give the pin table as a list such as [{"pin": "1", "name": "VIN"}, {"pin": "4, 7-9", "name": "GND"}].')
    found: Dict[str, _Wanted] = {}
    for row in rows:
        numbers = str(row.get("pin", "") if isinstance(row, Mapping) else "").strip()
        name = " ".join(str(row.get("name", "") if isinstance(row, Mapping) else "").split())
        if not numbers or not name:
            raise KiCadError(f"Each row needs pin and name, not {row!r}.")
        for number in expand_stacked_pins(f"[{re.sub(r'\s*[-–]\s*', '-', numbers)}]"):
            if number in found and found[number].name != name:
                raise KiCadError(f"Pin {number} is there twice, as {found[number].name} and {name}. Use the column of one package.")
            found[number] = _Wanted(number, name, str(row.get("symbol_name") or "").strip())
    return found


def _on_the_pages(wanted: Mapping[str, _Wanted], texts: Mapping[int, str], report: _Report) -> bool:
    """Look for every row on the pages.  Only what is there counts as the datasheet's."""
    lines = [line for text in texts.values() for line in text.splitlines()]
    everything = _plain(" ".join(lines))
    missing, apart, columns = [], [], 0
    for pin in wanted.values():
        with_name = [line for line in lines if _says(line, pin.name)]
        with_both = [line for line in with_name if _has_number(line, pin.number)]
        if with_both:
            columns += all(len(re.findall(r"(?<![\w.])[A-H]?\d{1,3}(?![\w.])", line)) > 2 for line in with_both)
        elif with_name or _plain(pin.name) in everything:
            apart.append(f"{pin.number} {pin.name}")
        else:
            missing.append(f"{pin.number} {pin.name}")
    where = f"page{'s' if len(texts) > 1 else ''} {', '.join(map(str, sorted(texts)))}"
    if missing:
        report.unclear.append(f"Not on {where} of the datasheet: {_listed(missing)}. Read the table again.")
    if apart:
        report.unclear.append(
            f"The names are on {where}, but not in one line with their numbers: {_listed(apart)}. Look at a picture of "
            "the page to be sure, and tell the user that this rests on the picture."
        )
    if columns > len(wanted) / 2:
        report.notes.append(
            "The table seems to have a column of numbers for each package. Make sure that the numbers are from the "
            "column of the package that is used."
        )
    return not missing


def _says(line: str, name: str) -> bool:
    """Say if a pin called *name* is in *line*, also when the page writes it as ``V IN``."""
    wanted, words = _plain(name), line.split()
    if len(wanted) > 4:
        return wanted in _plain(line)
    return any(
        wanted == _plain("".join(words[at:at + count])) or count == 1 and wanted in _names(words[at])
        for at in range(len(words)) for count in (1, 2, 3)
    )


def _has_number(line: str, number: str) -> bool:
    if _plain(number) in _GROUND_PAD:
        return any(word in _plain(line) for word in _GROUND_PAD)
    if re.search(rf"(?<![\w.]){re.escape(number)}(?![\w.])", line):
        return True
    # "7-9" on the page stands for pin 8 as well.
    if not number.isdigit():
        return False
    return any(int(a) <= int(number) <= int(b) for a, b in re.findall(r"(?<![\w.])(\d{1,3})\s*[-–]\s*(\d{1,3})(?![\w.])", line))


def _with_exposed_pad(wanted: Dict[str, _Wanted], subject: Subject, report: _Report) -> Dict[str, _Wanted]:
    """Give the pad below the chip the number that the symbol has for it."""
    named = [number for number in wanted if not re.search(r"\d", number) and _plain(number) in _GROUND_PAD]
    if len(named) != 1 or named[0] in subject.pins:
        return wanted
    left = [number for number in subject.pins if number not in wanted]
    if len(left) != 1:
        return wanted
    report.notes.append(f"Pin {left[0]} of the symbol is taken for the exposed pad.")
    pad = wanted.pop(named[0])
    return {**wanted, left[0]: _Wanted(left[0], pad.name, pad.symbol_name)}


def _compare_pins(subject: Subject, wanted: Mapping[str, _Wanted], report: _Report) -> None:
    pins = subject.pins
    if lost := _sorted(set(wanted) - set(pins)):
        report.wrong.append(f"The symbol has no pin {_listed([f'{n} ({wanted[n].name})' for n in lost])}.")
    if extra := _sorted(set(pins) - set(wanted)):
        named = [f"{n} ({pins[n]})" if pins[n] else n for n in extra]
        report.wrong.append(f"The datasheet has no pin {_listed(named)}, but the symbol does.")
    unnamed = []
    for number in _sorted(set(wanted) & set(pins)):
        want, has = wanted[number], pins[number]
        if not has or has == number:
            unnamed.append(number)
            continue
        if _same(want.name, has):
            report.same += 1
            continue
        # The name is there, only at another pin: that is a mistake, whatever the words mean.
        at = [other for other, name in pins.items() if other != number and _same(want.name, name)]
        if at and not (_alike(want.name, has) and _is_repeated(want.name, wanted)):
            report.wrong.append(
                f"Pin {number} is {want.name} in the datasheet, but {has} in the symbol, which has {want.name} on pin {_listed(at)}."
            )
        elif _alike(want.name, has) or want.symbol_name and _same(want.symbol_name, has):
            report.same += 1
        else:
            report.unclear.append(
                f"Pin {number} is {want.name} in the datasheet and {has} in the symbol. If the datasheet says that both "
                "mean the same, give symbol_name with this row."
            )
    if unnamed:
        report.not_compared.append(f"The symbol gives no name to pin {_listed(unnamed)}, so only the number was compared.")


def _is_repeated(name: str, wanted: Mapping[str, _Wanted]) -> bool:
    return sum(_same(name, pin.name) for pin in wanted.values()) > 1


def _compare_pads(subject: Subject, wanted: Mapping[str, _Wanted], report: _Report) -> None:
    if not subject.pads:
        report.not_compared.append(
            f"The footprint {subject.footprint} was not found in the libraries, so its pads were not compared."
            if subject.footprint else "The symbol has no footprint yet, so no pads were compared."
        )
        return
    pads = {pad.number for pad in subject.pads}
    if lost := _sorted(set(wanted) - pads):
        report.wrong.append(f"The footprint has no pad {_listed([f'{n} ({wanted[n].name})' for n in lost])}.")
    if extra := _sorted(pads - set(wanted)):
        report.unclear.append(f"The footprint has pad {_listed(extra)}, which the datasheet does not name.")


# ---------------------------------------------------------------- measures

#: How far a footprint may be from the drawing, in mm.  The land pattern of a
#: maker and that of the IPC differ by this much without any harm.
_PITCH_OFF, _ROWS_OFF, _PAD_OFF = 0.02, 0.45, 0.45


def _compare_measures(
    subject: Subject, package: Mapping[str, Any], texts: Mapping[int, str], read_page: PageReader, report: _Report,
) -> None:
    if not subject.pads:
        return
    text = read_page(int(package["page"])) if package.get("page") else " ".join(texts.values())
    measured = _measure(subject.pads)
    for name, off, what in (
        ("pitch", _PITCH_OFF, "The pitch of the pins"), ("rows_x", _ROWS_OFF, "The distance between the left and the right pads"),
        ("rows_y", _ROWS_OFF, "The distance between the top and the bottom pads"), ("exposed_pad", _PAD_OFF, "The exposed pad"),
    ):
        if package.get(name) in (None, ""):
            continue
        given = package[name] if isinstance(package[name], (list, tuple)) else [package[name]]
        try:
            wanted = [float(value) for value in given]
        except (TypeError, ValueError):
            raise KiCadError(f"{name} must be in millimetres, not {package[name]!r}.") from None
        if unknown := [value for value in wanted if not _is_written(value, text)]:
            report.unclear.append(f"{what}: {', '.join(f'{v:g}' for v in unknown)} mm is not in the text of the page.")
        has = measured.get(name)
        if has is None:
            report.wrong.append(f"{what} is {_size(wanted)} mm in the datasheet, and the footprint has none.")
        elif len(has) == len(wanted) and min(
            max(abs(a - b) for a, b in zip(wanted, order)) for order in (has, has[::-1])
        ) > off:
            report.wrong.append(f"{what} is {_size(wanted)} mm in the datasheet and {_size(has)} mm in the footprint.")
        else:
            report.notes.append(f"{what} fits: {_size(wanted)} mm, {_size(has)} mm in the footprint.")


def _size(values: Iterable[float]) -> str:
    return " x ".join(f"{value:.4g}" for value in values)


def _is_written(value: float, text: str) -> bool:
    number = f"{value:g}"
    forms = {number, f"{value:.1f}", f"{value:.2f}", f"{value:.3f}"}
    forms |= {form[1:] for form in forms if form.startswith("0.")}
    return any(
        re.search(rf"(?<![\d.]){re.escape(form)}(?!\d|\.\d)", text) for form in forms if abs(float(form or "nan") - value) < 1e-9
    )


def _measure(pads: Sequence[Pad]) -> Dict[str, List[float]]:
    exposed = _exposed_pad(pads)
    others = [pad for pad in pads if pad is not exposed and pad.number != getattr(exposed, "number", None)]
    found: Dict[str, List[float]] = {}
    if exposed:
        same = [pad for pad in pads if pad.number == exposed.number]
        found["exposed_pad"] = [
            max(pad.x + pad.width / 2 for pad in same) - min(pad.x - pad.width / 2 for pad in same),
            max(pad.y + pad.height / 2 for pad in same) - min(pad.y - pad.height / 2 for pad in same),
        ]
    if len(others) < 2:
        return found
    gaps: "Counter[float]" = Counter()
    for pad in others:
        near = min(math.hypot(pad.x - other.x, pad.y - other.y) for other in others if other is not pad)
        gaps[round(near, 3)] += 1
    found["pitch"] = [max(gaps, key=lambda gap: (gaps[gap], -gap))]
    for name, middles in (("rows_x", [pad.x for pad in others]), ("rows_y", [pad.y for pad in others])):
        found[name] = [round(max(middles) - min(middles), 3)]
    return found


def _exposed_pad(pads: Sequence[Pad]) -> Optional[Pad]:
    """Return the pad below the chip: far larger than the others, and in the middle of them."""
    if len(pads) < 4:
        return None
    by_size = sorted(pads, key=lambda pad: pad.width * pad.height)
    largest, usual = by_size[-1], by_size[len(by_size) // 2]
    if largest.width * largest.height < 2.5 * usual.width * usual.height:
        return None
    xs, ys = [pad.x for pad in pads], [pad.y for pad in pads]
    inside = min(xs) < largest.x < max(xs) or min(ys) < largest.y < max(ys)
    return largest if inside else None


def _check_direction(subject: Subject, report: _Report) -> None:
    """Chips count their pins against the clock, seen from the top.  A mirrored footprint does not."""
    exposed = _exposed_pad(subject.pads)
    numbered: Dict[int, Pad] = {}
    for pad in subject.pads:
        if pad.number.isdigit() and (exposed is None or pad.number != exposed.number):
            numbered.setdefault(int(pad.number), pad)
    if len(numbered) < 5 or any(not pad.number.isdigit() for pad in subject.pads if exposed is None or pad.number != exposed.number):
        return
    loop = [Position(numbered[number].x, numbered[number].y) for number in sorted(numbered)]
    # Twice the area inside, with a sign.  y points down.
    area = sum(a.x * b.y - b.x * a.y for a, b in zip(loop, [*loop[1:], loop[0]]))
    box = (max(p.x for p in loop) - min(p.x for p in loop)) * (max(p.y for p in loop) - min(p.y for p in loop))
    if box and area > 0.5 * box:
        report.wrong.append("The pads of the footprint are numbered with the clock. It is mirrored, or drawn as seen from below.")


def _sorted(numbers: Iterable[str]) -> List[str]:
    return sorted(numbers, key=reference_key)


def _listed(texts: Sequence[str], most: int = 12) -> str:
    return ", ".join(texts[:most]) + (f" and {len(texts) - most} more" if len(texts) > most else "")


# ----------------------------------------------------------------- keeping


class PartChecks:
    """What was compared with datasheets, kept with the project."""

    def __init__(self, project_dir: str | os.PathLike) -> None:
        self._file = Path(project_dir) / ".kiassist" / "part_checks.json"

    def _all(self) -> Dict[str, Dict[str, Any]]:
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))["parts"]
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Could not read %s: %s", self._file, exc)
            return {}
        return found if isinstance(found, dict) else {}

    def keep(self, subject: Subject, result: Mapping[str, Any], datasheet: Mapping[str, Any]) -> None:
        found = self._all()
        found[subject.fingerprint] = {
            "part": subject.name, "symbol": subject.symbol, "footprint": subject.footprint, "result": result["result"],
            "wrong": result["wrong"], "pages": result["pages"], "datasheet": datasheet.get("title") or datasheet.get("source", ""),
            "date": datetime.now(timezone.utc).date().isoformat(),
        }
        project_store(self._file.parent.parent)
        fresh = self._file.with_suffix(".tmp")
        fresh.write_text(json.dumps({"parts": found}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(fresh, self._file)

    def of(self, subject: Subject) -> Optional[Dict[str, Any]]:
        """Return what was found for *subject* as it is now, if it was compared."""
        return self._all().get(subject.fingerprint)

    def split(self, parts: Iterable[Part], project_dir: str | os.PathLike) -> Tuple[List[Tuple[Part, Dict[str, Any]]], List[Part]]:
        """Return the parts that were compared, with the result, and those that were not."""
        known = self._all()
        done, open_ = [], []
        for part in parts:
            found = known.get(subject_of_part(part, project_dir).fingerprint) if known else None
            if found is not None and found.get("result") != "unclear":
                done.append((part, found))
            else:
                open_.append(part)
        return done, open_
