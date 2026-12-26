"""Edits as drafts: made on a copy, checked and shown, then placed.

``make`` works out an edit on a copy of the design and says what it does.
``place`` puts exactly that into the design: as one undo step when it is open
in KiCad, otherwise into its files.  ``undo`` takes it back.
"""

from __future__ import annotations

import functools
import logging
import re
import tempfile
import threading
import uuid
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from ..progress import say
from . import saved_drafts, session
from .board_edits import SYNC, BoardEditor, copy_known_footprints, match_by_reference, sync_settings
from .board_rules import RULE_EDITS, RuleSet, apply_rules, merged_project, read_rules
from .changeset import (
    ChangeSet, Item, Snapshot, compare, is_schematic, read_items, sheet_key, still_the_same, take_snapshot,
)
from .checks import (
    UNCONNECTED, Issue, item_names, new_and_fixed_in_schematic, new_and_fixed_on_board, run_checks, split_usual, undriven,
)
from .circuit import Circuit, circuit_of, known_circuit, reference_key, remember_circuit, short_net_name
from .design_setup import SETUP_EDITS, DesignSetup, apply_all, read_setup, title_areas
from .design import (
    Design, Files, editor_of, find_design, format_version, read_current, read_open, read_saved, replace_files, write_copy,
)
from .findings import Dismissals, Finding
from .geometry import MM, Box, item_box
from .pictures import Picture, board_pictures, sheet_pictures
from .placement import compare_placements, describe_placement, score_of
from .legibility import UNTIDY, new_problems
from .requirements_check import Requirements, check_requirements
from .rewire import is_named
from .rules import check_circuit, new_findings
from .schematic_edits import EditError, PinNets, SchematicEditor, joined_nets, pin_nets
from .session import KiCadError, connect, in_plain_words, libraries_ready, open_document, windowless
from .text_angles import about_open_board, keep_angles

logger = logging.getLogger(__name__)

_KEPT = 20
#: So many texts on top of something are left to the user, who sees them in the picture.
_FEW_UNTIDY = 3
_SHOWN = 40


class Sheet(NamedTuple):
    name: str  #: for example ``/Power/``
    page: str
    file: str


@dataclass
class Draft:
    """An edit that was worked out on a copy."""

    id: str
    design: Design
    sentences: List[str]
    notes: List[str]
    changes: ChangeSet
    #: Net of each pin before and after, where it is not the same.
    nets: Dict[Tuple[str, str], Tuple[str, str]]
    new_issues: List[Issue]
    fixed_issues: List[Issue]
    issue_count: int
    #: Set when KiCad makes the change itself, from the schematic.
    sync: Any = None
    #: New parts that an update left at the corner of the page.
    waiting: List[Item] = field(default_factory=list, repr=False)
    #: The rules of the board before the change and with it, when it changes them.
    rules: Optional[Tuple[RuleSet, RuleSet]] = None
    #: The title blocks and the number of copper layers before the change and with it, when it changes them.
    setup: Optional[Tuple[DesignSetup, DesignSetup]] = None
    #: Where the title blocks that change are drawn, by the key of their sheet.
    titles: Dict[str, Box] = field(default_factory=dict, repr=False)
    #: New references of parts that keep everything else, by the old ones.
    renamed: Dict[str, str] = field(default_factory=dict)
    #: The sheets of a schematic, by their key.
    sheets: Dict[str, Sheet] = field(default_factory=dict)
    pictures: List[Picture] = field(default_factory=list)
    #: The files of the design before the change, and with it.
    before: Files = field(default_factory=dict, repr=False)
    after: Files = field(default_factory=dict, repr=False)
    #: The schematic a board is updated from.
    source: Files = field(default_factory=dict, repr=False)
    #: What was added or changed, as KiCad showed it right after placing.
    placed: List[Item] = field(default_factory=list, repr=False)
    #: What was asked for, to work it out again without some of it.
    path: str = ""
    edits: List[Dict[str, Any]] = field(default_factory=list, repr=False)
    #: What is where on each sheet, by the sheet's name: ``("C5", its area)``.
    places: Dict[str, List[Tuple[str, Box]]] = field(default_factory=dict, repr=False)
    #: The nets that may change, as the assistant announced them.
    only_nets: Optional[List[str]] = None
    #: What the change makes hard to read in a schematic, such as texts on top of each other.
    hard_to_read: List[Issue] = field(default_factory=list)
    #: What the electrical rules of KiAssist find that they did not find before, such as an LED without a resistor.
    design_issues: List[Finding] = field(default_factory=list)
    #: The circuit before the change and with it, for a schematic.
    circuits: Optional[Tuple[Circuit, Circuit]] = field(default=None, repr=False)
    #: How the changes came about: values that were assumed or calculated, and from which source.
    about: List[str] = field(default_factory=list)
    #: Changes of the assistant's draft that the user does not want.
    left_out: List[str] = field(default_factory=list)
    #: What the user should know, but nothing that another draft would do better.
    asides: List[str] = field(default_factory=list)
    #: New findings of a kind that this design has many of anyway.
    usual_issues: List[Issue] = field(default_factory=list)
    state: str = "draft"  #: then ``"open"`` or ``"files"`` by where it was placed, or ``"undone"``

    @property
    def check(self) -> str:
        return "DRC" if self.design.is_board else "ERC"

    @property
    def removes_parts(self) -> bool:
        """True when a part of the design would be gone afterwards."""
        return any(
            item.kind == "FootprintInstance"
            or item.kind == "SchematicSymbolInstance" and not item.wrapper.reference.startswith("#")
            or item.kind in ("SheetSymbol", "Zone")
            for item in self.changes.removed
        )

    @property
    def needs_a_look(self) -> bool:
        """True when the assistant should look at this again before anybody else does.

        A check found something, there is something to say about it, or it does
        what no check can judge: nets that were not announced, or where parts
        are on a board.  A few texts that lie on something are not worth it:
        moving them takes another draft, and the user sees them.
        """
        return bool(self.reasons_to_look())

    def reasons_to_look(self) -> List[str]:
        """Say what speaks against showing this draft to the user as it is."""
        reasons = []
        if self.new_issues:
            reasons.append(f"new {self.check} findings")
        if any(finding.severity == "error" for finding in self.design_issues):
            reasons.append("an error in design_issues")
        # Whoever only moves parts does it for the looks.
        only_moves = bool(self.edits) and all(edit.get("action") == "move_symbol" for edit in self.edits)
        few = 0 if only_moves else _FEW_UNTIDY
        if len(self.hard_to_read) > few or any(issue.key[0] not in UNTIDY for issue in self.hard_to_read):
            reasons.append("something in hard_to_read")
        if self.notes:
            reasons.append("warnings")
        if self.about if self.design.is_board else self.only_nets is None and self.nets:
            reasons.append("what it does to the placement" if self.design.is_board else "nets that change although nets was not given")
        return reasons

    @property
    def summary(self) -> str:
        """The change in one line."""
        more = len(self.sentences) - 1
        return self.sentences[0] + (f" and {more} more change{'s' if more > 1 else ''}" if more else "")

    def warnings(self) -> List[str]:
        said = list(dict.fromkeys([*self.notes, *self.asides]))
        if new := sum(issue.severity == "error" for issue in self.new_issues):
            said.append(f"{self.check} finds {new} new error{'s' if new > 1 else ''}.")
        return said

    def _issue(self, issue: Issue) -> Dict[str, Any]:
        """Return a new finding.  Ids of what this draft adds are left out, since the next one gives others."""
        new = {item.id for item in self.changes.created}
        new |= {
            pin.id.value for item in self.changes.created if hasattr(item.wrapper, "definition") for pin in _connections(item.wrapper)
        }
        found = issue.to_dict()
        found["ids"] = [name for name in found["ids"] if name not in new]
        if not found["ids"]:
            del found["ids"]
        return found

    def to_dict(self, *, pictures: bool = False) -> Dict[str, Any]:
        nets = [
            f"{reference}.{pin}: {_shown(new)} (was {_shown(old)})"
            for (reference, pin), (old, new) in sorted(
                self.nets.items(), key=lambda entry: (*reference_key(entry[0][0]), reference_key(entry[0][1])),
            )
        ]
        found: Dict[str, Any] = {
            "draft_id": self.id, "file": str(self.design.root), "state": self.state,
            "changes": self.sentences, "nets": _cut(nets), "warnings": self.warnings(), "check": self.check,
            "new_issues": _cut([self._issue(issue) for issue in self.new_issues]),
            "fixed_issues": _cut([str(issue) for issue in self.fixed_issues]),
            "usual_issues": [f"{number} x {message}" for message, number in Counter(i.message for i in self.usual_issues).most_common()],
            "issue_count": self.issue_count, "left_out": self.left_out, "only_nets": self.only_nets,
            "about": self.about, "hard_to_read": _cut([str(issue) for issue in self.hard_to_read]),
            "design_issues": _cut([
                {"severity": finding.severity, "message": finding.message, "fix": finding.fix} for finding in self.design_issues
            ]),
            "can_skip": self.state == "draft" and len(self.edits) > 1 and not self.sync,
        }
        if pictures:
            found["pictures"] = [picture.to_dict() for picture in self.pictures]
        return found


