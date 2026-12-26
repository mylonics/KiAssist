"""Circuit blocks: small circuits with their calculations, ready to draft.

A block is a JSON file.  It lists parameters, the nets it connects to, what is
calculated from them, and the changes for ``kicad_draft`` with placeholders for
the results.  KiAssist brings some in ``data``.  Users keep their own in
``blocks`` in KiAssist's folder, and those of one project in ``.kiassist/blocks``
next to it.  One of the same name takes the place of KiAssist's.

The keys of the file::

    name, title, description
    parameters   [{name, description, default | example, type, unit, choices, min, max, optional}]
    ports        [{name, description, net, volts, optional}]
    calculation  [{name, formula, unit, description} | {stop_if, message}]
    changes      the edits, as kicad_draft takes them
    notes        what the user should know
    sources      [{title, page, url}]

``{expression}`` in a text of *changes*, *notes* or a *message* is replaced by
its result.  In their lists, ``{"when": ..., "items": [...]}`` is only used when
the expression is true and ``{"repeat": ..., "items": [...]}`` that many times,
with ``i`` counting from 1.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

from ..config_store import kiassist_home, project_store
from ..kicad.schematic_edits import EDITS, EditError, check_block, check_edit
from ..kicad.session import KiCadError
from ..kicad.values import format_value, parse_value, rail_voltage
from .expressions import ExpressionError, evaluate, fill, rail

logger = logging.getLogger(__name__)

_DATA = Path(__file__).parent / "data"
_LARGEST_FILE = 200_000
_MOST_REPEATS = 64

_BLOCK_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_NAME = re.compile(r"[a-z][a-z0-9_]*")
_PORT_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
_UNIT_AT_END = re.compile(r"(Hz|[VAΩFHWs])$")
_TYPES = ("number", "integer", "text", "list", "flag")

#: A block comes from a file, so it may add to a design but not change it.
ACTIONS = ("add_block", "add_symbol", "connect", "add_wire", "add_label", "add_no_connect")

#: The change that draws a block, and its keys.
READY = "add_ready"
READY_EDIT = {READY: (("block",), ("parameters", "ports", "near", "x", "y", "sheet"))}

#: The keys of each kind of entry: those it needs, and the others.
_KEYS = {
    "block": (("name", "title", "description", "changes"), ("parameters", "ports", "calculation", "notes", "sources")),
    "parameter": (
        ("name", "description"), ("default", "example", "type", "unit", "choices", "min", "max", "optional"),
    ),
    "port": (("name", "description"), ("net", "volts", "optional")),
    "value": (("name", "formula"), ("unit", "description")),
    "stop": (("stop_if", "message"), ()),
    "source": (("title",), ("page", "url")),
}


class BlockError(KiCadError):
    """A block that cannot be used as asked.  The message says what to do."""


# -------------------------------------------------------------- parameters


@dataclass(frozen=True)
class Parameter:
    """Something to choose when a block is used."""

    name: str
    description: str
    type: str = "text"
    unit: str = ""
    default: Any = None
    required: bool = False
    example: Any = None
    choices: Tuple[Any, ...] = ()
    low: Optional[float] = None
    high: Optional[float] = None
    optional: bool = False  #: may be "none"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Parameter":
        _check_keys(data, "parameter")
        kind = data.get("type") or ("number" if "unit" in data else "text")
        name = _named(data["name"], _NAME, "vin")
        if kind not in _TYPES:
            raise BlockError(f"The type of {name} must be one of {', '.join(_TYPES)}.")
        if "default" not in data and data.get("example") is None:
            raise BlockError(f"{name} needs a default, or an example when it always has to be given.")
        bare = cls(name, str(data["description"]), kind, str(data.get("unit", "")))
        low, high = (None if data.get(key) is None else bare.read(data[key]) for key in ("min", "max"))
        found = cls(
            name, bare.description, kind, bare.unit, data.get("default"), "default" not in data, data.get("example"),
            tuple(bare.read(choice) for choice in data.get("choices") or ()), low, high,
            bool(data.get("optional", data.get("default", "") is None)),
        )
        for value in (found.default, found.example):
            if value is not None:
                found.read(value)
        return found

    def read(self, given: Any) -> Any:
        """Return the value of what the user or the model wrote."""
        if self.optional and isinstance(given, str) and given.strip().lower() == "none":
            return None
        value = getattr(self, f"_read_{self.type}")(given)
        if self.choices and value not in self.choices:
            raise BlockError(f"{self.name} must be one of {', '.join(map(self.shown, self.choices))}, not {given!r}.")
        if self.low is not None and value < self.low or self.high is not None and value > self.high:
            limits = [
                f"{word} {self.shown(limit)}" for word, limit in (("at least", self.low), ("at most", self.high))
                if limit is not None
            ]
            raise BlockError(f"{self.name} must be {' and '.join(limits)}, not {self.shown(value)}.")
        return value

    def shown(self, value: Any) -> str:
        """Return *value* for people."""
        if isinstance(value, (list, tuple)):
            return ", ".join(map(str, value))
        return format_value(value, self.unit) if self.type == "number" else str(value)

    def _read_number(self, given: Any) -> float:
        value = parse_value(given) if isinstance(given, str) else given
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            usual = self.example if self.example is not None else self.default
            raise BlockError(f"{self.name} must be a value such as {usual or f'10{self.unit}'!r}, not {given!r}.")
        written = _UNIT_AT_END.search(given.strip()) if isinstance(given, str) else None
        if written and self.unit and written[1] != self.unit:
            raise BlockError(f"{self.name} is in {self.unit}, but {given!r} is in {written[1]}.")
        return value

    def _read_integer(self, given: Any) -> int:
        if isinstance(given, str) and re.fullmatch(r"\s*\d+\s*", given):
            return int(given)
        if isinstance(given, bool) or not isinstance(given, (int, float)) or given != int(given):
            raise BlockError(f"{self.name} must be a whole number, not {given!r}.")
        return int(given)

    def _read_text(self, given: Any) -> str:
        if not isinstance(given, str) or not given.strip():
            raise BlockError(f"{self.name} must be a text, not {given!r}.")
        return given.strip()

    def _read_list(self, given: Any) -> Tuple[str, ...]:
        items = given.split(",") if isinstance(given, str) else given
        if not isinstance(items, (list, tuple)) or not all(isinstance(item, str) and item.strip() for item in items):
            raise BlockError(f'{self.name} must be a list of texts, for example ["SDA", "SCL"], not {given!r}.')
        found = tuple(item.strip() for item in items)
        if not found:
            raise BlockError(f"{self.name} must not be empty.")
        if twice := [item for item in found if found.count(item) > 1]:
            raise BlockError(f"{self.name} lists {twice[0]} twice.")
        return found

    def _read_flag(self, given: Any) -> bool:
        value = {"true": True, "false": False}.get(given.strip().lower()) if isinstance(given, str) else given
        if not isinstance(value, bool):
            raise BlockError(f"{self.name} must be true or false, not {given!r}.")
        return value

    def usual(self) -> str:
        """Return the choices, or what it is when nobody says it."""
        if self.choices:
            return ", ".join(self.shown(choice) for choice in self.choices)
        given = self.example if self.required else self.default
        return ", ".join(map(str, given)) if isinstance(given, (list, tuple)) else "none" if given is None else str(given)

    def to_dict(self) -> Dict[str, Any]:
        found: Dict[str, Any] = {"name": self.name, "description": self.description}
        if self.required:
            found["required"] = True
            found["example"] = self.example
        else:
            found["default"] = self.default
        if self.optional:
            found["optional"] = "Give \"none\" to leave it out."
        if self.choices:
            found["choices"] = [self.shown(choice) for choice in self.choices]
        elif self.type != "text":
            found["type"] = self.type
        return found


@dataclass(frozen=True)
class Port:
    """A net that a block connects to."""

    name: str
    description: str
    net: str = ""  #: used when none is given
    volts: str = ""  #: the parameter with its voltage, which the name of the net tells too
    optional: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Port":
        _check_keys(data, "port")
        port = cls(
            _named(data["name"], _PORT_NAME, "VIN"), str(data["description"]), str(data.get("net") or ""),
            str(data.get("volts") or ""), bool(data.get("optional", False)),
        )
        if not (port.net or port.volts or port.optional):
            raise BlockError(f"The port {port.name} needs a net that it uses when none is given.")
        return port


# ------------------------------------------------------------------ blocks


#: What models call a parameter that has another name in a block.
_SAME = {
    "value": ("capacitance", "resistance"), "package": ("size",), "footprint": ("size",), "quantity": ("count",), "number": ("count",),
}


@dataclass(frozen=True)
class Block:
    """A circuit block as its file describes it."""

    name: str
    title: str
    description: str
    changes: List[Any]
    parameters: List[Parameter] = field(default_factory=list)
    ports: List[Port] = field(default_factory=list)
    calculation: List[Dict[str, Any]] = field(default_factory=list)
    notes: List[Any] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    origin: str = "KiAssist"  #: or ``"user"`` or ``"project"``

    @classmethod
    def from_dict(cls, data: Any, origin: str = "KiAssist") -> "Block":
        _check_keys(data, "block")
        lists = {
            key: data.get(key) or [] for key in ("changes", "parameters", "ports", "calculation", "notes", "sources")
        }
        for key, entries in lists.items():
            if not isinstance(entries, list):
                raise BlockError(f"{key} must be a list.")
        for entry in lists["calculation"]:
            _check_keys(entry, "stop" if isinstance(entry, dict) and "stop_if" in entry else "value")
        for entry in lists["sources"]:
            _check_keys(entry, "source")
        block = cls(
            _named(data["name"], _BLOCK_NAME, "led-indicator"), str(data["title"]), str(data["description"]),
            lists["changes"], [Parameter.from_dict(entry) for entry in lists["parameters"]],
            [Port.from_dict(entry) for entry in lists["ports"]], lists["calculation"], lists["notes"], lists["sources"],
            origin,
        )
        block._check_names()
        return block

    def _check_names(self) -> None:
        values = [_named(entry["name"], _NAME, "r1") for entry in self.calculation if "name" in entry]
        names = [parameter.name for parameter in self.parameters] + values
        if twice := [name for name in names if names.count(name) > 1 or name in ("i", "pi")]:
            raise BlockError(f"The name {twice[0]!r} is used twice, or is taken.")
        for port in self.ports:
            if port.volts and not any(p.name == port.volts and p.type == "number" for p in self.parameters):
                raise BlockError(
                    f"volts of {port.name} must be the name of a parameter with a unit, not {port.volts!r}."
                )

    def to_dict(self) -> Dict[str, Any]:
        """Return what one has to know to use the block."""
        return {
            "name": self.name, "title": self.title, "description": self.description,
            "parameters": [parameter.to_dict() for parameter in self.parameters],
            "ports": [
                {"name": port.name, "description": port.description, "net": self._usual_net(port) or "none"}
                for port in self.ports
            ],
            "origin": self.origin,
        }

    def summary(self) -> Dict[str, Any]:
        """Return the same in short, enough for an ``add_ready`` in most cases."""
        def usual(parameter: Parameter) -> str:
            given = f"for example {parameter.example}" if parameter.required else f"default {parameter.default}"
            return f"{parameter.description.rstrip('.')}; {given}"

        return {
            "name": self.name, "description": self.description,
            "parameters": {parameter.name: usual(parameter) for parameter in self.parameters},
            "ports": {port.name: self._usual_net(port) or "none" for port in self.ports},
            **({"origin": self.origin} if self.origin != "KiAssist" else {}),
        }

    def _usual_net(self, port: Port) -> str:
        """Return the net of *port* with the defaults, for the list."""
        usual = {p.name: p.example if p.required else p.default for p in self.parameters}
        values = {p.name: p.read(usual[p.name]) for p in self.parameters if usual[p.name] is not None}
        try:
            return self._net_of(port, _Scope(values, {}))
        except ExpressionError:
            return ""

    # ----------------------------------------------------------- expanding

    def expand(
        self, parameters: Optional[Mapping[str, Any]] = None, ports: Optional[Mapping[str, str]] = None,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Return the changes for ``kicad_draft``, and what the user should know."""
        nets = self._given_nets(ports or {})
        values, assumed = self._values(parameters or {}, nets)
        scope = _Scope(values, {p.name: p.unit for p in self.parameters if p.type == "number"})
        for port in self.ports:
            if port.name not in nets:
                nets[port.name] = self._net_of(port, scope)
        self._check_nets(nets)
        scope.names.update(nets)

        results = self._calculate(scope)
        changes = scope.filled(self.changes)
        notes = []
        if assumed:
            notes.append(f"Assumed, because it was not given: {', '.join(assumed)}.")
        if results:
            notes.append(f"Calculated: {', '.join(results)}.")
        notes += scope.filled(self.notes)
        if self.sources:
            notes.append(f"The numbers are from {'; '.join(map(_cited, self.sources))}.")
        if self.origin == "project":  # the project may come from anybody
            notes.append("This block is a file of the project, not one of KiAssist's. Check its numbers.")
        return changes, notes

    def _given_nets(self, ports: Mapping[str, str]) -> Dict[str, str]:
        known = {port.name: port for port in self.ports}
        if unknown := [name for name in ports if name not in known]:
            raise BlockError(f"{self.name} has no port {unknown[0]!r}. Its ports are {', '.join(known) or 'none'}.")
        found = {}
        for name, net in ports.items():
            if net is None or net == "":
                continue
            if not isinstance(net, str) or not net.strip():
                raise BlockError(f"The port {name} needs the name of a net, not {net!r}.")
            found[name] = net.strip()
        return found

    def _values(self, given: Mapping[str, Any], nets: Mapping[str, str]) -> Tuple[Dict[str, Any], List[str]]:
        """Return the value of each parameter, and the defaults that were used."""
        known = [parameter.name for parameter in self.parameters]
        meant = {
            name: same[0] for name in given
            if name not in known and len(same := [one for one in _SAME.get(name, ()) if one in known and one not in given]) == 1
        }
        given = {meant.get(name, name): value for name, value in given.items()}
        if unknown := [name for name in given if name not in known]:
            shown = "; ".join(f"{parameter.name} ({parameter.usual()})" for parameter in self.parameters)
            raise BlockError(f"{self.name} has no parameter {unknown[0]!r}. Its parameters are {shown or 'none'}.")
        values, assumed = {}, []
        for parameter in self.parameters:
            name = parameter.name
            volts, net = next(
                ((v, nets[port.name]) for port in self.ports
                 if port.volts == name and port.name in nets and (v := rail_voltage(nets[port.name]))), (None, ""),
            )
            if given.get(name) is not None:
                values[name] = parameter.read(given[name])
                if volts is not None and values[name] is not None and abs(values[name] - volts) > 0.001 * abs(volts):
                    raise BlockError(
                        f"{name} is {parameter.shown(values[name])}, but the net {net} is "
                        f"{parameter.shown(volts)} by its name. Correct one of them."
                    )
            elif volts is not None:
                values[name] = parameter.read(volts)
            elif parameter.required:
                raise BlockError(
                    f"{name} is missing: {parameter.description.rstrip('.')}. For example {parameter.example!r}."
                )
            else:
                values[name] = None if parameter.default is None else parameter.read(parameter.default)
                if parameter.type == "number" and values[name] is not None:
                    assumed.append(f"{name} {parameter.shown(values[name])}")
        return values, assumed

    @staticmethod
    def _net_of(port: Port, scope: "_Scope") -> str:
        if port.net:
            return scope.fill(port.net)
        volts = scope.names.get(port.volts)
        return rail(volts) if volts is not None else ""

    def _check_nets(self, nets: Mapping[str, str]) -> None:
        """Two ports on one net would short what is between them."""
        used: Dict[str, str] = {}
        for port in self.ports:
            net = nets[port.name]
            if net and not port.optional and used.setdefault(net, port.name) != port.name:
                raise BlockError(f"The ports {used[net]} and {port.name} are both on {net}. Give each its own net.")

    def _calculate(self, scope: "_Scope") -> List[str]:
        """Work out the values of the block and return those to tell the user."""
        said = []
        for entry in self.calculation:
            if "stop_if" in entry:
                if evaluate(str(entry["stop_if"]), scope.names):
                    raise BlockError(scope.fill(str(entry["message"])))
                continue
            name, unit = entry["name"], str(entry.get("unit", ""))
            scope.names[name] = value = evaluate(str(entry["formula"]), scope.names)
            if unit:
                scope.units[name] = unit
            if entry.get("description"):
                shown = format_value(value, unit) if isinstance(value, (int, float)) else str(value)
                said.append(f"{entry['description']} {shown}")
        return said


