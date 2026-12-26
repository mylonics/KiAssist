"""The bill of materials of a design, with stock and prices from JLCPCB.

A part is only looked up by the number the user gave it.  "100nF 0402" fits
thousands of parts, so such a line stays open: KiAssist can suggest parts for
it, but the user has to choose one.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..config_store import kiassist_home, project_store
from ..importer.part_lookup import jlcpcb_parts, same_part_number
from .circuit import Circuit, Part, read_circuit, reference_key
from .design import find_design
from .session import KiCadError
from .values import format_value, parse_value, rated_voltage, tolerance

logger = logging.getLogger(__name__)

_MPN_FIELDS = (
    "MPN", "Manufacturer Part Number", "Mfr Part Number", "Mfr Part No", "Mfr Part", "Mfr PN", "Mfg Part Number",
    "Mfg Part", "Manufacturer Part", "Manufacturer PN", "MFPN", "Part Number", "Part No", "PN",
)
_MANUFACTURER_FIELDS = ("Manufacturer", "Manufacturer Name", "Mfr Name", "Mfr", "Mfg", "MF", "Brand")
_LCSC_FIELDS = (
    "LCSC", "LCSC Part", "LCSC Part Number", "LCSC Part No", "LCSC PN", "JLCPCB Part", "JLCPCB Part Number",
    "JLCPCB PN", "JLCPCB", "JLC", "JLC PN",
)
#: What a part without a number still has to stand.
_RATING_FIELDS = (("Voltage Rating", "Rated Voltage", "Voltage"), ("Tolerance",))
#: What people write into a field to say that there is nothing.
_NOTHING = {"", "~", "-", "--", "?", "n/a", "na", "none", "tbd", "dnp", "generic"}
_LCSC_NUMBER = re.compile(r"C\d+")
#: Footprints of holes and copper that are made with the board, so there is nothing to buy.
_PART_OF_BOARD = re.compile(
    r"(MountingHole|Fiducial|NetTie|Symbol):|TestPoint:TestPoint_(Pad|THTPad|Plated_Hole)|Jumper:SolderJumper"
)

#: Two-sided parts that a value and a size describe well enough to search for.
_GENERIC = {"R": "Ω", "C": "F", "L": "H"}
_SIZE = re.compile(r"(?:^|_)(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?:_|$)")
_AMOUNT = re.compile(r"(\d+(?:\.\d+)?\s?[pnuµμmkMG]?)(Ω|F|H)(?![A-Za-z])")

#: A basic part that JLCPCB always lists, to tell "not found" from "no answer".
KNOWN_PART = "C1525"
_MAX_AGE = timedelta(days=1)
_SUGGESTIONS = 3
#: How many answers to wait for at the same time.
_SIDE_BY_SIDE = 4


@dataclass(frozen=True)
class Offer:
    """A part in JLCPCB's catalogue."""

    lcsc: str
    mpn: str
    manufacturer: str = ""
    description: str = ""
    package: str = ""
    stock: int = 0
    #: Basic parts are always loaded on JLCPCB's machines, so they cost no extra fee.
    basic: bool = False
    min_quantity: int = 1
    url: str = ""
    #: ``(from this quantity, US dollars per part)``, smallest quantity first
    prices: Tuple[Tuple[int, float], ...] = ()
    checked: str = ""  #: when JLCPCB said so, in ISO format

    def purchase(self, needed: int) -> Tuple[int, Optional[float]]:
        """Return how many to buy to have *needed*, and the price of each."""
        quantity = max(needed, self.min_quantity, self.prices[0][0] if self.prices else 1)
        reached = [price for start, price in self.prices if start <= quantity]
        return quantity, reached[-1] if reached else None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lcsc": self.lcsc, "mpn": self.mpn, "manufacturer": self.manufacturer, "description": self.description,
            "package": self.package, "stock": self.stock, "basic": self.basic, "min_quantity": self.min_quantity,
            "url": self.url, "prices": [{"quantity": q, "price": p} for q, p in self.prices], "checked": self.checked,
        }


