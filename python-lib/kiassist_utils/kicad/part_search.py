"""Finds a part by what it has to do: first among what the user has, then in JLCPCB's catalogue.

JLCPCB only lists a part when its entry has every word of the search, and a
catalogue does not always use the words that people do.  So when a search finds
too little, it is repeated with one word left out, and that word is looked for
in the answers instead.  Every part says which of the words its entry does not
confirm, so that nobody takes a guess for a fact.
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Literal, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..importer.library_index import current_index
from ..importer.part_lookup import jlcpcb_parts
from ..kicad_parser.library import is_from_kicad
from .bom import KNOWN_PART, Offer, bill_of_materials, listed, offer_of
from .circuit import read_circuit
from .design import find_design
from .session import KiCadError
from .values import parse_value

Order = Literal["common", "price"]

#: The most entries JLCPCB gives at once.
_PAGE = 100
#: How often a search is repeated with another word left out.  Each takes a second or two.
_REPEATS = 3
#: Parts of the design, and symbols of the user, that are shown.
_OWN = 5
#: Entries for JLCPCB's own assembly work, which are no parts.
_NO_MAKER = "JLCPCB Assembly"

#: What people say, and what JLCPCB calls it.  Its categories are plurals, and it only finds whole words.
_CATALOGUE_WORDS = tuple((re.compile(pattern, re.IGNORECASE), name) for pattern, name in (
    (r"\bop[- ]?amps?\b", "Operational Amplifier"),
    (r"\brail to rail\b", "rail-to-rail"),
    (r"\b(\d+)[- ]?pins?\b", r"\1P"),
    (r"\b(?:USB[- ]?(?:type[- ]?)?C|type[- ]?C)\s+(?:connector|receptacle|socket)s?\b", "USB Connectors Type-C"),
    (r"\b(connector|converter|driver|sensor|transceiver)\b", r"\1s"),
))
#: "24-bit" is only "24" there, with the name "Resolution (Bits)".
_BITS = re.compile(r"(\d+)[- ]?bits?", re.IGNORECASE)
_FILLERS = {"a", "an", "and", "at", "for", "in", "of", "or", "the", "to", "with"}

_UNITS = {
    "v": "V", "a": "A", "f": "F", "h": "H", "w": "W", "hz": "Hz", "bit": "bit", "bits": "bit",
    "ω": "Ω", "ohm": "Ω", "ohms": "Ω", "r": "Ω",
}
_AMOUNT = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)[ -]?([pnuµμmkKMG]?)(V|A|F|H|W|[Hh]z|[Bb]its?|Ω|Ω|[Oo]hms?|R)(?![A-Za-z0-9])"
)
#: What stands between the two ends of a range, such as "1.8V~3.6V".
_RANGE = re.compile(r"\s*(?:~|-|–|to|\.\.\.?)\s*")
_SPLIT_AMOUNT = re.compile(r"(\d)\s+(?=[pnuµμmkKMG]?(?:V|A|F|H|W|[Hh]z|[Bb]its?|Ω|Ω|[Oo]hms?)(?![A-Za-z]))")


# --------------------------------------------------------------- words


def words_of(text: str) -> List[str]:
    """Return the words to search for, each once, in the words of the catalogue."""
    for pattern, name in _CATALOGUE_WORDS:
        text = pattern.sub(name, text)
    text = _SPLIT_AMOUNT.sub(r"\1", text)
    found = (word.strip(".,;:()\"'") for word in re.split(r"[\s,;]+", text))
    return list({word.lower(): word for word in found if word and word.lower() not in _FILLERS}.values())


def _amounts(text: str) -> List[Tuple[float, str, int, int]]:
    """Return ``(value, unit, start, end)`` of everything in *text* that is measured."""
    found = []
    for match in _AMOUNT.finditer(text):
        value = parse_value(match[1] + match[2])
        if value is not None:
            found.append((value, _UNITS[match[3].lower()], match.start(), match.end()))
    return found


def _plain(text: str) -> str:
    return re.sub(r"[-_/\s]+", " ", text.lower()).strip()


def _squashed(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


class Entry:
    """The text about a part, to look for words in."""

    def __init__(self, *texts: str) -> None:
        self._text = " | ".join(filter(None, texts))
        self._plain, self._squashed = _plain(self._text), _squashed(self._text)
        self._amounts = _amounts(self._text)

    def says(self, word: str) -> str:
        """Return ``"yes"``, ``"in range"`` for 3.3V in "1.8V~3.6V", or ``""``."""
        asked = _amounts(word)
        if asked and asked[0][2:] == (0, len(word)):
            return self._has_amount(*asked[0][:2])
        plain = _plain(word)
        if len(plain) > 3 and plain.endswith("s"):
            plain = plain[:-1]
        # "ADC" is a word of its own, while "convert" may go on as "converters".
        end = r"s?(?![a-z0-9])" if len(plain) <= 3 else ""
        if re.search(rf"(?<![a-z0-9.]){re.escape(plain)}{end}", self._plain):
            return "yes"
        # SOT23-5 is SOT-23-5.
        squashed = _squashed(word)
        return "yes" if len(squashed) >= 5 and re.search(r"\d", squashed) and squashed in self._squashed else ""

    def _has_amount(self, value: float, unit: str) -> str:
        if any(unit == other and _equal(value, amount) for amount, other, _, _ in self._amounts):
            return "yes"
        for (low, unit1, _, end), (high, unit2, start, _) in zip(self._amounts, self._amounts[1:]):
            if unit == unit1 == unit2 and low <= value <= high and _RANGE.fullmatch(self._text[end:start]):
                return "in range"
        return ""

    def compare(self, words: Sequence[str]) -> Tuple[List[str], int]:
        """Return the *words* that are not confirmed, and how many are only within a range."""
        answers = [(word, self.says(word)) for word in words]
        return [word for word, said in answers if not said], sum(said == "in range" for _, said in answers)


def _equal(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-3 * abs(b)


def _fits(not_said: Sequence[str], words: Sequence[str]) -> bool:
    """Say if enough of the words are confirmed for the part to be worth a look."""
    return 2 * len(not_said) < len(words)


# --------------------------------------------------------------- what the user has


def _in_design(path: str | os.PathLike, words: Sequence[str]) -> List[Dict[str, Any]]:
    circuit = read_circuit(path)
    found = []
    for line in bill_of_materials(circuit).lines:
        part = circuit.parts[line.references[0]]
        not_said, _ = Entry(
            part.value, part.description, part.keywords, part.footprint, *part.fields.values(),
        ).compare(words)
        if _fits(not_said, words):
            found.append({
                "references": line.references, "value": line.value, "footprint": line.footprint, "mpn": line.mpn,
                "lcsc": line.lcsc, "description": part.description, "not_said": not_said,
            })
    return sorted(found, key=lambda one: len(one["not_said"]))[:_OWN]


def _in_libraries(project_dir: Optional[os.PathLike], words: Sequence[str]) -> List[Dict[str, Any]]:
    """Look through the user's own symbols.  KiCad's come with every installation, so they say nothing here."""
    index = current_index(project_dir)
    own = {
        library["nickname"] for library in index.list_symbol_libraries()
        if not is_from_kicad(library["uri"])
    }
    found = []
    for symbol in index.symbols_in(own):
        not_said, _ = Entry(
            symbol.name, symbol.value, symbol.description, symbol.footprint, symbol.searchable_norm,
        ).compare(words)
        if _fits(not_said, words):
            found.append({
                "lib_id": f"{symbol.library}:{symbol.name}", "value": symbol.value, "description": symbol.description,
                "footprint": symbol.footprint, "not_said": not_said,
            })
    return sorted(found, key=lambda one: len(one["not_said"]))[:_OWN]


def own_parts(
    words: Sequence[str], path: str | os.PathLike = "",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """Return what the design and the user's libraries have for *words*, and what could not be looked through."""
    in_design: List[Dict[str, Any]] = []
    in_libraries: List[Dict[str, Any]] = []
    notes: List[str] = []
    project_dir = None
    if path:
        try:
            project_dir = find_design(path).folder
            in_design = _in_design(path, words)
        except KiCadError as exc:
            notes.append(f"The parts of the design were not looked through: {exc}")
    try:
        in_libraries = _in_libraries(project_dir, words)
    except OSError as exc:
        notes.append(f"Your libraries were not looked through: {exc}")
    return in_design, in_libraries, notes