@dataclass
class _Scope:
    """The values that expressions can use."""

    names: Dict[str, Any]
    units: Dict[str, str]

    def fill(self, text: str) -> str:
        return fill(text, self.names, self.units)

    def filled(self, node: Any) -> Any:
        """Return *node* with its placeholders replaced and its groups written out."""
        if isinstance(node, str):
            return self.fill(node)
        if isinstance(node, dict):
            return {key: self.filled(value) for key, value in node.items()}
        if isinstance(node, list):
            return [filled for item in node for filled in self._items(item)]
        return node

    def _items(self, item: Any) -> Iterator[Any]:
        if not _is_group(item):
            yield self.filled(item)
            return
        if "when" in item and not evaluate(str(item["when"]), self.names):
            return
        times = evaluate(str(item["repeat"]), self.names) if "repeat" in item else 1
        if isinstance(times, bool) or not isinstance(times, int) or not 0 <= times <= _MOST_REPEATS:
            raise ExpressionError(f"repeat must be a whole number up to {_MOST_REPEATS}, not {times!r}")
        for number in range(1, times + 1):
            names = {**self.names, "i": number} if "repeat" in item else self.names
            yield from _Scope(names, self.units).filled(item["items"])


def _is_group(item: Any) -> bool:
    return isinstance(item, dict) and isinstance(item.get("items"), list) and ("when" in item or "repeat" in item)