def _connections(part: Any) -> Iterable[Any]:
    """Return the pins of a symbol or the pads of a footprint."""
    return getattr(part.definition, "pins", None) or getattr(part.definition, "pads", ())


def _shown(net: str) -> str:
    return "not connected" if not net or net.startswith("unconnected-(") else net


def _cut(entries: List[Any]) -> List[Any]:
    if len(entries) <= _SHOWN:
        return entries
    return [*entries[:_SHOWN], f"{len(entries) - _SHOWN} more"]


def _different(before: PinNets, after: PinNets) -> Dict[Tuple[str, str], Tuple[str, str]]:
    found = {}
    for pin in {**before, **after}:
        old, new = before.get(pin, ""), after.get(pin, "")
        # KiCad names a net without a label after one of its pins, so the name
        # can change while the connection stays the same.  Still worth a line.
        if pin in after and _shown(old) != _shown(new) and not pin[0].startswith("#"):
            found[pin] = (old, new)
    return found


def _renamed(nets: PinNets, names: Mapping[str, str]) -> PinNets:
    """Return *nets* with the references that parts have now, by the ones they had."""
    kept = {pin: net for pin, net in nets.items() if pin[0] not in names}
    return {**kept, **{(names[part], pin): net for (part, pin), net in nets.items() if part in names}}


def _new_net_names(before: PinNets, after: PinNets) -> Dict[str, str]:
    """Return the names that KiCad has now for nets without a name of their own, which have the same pins as *after*."""
    def groups(nets: PinNets) -> Dict[str, FrozenSet[Tuple[str, str]]]:
        pins_of: Dict[str, Set[Tuple[str, str]]] = {}
        for pin, net in nets.items():
            pins_of.setdefault(net, set()).add(pin)
        return {net: frozenset(pins) for net, pins in pins_of.items()}

    now = {pins: net for net, pins in groups(after).items()}
    return {net: now[pins] for net, pins in groups(before).items() if not is_named(net) and now.get(pins, net) != net}


def _with_new_names(before: PinNets, after: PinNets) -> PinNets:
    names = _new_net_names(before, after)
    return {pin: names.get(net, net) for pin, net in before.items()}


def _new_references(changes: ChangeSet) -> Dict[str, str]:
    """Return the new references of parts that are on the board under another one, by the old ones."""
    pairs = [
        [item.wrapper.reference_field.text.value for item in pair] for pair in changes.updated if pair[1].kind == "FootprintInstance"
    ]
    return {old: new for old, new in pairs if old != new and old and new}


def _on_the_same_drawing(*snapshots: Snapshot) -> Dict[str, Set[str]]:
    """Return the other references that a part has where its sheet is used again."""
    names: Dict[str, Set[str]] = {}
    for snapshot in snapshots:
        for item in snapshot.values():
            if item.kind == "SchematicSymbolInstance":
                names.setdefault(item.id, set()).add(item.wrapper.reference)
    return {name: group - {name} for group in names.values() if len(group) > 1 for name in group}


def _not_announced(
    before: PinNets, after: PinNets, nets: Sequence[str], uses: Mapping[str, Set[str]] = MappingProxyType({}),
) -> List[str]:
    """Return the pins that change their net although it is not one of *nets*.

    A new net that KiCad has to name itself is nobody's surprise.  When a net
    only gets another name, one of the two is enough.  For a sheet that is
    used more than once it is enough to announce the nets of one use: *uses*
    has the other references of its parts.
    """
    announced = {short_net_name(str(net)) for net in nets}
    pins_of: Dict[str, List[Tuple[str, str]]] = {}
    for pin, net in before.items():
        pins_of.setdefault(net, []).append(pin)

    def is_fine(old: str, new: str) -> bool:
        was, now = _shown(old) != "not connected", _shown(new) != "not connected"
        named_by_kicad = new.startswith("Net-(") and new not in pins_of
        if was and now and new not in pins_of and all(after.get(pin, new) == new for pin in pins_of[old]):
            # The name of its sheet comes before that of a net, so that one changes when the net goes to another sheet.
            only_the_sheet = short_net_name(old) == short_net_name(new)
            return named_by_kicad or only_the_sheet or bool({short_net_name(old), short_net_name(new)} & announced)
        return (not was or short_net_name(old) in announced) and (not now or named_by_kicad or short_net_name(new) in announced)

    def was_announced(pin: Tuple[str, str]) -> bool:
        old, new = before.get(pin, ""), after.get(pin, "")
        return _shown(old) != _shown(new) and is_fine(old, new)

    found = []
    for pin in sorted({**before, **after}, key=lambda pin: (*reference_key(pin[0]), reference_key(pin[1]))):
        old, new = before.get(pin, ""), after.get(pin, "")
        if not pin[0].startswith("#") and _shown(old) != _shown(new) \
                and not any(was_announced((name, pin[1])) for name in (pin[0], *uses.get(pin[0], ()))):
            found.append(f"{pin[0]}.{pin[1]} from {_shown(old)} to {_shown(new)}")
    return found