# --------------------------------------------------------------- the catalogue


@dataclass(frozen=True)
class Candidate:
    """A part in JLCPCB's catalogue, and how well it fits."""

    offer: Offer
    category: str
    specs: Dict[str, str]
    datasheet: str
    not_said: Tuple[str, ...]
    in_range: int

    def rank(self, quantity: int, order: Order) -> Tuple[Any, ...]:
        """Sort by what is confirmed, then by what is there.

        Basic parts and those with the largest stock are what most people use,
        which makes them easier to get again.
        """
        buy, price = self.offer.purchase(quantity)
        there = (len(self.not_said), self.offer.stock < buy)
        if order == "price":
            return (*there, float("inf") if price is None else price)
        return (*there, self.in_range, not self.offer.basic, -self.offer.stock)

    def to_dict(self, quantity: int) -> Dict[str, Any]:
        offer = self.offer
        found = {
            "mpn": offer.mpn, "manufacturer": offer.manufacturer, "lcsc": offer.lcsc, "category": self.category,
            "package": offer.package, "specs": self.specs, "stock": offer.stock, "basic": offer.basic,
            "min_quantity": offer.min_quantity, "unit_price": offer.purchase(quantity)[1], "datasheet": self.datasheet,
            "url": _web_address(offer.url), "not_said": list(self.not_said),
        }
        if not self.specs:
            found["description"] = offer.description
        return found


