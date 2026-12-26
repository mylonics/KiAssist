"""Simulation of small circuits with the ngspice that KiCad comes with.

KiCad writes the netlist; ngspice runs in a process of its own
(:mod:`~kiassist_utils.kicad.ngspice_worker`).  ngspice reports success for a
netlist it could not read and guesses at values it does not understand, so
the netlist is checked line by line before, and the messages afterwards.
"""

from __future__ import annotations

import cmath
import ctypes.util
import json
import math
import re
import shutil
import sys
import tempfile
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .circuit import Circuit, Part, circuit_of_files
from .cli import MIN_API_VERSION, KiCadCli, find_kicad_cli, run_kicad_cli
from .design import Design, Files, find_design, read_current, write_copy
from .session import KiCadError
from .values import format_value, is_ground, parse_value, rail_voltage

ANALYSES = ("op", "transient", "ac")

_TIMEOUT_S = 30.0
_MAX_POINTS = 300_000
_MAX_PROBES = 20
_SHOWN_POINTS = 40
#: Pieces of a curve that is drawn.  More would not be seen.
_DRAWN_PIECES = 400
_MAX_MODEL_BYTES = 20_000_000

#: Parts that do nothing to a circuit: connectors, test points, holes, marks.
_PASSIVE = {"J", "P", "CN", "TP", "H", "MH", "FID", "LOGO", "MP"}
#: Position of the model's name in the line of an element, at the earliest.
_MODEL_AT = {"D": 3, "J": 4, "Q": 4, "M": 5, "X": 2}
#: What may stay of the directives that a user writes on a sheet.  Others
#: start an analysis, choose what is saved, or run commands.
_DIRECTIVES = {
    ".model", ".subckt", ".ends", ".param", ".params", ".func", ".ic", ".nodeset", ".global", ".options", ".option",
    ".temp", ".if", ".elseif", ".else", ".endif",
}
#: Models that start a program or load a library.
_PROGRAMS = re.compile(r"\b(?:d_process|d_cosim)\b", re.IGNORECASE)
_INCLUDE = re.compile(r"""^\s*\.(inc|include|lib)\b\s*(?:"([^"]*)"|'([^']*)'|(\S*))(.*)$""", re.IGNORECASE)
_DEFINES = re.compile(r"^\s*\.(?:model|subckt)\s+(\S+)", re.IGNORECASE)
_SPICE_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?(?:meg|mil|[tgkmunpf])?", re.IGNORECASE)
_SOURCE = re.compile(r"[\w .,+()-]+")
_SUPPLY_NAME = re.compile(r"[+]|V(?:CC|DD|EE|BAT|BUS|IN|SYS)", re.IGNORECASE)


@dataclass
class _Netlist:
    """A netlist that is ready to run, and what was assumed for it."""

    lines: List[str]
    nodes: Dict[str, str]  #: the name in ngspice of each net, by :func:`_key`
    names: Dict[str, str] = field(default_factory=dict)  #: the net of each node
    sources: Dict[str, str] = field(default_factory=dict)  #: the element that feeds a node, by node
    assumed: List[str] = field(default_factory=list)
    left_out: List[str] = field(default_factory=list)

    def node(self, net: str) -> str:
        for name in (net, f"/{net}"):
            if (node := self.nodes.get(_key(name))) in ("gnd", "0"):
                raise KiCadError(f"{net} is ground. It is 0 V and needs no source or probe.")
            if node is not None:
                return node
        known = ", ".join(sorted(self.names.values())[:40])
        raise KiCadError(f"There is no net {net!r} in the simulated part of the circuit. Its nets are {known}.")


def _key(net: str) -> str:
    """Return the same for a net and for what KiCad and ngspice make of its name."""
    net = re.sub(r"~\{([^{}]*)\}", r"~\1", net)  # a line above the name
    net = re.sub(r"[_^]\{([^{}]*)\}", r"\1", net)  # small letters, below or above
    return re.sub(r"[^\w+./-]", "_", net).lower()


def _elements(lines: Sequence[str], kinds: str = "") -> List[str]:
    """Return the lines of the circuit itself, not of its models."""
    found, inside = [], 0
    for line in lines:
        word = line.split(None, 1)[0].lower()
        inside += (word == ".subckt") - (word == ".ends")
        if not inside and not word.startswith(".") and (not kinds or word[0].upper() in kinds):
            found.append(line)
    return found