def _pad_nets(snapshot: Snapshot) -> PinNets:
    return {
        (item.wrapper.reference_field.text.value, pad.number): pad.net.name
        for item in snapshot.values() if item.kind == "FootprintInstance"
        for pad in item.wrapper.definition.pads if pad.number
    }


def _references(items: Sequence[Item]) -> List[str]:
    names = {i.wrapper.reference_field.text.value for i in items if i.kind == "FootprintInstance"}
    return sorted(names - {""}, key=reference_key)


def _places(document: Any, snapshot: Snapshot) -> Dict[str, List[Tuple[str, Box]]]:
    """Return where the named items are, to understand comments on a picture."""
    sheets = {"": ""} if not is_schematic(document) else {
        sheet_key(sheet): sheet.path.path_human_readable or "/" for sheet in document.iter_sheets()
    }
    names = item_names(snapshot)
    places: Dict[str, List[Tuple[str, Box]]] = {}
    for item in snapshot.values():
        if (name := names.get(item.id)) and item.sheet in sheets and (box := item_box(item.wrapper)):
            places.setdefault(sheets[item.sheet], []).append((name, box))
    return places


def _named_near(places: Sequence[Tuple[str, Box]], x: float, y: float) -> List[str]:
    """Return up to three things at or close to a point given in millimetres."""
    def distance(box: Box) -> float:
        return max(box.left - x * MM, x * MM - box.right, 0) + max(box.top - y * MM, y * MM - box.bottom, 0)

    close = sorted(((distance(box), box.right - box.left + box.bottom - box.top, name) for name, box in places))
    return list(dict.fromkeys(name for far, _size, name in close if far <= 8 * MM))[:3]


def _other_footprints(changes: ChangeSet) -> Dict[str, Tuple[str, str]]:
    """Return the parts that get another footprint, with the names of the old and the new one."""
    def named(items: Iterable[Item]) -> Dict[str, str]:
        found = [item.wrapper for item in items if item.kind == "FootprintInstance"]
        return {one.reference_field.text.value: one.definition.id.name for one in found}

    old = named([*changes.removed, *(before for before, _ in changes.updated)])
    new = named([*changes.created, *(after for _, after in changes.updated)])
    return {name: (old[name], new[name]) for name in sorted(old, key=reference_key) if name and new.get(name, old[name]) != old[name]}


def _from_another_library(changes: ChangeSet) -> List[str]:
    """Return the parts whose footprint KiCad exchanged for one of the same name from another library."""
    return _references([
        after for before, after in changes.updated
        if after.kind == "FootprintInstance" and before.wrapper.definition.id.name == after.wrapper.definition.id.name
        and before.wrapper.definition.id.library != after.wrapper.definition.id.library
    ])


def _new_parts(changes: ChangeSet) -> List[Item]:
    """Return the footprints of parts that the board did not have."""
    exchanged = _other_footprints(changes)
    return [
        item for item in changes.created
        if item.kind == "FootprintInstance" and item.wrapper.reference_field.text.value not in exchanged
    ]


def _place_of(item: Item) -> Tuple[int, int, float, int]:
    part = item.wrapper
    return part.position.x, part.position.y, part.orientation.degrees, part.layer


def _still_waiting(changes: ChangeSet, updated: Snapshot) -> List[Item]:
    """Return the new parts that are where KiCad put them in the *updated* board: at the corner of the page."""
    places = {item.id: _place_of(item) for item in updated.values() if item.kind == "FootprintInstance"}
    return [item for item in _new_parts(changes) if places.get(item.id) == _place_of(item)]


def _what_an_update_shows(changes: ChangeSet, more: bool) -> ChangeSet:
    """Return the changes of an update that can be seen on a board.

    Parts that only got another value or net look as before, and so do tracks
    and zones unless *more* was done than the update.
    """
    exchanged = {*_other_footprints(changes), *_from_another_library(changes)}
    seen = tuple(
        (before, after) for before, after in changes.updated
        if (more if after.kind != "FootprintInstance" else _place_of(before) != _place_of(after))
        or not exchanged.isdisjoint(_references([after]))
    )
    visible = ChangeSet(changes.created, changes.removed, seen)
    return visible if visible else changes


def _ids_of(parts: Iterable[Item]) -> Set[str]:
    """Return the ids of footprints and of their pads."""
    return {name for item in parts for name in (item.id, *(pad.id.value for pad in item.wrapper.definition.pads))}


def _without_parts(issues: List[Issue], parts: Iterable[Item]) -> List[Issue]:
    """Leave out what a DRC says about *parts*, which lie at the corner of the page."""
    away = _ids_of(parts)
    return [issue for issue in issues if away.isdisjoint(issue.ids)]


def _to_be_routed(issues: List[Issue], parts: Iterable[Item]) -> Tuple[List[Issue], List[Issue]]:
    """Take the missing connections of new *parts* out of *issues*: nobody made a mistake there."""
    new = _ids_of(parts)
    open_ones = [issue for issue in issues if issue.key[0] == UNCONNECTED and not new.isdisjoint(issue.ids)]
    return [issue for issue in issues if issue not in open_ones], open_ones


def _describe_sync(changes: ChangeSet, before: PinNets, after: PinNets) -> List[str]:
    renamed = _new_references(changes)
    nets = _different(_with_new_names(_renamed(before, renamed), after), after)
    exchanged = _other_footprints(changes)
    added, removed = ([name for name in _references(items) if name not in exchanged] for items in (changes.created, changes.removed))
    updated = [n for n in _references([after for _, after in changes.updated]) if n not in added and n not in exchanged]
    connected = {reference for reference, _ in nets} - set(added)
    said = []
    if added:
        said.append(f"Add {', '.join(added)} from the schematic")
    if removed:
        said.append(f"Remove {', '.join(removed)}, not in the schematic any more")
    if renamed:
        said.append("Rename " + ", ".join(f"{old} to {new}" for old, new in sorted(renamed.items(), key=lambda pair: reference_key(pair[1]))))
    said += [f"Give {name} the footprint {new} instead of {old}" for name, (old, new) in exchanged.items()]
    if taken := _from_another_library(changes):
        one = len(taken) == 1
        said.append(
            f"Exchange the footprint{'' if one else 's'} of {_few(taken)} for {'the one' if one else 'those'} of the same name in the "
            f"{'library' if one else 'libraries'} that the schematic names, with {'its' if one else 'their'} own pads and text positions "
            "(keep_footprints leaves them)"
        )
    if connected:
        said.append(f"Change the nets of {', '.join(sorted(connected, key=reference_key))}")
    values = {
        name: (before.wrapper.value_field.text.value, after.wrapper.value_field.text.value)
        for before, after in changes.updated if after.kind == "FootprintInstance"
        and (name := after.wrapper.reference_field.text.value) in updated
    }
    revalued = {name: values[name] for name in updated if name in values and values[name][0] != values[name][1]}
    said += [f"Set {name} value to {new} instead of {old}" for name, (old, new) in revalued.items()]
    if rest := [name for name in updated if name not in connected and name not in revalued and name not in renamed.values() and name not in taken]:
        said.append(f"Refresh the fields of {len(rest)} part{'s' if len(rest) > 1 else ''} from the schematic")
    return said or (["Bring the board in line with the schematic"] if changes else [])