def _cited(source: Mapping[str, Any]) -> str:
    page = f", page {source['page']}" if source.get("page") else ""
    return f"{source['title']}{page}" + (f" ({source['url']})" if source.get("url") else "")


def _named(name: Any, pattern: "re.Pattern[str]", example: str) -> str:
    if not isinstance(name, str) or len(name) > 60 or not pattern.fullmatch(name):
        raise BlockError(f"{name!r} cannot be a name here. Write it like {example!r}.")
    return name


def _check_keys(entry: Any, kind: str) -> None:
    required, optional = _KEYS[kind]
    if not isinstance(entry, dict):
        raise BlockError(f"A {kind} must be an object with {', '.join(required)}, not {entry!r}.")
    named = f"The {kind} {entry['name']}" if entry.get("name") else f"A {kind}"
    if missing := [key for key in required if entry.get(key) in (None, "", [])]:
        raise BlockError(f"{named} needs {', '.join(missing)}.")
    if unknown := [key for key in entry if key not in required + optional]:
        raise BlockError(f"{named} has {unknown[0]!r}, which is not used. Allowed: {', '.join(required + optional)}.")


# ------------------------------------------------------------------ files


def _folders(project_dir: Union[str, Path, None]) -> List[Tuple[str, Path]]:
    folders = [("KiAssist", _DATA), ("user", kiassist_home() / "blocks")]
    if project_dir:
        folders.append(("project", Path(project_dir) / ".kiassist" / "blocks"))
    return folders