@dataclass
class BomLine:
    """Parts that are bought as one."""

    value: str
    footprint: str  #: with its library
    references: List[str]
    mpn: str = ""
    manufacturer: str = ""
    lcsc: str = ""
    description: str = ""
    rating: str = ""  #: voltage and tolerance, of parts without a part number
    on_board: bool = True
    #: ``""`` before asking, then ``"found"``, ``"open"`` (needs a part number), ``"unclear"`` (the user has to
    #: decide), ``"not_found"`` or ``"no_answer"``.
    status: str = ""
    note: str = ""
    offer: Optional[Offer] = None
    #: Parts the user can choose from.  Never used without asking.
    suggestions: List[Offer] = field(default_factory=list)
    #: The line of the design with the same value and footprint, when that one has a part number and this one has not.
    twin: Optional[BomLine] = None

    @property
    def quantity(self) -> int:
        """Parts per board."""
        return len(self.references)

    @property
    def has_part_number(self) -> bool:
        return bool(self.mpn or self.lcsc)

    @property
    def package(self) -> str:
        """The footprint without its library."""
        return self.footprint.rpartition(":")[2]

    @property
    def lcsc_number(self) -> str:
        """The number to order by: the user's, or that of the part with exactly this MPN."""
        return self.lcsc or (self.offer.lcsc if self.offer else "")

    def cost(self, boards: int) -> Optional[float]:
        """Return the price in US dollars of the parts for *boards*, if known."""
        if self.offer is None:
            return None
        quantity, price = self.offer.purchase(self.quantity * boards)
        return None if price is None else quantity * price

    def enough_stock(self, boards: int) -> Optional[bool]:
        return None if self.offer is None else self.offer.stock >= self.offer.purchase(self.quantity * boards)[0]

    def to_dict(self, boards: int) -> Dict[str, Any]:
        found: Dict[str, Any] = {
            "references": self.references, "quantity": self.quantity, "needed": self.quantity * boards,
            "value": self.value, "footprint": self.footprint, "mpn": self.mpn, "manufacturer": self.manufacturer,
            "lcsc": self.lcsc, "status": self.status, "note": self.note,
        }
        if self.offer:
            quantity, price = self.offer.purchase(self.quantity * boards)
            cost = self.cost(boards)
            found["offer"] = {
                **self.offer.to_dict(), "buy": quantity, "unit_price": price,
                "cost": None if cost is None else round(cost, 4), "enough_stock": self.enough_stock(boards),
            }
        if self.suggestions:
            found["suggestions"] = [offer.to_dict() for offer in self.suggestions]
        return found


@dataclass
class Bom:
    """The parts to buy for a number of boards."""

    lines: List[BomLine]
    #: Parts that are in the design but not placed ("do not populate").
    not_placed: List[BomLine] = field(default_factory=list)
    #: Parts the design leaves out of the bill of materials, and holes and pads that are made with the board.
    excluded: List[BomLine] = field(default_factory=list)
    boards: int = 1
    #: Things about the design that make this list incomplete.
    notes: List[str] = field(default_factory=list)
    project_dir: Optional[Path] = None
    has_offers: bool = False

    def missing(self, numbers: bool = True) -> List[str]:
        """Say in sentences what is not known about the parts, with or without the part numbers that are missing."""
        said = list(self.notes)
        for line in self.lines:
            who = f"{listed(line.references)} ({', '.join(filter(None, (line.value or 'no value', line.package)))})"
            has = "has" if line.quantity == 1 else "have"
            if not line.has_part_number:
                if numbers:
                    said.append(f"{who} {has} no part number.{' ' + line.note if line.note else ''}")
            elif line.status in ("not_found", "unclear", "no_answer"):
                said.append(f"{who}: {line.note}")
            if not line.footprint:
                said.append(f"{who} {has} no footprint.")
        return said

    def cost(self) -> Dict[str, Any]:
        """Return what the parts cost, as far as it is known."""
        costs = [line.cost(self.boards) for line in self.lines]
        total = sum(cost for cost in costs if cost is not None)
        unknown = [reference for line, cost in zip(self.lines, costs) if cost is None for reference in line.references]
        times = [line.offer.checked for line in self.lines if line.offer]
        # Else whoever reads this adds up the lines again to say what can really be bought there.
        short = [(line, cost) for line, cost in zip(self.lines, costs) if cost and not line.enough_stock(self.boards)]
        lacking = {"not_enough_stock": {
            "references": [reference for line, _ in short for reference in line.references],
            "cost": round(sum(cost for _, cost in short), 2), "note": "JLCPCB has too few of them. Their cost is in the total.",
        }} if short else {}
        return {
            "currency": "USD", "total": round(total, 2), "per_board": round(total / self.boards, 4),
            "complete": not unknown, "without_price": unknown, **lacking,
            "not_basic": sum(1 for line in self.lines if line.offer and not line.offer.basic),
            "checked": min(times, default=""),
            "note": "Parts only. Shipping, assembly and JLCPCB's fee for each kind of part that is not basic "
                    "come on top.",
        }

    def to_dict(self) -> Dict[str, Any]:
        found: Dict[str, Any] = {
            "boards": self.boards,
            "lines": [line.to_dict(self.boards) for line in self.lines],
            "not_placed": [line.to_dict(self.boards) for line in self.not_placed],
            "excluded": [line.to_dict(self.boards) for line in self.excluded],
            "part_count": sum(line.quantity for line in self.lines),
            "missing": self.missing(),
        }
        if self.has_offers:
            found["cost"] = self.cost()
        return found

    def brief(self) -> Dict[str, Any]:
        """The same as :meth:`to_dict` for a model: without what is empty and what the other fields say already.

        The list of a design with 84 lines and prices is half as long, and is read in one go more often.
        """
        found = self.to_dict()
        for line in found["lines"]:
            offer = line.get("offer", {})
            for one in (offer, *line.get("suggestions", ())):
                for name in ("prices", "checked", "url", "package"):
                    one.pop(name, None)
            for name in ("lcsc", "mpn", "manufacturer"):
                if offer.get(name) == line[name]:
                    del line[name]
            if line["status"] == "found":
                del line["status"]
            if offer.get("enough_stock"):
                del offer["enough_stock"]  # the lines with too few have a note
            if offer.get("min_quantity", 0) <= line["needed"]:
                offer.pop("min_quantity", None)
        # That nothing is missing is worth saying.
        return {**_without_empty(found), "missing": found["missing"]}