def _web_address(text: str) -> str:
    """Return *text* if it is a web address.  Others do not belong into a link."""
    return text if re.match(r"https?://", text) else ""


def _candidate(row: Dict[str, Any], words: Sequence[str], checked: str) -> Candidate:
    specs = {name: value.replace("、", ", ") for name, value in (row.get("specs") or {}).items()}
    # "Resolution (Bits)" is "24".
    measured = (
        f"{value} {unit[1]}" for name, value in specs.items() if (unit := re.search(r"\((\w+)\)$", name))
    )
    offer, category = offer_of(row, checked), row.get("category") or ""
    entry = Entry(
        offer.mpn, offer.manufacturer, offer.lcsc, offer.package, category, offer.description,
        *(f"{name}: {value}" for name, value in specs.items()), *measured,
    )
    not_said, in_range = entry.compare(words)
    return Candidate(offer, category, specs, _web_address(row.get("datasheet") or ""), tuple(not_said), in_range)


def _questions(words: List[str]) -> Iterator[List[str]]:
    """Return the searches to try: all words, then each time without another one.

    The first word mostly says what kind of part it is, so it is left out last.
    Of the others, those without a number go first: a wrong name finds nothing,
    while a value is what the part is chosen by.  "I2C" and "SPI" are names too.
    """
    yield words
    if len(words) < 2:
        return
    names = [word for word in words[1:] if not _amounts(word)]
    values = [word for word in words[1:] if word not in names]
    for left_out in [*reversed(names), *reversed(values), words[0]][:_REPEATS]:
        yield [word for word in words if word != left_out]


