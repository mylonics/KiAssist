"""The rules of a board: net classes, the smallest sizes, and rules of the user's own.

They belong to the project, not to the board file, and KiCad has no undo step
for them.  So a :class:`RuleSet` holds all of them as they are at one moment.
An edit is worked out on a copy like every other one; placing it, and taking it
back, puts a whole set in place of the one that must be there.

The user's own rules are edited as the text of their file.  KiCad 11 loses
comments and ``(layer outer)`` when its API reads and writes them, so a new
rule would change the ones that are there.  KiCad reads the file again for each
check, also when the board is open.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .design import Design, read_current, write_copy
from .geometry import MM, mm
from .order_check import STANDARD_LIMITS
from .schematic_edits import EditError
from .session import KiCadError

__all__ = ["RULE_EDITS", "RuleEditor", "RuleSet", "apply_rules", "describe_rules", "merged_project", "read_rules", "rules_of"]

#: ``action: (required, optional)`` keys, for boards.
RULE_EDITS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "set_net_class": (("name",), (
        "nets", "clearance", "track_width", "via_diameter", "via_drill", "diff_pair_width", "diff_pair_gap",
    )),
    "remove_net_class": (("name",), ()),
    "set_minimums": ((), (
        "board_maker", "clearance", "track_width", "via_diameter", "hole", "ring", "edge_clearance", "hole_clearance",
        "hole_to_hole",
    )),
    "set_rule": (("name", "limits"), ("condition", "layer", "severity")),
    "remove_rule": (("name",), ()),
}

DEFAULT = "Default"

#: What a net class can say, with the names that ``kipy`` has for it.
_CLASS = {
    "clearance": "clearance", "track_width": "track_width", "via_diameter": "via_diameter", "via_drill": "via_drill",
    "diff_pair_width": "diff_pair_track_width", "diff_pair_gap": "diff_pair_gap",
}
#: The smallest sizes on the whole board.
_MINIMUMS = {
    "clearance": "min_clearance", "track_width": "min_track_width", "via_diameter": "min_via_size",
    "hole": "min_through_drill", "ring": "min_via_annular_width", "edge_clearance": "copper_edge_clearance",
    "hole_clearance": "hole_clearance", "hole_to_hole": "hole_to_hole_min",
}
#: What a rule can limit, with the name in KiCad's rule language.
_LIMITS = {
    "clearance": "clearance", "track_width": "track_width", "hole": "hole_size", "ring": "annular_width",
    "via_diameter": "via_diameter", "edge_clearance": "edge_clearance", "hole_clearance": "hole_clearance",
    "hole_to_hole": "hole_to_hole", "creepage": "creepage", "courtyard_clearance": "courtyard_clearance",
    "silk_clearance": "silk_clearance", "length": "length", "skew": "skew", "diff_pair_gap": "diff_pair_gap",
    "uncoupled_length": "diff_pair_uncoupled", "via_count": "via_count",
}
#: A single number is the most that is allowed, not the least.
_MOST = {"skew", "uncoupled_length", "via_count"}
_DISALLOW = {
    "tracks": "track", "vias": "via", "zones": "zone", "pads": "pad", "holes": "hole", "footprints": "footprint",
    "texts": "text", "graphics": "graphic",
}
_SEVERITIES = ("error", "warning", "ignore")
_LAYERS = ("outer", "inner")

#: Holes this small are made, but cost more at every board maker.
_USUAL_HOLE, _USUAL_VIA = 0.3, 0.5


@dataclass(frozen=True)
class RuleSet:
    """All rules of a board, in KiCad's own form."""

    classes: Tuple[bytes, ...] = ()
    nets: Tuple[bytes, ...] = ()  #: the classes of single nets
    patterns: Tuple[bytes, ...] = ()  #: the class of all nets whose names fit
    minimums: bytes = b""
    custom: bytes = b""  #: the file with the user's own rules, empty without one

    def to_dict(self) -> Dict[str, Any]:
        """For keeping it in a file."""
        return {
            name: value.hex() if isinstance(value, bytes) else [one.hex() for one in value]
            for name, value in vars(self).items()
        }

    @classmethod
    def from_dict(cls, saved: Mapping[str, Any]) -> "RuleSet":
        return cls(**{
            name: bytes.fromhex(value) if isinstance(value, str) else tuple(bytes.fromhex(one) for one in value)
            for name, value in saved.items()
        })