def _without_empty(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _without_empty(inner) for name, inner in value.items() if inner not in ("", [], None)}
    return [_without_empty(inner) for inner in value] if isinstance(value, list) else value


def listed(references: Sequence[str], most: int = 12) -> str:
    """Return the first *references* as text, and how many more there are."""
    more = len(references) - most
    return ", ".join(references[:most]) + (f" and {more} more" if more > 0 else "")


# --------------------------------------------------------------- the list


def _text(part: Part, names: Iterable[str]) -> str:
    found = part.field_named(*names).strip()
    return "" if found.lower() in _NOTHING else found


def _lcsc_number(part: Part) -> str:
    # "Supplier Part" can also hold the number of another shop.
    candidates = (_text(part, _LCSC_FIELDS).upper(), part.field_named("Supplier Part").strip().upper())
    return next((number for number in candidates if _LCSC_NUMBER.fullmatch(number)), "")


def _line_of(part: Part) -> BomLine:
    mpn, lcsc = _text(part, _MPN_FIELDS), _lcsc_number(part)
    return BomLine(
        part.value.strip(), part.footprint, [part.reference], mpn, _text(part, _MANUFACTURER_FIELDS), lcsc,
        part.description,
        "" if mpn or lcsc else " ".join(filter(None, (_text(part, names) for names in _RATING_FIELDS))), part.on_board,
    )


def _grouped(parts: Iterable[Part]) -> List[BomLine]:
    groups: Dict[Tuple[Any, ...], List[BomLine]] = {}
    for part in sorted(parts, key=lambda part: reference_key(part.reference)):
        line = _line_of(part)
        number = re.sub(r"\s", "", line.mpn).upper()
        same = groups.setdefault((line.value, line.footprint, number, line.rating, line.on_board), [])
        # Two LCSC numbers are two things to buy, a missing one is just missing.
        known = next((other for other in same if other.lcsc == line.lcsc), None)
        if known is None and line.mpn:
            known = next((other for other in same if not other.lcsc or not line.lcsc), None)
        if known is None:
            same.append(line)
            continue
        known.references += line.references
        for name in ("lcsc", "manufacturer", "description"):
            if not getattr(known, name):
                setattr(known, name, getattr(line, name))
    lines = [line for same in groups.values() for line in same]
    return sorted(lines, key=lambda line: reference_key(line.references[0]))