def _nodes(lines: Sequence[str]) -> Dict[str, str]:
    """Return what the netlist calls each net, by :func:`_key`."""
    return {_key(word): word.lower() for line in _elements(lines) for word in line.split()[1:]}


# --------------------------------------------------------------- ngspice


def _library(cli: KiCadCli) -> Tuple[str, List[str]]:
    """Return ngspice's library and its code models, from KiCad's install."""
    programs = cli.path.resolve().parent
    if sys.platform == "darwin":
        libraries = [programs.parent / "Frameworks" / "libngspice.0.dylib"]
        models = [programs.parent / "PlugIns" / "sim" / "ngspice"]
    elif sys.platform == "win32":
        libraries = [programs / name for name in ("ngspice.dll", "libngspice-0.dll", "libngspice-1.dll")]
        models = [programs.parent / "lib" / "ngspice"]
    else:
        # KiCad uses the ngspice of the system, which loads its models itself.
        libraries, models = [], []
    path = next((str(library) for library in libraries if library.is_file()), "") or ctypes.util.find_library("ngspice")
    if not path:
        raise KiCadError(
            "KiCad's simulator ngspice was not found. "
            + ("Install the package libngspice0." if sys.platform.startswith("linux") else "Install KiCad again.")
        )
    # The other models are for digital parts, and can start programs.
    names = ("spice2poly.cm", "analog.cm", "xtradev.cm", "table.cm")
    return path, [str(folder / name) for folder in models for name in names if (folder / name).is_file()]


def _worker() -> List[str]:
    if getattr(sys, "frozen", False):
        # There is no Python to start.  run_kiassist.py knows this argument.
        return [sys.executable, "--ngspice-worker"]
    return [sys.executable, "-I", str(Path(__file__).with_name("ngspice_worker.py"))]


def run_ngspice(
    lines: Sequence[str], command: str, vectors: Sequence[str] = (), *, timeout: float = _TIMEOUT_S,
) -> Tuple[Dict[str, List[Any]], List[str]]:
    """Run one analysis and return its vectors and what ngspice said.

    The lines are run as they are.  :func:`simulate` checks them first.
    """
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise KiCadError("KiAssist needs KiCad 11 or newer to simulate a circuit, and it was not found.")
    library, code_models = _library(cli)
    with tempfile.TemporaryDirectory(prefix="kiassist-spice-", ignore_cleanup_errors=True) as folder:
        job, result = Path(folder, "job.json"), Path(folder, "result.json")
        job.write_text(json.dumps({
            "library": library, "code_models": code_models, "netlist": list(lines), "command": command,
            "vectors": [name.lower() for name in vectors], "max_points": _MAX_POINTS,
        }), encoding="utf-8")
        program, *arguments = _worker()
        # Not kicad-cli, but it has to be waited for and stopped in the same way.
        code, _, said = run_kicad_cli(program, [*arguments, str(job), str(result)], timeout=timeout)
        if code == 124:
            raise KiCadError(
                f"The simulation took longer than {timeout:g} seconds and was stopped. Simulate a shorter time."
            )
        if not result.is_file():
            raise KiCadError(f"The simulator ended without a result ({code}). {said.strip()[-300:]}".strip())
        found = json.loads(result.read_text(encoding="utf-8"))
    messages = [text.partition(" ")[2] for text in found["messages"]]
    if points := found.get("too_long"):
        raise KiCadError(f"The simulation has {points} points, more than {_MAX_POINTS}. Simulate a shorter time.")
    if not str(found.get("plot", "")).startswith(command.split()[0]) or _failed(messages):
        raise KiCadError(f"The circuit could not be simulated: {_reason(messages)}")
    return found["vectors"], messages


def _failed(messages: Sequence[str]) -> bool:
    signs = ("circuit not parsed", "could not be simulated successfully", "simulation(s) aborted")
    text = "\n".join(messages).lower()
    return any(sign in text for sign in signs)


