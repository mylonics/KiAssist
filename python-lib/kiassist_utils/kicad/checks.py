"""ERC and DRC on a design that is open through the API."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Collection, Dict, FrozenSet, Iterable, List, Mapping, Tuple

from ..cancellation import Cancelled, is_cancelled
from .changeset import Snapshot, is_schematic, sheet_key
from .geometry import mm, symbol_pins
from .session import KiCadError

_TIMEOUT_S = 180.0
#: The finding of a DRC that two items of a net are not joined, from kiapi's DrcErrorType.
UNCONNECTED = 1
#: The finding that the outline of the board is missing or open.  It is about the board, not about a place on it.
_BAD_OUTLINE = 33


@dataclass(frozen=True)
class Issue:
    """One finding of ERC or DRC."""

    severity: str  #: ``"error"`` or ``"warning"``
    message: str
    items: Tuple[str, ...]  #: what it is about, for example ``"R5 pin 1"``
    ids: Tuple[str, ...]
    x: float
    y: float
    sheet: str = ""
    #: The same for the same finding in a later run.
    key: Tuple[int, FrozenSet[str]] = (0, frozenset())

    def __str__(self) -> str:
        about = f": {', '.join(self.items)}" if self.items else ""
        return f"{self.message}{about}"

    def to_dict(self) -> Dict[str, Any]:
        found = {"severity": self.severity, "message": self.message, "items": list(self.items), "ids": list(self.ids), "x": self.x, "y": self.y}
        if self.sheet:
            found["sheet"] = self.sheet
        return found


def _run_task(client: Any, start: Any, result_request: Any, result_type: Any) -> Any:
    from kipy.proto.common import tasks_pb2

    token = client.send(start, tasks_pb2.StartTaskResponse).token
    status = tasks_pb2.GetTaskStatus()
    status.token.CopyFrom(token)
    deadline = time.monotonic() + _TIMEOUT_S
    while (answer := client.send(status, tasks_pb2.TaskStatusResponse)).state == tasks_pb2.TS_RUNNING:
        if is_cancelled():
            raise Cancelled("Stopped by the user.")
        if time.monotonic() > deadline:
            raise KiCadError("KiCad's check took too long.")
        time.sleep(0.03)
    if answer.state != tasks_pb2.TS_COMPLETED:
        raise KiCadError(f"KiCad could not finish the check: {answer.error_message}")
    result_request.token.CopyFrom(token)
    return client.send(result_request, result_type)


def item_names(snapshot: Snapshot) -> Dict[str, str]:
    """Return a readable name for every item and pin, by id."""
    names: Dict[str, str] = {}
    for item in snapshot.values():
        wrapper, kind = item.wrapper, item.kind
        if kind == "SchematicSymbolInstance":
            if wrapper.reference.startswith("#"):
                # A power symbol: its reference means nothing to anyone.
                names[item.id] = f"{wrapper.value} symbol"
                names.update((pin.id, names[item.id]) for pin in symbol_pins(wrapper))
                continue
            names[item.id] = wrapper.reference
            for pin in symbol_pins(wrapper):
                shown = f" ({pin.name})" if pin.name and pin.name not in ("~", pin.number) else ""
                names[pin.id] = f"{wrapper.reference} pin {pin.number}{shown}"
        elif kind == "FootprintInstance":
            reference = wrapper.reference_field.text.value
            names[item.id] = reference
            for pad in wrapper.definition.pads:
                names[pad.id.value] = f"{reference} pad {pad.number}"
        elif kind.endswith("Label"):
            names[item.id] = f"label {wrapper.text.value}"
        elif kind in ("Track", "ArcTrack", "Via", "Zone") and getattr(wrapper, "net", None):
            names[item.id] = f"{kind.replace('ArcTrack', 'Track').lower()} on {wrapper.net.name or 'no net'}"
        else:
            names[item.id] = {"SchematicLine": "wire", "NoConnectMarker": "no-connect mark", "SheetSymbol": "sheet"}.get(kind, kind.lower())
    return names


def _drawn_on_parts(snapshot: Snapshot, wanted: Collection[str]) -> Dict[str, str]:
    """Return a name for those of the ids *wanted* that are texts and lines of a footprint, as on the silkscreen."""
    names: Dict[str, str] = {}
    for item in snapshot.values():
        if item.kind != "FootprintInstance":
            continue
        part = item.wrapper
        reference = part.reference_field.text.value or part.definition.id.name
        for field in (part.reference_field, part.value_field):
            names[field.text.id.value] = f"the {field.name.lower()} of {reference}"
        for drawn in part.definition.items:
            identity = getattr(getattr(drawn, "id", None), "value", "")
            if identity in wanted:
                names[identity] = f"{'a text' if 'Text' in type(drawn).__name__ else 'the drawing'} of {reference}"
    return {identity: name for identity, name in names.items() if identity in wanted}


def run_checks(document: Any, snapshot: Snapshot) -> List[Issue]:
    """Run ERC on a schematic or DRC on a board.

    Findings the user excluded are left out.  A board is checked without
    comparing it with its schematic.
    """
    from kipy.proto.common.types import RuleSeverity

    if is_schematic(document):
        from kipy.proto.schematic import schematic_tasks_pb2 as tasks

        start = tasks.StartErcTask()
        start.document.CopyFrom(document.document)
        found = _run_task(document.client, start, tasks.GetErcTaskResult(), tasks.ErcTaskResult)
        sheets = {sheet_key(sheet): sheet.path.path_human_readable for sheet in document.iter_sheets()}
    else:
        from kipy.proto.board import board_tasks_pb2 as tasks

        start = tasks.StartDrcTask()
        start.board.CopyFrom(document.document)
        found = _run_task(document.client, start, tasks.GetDrcTaskResult(), tasks.DrcTaskResult)
        sheets = {}

    def stays(item: str, place: str) -> str:
        """Return something that still stands for *item* after an edit."""
        # A pad or a printed line gets a new id with every change of its part, a teardrop always.
        if item in on_parts or " pad " in names.get(item, ""):
            return names[item]
        return item if item in names else place

    def about(marker: Any) -> FrozenSet[str]:
        """Return what tells a finding from others of its kind."""
        ids = [item.value for item in marker.items]
        if marker.error_type == _BAD_OUTLINE and names.keys().isdisjoint(ids):
            # Without any outline KiCad reports it in the middle of all parts, which moves with them.
            return frozenset()
        return frozenset(stays(i, f"{marker.position.x_nm},{marker.position.y_nm}") for i in ids)

    severities = {RuleSeverity.RS_ERROR: "error", RuleSeverity.RS_WARNING: "warning"}
    names = item_names(snapshot)
    # KiCad says a slightly different place each time for where a text lies on something.
    unknown = {item.value for marker in found.violations for item in marker.items} - names.keys()
    on_parts = _drawn_on_parts(snapshot, unknown) if unknown and not sheets else {}
    names.update(on_parts)
    issues = []
    for marker in found.violations:
        if marker.excluded or marker.severity not in severities:
            continue
        ids = tuple(item.value for item in marker.items)
        sheet = ""
        if sheets:
            for name in ("sheet_specific_path", "main_item_sheet_path"):
                if marker.HasField(name):
                    sheet = sheets.get("/".join(part.value for part in getattr(marker, name).path), "")
                    break
        issues.append(Issue(
            severity=severities[marker.severity], message=marker.description,
            items=tuple(dict.fromkeys(names[i] for i in ids if i in names)), ids=ids,
            x=mm(marker.position.x_nm), y=mm(marker.position.y_nm), sheet=sheet,
            key=(marker.error_type, about(marker)),
        ))
    issues.sort(key=lambda issue: (issue.severity != "error", issue.sheet, issue.message))
    return issues


def _nets_of(snapshot: Snapshot) -> Dict[str, str]:
    """Return the net of every pad, track, via and zone, by id."""
    nets: Dict[str, str] = {}
    for item in snapshot.values():
        if item.kind == "FootprintInstance":
            nets.update((pad.id.value, pad.net.name) for pad in item.wrapper.definition.pads)
        elif net := getattr(item.wrapper, "net", None):
            nets[item.id] = net.name
    return nets


def _net_of(issue: Issue, nets: Dict[str, str]) -> str:
    return next((nets[i] for i in issue.ids if nets.get(i)), "?")


def open_connections(issues: Iterable[Issue], snapshot: Snapshot) -> "Counter[str]":
    """Count the connections that are still to be routed, for each net."""
    nets = _nets_of(snapshot)
    return Counter(_net_of(issue, nets) for issue in issues if issue.key[0] == UNCONNECTED)


def new_and_fixed(before: List[Issue], after: List[Issue]) -> Tuple[List[Issue], List[Issue]]:
    """Return the issues that an edit added, and those it solved."""
    old, new = {i.key for i in before}, {i.key for i in after}
    return [i for i in after if i.key not in old], [i for i in before if i.key not in new]


def _with_new_reference(name: str, parts: Mapping[str, str]) -> str:
    """Return ``"R101 pad 1"`` for ``"R1 pad 1"``.  Ids stay as they are."""
    return " ".join(parts.get(word, word) for word in name.split(" ")) if " " in name else name


def new_and_fixed_on_board(
    before: List[Issue], old: Snapshot, after: List[Issue], new: Snapshot, parts: Mapping[str, str] = MappingProxyType({}),
    nets: Mapping[str, str] = MappingProxyType({}),
) -> Tuple[List[Issue], List[Issue]]:
    """Like :func:`new_and_fixed`, for a DRC.

    KiCad names the two items that are closest to each other for a missing
    connection.  With every track these are others, although it is the same
    connection that is missing.  So for them only their number counts.

    *parts* and *nets* have the new names of those that are called something else now.
    """
    if parts:
        before = [replace(issue, key=(issue.key[0], frozenset(_with_new_reference(name, parts) for name in issue.key[1]))) for issue in before]
    added, fixed = new_and_fixed(before, after)
    now, was = open_connections(after, new), Counter()
    for net, number in open_connections(before, old).items():
        was[nets.get(net, net)] += number

    def really(issues: List[Issue], snapshot: Snapshot, more: "Counter[str]") -> List[Issue]:
        net_of, kept = _nets_of(snapshot), []
        for issue in issues:
            if issue.key[0] == UNCONNECTED:
                net = _net_of(issue, net_of)
                net = nets.get(net, net) if snapshot is old else net
                if more[net] <= 0:
                    continue
                more[net] -= 1
            kept.append(issue)
        return kept

    return really(added, new, now - was), really(fixed, old, was - now)