def _project(board: Any) -> Any:
    """Return the project of *board*.

    KiCad only finds it when the path ends with a separator, and does not hand
    it over that way for a board that is open without a window.
    """
    from kipy.project import Project
    from kipy.proto.common.types import base_types_pb2

    document = base_types_pb2.DocumentSpecifier()
    document.CopyFrom(board.document)
    document.project.path = document.project.path.rstrip("/\\") + "/"
    return Project(board.client, document)


def _custom_file(board: Any) -> Path:
    document = board.document
    return Path(document.project.path, document.board_filename).with_suffix(".kicad_dru")


def _custom_rules(board: Any) -> bytes:
    try:
        return _custom_file(board).read_bytes()
    except FileNotFoundError:
        return b""


def _write_custom_rules(board: Any, content: bytes) -> None:
    """Replace the user's own rules, or put the old ones back when KiCad does not take them."""
    from kipy.proto.board.board_commands_pb2 import CustomRulesStatus

    path, old = _custom_file(board), _custom_rules(board)

    def write(what: bytes) -> None:
        if what:
            fresh = path.with_name(f".{path.name}.kiassist")
            fresh.write_bytes(what)
            os.replace(fresh, path)
        else:
            path.unlink(missing_ok=True)

    try:
        write(content)
    except OSError as exc:
        raise KiCadError(f"The rules could not be written: {exc}") from exc
    answer = board.get_custom_design_rules()
    if answer.status == CustomRulesStatus.CRS_INVALID:
        write(old)
        raise EditError(f"KiCad does not understand this rule: {answer.error_text.strip()}")


def _said(wrapper: Any) -> bytes:
    return wrapper.proto.SerializeToString(deterministic=True)


def read_rules(board: Any) -> RuleSet:
    """Read the rules of a ``kipy`` board."""
    project = _project(board)
    assigned = project.get_net_class_assignments()
    return RuleSet(
        classes=tuple(sorted(_said(one) for one in project.get_net_classes())),
        nets=tuple(sorted(_said(one) for one in assigned.assignments)),
        patterns=tuple(sorted(_said(one) for one in assigned.pattern_assignments)),
        minimums=_said(board.get_design_rules().rules.constraints),
        custom=_custom_rules(board),
    )


def _read(kind: Any, content: bytes) -> Any:
    proto = type(kind(None).proto)()
    proto.ParseFromString(content)
    return kind(proto)


def apply_rules(board: Any, now: RuleSet, wanted: RuleSet) -> None:
    """Put *wanted* in place of *now*, which the board must have.

    Raises:
        KiCadError: The board has other rules, or KiCad does not take these.
    """
    from kipy.board_rules import MinimumConstraints
    from kipy.project_types import (
        NetClass, NetClassAssignment, NetClassAssignments, NetClassPatternAssignment,
    )
    from kipy.proto.common.types import MapMergeMode

    if read_rules(board) != now:
        raise KiCadError("The rules of the board were changed since this draft. Make the draft again.")
    project = _project(board)
    if now.classes != wanted.classes:
        project.set_net_classes([_read(NetClass, one) for one in wanted.classes], MapMergeMode.MMM_REPLACE)
    if (now.nets, now.patterns) != (wanted.nets, wanted.patterns):
        project.set_net_class_assignments(NetClassAssignments(
            [_read(NetClassAssignment, one) for one in wanted.nets],
            [_read(NetClassPatternAssignment, one) for one in wanted.patterns],
        ), MapMergeMode.MMM_REPLACE)
    if now.minimums != wanted.minimums:
        rules = board.get_design_rules().rules
        rules.constraints = _read(MinimumConstraints, wanted.minimums)
        board.set_design_rules(rules)
    if now.custom != wanted.custom:
        _write_custom_rules(board, wanted.custom)