def _reason(messages: Sequence[str]) -> str:
    text = "\n".join(messages)
    if re.search(r"singular matrix:\s+check node \S+#branch", text):
        return "two voltage sources, or a source and a coil, are across the same nets."
    if match := re.search(r"singular matrix:\s+check node (\S+)", text):
        return f"the net {match[1]} has no path for direct current to ground."
    if "timestep too small" in text.lower():
        return (
            "ngspice found no solution (timestep too small). An ideal source that drives a capacitor, or a feedback "
            "without delay, can cause that."
        )
    lines = [line.strip() for line in messages if line.strip() and not line.startswith(("Note", "Circuit:"))]
    start = next((i for i, line in enumerate(lines) if "error" in line.lower()), 0)
    return " ".join(lines[start:start + 4])[:400] or "ngspice gave no reason."


# --------------------------------------------------------------- netlist


def _export(design: Design, files: Files, circuit: Circuit) -> str:
    """Return the netlist KiCad writes for *design*."""
    cli = find_kicad_cli(MIN_API_VERSION)
    with tempfile.TemporaryDirectory(prefix="kiassist-netlist-", ignore_cleanup_errors=True) as folder:
        work = Path(folder).resolve()
        root = write_copy(design, files, work)
        _copy_models([part.fields.get("Sim.Library", "") for part in circuit.parts.values()], design.folder, work)
        target = work / "kiassist.cir"
        code, out, err = run_kicad_cli(
            cli.path, ["sch", "export", "netlist", "--format", "spice", "--output", str(target), str(root)],
        )
        if code or not target.is_file():
            # With a model it cannot load, KiCad writes a netlist with the pins in the wrong order.
            said = [line for line in f"{err}\n{out}".splitlines() if line.strip() and not line.startswith("Fontconfig")]
            reason = " ".join(said)[:500].replace(str(work), "")
            raise KiCadError(f"KiCad could not write the netlist for the simulation: {reason}")
        text = target.read_text(encoding="utf-8")
        return text.replace(str(work), str(design.folder)).replace(work.as_posix(), design.folder.as_posix())


def _copy_models(names: Sequence[str], folder: Path, work: Path) -> None:
    """Copy model files of the project, and those they include, for KiCad to find."""
    waiting = list(names)
    while waiting:
        name = waiting.pop().strip().replace("${KIPRJMOD}/", "")
        source, target = folder / name, work / name
        if not name or Path(name).is_absolute() or ".." in Path(name).parts or target.exists() or not source.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        lines = source.read_text(encoding="latin-1").splitlines()
        waiting += [match[2] or match[3] or match[4] for line in lines if (match := _INCLUDE.match(line))]


def _statements(text: str, folder: Path, project: Path, seen: Set[Tuple[Path, str]], notes: List[str]) -> List[str]:
    """Return what is to be simulated in *text*, with the files it includes.

    A netlist can hold commands, and those can start any program.  So files
    are not left for ngspice to open, and only known directives stay.
    """
    found: List[str] = []
    in_commands = keep = False
    for line in text.splitlines():
        plain = line.strip()
        word = plain.split(None, 1)[0].lower() if plain else ""
        if _PROGRAMS.search(plain) and not plain.startswith("*"):
            raise KiCadError(f"KiAssist does not simulate this, because it can start any program: {plain[:80]}")
        if in_commands:
            in_commands = word != ".endc"
        elif word == ".control" or plain.startswith("*#"):
            in_commands = word == ".control"
            notes.append("Commands for the simulator in the schematic or in a model file were not run.")
        elif plain.startswith("+"):
            if keep:
                found[-1] += f"\n{plain}"
        elif not plain or plain.startswith("*"):
            continue  # can stand between a line and its continuation
        elif match := _INCLUDE.match(plain):
            keep = False
            found += _read_included(match, folder, project, seen, notes)
        elif keep := not word.startswith(".") or word in _DIRECTIVES:
            found.append(plain)
    return found


def _read_included(
    match: "re.Match[str]", folder: Path, project: Path, seen: Set[Tuple[Path, str]], notes: List[str],
) -> List[str]:
    name = match[2] or match[3] or match[4]
    section = match[5].split()[0].lower() if match[1].lower() == "lib" and re.match(r"\s+\w", match[5]) else ""
    path = next((path for base in (folder, project) if (path := base / name).is_file()), None)
    if path is None:
        if match[1].lower() == "lib" and re.fullmatch(r"\w+", name):
            return []  # ".lib NAME" starts a section of this file
        raise KiCadError(f"The model file {name} was not found. Correct Sim.Library of the parts that use it.")
    if (path.resolve(), section) in seen:
        return []
    seen.add((path.resolve(), section))
    if path.stat().st_size > _MAX_MODEL_BYTES:
        raise KiCadError(f"The model file {path.name} is too large to simulate with.")
    text = path.read_text(encoding="latin-1")
    if section:
        pattern = rf"^\s*\.lib\s+{re.escape(section)}\s*$(.*?)^\s*\.endl"
        body = re.search(pattern, text, re.IGNORECASE | re.MULTILINE | re.DOTALL)
        if body is None:
            raise KiCadError(f"The model file {path.name} has no section {section!r}.")
        text = body[1]
    return _statements(text, path.parent, project, seen, notes)