#: What KiCad's report of an update says about problems.  It does not mark these lines, and most others are routine.
_PROBLEM = re.compile(
    r"Cannot |Could not |Warning: |Invalid |Symbol .* has pins with no number|Copper zone .* has no pads connected"
    r"|Via connected to unknown net|Found a footprint matching|Net chain assignment|\S+ pad \S+ not found in "
)
_NO_PIN = re.compile(r"No net found for component (\S+) pad (\S+) \(no pin")
_NOT_FOUND = re.compile(r"Cannot (add|update) (\S+) \(footprint '([^']+)' not found\)")


def _problems_of_update(answer: Any, incomplete: Collection[str] = ()) -> Tuple[List[str], List[str]]:
    """Return what went wrong when KiCad updated a board, by its report, and what is only good to know.

    *incomplete* are the parts of which not every unit is in the schematic.
    """
    count = answer.error_count + answer.warning_count
    if not count:
        return [], []
    lines = [line.strip() for line in answer.report.splitlines()]
    said, asides = [line for line in dict.fromkeys(lines) if _PROBLEM.match(line) and not _NOT_FOUND.match(line)], []
    missing: Dict[Tuple[str, str], List[str]] = {}
    without_pin: Dict[str, List[str]] = {}
    for line in lines:
        if found := _NOT_FOUND.match(line):
            missing.setdefault((found[1], found[3]), []).append(found[2])
        elif found := _NO_PIN.match(line):
            without_pin.setdefault(found[1], []).append(found[2])
    for (what, footprint), parts in missing.items():
        left = "added" if what == "add" else "changed to it"
        said.append(f"The footprint {footprint} is in no library, so {_few(parts)} {'is' if len(parts) == 1 else 'are'} not {left}.")
    for reference in sorted(without_pin.keys() & set(incomplete), key=reference_key):
        pads = without_pin.pop(reference)
        one = len(pads) == 1
        said.append(
            f"{reference} pad{'' if one else 's'} {_few(pads)} ha{'s' if one else 've'} no pin in the schematic. "
            f"A unit of {reference} may be missing there."
        )
    if without_pin:
        # As the pads that only hold a connector, or the one under a chip whose symbol does not show it.
        asides.append(
            "These pads have no pin in the schematic and get no net: "
            + _few([f"{part}.{pad}" for part, pads in without_pin.items() for pad in dict.fromkeys(pads)]) + "."
        )
    # The report is in KiCad's language.
    return _cut(said) if said or asides else [f"KiCad reports {count} problem{'s' if count > 1 else ''} with the update."], asides


def _update_board(kicad: Any, board: Any, schematic: Any, settings: Any) -> Tuple[Any, Dict[str, str]]:
    """Update a board from its schematic, also with parts whose footprint is on the board but in no library.

    Returns what KiCad says about it, and the parts that were given the footprint of another one, by the new part.
    """
    answer = kicad.update_board_from_schematic(settings)
    missing: Dict[str, List[str]] = {}
    for line in answer.report.splitlines():
        if (found := _NOT_FOUND.match(line.strip())) and found[1] == "add":
            missing.setdefault(found[3], []).append(found[2])
    copied = copy_known_footprints(board, schematic, missing) if missing else {}
    return (kicad.update_board_from_schematic(settings) if copied else answer), copied


def _copied_from(copied: Mapping[str, str]) -> str:
    """Say which new parts got the footprint of which one."""
    by_model: Dict[str, List[str]] = {}
    for reference, model in copied.items():
        by_model.setdefault(model, []).append(reference)
    said = ", ".join(f"{_few(parts)} ha{'s' if len(parts) == 1 else 've'} that of {model}" for model, parts in by_model.items())
    return f"These footprints are in no library on this computer, so they are copied from parts on the board: {said}."


def _few(names: Collection[str]) -> str:
    names = sorted(names, key=reference_key)
    return ", ".join(names[:12]) + (f" and {len(names) - 12} more" if len(names) > 12 else "")


def _sync_notes(answer: Any, board: Any, schematic: Any, settings: Any) -> Tuple[List[str], List[str]]:
    """Say what is left to do after a board was updated from its schematic, and what is only good to know."""
    placed: Dict[str, Set[int]] = {}
    units: Dict[str, int] = {}
    for symbol in schematic.get_symbols():
        placed.setdefault(symbol.reference, set()).add(symbol.unit)
        units[symbol.reference] = max(symbol.definition.unit_count, 1)
    said, asides = _problems_of_update(answer, [name for name, there in placed.items() if len(there) < units[name]])
    known = placed.keys()
    extra = sorted({
        name for footprint in board.get_footprints()
        if (name := footprint.reference_field.text.value) and name not in known
        and not footprint.attributes.not_in_schematic
    }, key=reference_key)
    if extra and not settings.delete_extra_footprints:
        said.append(f"On the board but not in the schematic: {', '.join(extra)}. The option delete_extra removes them.")
    return said, asides


def _plain_errors(method: Any) -> Any:
    """Turn errors of the KiCad connection into ones a user can read."""
    @functools.wraps(method)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        from kipy.errors import KiCadError as KipyError

        try:
            return method(*args, **kwargs)
        except KipyError as exc:
            raise KiCadError(in_plain_words(exc)) from exc

    return wrapped


#: kiapi's AMM_REFERENCE: a symbol and its footprint are those with the same reference.
_BY_REFERENCE = 2
#: Board edits that put parts somewhere.
_PLACING = {"move_footprint", "add_footprint", "repeat_layout", "arrange"}


def _what_it_does_to_the_placement(draft: Draft) -> List[str]:
    """Compare how long the connections are and how often they cross."""
    if not draft.design.is_board or not any(edit.get("action") in _PLACING for edit in draft.edits):
        return []
    name = draft.design.root.name
    if draft.waiting:
        return []  # nothing can be said while parts lie at the corner of the page
    before, after = (score_of(files[name]) for files in (draft.before, draft.after))
    if draft.sync and _new_parts(draft.changes):
        # Without these parts the board had fewer connections, so they were shorter, but not better.
        return [said] if (said := describe_placement(after)) else []
    return [said] if (said := compare_placements(before, after)) else []