def _read(path: Path, origin: str) -> Block:
    try:
        if path.stat().st_size > _LARGEST_FILE:
            raise BlockError("it is too large for a block.")
        block = Block.from_dict(json.loads(path.read_text(encoding="utf-8")), origin)
        if block.name != path.stem:
            raise BlockError(f"its name is {block.name}, so the file must be {block.name}.json.")
        return block
    except (OSError, ValueError, RecursionError, KiCadError) as exc:
        raise BlockError(f"The block in {path} cannot be used: {exc}") from exc


def list_blocks(project_dir: Union[str, Path, None] = None) -> List[Block]:
    """Return the blocks that can be used, sorted by name.  Broken files are left out."""
    blocks: Dict[str, Block] = {}
    for origin, folder in _folders(project_dir):
        for path in sorted(folder.glob("*.json")):
            try:
                blocks[path.stem] = _read(path, origin)
            except BlockError as exc:
                logger.warning("%s", exc)
    return sorted(blocks.values(), key=lambda block: block.name)


def _words(text: str) -> Set[str]:
    return {word.rstrip("s") for word in re.split(r"[^a-z0-9]+", text.lower()) if word}


def meant(name: str, project_dir: Union[str, Path, None] = None) -> List[str]:
    """Return the blocks that *name* can mean: the one of that name, or those with all of its words.

    ``divider`` is the block ``resistor-divider``, and ``ldo`` can be two.
    """
    names = [block.name for block in list_blocks(project_dir)]
    if name in names:
        return [name]
    wanted = _words(str(name))
    return [one for one in names if wanted <= _words(one)] if wanted else []