def _part_of(line: str, circuit: Circuit) -> Optional[Part]:
    """Return the part that a line stands for.  KiCad may put a letter in front."""
    name = line.split(None, 1)[0]
    return circuit.parts.get(name) or circuit.parts.get(name[1:])


def _with_value(line: str, part: Part) -> Optional[str]:
    """Return the line of a resistor, capacitor or coil with a value ngspice reads right.

    ngspice takes ``10k 1%`` for 1 ohm.  ``None`` when there is no value.
    """
    words = line.split()
    if len(words) == 4 and _SPICE_NUMBER.fullmatch(words[3]) or any("=" in word or "{" in word for word in words[3:]):
        return line
    value = parse_value(part.value)
    return None if value is None else f"{' '.join(words[:3])} {value:.6g}"


def _has_model(line: str, models: Set[str]) -> bool:
    words = line.split()
    if len(words) == 2 and words[1] == f"__{words[0]}":
        return False  # KiCad's way to write a part it knows nothing about
    start = _MODEL_AT.get(words[0][0].upper())
    return start is None or any(word.lower() in models for word in words[start:])


def _opamp_lines(part: Part, nodes: Mapping[str, str]) -> List[str]:
    """Return KiCad's simple op-amp for each amplifier in *part*."""
    pins = {pin.number: pin for pin in part.pins}
    supplies = [next((p for p in part.pins if p.name in names and p.net), None)
                for names in (("V+", "VCC", "VDD", "VS+", "VCC+"), ("V-", "VEE", "GND", "VSS", "VS-", "VCC-"))]
    outputs = [pin for pin in part.pins if pin.kind == "output"]
    by_name = {name: [pin for pin in part.pins if pin.name == name] for name in "+-"}
    lines = []
    for number, output in enumerate(outputs, 1):
        inputs = None
        if len(outputs) == 1 and all(len(found) == 1 for found in by_name.values()):
            inputs = by_name["+"][0], by_name["-"][0]
        elif output.number.isdigit():
            # In every usual package the output is next to its - input, then comes +.
            for step in (1, -1):
                minus, plus = (pins.get(str(int(output.number) + step * n)) for n in (1, 2))
                if minus and plus and (plus.name, minus.name) == ("+", "-"):
                    inputs = plus, minus
        if inputs is None or None in supplies:
            raise KiCadError(
                f"{part.reference} ({part.value}) cannot be taken for an ideal op-amp: its pins are not those of a "
                "usual one, or its supply pins are not connected."
            )
        if not output.net:
            continue  # an amplifier that is not used
        keys = [_key(pin.net or f"open_{part.reference}_{pin.number}") for pin in (*inputs, *supplies, output)]
        joined = " ".join(nodes.get(key, key) for key in keys)
        lines.append(f"X{part.reference}_{number} {joined} kicad_builtin_opamp POLE=10 GAIN=100k VOFF=0 ROUT=10")
    return lines