def bill_of_materials(circuit: Circuit, boards: int = 1, project_dir: str | os.PathLike | None = None) -> Bom:
    """Return the parts of *circuit*, grouped by value, footprint and part number.

    Args:
        circuit:     The design, see :func:`~kiassist_utils.kicad.circuit.read_circuit`.
        boards:      How many boards the parts are for.
        project_dir: Where the answers of JLCPCB are kept for a day.
    """
    _check_boards(boards)
    parts = list(circuit.parts.values())
    bought, excluded = [], []
    for part in parts:
        (bought if part.in_bom and not _PART_OF_BOARD.match(part.footprint) else excluded).append(part)
    bom = Bom(
        lines=_grouped(part for part in bought if not part.dnp),
        not_placed=_grouped(part for part in bought if part.dnp),
        excluded=_grouped(excluded),
        boards=boards, project_dir=Path(project_dir) if project_dir else None,
    )
    if shared := [part for part in parts if part.shared_by > 1]:
        names = ", ".join(f"{part.reference} ({part.shared_by} parts)" for part in shared)
        bom.notes.append(
            f"Several parts have the same reference and are counted as one, so there are too few in this list: {names}. "
            "Give each a number of its own first."
        )
    for part in parts:
        written = _text(part, _LCSC_FIELDS)
        if re.search(r"\d", written) and not _LCSC_NUMBER.fullmatch(written.upper()):
            bom.notes.append(f"{part.reference}: {written!r} is not an LCSC number. They look like C1525.")
    _name_twins(bom.lines)
    return bom


def read_bom(
    path: str | os.PathLike, boards: int = 1, *, prices: bool = False, cancel: Optional[threading.Event] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> Bom:
    """Return the parts to buy for the design at *path*, with changes that are not saved in KiCad.

    With *prices*, JLCPCB is asked for them, see :func:`add_offers`.
    """
    _check_boards(boards)
    bom = bill_of_materials(read_circuit(path), boards, find_design(path).folder)
    return add_offers(bom, boards, cancel, progress) if prices else bom


def _name_twins(lines: List[BomLine]) -> None:
    """Say where the design itself has a part number for the same value and footprint."""
    for line in lines:
        if line.has_part_number:
            continue
        twins = [
            other for other in lines
            if other.has_part_number and (other.value, other.footprint) == (line.value, line.footprint)
        ]
        if len(twins) == 1:
            line.twin = twins[0]
            number = twins[0].mpn or twins[0].lcsc
            line.note = f"{listed(twins[0].references, 3)} with the same value and footprint: {number}."


def _check_boards(boards: int) -> None:
    if isinstance(boards, bool) or not isinstance(boards, int) or boards < 1:
        raise KiCadError(f"The number of boards must be 1 or more, not {boards!r}.")


# --------------------------------------------------------------- stock and prices


class _Answers:
    """What JLCPCB said about a search, kept for a day."""

    _lock = threading.Lock()

    def __init__(self, project_dir: Optional[Path], cancel: Optional[threading.Event]) -> None:
        self._project_dir = project_dir
        self._cancel = cancel
        self._file = (project_dir / ".kiassist" if project_dir else kiassist_home()) / "offers.json"
        self._known = self._read()
        self._reachable = True
        #: Several searches run side by side.
        self._changing = threading.Lock()

    def _read(self) -> Dict[str, Any]:
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))["answers"]
            return {key: answer for key, answer in found.items() if _fresh(answer["checked"])}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Prices kept from earlier could not be read: %s", exc)
            return {}

    def _write(self) -> None:
        try:
            with self._lock:
                if self._project_dir:
                    project_store(self._project_dir)
                self._file.parent.mkdir(parents=True, exist_ok=True)
                fresh = self._file.with_suffix(".tmp")
                text = json.dumps({"answers": self._known}, indent=1, ensure_ascii=False) + "\n"
                fresh.write_text(text, encoding="utf-8")
                os.replace(fresh, self._file)
        except OSError as exc:  # the answers are still good for this time
            logger.warning("Prices could not be kept: %s", exc)

    def stop_if_asked(self) -> None:
        if is_cancelled() or self._cancel is not None and self._cancel.is_set():
            raise Cancelled("Stopped by the user.")

    def has(self, search: str) -> bool:
        return search.upper() in self._known

    def ask(self, search: str, limit: int = 10) -> Optional[List[Offer]]:
        """Return the parts JLCPCB lists for *search*, or ``None`` without an answer."""
        self.stop_if_asked()
        key = search.upper()
        if key not in self._known:
            if not self._reachable:
                return None
            rows = jlcpcb_parts(search, limit)
            if not rows:  # also when the request failed
                self.stop_if_asked()
                with self._changing:
                    self._reachable = self._reachable and bool(jlcpcb_parts(KNOWN_PART, 1))
                if not self._reachable:
                    return None
            with self._changing:
                self._known[key] = {"checked": datetime.now(timezone.utc).isoformat(timespec="seconds"), "parts": rows}
                self._write()
        answer = self._known[key]
        return [offer_of(row, answer["checked"]) for row in answer["parts"]]

    def ask_all(self, searches: Sequence[Tuple[str, int]], progress: Optional[Callable[[str], None]] = None) -> None:
        """Ask for several searches, each with its limit, at the same time.  :meth:`ask` then has their answers."""
        left = [(search, limit) for search, limit in dict.fromkeys(searches) if not self.has(search)]
        if progress and left:
            progress(f"Asking JLCPCB for {'stock and prices' if len(left) > 1 else left[0][0]}")
        pool = ThreadPoolExecutor(_SIDE_BY_SIDE, thread_name_prefix="jlcpcb")
        try:
            asked = [pool.submit(copy_context().run, self.ask, search, limit) for search, limit in left]
            for number, answer in enumerate(as_completed(asked), start=1):
                answer.result()
                if progress and number < len(left):
                    progress(f"Asking JLCPCB for stock and prices, {number} of {len(left)} parts done")
                self.stop_if_asked()
        finally:  # whoever stops it does not wait for the answers that are on their way
            pool.shutdown(wait=False, cancel_futures=True)