def _file_of(name: Any, project_dir: Union[str, Path, None]) -> Optional[Tuple[Path, str]]:
    if isinstance(name, str) and _BLOCK_NAME.fullmatch(name):
        for origin, folder in reversed(_folders(project_dir)):
            if (path := folder / f"{name}.json").is_file():
                return path, origin
    return None


def _find(name: str, project_dir: Union[str, Path, None]) -> Tuple[Path, str]:
    """Return the file of a block and where it is from."""
    if found := _file_of(name, project_dir):
        return found
    close = meant(name, project_dir)
    if len(close) == 1 and (found := _file_of(close[0], project_dir)):
        return found
    if close:
        raise BlockError(f"{name!r} can be {' or '.join(close)}. Give one of these names.")
    names = ", ".join(block.name for block in list_blocks(project_dir))
    raise BlockError(f"There is no block {name!r}. There are {names}.")


def get(name: str, project_dir: Union[str, Path, None] = None) -> Block:
    """Return the block called *name*."""
    return _read(*_find(name, project_dir))


def written(name: str, project_dir: Union[str, Path, None] = None) -> Dict[str, Any]:
    """Return a block as its file has it, which is what :func:`save_block` takes."""
    path, origin = _find(name, project_dir)
    _read(path, origin)  # says why when it cannot be used
    return json.loads(path.read_text(encoding="utf-8"))