def _prepare(
    text: str, project: Path, circuit: Circuit, sources: Mapping[str, Any], leave_out: Sequence[str],
    ideal_opamps: Sequence[str],
) -> _Netlist:
    """Turn KiCad's netlist into one that is safe and complete, or say what is missing."""
    if unknown := [name for name in (*leave_out, *ideal_opamps) if name not in circuit.parts]:
        raise KiCadError(f"There is no part {unknown[0]!r} in the schematic.")
    assumed: List[str] = []
    seen: Set[Tuple[Path, str]] = set()
    statements = _statements(text, project, project, seen, assumed)
    models = {match[1].lower() for line in statements if (match := _DEFINES.match(line))}

    lines: List[str] = []
    gone: Dict[str, List[str]] = {"not placed": [], "nothing to simulate": [], "as asked": []}
    no_model: List[str] = []
    no_value: List[str] = []
    inside = 0  #: how deep in subcircuits, whose parts can have the names of ours
    for line in statements:
        word = line.split(None, 1)[0].lower()
        inside += (word == ".subckt") - (word == ".ends")
        part = None if inside or word.startswith(".") else _part_of(line, circuit)
        if part is None:
            lines.append(line)
        elif part.dnp:
            gone["not placed"].append(part.reference)
        elif part.reference in leave_out:
            gone["as asked"].append(part.reference)
        elif part.reference in ideal_opamps:
            continue
        elif not _has_model(line, models):
            if part.prefix in _PASSIVE:
                gone["nothing to simulate"].append(part.reference)
            else:
                no_model.append(f"{part.reference} ({part.value or part.lib_id})")
        elif line[0].upper() in "RCL" and line.split(None, 1)[0] == part.reference:
            if (fixed := _with_value(line, part)) is None:
                no_value.append(f"{part.reference} ({part.value or 'empty'})")
            else:
                lines.append(fixed)
        else:
            lines.append(line)
    if no_model:
        raise KiCadError(
            f"There is no simulation model for {', '.join(no_model[:20])}. The user can add one in KiCad (symbol "
            "properties, Simulation Model). Otherwise use ideal_opamps for op-amps, or leave_out for parts that do not "
            "matter here."
        )
    if no_value:
        raise KiCadError(f"The value cannot be read of {', '.join(no_value[:20])}. Correct it, or use leave_out.")
    if not _elements(lines) and not ideal_opamps:
        raise KiCadError("The design has no parts that can be simulated.")

    if ideal_opamps:
        library, nodes = _stock_models(), _nodes(lines)
        lines += _statements(library.read_text(encoding="utf-8"), library.parent, project, seen, assumed)
        for reference in dict.fromkeys(ideal_opamps):
            lines += _opamp_lines(circuit.parts[reference], nodes)
        assumed.append(f"{', '.join(ideal_opamps)}: an ideal op-amp with 1 MHz bandwidth, not the real part.")
    default = [m[1] for line in lines if (m := re.fullmatch(r"\.model __(\S+) D", line, re.IGNORECASE))]
    if default:
        assumed.append(f"{', '.join(default)}: a general diode with about 0.7 V, not the real part.")

    left_out = [f"{', '.join(names)} ({why})" for why, names in gone.items() if names]
    nodes, nets = _nodes(lines), {}
    for net in circuit.nets:
        if (other := nets.setdefault(_key(net), net)) != net and _key(net) in nodes:
            raise KiCadError(f"The simulator cannot tell the nets {other} and {net} apart. Rename one of them.")
    netlist = _Netlist(
        lines, nodes={key: nodes[key] for key in nets if key in nodes},
        names={nodes[key]: net for key, net in nets.items() if key in nodes}, assumed=assumed, left_out=left_out,
    )
    _add_sources(netlist, circuit, sources)
    netlist.assumed = list(dict.fromkeys(netlist.assumed))
    netlist.lines = "\n".join(["KiAssist", *netlist.lines, ".end"]).split("\n")
    return netlist


def _stock_models() -> Path:
    """Return the file with the simple models that KiCad's libraries have."""
    programs = find_kicad_cli(MIN_API_VERSION).path.resolve().parent
    for share in (programs.parent / "SharedSupport", programs.parent / "share" / "kicad"):
        if (path := share / "symbols" / "Simulation_SPICE.sp").is_file():
            return path
    raise KiCadError("KiCad's symbol libraries are needed for an ideal op-amp, and they are not installed.")