class _ReadOnce:
    """The parts and nets of a schematic at one moment, asked for once although several steps need them."""

    def __init__(self, schematic: Any) -> None:
        self.get_netlist = functools.cache(schematic.get_netlist)
        self.get_symbols = functools.cache(schematic.get_symbols)


def _what_the_rules_find(draft: Draft) -> List[Finding]:
    """Return what the electrical rules find in the changed schematic only, without what the user dismissed."""
    if not draft.circuits:
        return []
    old, new = draft.circuits
    now = check_circuit(new)
    if all(finding.severity == "note" for finding in now.findings):
        return []
    found = new_findings(check_circuit(old), now, new, draft.renamed)
    return Dismissals(draft.design.folder).split(found)[0] if found else []


def _broken_requirements(draft: Draft) -> List[str]:
    """Return what the user asked for and would no longer have."""
    if draft.design.is_board:
        return []
    try:
        wanted = Requirements(draft.design.folder).load()
        if not wanted or not draft.circuits:
            return []
        now = check_requirements(draft.circuits[1], wanted)
        if not now.findings and not now.not_checked:
            return []
        was = check_requirements(draft.circuits[0], wanted)
    except KiCadError as exc:
        return [f"The requirements were not checked: {exc}"]
    known = {finding.rule for finding in was.findings}
    broken = [f"{finding.message} {finding.fix}".strip() for finding in now.findings if finding.rule not in known]
    return broken + [f"No longer checked: {line}" for line in now.not_checked if line not in was.not_checked]