def expand(
    name: str, parameters: Optional[Mapping[str, Any]] = None, ports: Optional[Mapping[str, str]] = None, *,
    near: str = "", x: Optional[float] = None, y: Optional[float] = None, sheet: Optional[str] = None,
    project_dir: Union[str, Path, None] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Return the changes that draw a block, for ``kicad_draft``, and notes for the user.

    Args:
        name:        The block, see :func:`list_blocks`.
        parameters:  Values by name, such as ``{"vout": "3.3V"}``.  Others keep their default.
        ports:       Nets by port, such as ``{"VIN": "+5V"}``.
        near:        A part to place it next to.  Without a place it goes where there is room.
        x, y:        Its upper left corner in mm, instead of *near*.
        sheet:       The sheet it goes on.
        project_dir: Where to look for blocks of the project.
    """
    block = get(name, project_dir)
    try:
        changes, notes = block.expand(parameters, ports)
        _check_changes(changes)
    except ExpressionError as exc:
        raise BlockError(f"The block {name} cannot be worked out with these values: {exc}.") from exc
    place = {"near": near or None, "x": x, "y": y, "sheet": sheet}
    first = next((change for change in changes if change["action"] in ("add_block", "add_symbol")), None)
    if first is not None:
        first.update({key: value for key, value in place.items() if value is not None})
    return changes, notes


class ReadyChanges(NamedTuple):
    """Changes in which each ready circuit is written out."""

    changes: Any
    nets: List[str]  #: those of the circuits
    about: List[str]
    numbers: List[int]  #: which of the changes as they were given each one comes from, from 1


def with_ready(changes: Any, project_dir: Union[str, Path, None] = None) -> ReadyChanges:
    """Write out the blocks that ``add_ready`` names in *changes* for ``kicad_draft``."""
    if not isinstance(changes, (list, tuple)):
        return ReadyChanges(changes, [], [], [])
    found = ReadyChanges([], [], [], [])
    for number, change in enumerate(changes, start=1):
        drawn: Sequence[Any] = [change]
        if isinstance(change, dict) and change.get("action") == READY:
            try:
                wanted = check_edit(change, READY_EDIT)
                name = wanted.pop("block")
                drawn, about = expand(name, **wanted, project_dir=project_dir)
            except KiCadError as exc:
                raise BlockError(f"Change {number} ({READY}): {exc}") from exc
            found.nets.extend(net for net in nets_of(drawn) if net not in found.nets)
            found.about.extend(f"{name}: {line}" for line in about)
        found.changes.extend(drawn)
        found.numbers.extend([number] * len(drawn))
    return found


def nets_of(changes: Iterable[Mapping[str, Any]]) -> List[str]:
    """Return the nets that *changes* of a block name, which are those a draft of it may change."""
    names: List[Any] = []
    for change in changes:
        names += [connection.get("net") for connection in change.get("connections", ())]
        names.append(change.get("text") if change.get("action") == "add_label" else change.get("net"))
    return list(dict.fromkeys(str(name) for name in names if name))


def _check_changes(changes: List[Dict[str, Any]]) -> None:
    """Find mistakes in a block that show without KiCad."""
    if not changes:
        raise BlockError("The block has no changes with these values.")
    for number, change in enumerate(changes, start=1):
        try:
            arguments = check_edit(change, EDITS)
            if change["action"] not in ACTIONS:
                raise EditError(f"a block cannot use {change['action']}, only {', '.join(ACTIONS)}.")
            if change["action"] == "add_block":
                check_block(arguments["parts"], arguments["connections"])
        except EditError as exc:
            raise BlockError(f"Change {number} of the block is wrong: {exc}") from exc


def save_block(data: Mapping[str, Any], project_dir: Union[str, Path, None] = None, *, overwrite: bool = False) -> Path:
    """Write a block for all projects of the user, or with *project_dir* for that one.

    It is worked out once with its defaults and examples, so that a mistake is
    found now and not when it is needed.
    """
    block = Block.from_dict(data)
    try:
        changes, _ = block.expand({p.name: p.example for p in block.parameters if p.required})
    except ExpressionError as exc:
        raise BlockError(f"The block {block.name} cannot be worked out with its defaults: {exc}.") from exc
    _check_changes(changes)
    folder = (project_store(project_dir) if project_dir else kiassist_home()) / "blocks"
    path = folder / f"{block.name}.json"
    if path.exists() and not overwrite:
        raise BlockError(
            f"There is a block {block.name} in {folder} already. Choose another name, or say to replace it."
        )
    folder.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    draft.replace(path)
    return path