def _fresh(checked: str) -> bool:
    age = datetime.now(timezone.utc) - datetime.fromisoformat(checked)
    return timedelta() <= age < _MAX_AGE


def offer_of(row: Dict[str, Any], checked: str) -> Offer:
    """Return a row of :func:`~..importer.part_lookup.jlcpcb_parts` as an offer."""
    prices = sorted((int(step["quantity"]), float(step["price"])) for step in row.get("price_breaks") or [])
    return Offer(
        lcsc=row.get("lcsc_pn") or "", mpn=row.get("mpn") or "", manufacturer=row.get("brand") or "",
        description=row.get("description") or "", package=row.get("package") or "", stock=int(row.get("stock") or 0),
        basic=bool(row.get("basic")), min_quantity=int(row.get("min_qty") or 1), url=row.get("url") or "",
        prices=tuple(prices), checked=checked,
    )


def add_offers(
    bom: Bom, boards: int, cancel: Optional[threading.Event] = None, progress: Optional[Callable[[str], None]] = None,
    *, suggest: bool = True,
) -> Bom:
    """Ask JLCPCB for the stock and price of every line with a part number.

    Only part numbers are sent, and for resistors, capacitors and inductors
    without one their value and size, such as ``100nF 0402``.

    Args:
        boards:   How many boards to buy parts for.
        cancel:   Set to stop.  What was found until then is kept.
        progress: Is told what is being looked up.
        suggest:  Also look for basic parts for lines without a part number.

    Raises:
        Cancelled: The user stopped it.
    """
    _check_boards(boards)
    bom.boards, answers = boards, _Answers(bom.project_dir, cancel)
    searches = [(line, search) for line in bom.lines if (search := _search_of(line, suggest))]
    answers.ask_all([(search, 10 if line.has_part_number else 20) for line, search in searches], progress)
    for line, search in searches:
        if line.has_part_number:
            _find_offer(line, boards, answers.ask(search))
        elif found := answers.ask(search, 20):
            line.suggestions = _fitting(line, boards, found)
    for line in bom.lines:
        if not line.has_part_number:
            line.status = "open"
            line.note = " ".join(filter(None, [line.note, _choice(line.suggestions)]))
    bom.has_offers = True
    return bom


def _search_of(line: BomLine, suggest: bool) -> str:
    if line.has_part_number:
        return line.lcsc or line.mpn
    return _generic_search(line) if suggest else ""