class DraftStore:
    """The drafts of this session, and placed ones of earlier sessions.

    Safe to use from several threads.
    """

    def __init__(self) -> None:
        self._drafts: "OrderedDict[str, Draft]" = OrderedDict()
        self._lock = threading.RLock()

    def get(self, draft_id: str) -> Draft:
        with self._lock:
            draft = self._drafts.get(str(draft_id))
            if draft is None and (draft := saved_drafts.load(str(draft_id))) is not None:
                self._keep(draft)
        if draft is None:
            raise KiCadError(f"There is no draft {draft_id!r}. Make a new one.")
        return draft

    # ---------------------------------------------------------------- make

    @_plain_errors
    def make(
        self, path: str, changes: Sequence[Dict[str, Any]], nets: Optional[Sequence[str]] = None,
        about: Sequence[str] = (), source: Optional[Files] = None,
    ) -> Draft:
        """Work out *changes* on a copy of the design at *path*.

        With *nets* it is an error when a pin joins or leaves any other net.
        *about* is what the user should know of how the changes came about.
        *source* is the schematic to update a board from, when it is not the
        one that is there: that of a draft that comes first.
        """
        if isinstance(changes, (str, dict)) or not changes:
            raise EditError('changes must be a list, for example [{"action": "add_symbol", ...}].')
        if isinstance(nets, str):
            nets = [nets]
        design = find_design(path)
        sync, postponed = None, 0
        if updates := [n for n, change in enumerate(changes) if isinstance(change, dict) and change.get("action") == SYNC]:
            if not design.is_board:
                raise EditError(f"{SYNC} works on a board. Give the path of the board.")
            if updates != [0]:
                raise EditError(f"{SYNC} has to be the first change of a draft, and only once.")
            sync = sync_settings(changes[0])
            if len(changes) > 1 and editor_of(design) is not None:
                # KiCad makes the update again in the open board, and the new parts get other ids there.
                changes, postponed = changes[:1], len(changes) - 1

        before = read_current(design)
        with tempfile.TemporaryDirectory(prefix="kiassist-draft-", ignore_cleanup_errors=True) as folder:
            work = Path(folder).resolve()
            root = write_copy(design, before, work)
            if sync:
                source = source or read_current(design.partner())
                write_copy(design.partner(), source, work)
            draft = self._work_out(design, root, changes, sync, nets, before)
            draft.before, draft.source = dict(before), source or {}
            draft.path, draft.edits = str(path), [dict(change) for change in changes]
            if design.is_board:
                draft.after = {root.name: root.read_bytes()}
                if draft.rules:
                    _add_rule_files(draft, work)
            else:
                draft.after = read_saved(Design(root))
                if taken := [name for name in draft.after if name not in before and (design.folder / name).exists()]:
                    raise EditError(f"There is already a file {taken[0]} in the project. Give the sheet another file name.")
            say("Drawing the pictures")
            with ThreadPoolExecutor(max_workers=1) as beside:  # KiCad draws in a process of its own
                findings = beside.submit(_what_the_rules_find, draft)
                draft.pictures = self._draw(draft, root)
                draft.design_issues = findings.result()
        if draft.circuits:  # a corrected draft starts from the same design
            remember_circuit(design, before, draft.circuits[0])
        draft.about = [*about, *_what_it_does_to_the_placement(draft)]
        if postponed:
            one = postponed == 1
            draft.notes.append(
                f"The board is open in KiCad, which makes the update there by itself. So the other {'change' if one else f'{postponed} changes'} "
                f"{'is' if one else 'are'} not in this draft: {'it needs' if one else 'they need'} another one after it is placed."
            )
        self._note_format(draft)
        if design.is_board and not draft.sync and editor_of(design) is not None and (turned := about_open_board(draft.changes)):
            draft.asides.append(turned)
        draft.notes += _broken_requirements(draft)
        with self._lock:
            # Not a number: chats of earlier sessions name their drafts too.
            draft.id = f"d{uuid.uuid4().hex[:6]}"
            self._keep(draft)
        return draft

    def _keep(self, draft: Draft) -> None:
        self._drafts[draft.id] = draft
        while len(self._drafts) > _KEPT:
            self._drafts.popitem(last=False)

    def without(self, draft_id: str, skip: Sequence[int]) -> Draft:
        """Work a draft out again, without the changes numbered *skip* (from 0)."""
        draft = self.get(draft_id)
        if draft.state != "draft" or draft.sync:
            raise KiCadError("Single changes of this draft cannot be left out.")
        left = [edit for number, edit in enumerate(draft.edits) if number not in set(skip)]
        if not left:
            raise KiCadError("Nothing would be left of this draft. Decline it instead.")
        try:
            smaller = self.make(draft.path, left)
        except EditError as exc:
            raise KiCadError(f"The other changes do not work without that one. {exc}") from exc
        smaller.left_out = [draft.sentences[number] for number in sorted(set(skip)) if 0 <= number < len(draft.sentences)]
        return smaller

    def replace(self, draft_id: str, chosen_id: str) -> None:
        """Let *draft_id* stand for the draft that the user chose instead."""
        with self._lock:
            chosen = self.get(chosen_id)
            if self.get(draft_id).state != "draft" or chosen.state != "draft":
                raise KiCadError(f"Draft {draft_id} was already placed.")
            self._drafts[draft_id] = chosen
            chosen.id = draft_id

    def describe_comments(self, draft_id: str, comments: Sequence[Dict[str, Any]]) -> str:
        """Return what the user wrote on the pictures of a draft, with what is there.

        Each comment has a ``title``, that of the picture, ``x`` and ``y`` in
        millimetres, and a ``text``.
        """
        draft, said = self.get(draft_id), []
        for number, comment in enumerate(comments, start=1):
            title, x, y = str(comment["title"]), float(comment["x"]), float(comment["y"])
            near = _named_near(draft.places.get("" if draft.design.is_board else title, []), x, y)
            where = f"{title}, x {x:g} mm, y {y:g} mm" + (f", near {', '.join(near)}" if near else "")
            said.append(f"{number}. At {where}: {' '.join(str(comment['text']).split())}")
        return "\n".join(said)

    @_plain_errors
    def before_pictures(self, draft_id: str) -> List[Picture]:
        """Draw the design as it was, in the same places as the draft's pictures."""
        draft = self.get(draft_id)
        with tempfile.TemporaryDirectory(prefix="kiassist-before-", ignore_cleanup_errors=True) as folder:
            root = write_copy(draft.design, draft.before, Path(folder).resolve())
            # A new sheet has no picture without the change.
            return self._draw(draft, root, {key: s for key, s in draft.sheets.items() if s.file in draft.before})

    def _work_out(
        self, design: Design, root: Path, changes: Sequence[Dict[str, Any]], sync: Any, only_nets: Optional[Sequence[str]],
        before: Files,
    ) -> Draft:
        from kipy.proto.common.types import DocumentType

        first = root.with_suffix(".kicad_sch") if sync else root
        say("Opening a copy in KiCad")
        with windowless(first, libraries="footprint" if design.is_board else "symbol", scratch=True) as kicad:
            if sync:
                kicad.open_document(str(root), DocumentType.DOCTYPE_PCB)
            document = kicad.get_board() if design.is_board else kicad.get_schematic()
            has_fills = design.is_board and any(zone.filled for zone in document.get_zones())
            if has_fills:
                document.refill_zones(max_poll_seconds=120, poll_interval_seconds=0.05)
            old = take_snapshot(document)
            read = document if design.is_board else _ReadOnce(document)
            old_nets = _pad_nets(old) if design.is_board else pin_nets(read)
            old_circuit = None if design.is_board else known_circuit(design, before) or circuit_of(read)
            say(f"Running {'DRC' if design.is_board else 'ERC'} on the design as it is")
            old_issues = run_checks(document, old)
            was_undriven = {} if design.is_board else undriven(old_issues, old, old_nets)
            has_rules = design.is_board and any(change.get("action") in RULE_EDITS for change in changes)
            old_rules = read_rules(document) if has_rules else None
            old_setup = read_setup(document) if any(change.get("action") in SETUP_EDITS for change in changes) else None

            notes: List[str] = []
            asides: List[str] = []
            own_names: List[str] = []
            renamed: Dict[str, str] = {}
            was = old_nets
            say("Making the changes")
            if sync:
                schematic = kicad.get_schematic()
                if match_by_reference(document, schematic):
                    sync.match_mode = _BY_REFERENCE
                answer, copied = _update_board(kicad, document, schematic, sync)
                said, asides = _sync_notes(answer, document, schematic, sync)
                notes += said
                if copied:
                    asides.append(_copied_from(copied))
                updated = take_snapshot(document)
                sentences = _describe_sync(compare(old, updated), old_nets, _pad_nets(updated))
                if others := changes[1:]:
                    editor = BoardEditor(document)  # only when the board is not open in KiCad
                    sentences += editor.run(others, first=2)
                    notes += editor.notes
            else:
                editor = BoardEditor(document, editor_of(design) is not None) if design.is_board else SchematicEditor(
                    kicad, document, _sheet_of_file(document, design.sheet_file)
                )
                try:
                    sentences = editor.run(changes)
                except EditError as exc:
                    if libraries_ready():
                        raise
                    raise EditError(
                        f"{exc} KiCad's own libraries are not installed on this computer, or KiCad's symbol editor was "
                        "never opened. The user can fix that."
                    ) from None
                notes += editor.notes
                if isinstance(editor, SchematicEditor):
                    asides = editor.asides
                    was_undriven = {
                        kind: set(editor.with_new_pins(dict.fromkeys(pins, ""))) for kind, pins in was_undriven.items()
                    }
                    old_nets = editor.with_parts_apart(old_nets)
                    own_names, was, renamed = editor.own_names, editor.with_new_pins(old_nets), editor.renamed

            has_fills |= any(change.get("action") in ("add_zone", "stitch_vias", "route") for change in changes)
            if has_fills:
                document.refill_zones(max_poll_seconds=120, poll_interval_seconds=0.05)
            new = take_snapshot(document)
            changed = compare(old, new)
            if design.is_board and keep_angles(document, root, new):
                # Every item reads a little different now, so what has changed is known from before.
                if has_fills:
                    document.refill_zones(max_poll_seconds=120, poll_interval_seconds=0.05)
                new = take_snapshot(document)
            read = document if design.is_board else _ReadOnce(document)
            new_nets = _pad_nets(new) if design.is_board else pin_nets(read)
            net_names: Dict[str, str] = {}
            if sync and (renamed := _new_references(changed)):
                was = old_nets = _renamed(old_nets, renamed)
            elif renamed:
                old_nets = _renamed(old_nets, renamed)
            if renamed:
                # A part that only has another number keeps its nets, also those that KiCad names after it.
                net_names = _new_net_names(old_nets, new_nets)
                was, old_nets = _with_new_names(was, new_nets), _with_new_names(old_nets, new_nets)
            nets = _different(old_nets, new_nets)
            rules = (old_rules, new_rules) if old_rules and (new_rules := read_rules(document)) != old_rules else None
            setup = (old_setup, new_setup) if old_setup and (new_setup := read_setup(document)) != old_setup else None
            if not changed and not rules and not setup:
                raise EditError(" ".join(["These changes leave the design as it is.", *dict.fromkeys(notes)]))
            # The nets of an update are those of the schematic, and nobody chose them here.
            known = None if only_nets is None or sync else [*only_nets, *own_names]
            if known is not None and (
                surprises := _not_announced(was, new_nets, known, {} if design.is_board else _on_the_same_drawing(old, new))
            ):
                raise EditError(
                    "This would also change pins on nets that are not in nets: " + "; ".join(_cut(surprises))
                    + ". Correct the changes, or name those nets as well if that is what you want."
                )
            waiting = _still_waiting(changed, updated) if sync else []
            if waiting:
                every = len(waiting) == len(_new_parts(changed))
                notes.insert(0, (
                    "New parts are at the corner of the page." if every else
                    f"{', '.join(_references(waiting))} {'is' if len(waiting) == 1 else 'are'} still at the corner of the page."
                ) + " They still have to be placed and connected.")
            if not design.is_board:
                notes += [
                    f"{' and '.join(joined)} are one net now. To move a pin to another net, use disconnect before connect."
                    for joined in joined_nets(was, new_nets)
                ]
            say(f"Running {'DRC' if design.is_board else 'ERC'} on the change")
            issues = run_checks(document, new)
            circuits = (old_circuit, circuit_of(read)) if old_circuit is not None else None
            touched = {item.id for item in (*changed.created, *(after for _, after in changed.updated))}
            marks = [] if design.is_board else new_problems(document, old, new, touched)
            places = _places(document, new)
            titles = title_areas(document, setup[1].other_sheets(setup[0])) if setup else {}
            added, fixed = (
                new_and_fixed_on_board(
                    old_issues, old, issues, new, renamed, net_names,
                    None if rules or setup else [*changed.created, *changed.removed, *(item for pair in changed.updated for item in pair)],
                ) if design.is_board
                else new_and_fixed_in_schematic(old_issues, issues, new, new_nets, was_undriven, renamed)
            )
            added, usual = (added, []) if design.is_board else split_usual(added, old_issues)
            if issues.cut_off:
                asides.append(
                    f"This board has more findings than KiCad lists: {', '.join(sorted(set(issues.cut_off.values())))}. "
                    "New ones of that kind may be missing here."
                )
            if sync:
                added, issues = _without_parts(added, waiting), _without_parts(issues, waiting)
                added, unrouted = _to_be_routed(added, _new_parts(changed))
                if unrouted:
                    one = len(unrouted) == 1
                    notes.append(f"{len(unrouted)} connection{'' if one else 's'} of the new parts {'is' if one else 'are'} not routed yet.")
            document.save()
            sheets = {
                sheet_key(sheet): Sheet(
                    sheet.path.path_human_readable or "/", sheet.page_number,
                    sheet.filename.replace("\\", "/") or design.root.name,
                )
                for sheet in document.iter_sheets()
            } if not design.is_board else {}
        return Draft(
            "", design, sentences, notes, changed, nets, added, fixed, len(issues), sync, rules=rules, sheets=sheets,
            waiting=waiting, places=places, hard_to_read=marks, circuits=circuits,
            only_nets=None if only_nets is None else [str(net) for net in only_nets],
            setup=setup, titles=titles, renamed=renamed, asides=asides, usual_issues=usual,
        )

    @staticmethod
    def _draw(draft: Draft, root: Path, sheets: Optional[Dict[str, Sheet]] = None) -> List[Picture]:
        try:
            if draft.design.is_board:
                shown = _what_an_update_shows(draft.changes, len(draft.edits) > 1) if draft.sync else draft.changes
                return board_pictures(root, shown, draft.waiting)
            return sheet_pictures(root, draft.sheets if sheets is None else sheets, draft.changes, draft.titles)
        except (OSError, ValueError) as exc:
            logger.warning("No picture of the draft: %s", exc)
            return []

    @staticmethod
    def _note_format(draft: Draft) -> None:
        older = [
            name for name, content in _touched_files(draft).items()
            if name in draft.before and format_version(draft.before[name]) < format_version(content)
        ]
        if older:
            draft.asides.append(
                f"Placing this saves {', '.join(older)} in the file format of KiCad 11. Older versions cannot open it."
            )

    # --------------------------------------------------------------- place

    @_plain_errors
    def place(self, draft_id: str) -> Dict[str, Any]:
        """Put a draft into the design."""
        from kipy.errors import KiCadError as KipyError

        with self._lock:
            draft = self.get(draft_id)
            if draft.state != "draft":
                raise KiCadError(
                    f"Draft {draft.id} was undone. Make a new one." if draft.state == "undone" else
                    f"Draft {draft.id} is in the design already. There is nothing left to do for it."
                )
            editor = editor_of(draft.design)
            if editor is None:
                _rules_can_be_written(draft)
                replace_files(draft.design.folder, _touched_files(draft), draft.before)
                draft.state = "files"
                saved_drafts.save(draft)
                if draft.circuits and not _adds_unseen_parts(draft):  # the next question about the design needs no KiCad then
                    remember_circuit(draft.design, read_saved(draft.design), draft.circuits[1])
                return self._placed(
                    draft, "file", "The design is not open in KiCad, so it is saved to its file. kicad_undo takes it back.",
                )

            if draft.sync and len(draft.edits) > 1:
                raise KiCadError(
                    "The board was opened in KiCad since this draft, which now makes the update by itself. Make the draft again."
                )
            now = read_open(draft.design, editor)
            if any(now.get(name) != content for name, content in draft.before.items() if name in _touched_files(draft, rules=False)) or (
                draft.sync and read_current(draft.design.partner()) != draft.source
            ):
                raise KiCadError(
                    "The design was changed in KiCad since this draft. Make the draft again, so that it fits what is there now."
                )
            if draft.sync and {document.kind for document in editor.documents} != {"schematic", "board"}:
                raise KiCadError(
                    "KiCad can only update the open board when the schematic is open too. Open both from KiCad's project window."
                )
            steps = 1
            with open_document(editor.socket, draft.design.root) as document:
                if draft.sync:
                    with connect(editor.socket, timeout_ms=60_000) as kicad:
                        _update_board(kicad, document, kicad.get_schematic(), draft.sync)
                else:
                    if draft.rules:
                        apply_rules(document, *draft.rules)
                    try:
                        steps = apply_all(document, draft.changes, draft.setup, f"KiAssist: {draft.summary}"[:200])
                    except KiCadError:
                        if draft.rules:
                            apply_rules(document, *reversed(draft.rules))
                        raise
                    try:
                        draft.placed = read_items(document, draft.changes)
                    except KipyError as exc:
                        # It is in the design all the same.  KiCad only says no more while a part hangs on its cursor.
                        logger.debug("Could not read what was placed: %s", exc)
                        draft.placed = [*draft.changes.created, *(after for _, after in draft.changes.updated)]
            draft.state = "open"
            saved_drafts.save(draft)
            result = self._placed(
                draft, "KiCad",
                f"It is in the open design, not saved yet. Only kicad_undo takes back {_beyond_undo(draft)}; Ctrl+Z in KiCad does not."
                if draft.rules or draft.setup else
                "It is in the open design, not saved yet. Edit > Undo in KiCad takes it back, kicad_undo cannot." if draft.sync else
                f"It is in the open design as {'one step' if steps < 2 else f'{steps} steps'}, not saved yet. "
                f"{'Ctrl+Z' if steps < 2 else f'{steps} times Ctrl+Z'} in KiCad or kicad_undo takes it back.",
            )
            if draft.design.is_board and not draft.sync and (turned := about_open_board(draft.changes)):
                result["note"] += f" {turned}"
            lost = 0 if draft.sync else len(draft.changes.created) + len(draft.changes.updated) - len(draft.placed)
            if lost:
                result["warnings"] = [f"KiCad did not keep {lost} of the items."]
            return result

    @staticmethod
    def _placed(draft: Draft, where: str, note: str) -> Dict[str, Any]:
        note += f" What you read of {draft.design.root.name} before is outdated now."
        result: Dict[str, Any] = {"placed": True, "changes": draft.sentences, "where": where, "note": note}
        if draft.left_out:
            result["left_out"] = draft.left_out
            result["note"] += " The user did not want the changes in left_out. Do not make them again."
        return result

    def known(self, draft_ids: Iterable[str]) -> List[Draft]:
        """Return those of the drafts that are still there."""
        with self._lock:
            return [draft for name in draft_ids if (draft := self._drafts.get(name)) is not None]

    def not_placed(self, draft_ids: Iterable[str]) -> List[Draft]:
        """Return those of the drafts that are still there and not in the design."""
        return [draft for draft in self.known(draft_ids) if draft.state == "draft"]

    def errors_left(self, draft_ids: Sequence[str]) -> List[Issue]:
        """Return the ERC errors that placed drafts brought and none of them solved."""
        left: Dict[Tuple[Path, Any], Issue] = {}
        for draft_id in draft_ids:
            try:
                draft = self.get(draft_id)
            except KiCadError:
                continue
            # A board has unrouted connections until it is finished.
            if draft.state not in ("open", "files") or draft.design.is_board:
                continue
            left.update({(draft.design.root, i.key): i for i in draft.new_issues if i.severity == "error"})
            for issue in draft.fixed_issues:
                left.pop((draft.design.root, issue.key), None)
        return list(left.values())

    # ---------------------------------------------------------------- undo

    @_plain_errors
    def undo(self, draft_id: str) -> Dict[str, Any]:
        """Take a placed draft back."""
        with self._lock:
            draft = self.get(draft_id)
            if draft.state not in ("open", "files"):
                raise KiCadError(f"Draft {draft.id} is not in the design.")
            editor = editor_of(draft.design)
            by_hand = "Use Edit > Undo in KiCad instead."
            if editor is None:
                if draft.state != "files":
                    raise KiCadError("The design was open in KiCad when this was placed and is closed now. Open it again first.")
                _rules_can_be_written(draft)
                touched = _touched_files(draft)
                replace_files(draft.design.folder, {name: draft.before.get(name) for name in touched}, touched)
            else:
                if draft.sync:
                    raise KiCadError(f"An update from the schematic can only be undone in KiCad. {by_hand}")
                changes = draft.changes.inverse()
                with open_document(editor.socket, draft.design.root) as document:
                    if _loses_references(document, changes):
                        raise KiCadError(f"This removed a part from a sheet that is used more than once. {by_hand}")
                    if not still_the_same(document, draft.placed):
                        raise KiCadError(f"Some of these items were changed since. {by_hand}")
                    if draft.rules:
                        apply_rules(document, *reversed(draft.rules))
                    setup = (draft.setup[1], draft.setup[0]) if draft.setup else None
                    apply_all(document, changes, setup, f"KiAssist: undo {draft.summary}"[:200])
            draft.state = "undone"
            saved_drafts.save(draft)
            return {"undone": True, "changes": draft.sentences}


