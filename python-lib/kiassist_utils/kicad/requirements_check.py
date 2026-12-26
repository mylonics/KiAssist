"""Requirements of the user that a program checks on every draft.

"At least 100 µF on +5V" is easy to agree on and easy to lose in a later
change.  Each requirement keeps the user's sentence next to a check, so that a
finding can quote it.  They are kept with the project.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from ..config_store import project_store
from .circuit import Circuit, Part, Pin, short_net_name
from .findings import Finding, Report
from .kinds import (
    CHIP_SIZES, Link, capacitors_on, chip_size, in_series, is_rail, is_reference, joined, kind_of, library_name,
    listed, parallel, part_number, pin_name, pin_names, rail_behind, rating_of, read_value, resistors_on, shown,
    value_of,
)
from .session import KiCadError
from .values import format_value, rated_voltage

#: Every kind of requirement: what it needs, and what it says.
KINDS: Dict[str, Tuple[Tuple[str, ...], str]] = {
    "min_capacitance": (("net", "value"), "the capacitors from a net to ground have at least this value together"),
    "max_capacitance": (("net", "value"), "the capacitors from a net to ground have at most this value together"),
    "min_resistance": (("net", "value"), "the resistance between two nets, or of the pull-up of one, is at least this"),
    "max_resistance": (("net", "value"), "the resistance between two nets, or of the pull-up of one, is at most this"),
    "part_present": (("part",), "a part with this value, part number, name or kind is on the board"),
    "part_absent": (("part",), "no such part is on the board"),
    "net_on_pin": (("net", "part", "pin"), "a net is connected to a pin"),
    "net_not_on_pin": (("net", "part", "pin"), "a net is not connected to a pin"),
    "capacitor_rating": (("net", "value"), "all capacitors on a net are made for at least this voltage"),
    "bom_field": ((), "every part in the bill of materials has a field, the part number (MPN) unless another is named"),
    "package_sizes": (("packages",), "resistors, capacitors and other chips have one of these sizes"),
}


@dataclass(frozen=True)
class Requirement:
    """What the user wants, in words and as a check."""

    text: str  #: the sentence of the user
    kind: str  #: one of :data:`KINDS`
    net: str = ""
    other_net: str = ""  #: for a resistance; empty for a pull-up to any supply
    #: A reference (U1), or what is in the value, part number or library name.
    part: str = ""
    pin: str = ""  #: number or name
    value: str = ""  #: as people write it: 100uF, 4.7k, 16V
    field: str = ""
    packages: Tuple[str, ...] = ()  #: chip sizes in inches: 0402, 0603

    @property
    def id(self) -> str:
        """The same for the same check, however the sentence is worded."""
        facts = [str(value).strip().upper() for name, value in asdict(self).items() if name != "text"]
        return hashlib.sha256("\n".join(facts).encode()).hexdigest()[:8]

    def to_dict(self) -> Dict[str, Any]:
        """Return what is set, to store or to show."""
        fields = {name: value for name, value in asdict(self).items() if value}
        return {**fields, "packages": list(self.packages)} if self.packages else fields

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Requirement":
        """Read a requirement; what cannot be checked is for :meth:`problem` to say."""
        texts = {name: str(data.get(name) or "").strip()
                 for name in ("text", "kind", "net", "other_net", "part", "pin", "value", "field")}
        packages = data.get("packages") or ()
        if isinstance(packages, str):
            packages = re.split(r"[,;\s]+", packages.strip())
        return cls(**texts, packages=tuple(str(size).strip() for size in packages))

    def problem(self) -> str:
        """Return why this requirement cannot be checked, as a sentence, or ``""``."""
        if not self.text.strip():
            return "The requirement has no text. Give the sentence of the user that it stands for."
        if not self.kind:
            return f"The kind is missing. Use one of: {', '.join(KINDS)}."
        if self.kind not in KINDS:
            near = difflib.get_close_matches(self.kind, KINDS, 1)
            return (f"KiAssist knows no kind of requirement called “{self.kind}”. "
                    + (f"Did you mean {near[0]}? " if near else "") + f"Use one of: {', '.join(KINDS)}.")
        missing = [name for name in KINDS[self.kind][0] if not getattr(self, name)]
        if missing:
            return f"A requirement of the kind {self.kind} needs {' and '.join(missing)}: {KINDS[self.kind][1]}."
        if self.kind in _QUANTITIES and self.quantity() is None:
            unit, example = _QUANTITIES[self.kind]
            return f"“{self.value}” is not a {unit} KiAssist can read. Write it like {example}."
        if wrong := [size for size in self.packages if size not in CHIP_SIZES]:
            return f"{listed(wrong)} is not a chip size KiAssist knows. Use sizes in inches: {', '.join(CHIP_SIZES)}."
        return ""

    def quantity(self) -> Optional[float]:
        """Return the value in farad, ohm or volt, or ``None`` when it is not one."""
        unit = _QUANTITIES[self.kind][0]
        if unit == "voltage":
            text = re.sub(r"\s*v(olts?)?", "V", self.value.strip(), flags=re.IGNORECASE)
            return rated_voltage(text if "V" in text else f"{text}V") or None
        value = read_value(self.value)
        named = re.search(r"([a-zµμΩΩ]*?)$", re.sub(r"\d+$", "", self.value.strip()), re.IGNORECASE)
        letters = named[1] if named else ""
        if unit == "capacitance":
            # A bare 100 is as good as never 100 farad.
            fits = re.fullmatch(r"[pnuµμm]?F|[pnuµμ]", letters, re.IGNORECASE)
        else:
            fits = re.fullmatch(r"[mkMG]?(R|Ω|Ω|ohms?)?|Meg", letters, re.IGNORECASE)
        return value if value and value > 0 and fits else None


_QUANTITIES = {
    **dict.fromkeys(("min_capacitance", "max_capacitance"), ("capacitance", "100uF")),
    **dict.fromkeys(("min_resistance", "max_resistance"), ("resistance", "4.7k")),
    "capacitor_rating": ("voltage", "16V"),
}


# --------------------------------------------------------------- storage

#: The app and a chat may both change them.
_lock = threading.Lock()


class Requirements:
    """The requirements of one project, kept with it."""

    def __init__(self, project_dir: str | os.PathLike) -> None:
        self._file = Path(project_dir) / ".kiassist" / "requirements_checks.json"

    def load(self) -> List[Requirement]:
        """Return all requirements.

        Raises:
            KiCadError: The file cannot be read.  An empty list would look as
                if there were none.
        """
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))["requirements"]
            return [Requirement.from_dict(entry) for entry in found]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise KiCadError(f"The requirements of this project could not be read from {self._file}. "
                             "Repair the file, or delete it to start again without requirements.") from exc

    def save(self, requirements: Iterable[Requirement]) -> None:
        project_store(self._file.parent.parent)
        fresh = self._file.with_suffix(".tmp")
        data = {"requirements": [requirement.to_dict() for requirement in requirements]}
        fresh.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(fresh, self._file)

    def add(self, requirement: Requirement) -> Requirement:
        """Keep *requirement*.  The same check in other words takes the place of the old one.

        Raises:
            KiCadError: It cannot be checked; the message says why.
        """
        if problem := requirement.problem():
            raise KiCadError(problem)
        with _lock:
            kept = [other for other in self.load() if other.id != requirement.id]
            self.save([*kept, requirement])
        return requirement

    def remove(self, requirement_id: str) -> Requirement:
        """Forget the requirement with this id, and return it.

        Raises:
            KiCadError: There is none with this id.
        """
        with _lock:
            found = self.load()
            gone = next((one for one in found if one.id == requirement_id.strip()), None)
            if gone is None:
                known = "; ".join(f"{one.id}: {one.text}" for one in found) or "none"
                raise KiCadError(f"There is no requirement with the id “{requirement_id}”. This project has: {known}.")
            self.save([one for one in found if one is not gone])
        return gone


# -------------------------------------------------------------- checking


class _Unclear(Exception):
    """The requirement cannot be checked on this schematic.  The message says why."""


class _Broken(Exception):
    """The requirement is not met."""

    def __init__(self, what: str, fix: str, evidence: Iterable[str] = (), parts: Iterable[Part] = (),
                 nets: Iterable[str] = ()) -> None:
        super().__init__(what)
        self.what, self.fix = what, fix
        self.evidence, self.parts, self.nets = tuple(evidence), list(parts), tuple(nets)


def check_requirements(circuit: Circuit, requirements: Iterable[Requirement]) -> Report:
    """Compare *circuit* with what the user asked for."""
    report = Report()
    for requirement in requirements:
        said = f"“{requirement.text or requirement.kind}”"
        try:
            if problem := requirement.problem():
                raise _Unclear(problem)
            report.checked.append(f"{said}: {_CHECKS[requirement.kind](circuit, requirement)}")
        except _Unclear as exc:
            report.not_checked.append(f"{said}: {exc}")
        except _Broken as exc:
            report.findings.append(Finding(
                f"requirement-{requirement.kind.replace('_', '-')}-{requirement.id}", "error",
                f"The requirement {said} is not met: {exc.what}.", exc.evidence,
                tuple(dict.fromkeys(part.reference for part in exc.parts)), exc.nets, exc.fix,
                exc.parts[0].sheet if exc.parts else "", source="requirements",
            ))
    return report


def _closest(name: str, known: Iterable[str]) -> str:
    """Return a sentence with the names that look most like *name*."""
    by_key: Dict[str, str] = {}
    for one in known:
        by_key.setdefault(short_net_name(one).lstrip("+"), one)
    near = difflib.get_close_matches(short_net_name(name).lstrip("+"), by_key, 3, 0.5)
    return f"The closest are {listed(by_key[key] for key in near)}" if near else "Nothing has a similar name"


def _net(circuit: Circuit, name: str) -> str:
    """Return the net that people call *name*: the sheet and the case may be left out."""
    if name in circuit.nets:
        return name
    for found in ([net for net in circuit.nets if net.upper() == name.strip().upper()],
                  [net for net in circuit.nets if short_net_name(net) == short_net_name(name)]):
        if len(found) == 1:
            return found[0]
        if found:
            raise _Unclear(f"several nets are called {name}: {listed(found)}. Give the name with its sheet")
    supplies = [net for net in circuit.nets if is_rail(circuit, net)]
    raise _Unclear(f"there is no net {name} in this schematic. {_closest(name, circuit.nets)}. "
                   f"The supplies are {listed(supplies, 6) or 'not named'}")


def _matches(part: Part, text: str) -> bool:
    """Say if people would call *part* this: by reference, value, part number, library name or kind."""
    wanted, kind = text.strip().upper(), kind_of(part)
    names = [name.strip().upper() for name in (part.value, part_number(part), library_name(part))]
    if wanted in (part.reference.upper(), *names) or wanted.lower() in (kind, f"{kind}s"):
        return True
    value = read_value(text) if re.match(r"[\d.]", wanted) else None
    if value is not None and kind in _kinds_with(wanted) and _equal(value_of(part), value):
        return True
    if len(wanted) < 4 or value is not None and not wanted.isdigit():
        return False
    # An ESP32-C3-WROOM-02 is an ESP32 too, and an LM7805 a 7805.
    return any(re.match(rf"[A-Z]{{{int(wanted.isdigit())},4}}{re.escape(wanted)}", name) for name in names)


def _kinds_with(value: str) -> Tuple[str, ...]:
    """Return the kinds of parts whose value is written like this: 100nF is not a resistor."""
    match = re.match(r"[\d.,]+\s*[A-ZΩΜ]*\d*", value)  # capital µ is Μ
    value = match[0] if match else value
    if value.endswith("F"):
        return ("capacitor",)
    if value.endswith("HZ"):
        return ("crystal", "oscillator", "resonator")
    if value.endswith("H"):
        return ("inductor",)
    if re.search(r"\d\s*[NPUΜ]\d*$", value):
        return ("capacitor", "inductor")
    return ("resistor", "potentiometer", "thermistor", "ferrite") if not value.endswith("V") else ()


def _equal(a: Optional[float], b: float) -> bool:
    return a is not None and abs(a - b) <= 1e-6 * abs(b)


def _found(circuit: Circuit, text: str) -> List[Part]:
    exact = [part for part in circuit.parts.values() if part.reference.upper() == text.strip().upper()]
    return exact or [part for part in circuit.parts.values() if _matches(part, text)]


def _named(circuit: Circuit, text: str) -> List[Part]:
    parts = _found(circuit, text)
    if not parts:
        raise _Unclear(f"there is no part {text} in this schematic. {_closest(text, _part_names(circuit, True))}")
    return parts


def _part_names(circuit: Circuit, references: bool) -> List[str]:
    names = [name for part in circuit.parts.values() for name in (part.value, library_name(part)) if name]
    return [*circuit.parts, *names] if references else names


def _capacitance(circuit: Circuit, requirement: Requirement) -> str:
    net, wanted = _net(circuit, requirement.net), requirement.quantity() or 0.0
    parts = [part for part in capacitors_on(circuit, net) if is_reference(circuit, part.other_net(net))]
    values = {part.reference: value_of(part) for part in parts}
    total = sum(value or 0.0 for value in values.values())
    unread = [reference for reference, value in values.items() if value is None]
    least = requirement.kind == "min_capacitance"
    # What cannot be read only adds to the sum.
    if unread and (total < wanted if least else total <= wanted):
        raise _Unclear(f"the value of {listed(unread)} on {net} could not be read. Write it like 10uF")
    met = total >= wanted * (1 - 1e-6) if least else total <= wanted * (1 + 1e-6)
    text = f"{net} has {format_value(total, 'F')}" if parts else f"{net} has no capacitor to ground"
    if met:
        return text
    limit = f"at {'least' if least else 'most'} {format_value(wanted, 'F')}"
    raise _Broken(
        text, f"{'Change the' if parts else 'Add'} capacitors on {net} so that they are {limit} together.",
        [f"{part.reference} ({part.value})" for part in parts] + [f"asked for is {limit}"], parts, [net])


def _between(circuit: Circuit, net: str, other: str) -> List[Link]:
    """Return the resistors from *net* to *other*, or to any supply, also several in a row."""
    links = [link if link.net == other else in_series(circuit, link, net) for link in resistors_on(circuit, net)]
    return [link for link in links if (link.net == other if other else rail_behind(circuit, link.net))]


def _resistance(circuit: Circuit, requirement: Requirement) -> str:
    net, wanted = _net(circuit, requirement.net), requirement.quantity() or 0.0
    other = _net(circuit, requirement.other_net) if requirement.other_net else ""
    least = requirement.kind == "min_resistance"
    links, where = _between(circuit, net, other), f"from {net} to {other or 'a supply'}"
    limit = f"at {'least' if least else 'most'} {format_value(wanted, 'Ω')}"
    if not links and least:
        raise _Unclear(f"there is no resistor {where}")
    if not links:
        raise _Broken(f"there is no resistor {where}", f"Add a resistor of {limit} {where}.", nets=[net])
    total = parallel(links)
    if total is None:
        unread = listed(link.part.reference for link in links if not link.ohms)
        raise _Unclear(f"the value of {unread} could not be read. Write it like 4.7k")
    text = f"{format_value(total, 'Ω')} {where}"
    if total >= wanted * (1 - 1e-6) if least else total <= wanted * (1 + 1e-6):
        return text
    raise _Broken(
        f"it is {text}", f"Change {listed(link.part.reference for link in links)} so that there are {limit} {where}.",
        [*map(str, links), f"asked for is {limit}"], [link.part for link in links], [net])


def _presence(circuit: Circuit, requirement: Requirement) -> str:
    name = requirement.part
    parts = _found(circuit, name)
    placed = [part for part in parts if not part.dnp]
    if requirement.kind == "part_absent":
        if placed:
            names = listed(part.reference for part in placed)
            raise _Broken(f"{names} {'is' if len(placed) == 1 else 'are'} there",
                          f"Remove {names}, or use something other than {name} there.",
                          [f"{part.reference} ({part.value})" for part in placed], placed)
        return f"no {name} is on the board"
    if placed:
        return f"{listed(part.reference for part in placed)} ({placed[0].value})"
    if parts:
        raise _Broken(f"{listed(part.reference for part in parts)} is set to “do not populate”",
                      f"Clear “do not populate” of {listed(part.reference for part in parts)}.", parts=parts)
    near = _closest(name, _part_names(circuit, False))
    raise _Broken(f"there is no {name}", f"Add a {name} to the schematic.", [near])


def _pins(part: Part, text: str) -> List[Pin]:
    wanted = text.strip().upper()
    by_number = [pin for pin in part.pins if pin.number.upper() == wanted]
    return by_number or [pin for pin in part.pins if wanted == pin_name(pin) or wanted in pin_names(pin)]


def _connection(circuit: Circuit, requirement: Requirement) -> str:
    net, parts = _net(circuit, requirement.net), _named(circuit, requirement.part)
    pins = [pin for part in parts for pin in _pins(part, requirement.pin)]
    if not pins:
        names = [name for part in parts for pin in part.pins for name in pin_names(pin)]
        raise _Unclear(f"{listed(part.reference for part in parts)} has no pin {requirement.pin}. "
                       f"{_closest(requirement.pin, names)}")
    # A ferrite or 0 ohm resistor in between is still a connection.
    near = set(joined(circuit, net))
    on, off = [pin for pin in pins if pin.net in near], [pin for pin in pins if pin.net not in near]
    wrong = off if requirement.kind == "net_on_pin" else on
    if not wrong:
        return f"{listed(map(shown, pins))} {'is' if len(pins) == 1 else 'are'} {'' if on else 'not '}on {net}"
    names, wanted = listed(map(shown, wrong)), requirement.kind == "net_on_pin"
    raise _Broken(
        f"{names} {'is' if len(wrong) == 1 else 'are'} {'not ' if wanted else ''}on {net}",
        f"Connect {names} to {net}." if wanted else f"Disconnect {names} from {net}.",
        [f"{shown(pin)} is on {pin.net or 'no net'}" for pin in wrong], [circuit.part_of(pin) for pin in wrong], [net])


def _ratings(circuit: Circuit, requirement: Requirement) -> str:
    net, wanted = _net(circuit, requirement.net), requirement.quantity() or 0.0
    parts = capacitors_on(circuit, net)
    if not parts:
        return f"there is no capacitor on {net}"
    ratings = {part.reference: rating_of(part)[0] for part in parts}
    low = [part for part in parts if (ratings[part.reference] or wanted) < wanted]
    unrated = [reference for reference, volts in ratings.items() if volts is None]
    if low:
        names = listed(part.reference for part in low)
        evidence = [f"{part.reference} ({part.value}) is made for {format_value(ratings[part.reference] or 0, 'V')}"
                    for part in low]
        raise _Broken(
            f"{names} on {net} {'is' if len(low) == 1 else 'are'} made for less",
            f"Replace {names} by capacitors for at least {format_value(wanted, 'V')}.",
            evidence + ([f"no rating given for {listed(unrated)}"] if unrated else []), low, [net])
    if unrated:
        raise _Unclear(f"{listed(unrated)} on {net} {'has' if len(unrated) == 1 else 'have'} no rating. "
                       "Write it in the value, like 10uF 16V, or in a field Voltage")
    return f"{listed(ratings)} on {net} are made for {format_value(min(filter(None, ratings.values())), 'V')} or more"


#: What stands in a field that nobody filled in.
_EMPTY = re.compile(r"[~\-?.\s]*|TBD|TODO|N/?A|NONE|XXX+", re.IGNORECASE)


def _field(part: Part, name: str) -> str:
    plain = re.sub(r"[^a-z]", "", name.lower())
    if plain in ("mpn", "partnumber", "manufacturerpartnumber"):
        return part_number(part)
    if plain in ("value", "footprint", "datasheet", "description"):
        return getattr(part, plain)
    return part.field_named(name)


def _bom_field(circuit: Circuit, requirement: Requirement) -> str:
    name = requirement.field or "MPN"
    parts = [part for part in circuit.parts.values() if part.in_bom and not part.dnp]
    empty = [part for part in parts if _EMPTY.fullmatch(_field(part, name).strip())]
    if not empty:
        return f"all {len(parts)} parts in the bill of materials have it"
    raise _Broken(f"{len(empty)} of {len(parts)} parts {'has' if len(empty) == 1 else 'have'} no {name}",
                  f"Fill in the field {name} of {listed(part.reference for part in empty)}.",
                  [f"without {name}: {listed((part.reference for part in empty), 40)}"], empty)


def _sizes(circuit: Circuit, requirement: Requirement) -> str:
    chips = [part for part in circuit.parts.values() if not part.dnp and kind_of(part) in (
        "resistor", "capacitor", "inductor", "ferrite", "led", "diode", "fuse", "thermistor")]
    if requirement.part:
        chips = [part for part in chips if _matches(part, requirement.part)]
    sizes = {part.reference: chip_size(part) for part in chips if chip_size(part)}
    if wrong := [reference for reference, size in sizes.items() if size not in requirement.packages]:
        parts = [circuit.parts[reference] for reference in wrong]
        raise _Broken(
            f"{listed(wrong)} {'has' if len(wrong) == 1 else 'have'} another size",
            f"Give {listed(wrong)} a footprint of the size {' or '.join(requirement.packages)}.",
            [f"{part.reference} ({part.value}) has the size {sizes[part.reference]}" for part in parts], parts)
    if bare := [part.reference for part in chips if not part.footprint]:
        raise _Unclear(f"{listed(bare)} {'has' if len(bare) == 1 else 'have'} no footprint yet")
    return f"{len(sizes)} chips have one of the sizes {listed(requirement.packages)}; other packages are not looked at"


_CHECKS: Dict[str, Callable[[Circuit, Requirement], str]] = {
    "min_capacitance": _capacitance, "max_capacitance": _capacitance,
    "min_resistance": _resistance, "max_resistance": _resistance,
    "part_present": _presence, "part_absent": _presence,
    "net_on_pin": _connection, "net_not_on_pin": _connection,
    "capacitor_rating": _ratings, "bom_field": _bom_field, "package_sizes": _sizes,
}