def _add_sources(netlist: _Netlist, circuit: Circuit, sources: Mapping[str, Any]) -> None:
    """Add the sources asked for, and supplies whose name says their voltage."""
    fed = {word.lower() for line in _elements(netlist.lines, "V") for word in line.split()[1:3]}

    def add(net: str, text: str) -> None:
        node = netlist.node(net)
        name = netlist.sources[node] = f"vkiassist{len(netlist.sources) + 1}"
        netlist.lines.append(f"{name} {node} 0 {text}")
        fed.add(node)

    for net, wanted in sources.items():
        text = f"DC {wanted:g}" if isinstance(wanted, (int, float)) else str(wanted).strip()
        if _SPICE_NUMBER.fullmatch(text):
            text = f"DC {text}"
        # SPICE reads 1M as a thousandth.  KiCad and people mean a million.
        text = re.sub(r"(?<=[\d.])M(?![A-Za-z])", "Meg", text)
        if not _SOURCE.fullmatch(text):
            raise KiCadError(
                f"The source for {net} is not understood: {text!r}. Use for example 5, AC 1 or SIN(0 1 1k)."
            )
        add(net, text)

    grounded = "gnd" in netlist.nodes.values() or "0" in netlist.nodes.values()
    for net in circuit.nets:
        node = netlist.nodes.get(_key(net))
        if node is None or node in fed or node in ("gnd", "0"):
            continue
        name = net.rsplit("/", 1)[-1]
        if is_ground(net) and "VEE" not in name.upper():  # VEE can be a negative supply
            add(net, "DC 0")
            netlist.assumed.append(f"{net} is ground, 0 V.")
            grounded = True
        elif not is_ground(net) and (volts := rail_voltage(net)) is not None:
            add(net, f"DC {volts:g}")
            netlist.assumed.append(f"{net} is {volts:g} V, by its name.")
        elif _SUPPLY_NAME.match(name):
            netlist.assumed.append(f"{net} has no source. If it is a supply, give its voltage in sources.")
    if not grounded:
        raise KiCadError("None of the simulated parts is connected to ground. A simulation needs a net called GND.")
    if all(line.endswith(" DC 0") for line in _elements(netlist.lines, "VI")):
        raise KiCadError('Nothing feeds the circuit. Say in sources what does, for example {"/IN": 5}.')


# --------------------------------------------------------------- results


def _quantity(value: Any, name: str, unit: str) -> float:
    if isinstance(value, str):
        text = value.strip()
        found = parse_value(text[:-len(unit)] if text.lower().endswith(unit.lower()) else text)
    else:
        found = float(value) if isinstance(value, (int, float)) else None
    if found is None or not math.isfinite(found) or found <= 0:
        raise KiCadError(f"{name} must be more than 0, for example {'5ms' if unit == 's' else '10kHz'}, not {value!r}.")
    return found


def _fastest(lines: Sequence[str]) -> float:
    """Return the highest frequency of the sine sources, or 0."""
    found = [0.0]
    for match in re.finditer(r"\bSIN\s*\(([^)]*)\)", "\n".join(lines), re.IGNORECASE):
        words = match[1].replace(",", " ").split()
        if len(words) > 2:
            text = re.sub("meg", "M", words[2], flags=re.IGNORECASE)
            found.append(parse_value(text) or 0.0)
    return max(found)


def _short(value: float) -> float:
    # What is left of rounding in ngspice, not a voltage.
    return float(f"{value:.5g}") if abs(value) > 1e-15 else 0.0


def _over_time(times: List[float], values: List[float]) -> Dict[str, Any]:
    area = sum((b - a) * (u + v) / 2 for a, b, u, v in zip(times, times[1:], values, values[1:]))
    end = times[-1]
    points = []
    for step in range(_SHOWN_POINTS + 1):
        at = end * step / _SHOWN_POINTS
        i = min(max(bisect_left(times, at), 1), len(times) - 1)
        span = times[i] - times[i - 1]
        part = min((at - times[i - 1]) / span, 1) if span else 1
        points.append([_short(at), _short(values[i - 1] + part * (values[i] - values[i - 1]))])
    return {
        "start": _short(values[0]), "end": _short(values[-1]), "min": _short(min(values)), "max": _short(max(values)),
        "average": _short(area / end), "points_s_v": points,
    }


def _curve(times: List[float], values: List[float]) -> List[List[float]]:
    """Return a curve to draw: the lowest and the highest point of each short piece, so that no peak is lost."""
    if len(times) <= 2 * _DRAWN_PIECES:
        chosen: Iterable[int] = range(len(times))
    else:
        found, at = {0, len(times) - 1}, 0
        for piece in range(1, _DRAWN_PIECES + 1):
            end = bisect_left(times, times[-1] * piece / _DRAWN_PIECES, at)
            if end > at:
                found |= {min(range(at, end), key=values.__getitem__), max(range(at, end), key=values.__getitem__)}
            at = end
        chosen = sorted(found)
    return [[_short(times[i]), _short(values[i])] for i in chosen]