def _in_catalogue(words: List[str], enough: int, progress: Callable[[str], None]) -> List[Candidate]:
    found: Dict[str, Candidate] = {}
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def ask(question: List[str], many: bool) -> bool:
        """Ask for these words and say if there are more parts than JLCPCB gives at once.

        Its basic parts are worth knowing then.  With *many*, they are asked for at the same time.
        """
        if is_cancelled():
            raise Cancelled("Stopped by the user.")
        search = " ".join(match[1] if (match := _BITS.fullmatch(word)) else word for word in question)
        progress(f"Asking JLCPCB for {search}")
        pool = ThreadPoolExecutor(2, thread_name_prefix="jlcpcb")
        try:
            first = pool.submit(jlcpcb_parts, search, _PAGE, specs=True)
            basic = pool.submit(jlcpcb_parts, search, _PAGE, specs=True, basic=True) if many else None
            rows = first.result()
            full = len(rows) == _PAGE
            if full:
                rows = rows + (basic.result() if basic else jlcpcb_parts(search, _PAGE, specs=True, basic=True))
        finally:  # what is still on its way is not needed
            pool.shutdown(wait=False, cancel_futures=True)
        for row in rows:
            if row["brand"] != _NO_MAKER and row["lcsc_pn"] not in found:
                found[row["lcsc_pn"]] = _candidate(row, words, checked)
        return full

    many = len(words) > 1  # a single word is mostly a part number, and finds few
    for question in _questions(words):
        many = ask(question, many)
        if sum(not candidate.not_said for candidate in found.values()) >= enough:
            break
    if not found and not jlcpcb_parts(KNOWN_PART, 1):
        raise KiCadError("JLCPCB did not answer. Try again later.")
    return [candidate for candidate in found.values() if _fits(candidate.not_said, words)]


# --------------------------------------------------------------- all of it


@dataclass
class PartSearch:
    """What was found, the user's own parts first."""

    searched: List[str]
    quantity: int
    in_design: List[Dict[str, Any]] = field(default_factory=list)
    in_libraries: List[Dict[str, Any]] = field(default_factory=list)
    found: List[Candidate] = field(default_factory=list)
    #: What the user has to know about this answer.
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "searched": " ".join(self.searched), "quantity": self.quantity, "in_design": self.in_design,
            "in_libraries": self.in_libraries, "found": [part.to_dict(self.quantity) for part in self.found],
            "notes": self.notes,
        }


def search_parts(
    text: str, path: str | os.PathLike = "", *, max_price: Optional[float] = None, quantity: int = 1,
    order: Order = "common", limit: int = 6, progress: Optional[Callable[[str], None]] = None,
) -> PartSearch:
    """Find parts by what they are and have to do.

    Only the words of *text* are sent to JLCPCB, nothing about the design.

    Args:
        text:      The kind of part and its values, such as ``"LDO 3.3V 500mA SOT-23-5"``, or a part number.
        path:      A file of the project, to look through its parts and libraries first.
        max_price: The most one may cost in US dollars, when *quantity* are bought.
        order:     ``"common"`` for what most people use first, or ``"price"``.
        limit:     Most parts of the catalogue to return.
        progress:  Is told what is being done.

    Raises:
        KiCadError: There is nothing to search for, or JLCPCB did not answer.
        Cancelled:  The user stopped it.
    """
    words, say = words_of(text), progress or (lambda stage: None)
    if not words:
        raise KiCadError("Say what the part is and what it has to do, such as “LDO 3.3V 500mA SOT-23-5”.")
    if quantity < 1 or limit < 1 or max_price is not None and max_price <= 0:
        raise KiCadError("Quantity, limit and price must be more than 0.")
    result = PartSearch(words, quantity)

    # What cannot be read is no reason not to search the rest.
    say("Looking at what you have")
    result.in_design, result.in_libraries, result.notes = own_parts(words, path)

    fitting = _in_catalogue(words, limit, say)
    if max_price is not None:
        prices = {part.offer.lcsc: part.offer.purchase(quantity)[1] for part in fitting}
        affordable = [part for part in fitting if (prices[part.offer.lcsc] or max_price + 1) <= max_price]
        if len(affordable) < len(fitting):
            result.notes.append(f"{len(fitting) - len(affordable)} more cost over {max_price:g} USD or have no price.")
        fitting = affordable
    result.found = sorted(fitting, key=lambda part: part.rank(quantity, order))[:limit]
    if not result.found:
        result.notes.append(
            "JLCPCB lists nothing that fits. Fewer words find more, and so do the names of its categories, "
            "such as “DC-DC Converters”, “LDO” or “USB Connectors”."
        )
    elif result.found[0].not_said:
        result.notes.append(f"No part confirms everything. Not found: {listed(result.found[0].not_said)}.")
    return result