def buying_details(part: Part) -> Dict[str, Any]:
    """Return what the design says about a part for buying it, and the words to search for it with."""
    line = _line_of(part)
    # A value like "Conn_01x04" describes the symbol, and no shop knows it.
    value = "" if re.match(r"(?i)conn_|~?$", line.value) else line.value
    # A word such as "green" says something only with what the part is.
    kind = part.lib_id.rpartition(":")[2].replace("_", " ")
    if value and not re.search(r"\d", value) and kind and kind.lower() != value.replace("_", " ").lower():
        value = " ".join(filter(None, (kind, value, _size_of(line))))
    return {
        "value": line.value, "size": _size_of(line), "package": line.package, "mpn": line.mpn, "manufacturer": line.manufacturer,
        "lcsc": line.lcsc, "search": line.mpn or _search_of(line, True) or value,
    }


def field_for(part: Part, kind: Literal["mpn", "manufacturer", "lcsc"]) -> str:
    """Return the name of the field that *part* keeps this in, or the one the importer uses."""
    names, new = {
        "mpn": (_MPN_FIELDS, "MPN"), "manufacturer": (_MANUFACTURER_FIELDS, "MF"), "lcsc": (_LCSC_FIELDS, "LCSC"),
    }[kind]
    return part.name_of_field(*names) or new


def _choice(suggestions: List[Offer]) -> str:
    if not suggestions:
        return "Choose a part and enter its number in the schematic."
    names = " or ".join(f"{offer.mpn} ({offer.lcsc})" for offer in suggestions)
    return f"JLCPCB has {names} as a basic part. Choose one and enter its number in the schematic."


def _find_offer(line: BomLine, boards: int, found: Optional[List[Offer]]) -> None:
    line.offer, line.suggestions, line.note = None, [], ""
    number = line.lcsc or line.mpn
    if found is None:
        line.status, line.note = "no_answer", "JLCPCB did not answer. Try again later."
        return
    if line.lcsc:
        exact = [offer for offer in found if offer.lcsc.upper() == line.lcsc]
    else:
        exact = _by_manufacturer([offer for offer in found if same_part_number(offer.mpn, line.mpn)], line.manufacturer)
    if not exact:
        line.status, line.note = "not_found", f"JLCPCB does not list {number}."
        return
    if line.lcsc and line.mpn and not _alike(exact[0].mpn, line.mpn):
        line.status, line.suggestions = "unclear", exact[:1]
        line.note = (
            f"{line.lcsc} is {exact[0].mpn} at JLCPCB, but the part number in the design is {line.mpn}. "
            "One of them is wrong."
        )
        return
    makers = list(dict.fromkeys(offer.manufacturer for offer in exact))
    if len(makers) > 1:
        exact.sort(key=lambda offer: _rank(offer, line, boards))
        line.status, line.suggestions = "unclear", exact[:_SUGGESTIONS]
        line.note = f"{number} is made by {listed(makers, 4)}. Choose one and enter its LCSC number in the schematic."
        return
    line.offer = min(exact, key=lambda offer: _rank(offer, line, boards))
    line.status = "found"
    needed = line.quantity * boards
    buy = line.offer.purchase(needed)[0]
    if not line.enough_stock(boards):
        line.note = f"JLCPCB has {line.offer.stock} of {number}, and {buy} are needed."
    elif buy > needed:
        line.note = f"JLCPCB sells {number} from {buy} pieces."


def _rank(offer: Offer, line: BomLine, boards: int) -> Tuple[bool, bool, float]:
    """Sort offers: enough of it first, then basic parts, then the price."""
    quantity, price = offer.purchase(line.quantity * boards)
    return offer.stock < quantity, not offer.basic, float("inf") if price is None else quantity * price


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _by_manufacturer(offers: List[Offer], manufacturer: str) -> List[Offer]:
    """Keep the offers of *manufacturer*, if any is recognized as such."""
    wanted = _plain(manufacturer)
    named = [offer for offer in offers if wanted and (
        _plain(offer.manufacturer).startswith(wanted) or wanted.startswith(_plain(offer.manufacturer) or "-")
    )]
    return named or offers


def _alike(a: str, b: str) -> bool:
    """Say if two numbers are the same part, apart from a suffix for the packaging."""
    left, right = _plain(a), _plain(b)
    return left == right or min(len(left), len(right)) >= 5 and (left.startswith(right) or right.startswith(left))


# --------------------------------------------------------------- suggestions