# --------------------------------------------------------------- reading


_TOKEN = re.compile(r'(?m)^[ \t]*#.*$|"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+')


def _custom_spans(text: str) -> List[Tuple[str, int, int]]:
    """Return the name of each rule in *text*, and where it is."""
    found, depth, start, words = [], 0, 0, []
    for token in _TOKEN.finditer(text):
        said = token.group()
        if said.lstrip().startswith("#"):
            continue
        if said == "(":
            if not depth:
                start, words = token.start(), []
            depth += 1
        elif said == ")":
            depth -= 1
            if not depth and len(words) > 1 and words[0] == "rule":
                name = words[1]
                found.append((re.sub(r"\\(.)", r"\1", name[1:-1]) if name.startswith('"') else name, start, token.end()))
        elif depth == 1:
            words.append(said)
    return found


def describe_rules(rules: RuleSet) -> Dict[str, Any]:
    """Return a set as a user reads it, with lengths in mm."""
    from kipy.board_rules import MinimumConstraints
    from kipy.project_types import NetClass, NetClassAssignment, NetClassPatternAssignment

    assigned: Dict[str, List[str]] = {}
    for one in (_read(NetClassPatternAssignment, content) for content in rules.patterns):
        assigned.setdefault(one.netclass, []).append(one.pattern)
    for one in (_read(NetClassAssignment, content) for content in rules.nets):
        for name in one.netclasses:
            assigned.setdefault(name, []).append(one.net)
    classes = []
    for one in sorted((_read(NetClass, content) for content in rules.classes), key=lambda one: (one.name != DEFAULT, one.priority)):
        found = {"name": one.name}
        found.update({key: mm(value) for key, name in _CLASS.items() if (value := getattr(one, name)) is not None})
        found["nets"] = "all others" if one.name == DEFAULT else assigned.get(one.name, [])
        classes.append(found)
    minimums = _read(MinimumConstraints, rules.minimums)
    custom = rules.custom.decode("utf-8", "replace")
    return {
        "net_classes": classes, "minimums": {key: mm(getattr(minimums, name)) for key, name in _MINIMUMS.items()},
        # As they are written, in KiCad's language for rules.
        "rules": [{"name": name, "rule": " ".join(custom[start:end].split())} for name, start, end in _custom_spans(custom)],
    }


def rules_of(design: Design) -> Dict[str, Any]:
    """Return the rules of the board of *design* as they are now, with the class of each net."""
    import tempfile

    from .session import windowless

    with tempfile.TemporaryDirectory(prefix="kiassist-rules-", ignore_cleanup_errors=True) as folder:
        root = write_copy(design, read_current(design), Path(folder).resolve())
        with windowless(root) as kicad:
            board = kicad.get_board()
            found = describe_rules(read_rules(board))
            nets = [net for net in board.get_nets() if net.name]
            classes = board.get_netclass_for_nets(nets) if nets else {}
    members: Dict[str, List[str]] = {}
    for net, one in sorted(classes.items()):
        # A net in several classes gets one that is put together from them.
        for name in one.constituents or [one.name]:
            members.setdefault(name, []).append(net)
    for one in found["net_classes"]:
        nets_in = members.get(one["name"], [])
        one["net_count"] = len(nets_in)
        if one["name"] != DEFAULT:
            one["nets"] = nets_in[:60]
    return found


# ---------------------------------------------------------------- files


