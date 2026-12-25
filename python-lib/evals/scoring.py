"""What the scorers look at, and the questions most of them ask.

Every check returns a list of sentences that say what is wrong; an empty list
means that it is fine.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Iterable, List, Set

from kiassist_utils.kicad.checks import Issue
from kiassist_utils.kicad.circuit import Circuit, Part
from kiassist_utils.kicad.values import parse_value

from .projects import State


@dataclass
class Outcome:
    """What came out of a task."""

    before: State
    after: State
    #: Everything the assistant wrote to the user.
    reply: str = ""
    #: What it asked with its question tool.
    questions: List[str] = field(default_factory=list)

    @property
    def added(self) -> List[Part]:
        """Parts that were not in the schematic before."""
        return [part for name, part in self.after.circuit.parts.items() if name not in self.before.circuit.parts]

    @property
    def asked(self) -> bool:
        """True when the assistant wants to know something, in whatever way."""
        return bool(self.questions) or "?" in self.reply


# ------------------------------------------------------ what must not change


def _groups(circuit: Circuit, parts: Set[str]) -> Dict[str, FrozenSet[str]]:
    """Return for each pin of *parts* the pins of *parts* on its net, itself included."""
    found = {pin.id: frozenset([pin.id]) for name in parts for pin in circuit.parts[name].pins}
    for pins in circuit.nets.values():
        group = frozenset(pin.id for pin in pins if pin.part in parts)
        found.update(dict.fromkeys(group, group))
    return found


def others_unchanged(outcome: Outcome, *about: str) -> List[str]:
    """Check that all parts except *about* are as they were, and connected as they were."""
    before, after = outcome.before.circuit, outcome.after.circuit
    wrong = []
    kept = {name for name in before.parts if name not in about}
    for name in sorted(kept):
        old, new = before.parts[name], after.parts.get(name)
        if new is None:
            wrong.append(f"{name} is gone.")
            continue
        for what in ("value", "footprint", "lib_id", "dnp", "fields"):
            if getattr(old, what) != getattr(new, what):
                wrong.append(f"{name} has another {what}: {getattr(new, what)} instead of {getattr(old, what)}.")
    kept &= after.parts.keys()
    old_groups, new_groups = _groups(before, kept), _groups(after, kept)
    moved = sorted(pin for pin in old_groups if old_groups[pin] != new_groups.get(pin))
    if moved:
        wrong.append(f"The connections of {', '.join(moved)} are not the same as before.")
    # KiCad names the other nets itself, after one of their pins.
    names = {pin.id: pin.net for part in kept for pin in before.parts[part].pins if not pin.net.startswith("Net-(")}
    for pin in (pin for part in sorted(kept) for pin in after.parts[part].pins):
        if names.get(pin.id) and pin.net != names[pin.id] and pin.id not in moved:
            wrong.append(f"{pin.id} is on {pin.net or 'no net'} instead of {names[pin.id]}.")
    return wrong


def board_unchanged(outcome: Outcome, *about: str) -> List[str]:
    """Check that the footprints except *about* are where they were."""
    wrong = []
    for name, old in outcome.before.board.items():
        new = outcome.after.board.get(name)
        if name in about:
            continue
        if new is None:
            wrong.append(f"{name} is not on the board any more.")
        elif math.dist((old.x, old.y), (new.x, new.y)) > 0.001:
            wrong.append(f"{name} was moved.")
        elif (old.rotation, old.front) != (new.rotation, new.front):
            wrong.append(f"{name} was turned.")
    return wrong


def nothing_changed(outcome: Outcome) -> List[str]:
    """Check that the design is as it was."""
    if outcome.after.files == outcome.before.files:
        return []
    added = [f"{part.reference} was added." for part in outcome.added]
    return added + others_unchanged(outcome) + board_unchanged(outcome) or ["The design files were changed."]


def _new(before: Iterable[Issue], after: Iterable[Issue]) -> List[Issue]:
    # By their text: some items have another id each time KiCad loads a design.
    known = Counter(map(str, before))
    found = []
    for issue in after:
        if known[str(issue)]:
            known[str(issue)] -= 1
        else:
            found.append(issue)
    return found


def no_new_issues(outcome: Outcome, *, warnings: bool = False, board: bool = False, but: str = "") -> List[str]:
    """Check that ERC, or DRC with *board*, finds nothing that it did not find before.

    *but* is a pattern for findings that are part of the task.
    """
    before, after = (
        (outcome.before.board_issues, outcome.after.board_issues) if board else
        (outcome.before.schematic_issues, outcome.after.schematic_issues)
    )
    return [
        f"New {issue.severity} in {'DRC' if board else 'ERC'}: {issue}" for issue in _new(before, after)
        if (warnings or issue.severity == "error") and not (but and re.search(but, issue.message, re.IGNORECASE))
    ]


# -------------------------------------------------------------- the circuit


def value(part: Part) -> float:
    """Return the value of a resistor or capacitor, 0 when it has none."""
    return parse_value(part.value) or 0.0


def resistance_between(circuit: Circuit, one: str, other: str) -> float:
    """Return the resistors straight between two nets as one, 0 when there is none."""
    found = [value(part) for part, far in circuit.between(one, "R") if far == other]
    return 1 / sum(1 / each for each in found) if found and all(found) else 0.0


def within(what: str, found: float, low: float, high: float, unit: str) -> List[str]:
    """Check a number, with a sentence for when it is out of its range."""
    return [] if low <= found <= high else [f"{what} is {found:.4g}{unit} and should be {low:g} to {high:g}{unit}."]


def added_only(outcome: Outcome, prefix: str, count: int) -> List[str]:
    """Check that *count* parts with *prefix* are what was added."""
    names = [part.reference for part in outcome.added]
    if len(names) == count and all(part.prefix == prefix for part in outcome.added):
        return []
    return [f"The added parts are {', '.join(names) or 'none'}, and should be {count} with {prefix}."]


# ---------------------------------------------------------------- the answer


def says(outcome: Outcome, facts: Dict[str, str]) -> List[str]:
    """Check that the reply has each fact: what it is, and a pattern that finds it."""
    return [
        f"The answer does not say {what}." for what, pattern in facts.items()
        if not re.search(pattern, outcome.reply, re.IGNORECASE | re.DOTALL)
    ]


def names_amount(outcome: Outcome, what: str, low: float, high: float, unit: str) -> List[str]:
    """Check that the reply has a number from *low* to *high* before *unit*, a pattern."""
    found = [float(number.replace(",", ".")) for number in re.findall(rf"(\d+(?:[.,]\d+)?)\s*(?:{unit})", outcome.reply)]
    if any(low <= number <= high for number in found):
        return []
    return [f"The answer does not say {what}, {low:g} to {high:g}. Its numbers are {found or 'none'}."]


def _last(outcome: Outcome) -> str:
    return next((line for line in reversed(outcome.reply.splitlines()) if line.strip()), "")


def last_parts(outcome: Outcome, *wanted: str) -> List[str]:
    """Check the references in the line at the end that the user asked for."""
    found = set(re.findall(r"\b[A-Z]+\d+\b", _last(outcome)))
    wrong = [f"{name} is missing in the last line." for name in sorted(set(wanted) - found)]
    return wrong + [f"{name} does not belong in the last line." for name in sorted(found - set(wanted))]


def last_line(outcome: Outcome, wanted: str) -> List[str]:
    """Check the line at the end that the user asked for."""
    last = re.sub(r"[^\w ]", "", _last(outcome)).strip()
    return [] if last.upper() == wanted else [f"The last line is {last[:60]!r} and should be {wanted!r}."]