def _rules_can_be_written(draft: Draft) -> None:
    """Refuse to write the rules into the files while KiCad has them in memory."""
    if draft.rules and session.has_project_open(draft.design.project):
        raise KiCadError(
            "The project is open in KiCad, which keeps its rules in memory and would write the other ones back. "
            f"Open {draft.design.root.name} there as well, or close KiCad, then try again."
        )


def _beyond_undo(draft: Draft) -> str:
    """Say what KiCad changes at once, without an undo step."""
    said = ["the rules of a board"] if draft.rules else []
    if draft.setup:
        now, wanted = draft.setup
        said += ["the copper layers"] if now.copper_layers != wanted.copper_layers else []
        said += ["a title block"] if wanted.other_sheets(now) else []
    return " and ".join(said)


def _adds_unseen_parts(draft: Draft) -> bool:
    """True when something is added to a sheet that is used twice.  KiCad only knows it on both after it read the files."""
    uses = Counter(sheet.file for sheet in draft.sheets.values())
    return any(item.sheet in draft.sheets and uses[draft.sheets[item.sheet].file] > 1 for item in draft.changes.created)


def _sheet_of_file(document: Any, name: str) -> str:
    for sheet in document.iter_sheets():
        if name and sheet.filename.replace("\\", "/") == name:
            return sheet.path.path_human_readable
    return "/"