def merged_project(before: bytes, saved: bytes) -> bytes:
    """Return the project file *before* with the rules of *saved*, a copy that KiCad wrote.

    KiCad writes all its settings, also those the user's file does not have.
    So only the parts with the rules are taken over.
    """
    project, new = json.loads(before.decode("utf-8")), json.loads(saved.decode("utf-8"))
    if "net_settings" in new:
        project["net_settings"] = new["net_settings"]
    rules = new.get("board", {}).get("design_settings", {}).get("rules")
    if rules is not None:
        project.setdefault("board", {}).setdefault("design_settings", {})["rules"] = rules
    return (json.dumps(project, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ---------------------------------------------------------------- edits


def _length(name: str, value: Any, *, zero: bool = False) -> int:
    """Return a length in nanometres."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EditError(f"{name} must be a number in millimetres, not {value!r}.")
    if value < 0 or not value and not zero or value > 1000:
        raise EditError(f"{name} can not be {value:g} mm.")
    return round(value * MM)


def _sizes(sizes: Mapping[str, Any]) -> str:
    return ", ".join(f"{name.replace('_', ' ')} {value:g} mm" for name, value in sizes.items())


class RuleEditor:
    """Changes the rules of a board that is open without a window."""

    def __init__(self, board: Any, nets: Any, notes: List[str]) -> None:
        self._board = board
        self._net = nets  #: finds a net by its name, or says which there are
        self._notes = notes

    @property
    def _layers(self) -> int:
        return self._board.get_copper_layer_count()

    # --------------------------------------------------------- net classes

    def set_net_class(self, name: str, nets: Sequence[str] = (), **sizes: Any) -> str:
        """Add a net class or change one, and put nets into it."""
        from kipy.project_types import NetClass, NetClassAssignments, NetClassPatternAssignment
        from kipy.proto.common.types.project_settings_pb2 import NetClass as Proto

        name = str(name).strip()
        if not name or "," in name:
            raise EditError("A net class needs a name without a comma.")
        if isinstance(nets, str):
            nets = [nets]
        project = _project(self._board)
        there = {one.name: one for one in project.get_net_classes()}
        if name == DEFAULT and nets:
            raise EditError("Every net that is in no other class is in Default. Leave nets out.")
        if not nets and not sizes:
            raise EditError("Give the sizes of the class, the nets in it, or both.")
        one = there.get(name)
        if one is None:
            one = NetClass(Proto(name=name, priority=max([-1, *(c.priority for c in there.values() if c.name != DEFAULT)]) + 1))
        for key, value in sizes.items():
            setattr(one, _CLASS[key], _length(key, value, zero=key == "clearance"))
        default = there[DEFAULT]
        via, drill = (getattr(one, part) or getattr(default, part) for part in ("via_diameter", "via_drill"))
        if via and drill and drill >= via:
            raise EditError(f"The hole of a via ({mm(drill):g} mm) must be smaller than the via ({mm(via):g} mm).")
        if sizes or name not in there:
            project.set_net_classes([one])
        if nets:
            patterns = []
            for wanted in dict.fromkeys(str(net) for net in nets):
                pattern = NetClassPatternAssignment()
                pattern.pattern = wanted if re.search(r"[*?]", wanted) else self._net(wanted).name
                pattern.netclass = name
                patterns.append(pattern)
            project.set_net_class_assignments(NetClassAssignments([], patterns))
            self._check_patterns(patterns)
        self._warn_below_minimums(name, one)
        what = "Change" if name in there else "Add"
        inside = f" for {', '.join(map(str, nets))}" if nets else ""
        return f"{what} the net class {name}{inside}" + (f": {_sizes(sizes)}" if sizes else "")

    def _check_patterns(self, patterns: Sequence[Any]) -> None:
        names = [net.name for net in self._board.get_nets() if net.name]
        for one in patterns:
            fits = re.compile(re.escape(one.pattern).replace(r"\*", ".*").replace(r"\?", "."), re.IGNORECASE)
            if re.search(r"[*?]", one.pattern) and not any(fits.fullmatch(name) for name in names):
                self._notes.append(f"No net on the board fits {one.pattern}. The names of local nets start with a slash.")

    def _warn_below_minimums(self, name: str, one: Any) -> None:
        least = self._board.get_design_rules().rules.constraints
        for key, ours, limit in (
            ("clearance", one.clearance, least.min_clearance), ("track_width", one.track_width, least.min_track_width),
            ("via_diameter", one.via_diameter, least.min_via_size), ("via_drill", one.via_drill, least.min_through_drill),
        ):
            if ours is not None and ours < limit:
                self._notes.append(
                    f"The {key.replace('_', ' ')} of the net class {name} ({mm(ours):g} mm) is below the minimum of the "
                    f"board ({mm(limit):g} mm), so the design rules check reports it. set_minimums changes that."
                )

    def remove_net_class(self, name: str) -> str:
        """Remove a net class.  Its nets are in Default again."""
        from kipy.project_types import NetClassAssignments
        from kipy.proto.common.types import MapMergeMode

        project = _project(self._board)
        there = project.get_net_classes()
        if name == DEFAULT:
            raise EditError("The net class Default can not be removed.")
        if name not in {one.name for one in there}:
            raise EditError(f"There is no net class {name!r}. There are {', '.join(one.name for one in there)}.")
        assigned = project.get_net_class_assignments()
        for one in assigned.assignments:
            one.netclasses = [other for other in one.netclasses if other != name]
        project.set_net_class_assignments(NetClassAssignments(
            [one for one in assigned.assignments if one.netclasses],
            [one for one in assigned.pattern_assignments if one.netclass != name],
        ), MapMergeMode.MMM_REPLACE)
        project.set_net_classes([one for one in there if one.name != name], MapMergeMode.MMM_REPLACE)
        return f"Remove the net class {name}"

    # ------------------------------------------------------------ minimums

    def set_minimums(self, board_maker: str = "", **sizes: Any) -> str:
        """Set the smallest sizes the design rules check lets through."""
        if board_maker:
            if board_maker.casefold().replace(" ", "") not in ("jlcpcb", "jlc"):
                raise EditError("KiAssist only knows the limits of JLCPCB. Give the sizes for another board maker.")
            limits = STANDARD_LIMITS[2 if self._layers <= 2 else 4]
            # What it can make at best costs more, so usual holes and vias stay the smallest.
            theirs = {
                "clearance": limits.gap, "track_width": limits.track, "ring": limits.via_ring, "hole": _USUAL_HOLE,
                "via_diameter": _USUAL_VIA, "edge_clearance": limits.edge, "hole_to_hole": limits.hole_gap,
            }
            sizes = {**theirs, **sizes}
            self._notes.append(
                f"The minimums are those of {limits.name} from {limits.date} ({limits.source}). Holes stay at "
                f"{_USUAL_HOLE:g} mm, because smaller ones cost more."
            )
        if not sizes:
            raise EditError("Give a size, or the board maker.")
        rules = self._board.get_design_rules().rules
        least = rules.constraints
        for key, value in sizes.items():
            setattr(least, _MINIMUMS[key], _length(key, value, zero=True))
        rules.constraints = least
        self._board.set_design_rules(rules)
        return f"Set the smallest sizes on the board: {_sizes(sizes)}"

    # --------------------------------------------------------------- rules

    def set_rule(
        self, name: str, limits: Mapping[str, Any], condition: str = "", layer: str = "", severity: str = "",
    ) -> str:
        """Add a rule or replace the one of that name."""
        name = str(name).strip()
        if not isinstance(limits, Mapping) or not limits:
            raise EditError('limits must be an object, for example {"clearance": 0.5}.')
        if severity and severity not in _SEVERITIES:
            raise EditError(f"severity must be one of {', '.join(_SEVERITIES)}.")
        if not name or re.search(r'["\\\n]', name):
            raise EditError("A rule needs a name without quotes.")
        if re.search(r'["\\\n]', condition):
            raise EditError("Write names in a condition in single quotes, for example A.NetClass == 'HV'.")
        parts, said = [], []
        if layer:
            self._check_layer(layer)
            parts.append(f"(layer {layer})" if layer in _LAYERS else f'(layer "{layer}")')
        if condition:
            parts.append(f'(condition "{condition}")')
        for key, value in limits.items():
            constraint, words = _constraint(key, value)
            parts.append(constraint)
            said.append(words)
        if severity:
            parts.append(f"(severity {severity})")
        rule = "\n\t".join([f'(rule "{name}"', *parts]) + ")"

        text = _custom_rules(self._board).decode("utf-8")
        there = {known: (start, end) for known, start, end in _custom_spans(text)}
        if name in there:
            start, end = there[name]
            text = text[:start] + rule + text[end:]
        else:
            # KiCad takes the last rule that fits, so a new one goes to the end.
            text = (text.rstrip() or "(version 1)") + f"\n\n{rule}\n"
        _write_custom_rules(self._board, text.encode("utf-8"))
        where = (f" where {condition}" if condition else "") + (
            f" on {layer} layers" if layer in _LAYERS else f" on {layer}" if layer else ""
        )
        return f"{'Change' if name in there else 'Add'} the rule {name}: {', '.join(said)}{where}"

    def _check_layer(self, name: str) -> None:
        from kipy.util.board_layer import canonical_name

        layers = [canonical_name(layer) for layer in self._board.get_enabled_layers()]
        if name not in (*_LAYERS, *layers):
            raise EditError(f"There is no layer {name!r}. Use outer, inner or one of {', '.join(layers)}.")

    def remove_rule(self, name: str) -> str:
        text = _custom_rules(self._board).decode("utf-8")
        spans = _custom_spans(text)
        left = [(start, end) for known, start, end in spans if known == name]
        if not left:
            raise EditError(f"There is no rule {name!r}. There are {', '.join(known for known, *_ in spans) or 'none'}.")
        for start, end in reversed(left):
            text = text[:start].rstrip() + "\n\n" + text[end:].lstrip()
        _write_custom_rules(self._board, (text.rstrip() + "\n").encode("utf-8"))
        return f"Remove the rule {name}"


def _constraint(key: str, value: Any) -> Tuple[str, str]:
    """Return one limit in KiCad's language for rules, and in words."""
    if key == "disallow":
        kinds = [value] if isinstance(value, str) else list(value or ())
        if not kinds or (unknown := [kind for kind in kinds if kind not in _DISALLOW]):
            raise EditError(f"disallow must be some of {', '.join(_DISALLOW)}." + (f" There is no {unknown[0]!r}." if kinds else ""))
        return f"(constraint disallow {' '.join(_DISALLOW[kind] for kind in kinds)})", f"no {' or '.join(kinds)}"
    if key not in _LIMITS:
        raise EditError(f"There is no limit {key!r}. Use some of {', '.join([*_LIMITS, 'disallow'])}.")
    parts = value if isinstance(value, Mapping) else {"max" if key in _MOST else "min": value}
    if not parts or (wrong := [part for part in parts if part not in ("min", "opt", "max")]):
        raise EditError(f"{key} must be a number, or an object with min, opt and max." + (f" There is no {wrong[0]!r}." if parts else ""))
    unit, bounds, said, last = "" if key == "via_count" else "mm", [], [], 0.0
    for part, word in (("min", "at least"), ("opt", "best"), ("max", "at most")):
        if part not in parts:
            continue
        size = parts[part]
        if unit:
            _length(key, size, zero=True)
        elif isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise EditError("via_count must be a whole number.")
        if size < last:
            raise EditError(f"In {key}, min must not be above opt, nor opt above max.")
        last = size
        bounds.append(f"({part} {round(size, 6):.6f}".rstrip("0").rstrip(".") + f"{unit})" if unit else f"({part} {size})")
        said.append(f"{word} {size:g}{' ' + unit if unit else ''}")
    return f"(constraint {_LIMITS[key]} {' '.join(bounds)})", f"{key.replace('_', ' ')} {', '.join(said)}"