def _size_of(line: BomLine) -> str:
    match = _SIZE.search(line.package)
    return match[1] if match else ""


def _generic_search(line: BomLine) -> str:
    """Return ``"100nF 0402"`` for a line that this describes, or ``""``."""
    unit = _GENERIC.get(reference_key(line.references[0])[0])
    value, size = parse_value(line.value), _size_of(line)
    if unit is None or value is None or not size:
        return ""
    return f"{format_value(value, unit, digits=4).replace('µ', 'u')} {size}"


def _fitting(line: BomLine, boards: int, found: List[Offer]) -> List[Offer]:
    """Return the basic parts in *found* that are in stock and surely have the value of *line*."""
    unit = _GENERIC[reference_key(line.references[0])[0]]
    value = parse_value(line.value)
    volts, spread = rated_voltage(line.value, line.rating), tolerance(line.value, line.rating)

    def fits(offer: Offer) -> bool:
        amounts = [parse_value(text) for text, found_unit in _AMOUNT.findall(offer.description) if found_unit == unit]
        if offer.package != _size_of(line) or not any(_equal(amount, value) for amount in amounts):
            return False
        if volts is not None and (rated_voltage(offer.description) or 0) < volts:
            return False
        if spread is not None and (tolerance(offer.description) or 1) > spread:
            return False
        return offer.basic and offer.stock >= offer.purchase(line.quantity * boards)[0]

    return sorted(filter(fits, found), key=lambda offer: _rank(offer, line, boards))[:_SUGGESTIONS]


def _equal(a: Optional[float], b: Optional[float]) -> bool:
    return a is not None and b is not None and abs(a - b) <= 1e-3 * abs(b)


# --------------------------------------------------------------- files


def to_csv(bom: Bom, style: str = "general") -> str:
    """Return the list as CSV.

    Args:
        style: ``"jlcpcb"`` for the columns JLCPCB's assembly service reads, or
               ``"general"`` with everything that is known.
    """
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    if style == "jlcpcb":
        writer.writerow(["Comment", "Designator", "Footprint", "JLCPCB Part #"])
        for line in bom.lines:
            if line.on_board:
                writer.writerow([line.value, ",".join(line.references), line.package, line.lcsc_number])
    elif style == "general":
        writer.writerow([
            "References", "Quantity per board", "Quantity", "Value", "Footprint", "Manufacturer", "MPN", "LCSC",
            "Description", "Unit price USD", "Cost USD", "Stock", "Checked", "Note",
        ])
        for line in bom.lines:
            offer, needed = line.offer or Offer("", ""), line.quantity * bom.boards
            price, cost = offer.purchase(needed)[1], line.cost(bom.boards)
            writer.writerow([
                ", ".join(line.references), line.quantity, needed, line.value, line.package,
                line.manufacturer or offer.manufacturer, line.mpn or offer.mpn, line.lcsc_number, line.description,
                "" if price is None else price, "" if cost is None else round(cost, 4),
                offer.stock if line.offer else "", offer.checked, line.note,
            ])
        for line in bom.not_placed:
            writer.writerow([
                ", ".join(line.references), 0, 0, line.value, line.package, line.manufacturer, line.mpn, line.lcsc,
                line.description, "", "", "", "", "Not placed",
            ])
    else:
        raise KiCadError(f"There is no list format {style!r}. Use general or jlcpcb.")
    return out.getvalue()


def save_bom(path: str | os.PathLike, boards: int = 1, prices: bool = False, progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Write the list as CSV into the folder of the project, in place of the one from before."""
    bom = read_bom(path, boards, prices=prices, progress=progress)
    content = to_csv(bom).encode("utf-8-sig")  # without the mark a spreadsheet shows \u00b5 and \u03a9 as two letters each
    design = find_design(path)
    file = design.folder / f"{design.root.stem}_bom.csv"
    try:
        if file.exists() and file.read_bytes().split(b"\n")[0] != content.split(b"\n")[0]:
            file = file.with_name(f"{design.root.stem}_bom_kiassist.csv")  # the other one is not from here
        file.write_bytes(content)
    except OSError as exc:
        raise KiCadError(f"{file.name} could not be written: {exc}. Is it open in another program?") from exc
    found = bom.to_dict()
    return {"file": str(file), **{key: found[key] for key in ("part_count", "missing", "cost") if key in found}}