def _over_frequency(hertz: List[float], values: List[List[float]]) -> Tuple[Dict[str, Any], List[List[float]]]:
    """Return what to say about a curve, and the curve."""
    levels = [20 * math.log10(max(math.hypot(*value), 1e-20)) for value in values]
    phases: List[float] = []
    for value in values:
        phase = math.degrees(cmath.phase(complex(*value)))
        while phases and phase - phases[-1] > 180:
            phase -= 360
        while phases and phase - phases[-1] < -180:
            phase += 360
        phases.append(phase)
    top = max(range(len(levels)), key=levels.__getitem__)
    limit = levels[top] - 20 * math.log10(math.sqrt(2))

    def crossing(steps: range) -> Optional[float]:
        for i in steps:
            j = i - steps.step
            if levels[i] <= limit < levels[j]:
                part = (levels[j] - limit) / (levels[j] - levels[i])
                return _short(hertz[j] * (hertz[i] / hertz[j]) ** part)
        return None

    every = max(len(hertz) // _SHOWN_POINTS, 1)
    curve = [[_short(hz), round(level, 2), round(phase, 1)] for hz, level, phase in zip(hertz, levels, phases)]
    return {
        "max_db": _short(levels[top]), "max_at_hz": _short(hertz[top]),
        "low_cutoff_hz": crossing(range(top - 1, -1, -1)), "high_cutoff_hz": crossing(range(top + 1, len(levels))),
        "points_hz_db_deg": curve[::every],
    }, curve


def _summary(analysis: str, probe: str, found: Any) -> str:
    unit = "A" if probe.upper().startswith("I(") else "V"
    if analysis == "op":
        return f"{probe} is {format_value(found, unit, 4)}"
    if analysis == "transient":
        start, end, low, high, mean = (format_value(found[k], unit) for k in ("start", "end", "min", "max", "average"))
        return f"{probe} starts at {start} and ends at {end}. It stays between {low} and {high}, {mean} on average"
    if "db" in found:
        return f"{probe} is at {round(found['db'], 2) + 0:g} dB and {round(found['degrees'], 1) + 0:g}° at {format_value(found['hz'], 'Hz')}"
    said = f"{probe} is highest at {format_value(found['max_at_hz'], 'Hz')} with {round(found['max_db'], 1) + 0:g} dB"
    cuts = [f"{format_value(hz, 'Hz')}" for key in ("low_cutoff_hz", "high_cutoff_hz") if (hz := found[key])]
    return said + (f", and 3 dB lower at {' and '.join(cuts)}" if cuts else ", without a 3 dB limit in this range")


# -------------------------------------------------------------- simulate


def simulate(
    path: str | Path, analysis: str = "op", probes: Sequence[str] = (), *, sources: Optional[Mapping[str, Any]] = None,
    time: Any = "", from_hz: Any = 1, to_hz: Any = 10e6, leave_out: Sequence[str] = (),
    ideal_opamps: Sequence[str] = (), timeout: float = _TIMEOUT_S,
) -> Dict[str, Any]:
    """Simulate the schematic at *path*, with changes that are not saved in KiCad.

    Args:
        analysis:     ``"op"`` for steady voltages, ``"transient"`` over time, ``"ac"`` over frequency.
        probes:       Nets to look at, or ``I(NET)`` for the current that a source delivers into a net.
        sources:      What feeds a net against ground: volts, or as in SPICE ``"SIN(0 1 1k)"``,
                      ``"PULSE(0 5 0 1n 1n 1m 2m)"``, ``"AC 1"``.  ``M`` is a million and ``m`` a thousandth.
                      Supplies such as ``+5V`` are added by name.
        time:         Length of a transient simulation, for example ``"5ms"``.
        from_hz:      First frequency of ``"ac"``; with the same as *to_hz* the answer is for this one.
        leave_out:    References of parts to simulate without.
        ideal_opamps: References of op-amps to put a simple model in for.

    Returns:
        ``curves`` has the points to draw for each probe, over time or as frequency, dB and degrees, and nothing for
        ``"op"``.  ``results`` has fewer of them.

    Raises:
        KiCadError: Something is missing for a simulation, or it failed.
    """
    if analysis not in ANALYSES:
        raise KiCadError(f"analysis must be one of {', '.join(ANALYSES)}, not {analysis!r}.")
    if len(probes) > _MAX_PROBES:
        raise KiCadError(f"Look at {_MAX_PROBES} nets at most.")
    if not probes and analysis != "op":
        raise KiCadError("Say in probes which nets to look at.")
    if isinstance(probes, str) or isinstance(leave_out, str) or isinstance(ideal_opamps, str):
        raise KiCadError("probes, leave_out and ideal_opamps must be lists.")

    design = find_design(path)
    if design.is_board:
        design = design.partner()
    files = read_current(design)
    circuit = circuit_of_files(design, files)
    netlist = _prepare(
        _export(design, files, circuit), design.folder, circuit, sources or {}, leave_out, ideal_opamps,
    )

    vectors = {}
    for probe in probes:
        if match := re.fullmatch(r"I\((.+)\)", probe.strip(), re.IGNORECASE):
            if (source := netlist.sources.get(netlist.node(match[1]))) is None:
                known = ", ".join(netlist.names[node] for node in netlist.sources) or "no net"
                raise KiCadError(f"KiAssist added no source at {match[1]!r}. It added sources at {known}.")
            vectors[probe] = f"{source}#branch"
        else:
            vectors[probe] = netlist.node(probe)
    if not probes:
        vectors = {net: node for node, net in netlist.names.items() if node not in ("gnd", "0")}
        vectors.update((f"I({netlist.names[node]})", f"{name}#branch") for node, name in netlist.sources.items())

    axis = ""
    if analysis == "op":
        command = "op"
    elif analysis == "transient":
        length, axis = _quantity(time, "time", "s"), "time"
        step = min(length / 1000, 1 / (50 * f) if (f := _fastest(_elements(netlist.lines, "V"))) else math.inf)
        if length / step > _MAX_POINTS:
            raise KiCadError(
                f"{format_value(length, 's')} is too long for a source of {format_value(f, 'Hz')}. "
                "Simulate a shorter time."
            )
        command = f"tran {step:g} {length:g} 0 {step:g}"
    else:
        low, high, axis = _quantity(from_hz, "from_hz", "Hz"), _quantity(to_hz, "to_hz", "Hz"), "frequency"
        if not low <= high <= low * 1e12:
            raise KiCadError("to_hz must be higher than from_hz, or the same for one frequency.")
        if not any(re.search(r"\bAC\b", line, re.IGNORECASE) for line in _elements(netlist.lines, "VI")):
            raise KiCadError('No source has an AC part. Give one to the input, for example sources {"/IN": "AC 1"}.')
        command = f"ac dec 50 {low:g} {high:g}" if low < high else f"ac lin 1 {low:g} {low:g}"

    found, messages = run_ngspice(
        netlist.lines, command, [*vectors.values(), *([axis] if axis else [])], timeout=timeout,
    )
    results: Dict[str, Any] = {}
    curves: Dict[str, List[List[float]]] = {}
    for probe, vector in vectors.items():
        if (values := found.get(vector.lower())) is None:
            continue
        # ngspice counts the current into a source, people the one out of it.
        if vector.endswith("#branch"):
            values = [[-value[0], -value[1]] for value in values] if analysis == "ac" else [-value for value in values]
        if analysis == "op":
            results[probe] = _short(values[-1])
        elif analysis == "transient":
            results[probe], curves[probe] = _over_time(found[axis], values), _curve(found[axis], values)
        elif len(values) == 1:
            level, degrees = cmath.polar(complex(*values[0]))
            results[probe] = {
                "hz": _short(low), "db": round(20 * math.log10(max(level, 1e-20)), 3), "degrees": round(math.degrees(degrees), 2),
            }
        else:
            results[probe], curves[probe] = _over_frequency([value[0] for value in found[axis]], values)
    loose = sorted({m[1] for text in messages if (m := re.search(r"singular matrix:\s+check node (\S+)", text))})
    return {
        "analysis": analysis,
        "summary": [_summary(analysis, probe, value) for probe, value in list(results.items())[:_MAX_PROBES]],
        "results": results, "curves": curves, "assumed": netlist.assumed, "left_out": netlist.left_out,
        "uncertain": [
            f"{netlist.names.get(node, node)} has no path for direct current, so its voltage is a guess."
            for node in loose
        ],
    }