def _touched_files(draft: Draft, *, rules: bool = True) -> Files:
    """Return the files that hold what the draft changes, with or without those that hold rules."""
    if draft.design.is_board:
        board = draft.design.root.name
        return {
            name: content for name, content in draft.after.items()
            if (bool(draft.changes or draft.setup) if name == board else rules and content != draft.before.get(name))
        }
    touched = {*draft.changes.sheets, *(draft.setup[1].other_sheets(draft.setup[0]) if draft.setup else ())}
    names = {draft.sheets[key].file for key in touched} | (draft.after.keys() - draft.before.keys())
    return {name: draft.after[name] for name in sorted(names)}


def _add_rule_files(draft: Draft, work: Path) -> None:
    """Add the files with the rules, as they are and as they will be, to those of the draft."""
    project = draft.design.project
    if project is None:
        raise EditError("This board has no project, and KiCad keeps the rules of a board there. Open it in KiCad and save it first.")
    old, new = draft.rules
    if old.custom != new.custom:
        rules = project.with_suffix(".kicad_dru")
        if rules.is_file():
            draft.before[rules.name] = rules.read_bytes()
        draft.after[rules.name] = new.custom
    if (old.classes, old.nets, old.patterns, old.minimums) != (new.classes, new.nets, new.patterns, new.minimums):
        draft.before[project.name] = project.read_bytes()
        draft.after[project.name] = merged_project(draft.before[project.name], (work / project.name).read_bytes())


def _loses_references(document: Any, changes: ChangeSet) -> bool:
    """True when *changes* adds a part to a sheet that is used more than once.

    KiCad cannot be told the reference it had on the other sheets.
    """
    if not is_schematic(document):
        return False
    files = [sheet.filename for sheet in document.iter_sheets()]
    file_of = {sheet_key(sheet): sheet.filename for sheet in document.iter_sheets()}
    return any(
        item.kind == "SchematicSymbolInstance" and files.count(file_of.get(item.sheet, "")) > 1
        for item in changes.created
    )


#: Shared by the chat, the tools and the user interface.
drafts = DraftStore()
