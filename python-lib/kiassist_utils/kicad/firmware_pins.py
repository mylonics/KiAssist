"""Compare the pins that a firmware uses with those of the schematic.

Read are the places where a project says which pin does what: STM32CubeMX
``.ioc`` files, Zephyr devicetrees and overlays, ``sdkconfig``, and constants in
C, C++, Arduino and MicroPython code.  Nothing is compiled, so a pin that the
code works out while it runs is not found; the answer says what was read.

A GPIO has one name here for all of these: ``PA9`` (STM32, AVR), ``P0.06``
(nRF) or ``GPIO5`` (ESP32, RP2040).
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from .circuit import Circuit, Part, Pin, reference_key
from .session import KiCadError

__all__ = ["Use", "compare_firmware", "find_uses", "firmware_check", "is_firmware"]

_MAX_FILES, _MAX_BYTES, _SHOWN = 4_000, 2_000_000, 60
#: Folders with code of others, or with what was built.
_SKIPPED = {
    "build", "node_modules", "drivers", "middlewares", "managed_components", "components_esp", "venv", "cmakefiles", "zephyr",
    "modules", "esp-idf", "pico-sdk", "__pycache__", "libdeps",
}
_CODE = {".c", ".h", ".cpp", ".hpp", ".cc", ".hh", ".ino"}


@dataclass(frozen=True)
class Use:
    """One pin as the firmware uses it."""

    gpio: str  #: ``PA9``, ``P0.06``, ``GPIO5``, or ``#13`` for a bare number
    name: str  #: what the firmware calls it, such as ``STATUS_LED``
    function: str  #: what it does, such as ``UART0_TX``, if that is known
    file: str
    line: int

    @property
    def where(self) -> str:
        return f"{self.file}:{self.line}"

    @property
    def said(self) -> str:
        return " ".join(dict.fromkeys(filter(None, (self.name, self.function))))


# ------------------------------------------------------------ names of pins

_PORT = re.compile(r"^P([A-K])_?(\d{1,2})$")
_NORDIC = re.compile(r"^P([0-3])[._](\d{1,2})$")
_NUMBERED = re.compile(r"^(?:GPIO|IO|GP)_?(\d{1,2})$")


def gpio_named(text: str) -> str:
    """Return the GPIO that a word names, or ``""``."""
    word = text.strip().upper()
    if match := _PORT.match(word):
        return f"P{match[1]}{int(match[2])}"
    if match := _NORDIC.match(word):
        return f"P{match[1]}.{int(match[2]):02d}"
    if match := _NUMBERED.match(word):
        return f"GPIO{int(match[1])}"
    return ""


def _gpios_of(part: Part) -> Dict[str, Pin]:
    """Return the pins of a controller by their GPIO, from the names in its symbol."""
    found: Dict[str, Pin] = {}
    for pin in part.pins:
        for word in re.split(r"[/\s,;()|-]+", pin.name.replace("~", "").replace("{", "").replace("}", "")):
            if gpio := gpio_named(word):
                found.setdefault(gpio, pin)
    return found


def _controller(circuit: Circuit, reference: str) -> Tuple[Part, Dict[str, Pin]]:
    if reference:
        if reference not in circuit.parts:
            raise KiCadError(f"There is no part {reference}.")
        part = circuit.parts[reference]
        if not (gpios := _gpios_of(part)):
            raise KiCadError(f"The symbol of {reference} names no pin like PA9, P0.06 or GPIO5, so there is nothing to compare.")
        return part, gpios
    found = [(part, gpios) for part in circuit.parts.values() if not part.dnp and len(gpios := _gpios_of(part)) >= 4]
    if not found:
        raise KiCadError("No part of the schematic has pins like PA9, P0.06 or GPIO5. Give the reference of the controller.")
    if len(found) > 1:
        raise KiCadError(f"There are several controllers: {', '.join(part.reference for part, _ in found)}. Give the reference of one.")
    return found[0]


# ------------------------------------------------------------- reading files


def is_firmware(path: Path) -> bool:
    """Say if this can be a file that says something about pins."""
    return _reader_for(path) is not None


def find_uses(firmware: str | os.PathLike) -> Tuple[List[Use], List[str]]:
    """Return the pins in the firmware at a folder or file, and the files that say something about them."""
    root = Path(os.path.abspath(Path(firmware).expanduser()))
    if root.is_file():
        files, base = [root], root.parent
    elif root.is_dir():
        files, base = list(_files(root)), root
    else:
        raise KiCadError(f"There is no firmware at {root}.")
    uses: List[Use] = []
    read: List[str] = []
    for file in files:
        reader = _reader_for(file)
        try:
            if reader is None or file.stat().st_size > _MAX_BYTES:
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = file.relative_to(base).as_posix()
        if found := [replace(use, file=name) for use in reader(text)]:
            uses += found
            read.append(name)
    return list(dict.fromkeys(uses)), read


def _files(root: Path) -> Iterator[Path]:
    count = 0
    for folder, below, names in os.walk(root):
        below[:] = sorted(name for name in below if name.lower() not in _SKIPPED and not name.startswith("."))
        for name in sorted(names):
            path = Path(folder, name)
            if _reader_for(path) is not None and not path.is_symlink():
                count += 1
                if count > _MAX_FILES:
                    return
                yield path


def _reader_for(file: Path) -> Optional[Callable[[str], Iterable[Use]]]:
    suffix = file.suffix.lower()
    if suffix == ".ioc":
        return _read_cubemx
    if suffix in (".dts", ".dtsi", ".overlay"):
        return _read_devicetree
    if suffix in _CODE:
        return _read_code
    if suffix == ".py":
        return _read_python
    if file.name.startswith("sdkconfig"):
        return _read_sdkconfig
    return None


def _read_cubemx(text: str) -> Iterable[Use]:
    """``PA9.Signal=USART1_TX`` and ``PA5.GPIO_Label=STATUS_LED``."""
    signals: Dict[str, Tuple[str, int]] = {}
    labels: Dict[str, Tuple[str, int]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"(P[A-K]\d{1,2})[^=.]*\.(Signal|GPIO_Label)=(.*)", line)
        if match:
            value = match[3].split("[")[0].replace("\\#", "#").strip()
            (signals if match[2] == "Signal" else labels)[gpio_named(match[1])] = value, number
    for gpio in sorted({*signals, *labels}, key=reference_key):
        signal, line = signals.get(gpio, ("", 0))
        label, label_line = labels.get(gpio, ("", 0))
        signal = re.sub(r"^(?:S_|SH\.|SYS_)", "", signal)
        yield Use(gpio, label, "" if signal.startswith("GPXTI") or signal.startswith("GPIO_") else signal, "", label_line or line)


#: ``uart0_tx_gpio1``, ``UART0_TX_P0`` and ``usart1_tx_pa9``: a function and its pin in one name.
_WITH_PIN = re.compile(r"\b([A-Za-z]\w*?)_(P[A-Ka-k]\d{1,2}|p[a-k]\d{1,2}|(?:GPIO|gpio|P)\d{1,2})\b")


def _read_devicetree(text: str) -> Iterable[Use]:
    """Walk through the nodes.  What is in one that is switched off does not count."""
    # The name of each open node, what was found in it, and whether it is off.
    nodes: List[Tuple[str, List[Use], List[bool]]] = [("", [], [])]
    line = 1
    for piece, end in re.findall(r"([^{};]*)([{};])", _without_comments(text)):
        start = line + piece[:len(piece) - len(piece.lstrip())].count("\n")
        line += piece.count("\n")
        name, found, off = nodes[-1]
        if end == "{":
            label = re.search(r"(?:([\w-]+)\s*:\s*)?&?([\w,.+/-]+)(?:@[\w,]+)?\s*$", piece)
            nodes.append(((label[1] or label[2]).strip("/") if label else "", [], []))
        elif end == ";":
            if re.fullmatch(r"\s*status\s*=\s*\"disabled\"\s*", piece):
                off.append(True)
            found += _devicetree_statement(piece, name, start)
        elif len(nodes) > 1:
            nodes.pop()
            if not off:
                nodes[-1][1].extend(found)
    return [use for _name, found, off in nodes if not off for use in found]


def _devicetree_statement(statement: str, node: str, line: int) -> Iterator[Use]:
    for function, port, pin in re.findall(r"NRF_PSEL(?:_DISCONNECTED)?\(\s*(\w+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", statement):
        yield Use(f"P{port}.{int(pin):02d}", "", function, "", line)
    if match := re.search(r"([\w,-]*gpios)\s*=\s*(.*)", statement, re.DOTALL):
        what = match[1].removesuffix("gpios").strip("-")
        entries = re.findall(r"&gpio([a-k]|\d)\s+(\d{1,2})\b", match[2])
        for index, (port, pin) in enumerate(entries):
            gpio = f"P{port.upper()}{int(pin)}" if port.isalpha() else f"&{port}.{int(pin)}"
            name = "_".join(filter(None, (node, what)))
            yield Use(gpio, f"{name}_{index}" if len(entries) > 1 else name, "", "", line)
    if re.search(r"\b(?:pinctrl-\d|pinmux)\s*=", statement):
        for function, pin in _WITH_PIN.findall(statement):
            gpio = gpio_named(pin) or f"GPIO{int(re.sub(r'\D', '', pin))}"
            yield Use(gpio, "", function.upper(), "", line)


def _without_comments(text: str) -> str:
    """Remove the comments and keep the lines where they are."""
    text = re.sub(r"/\*.*?\*/", lambda match: "\n" * match[0].count("\n"), text, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", text)


#: A name that is about a pin, so that ``#define RETRIES 3`` is none.
_ABOUT_A_PIN = re.compile(r"(?:^|_)(?:PIN|GPIO|IO|LED|BTN|BUTTON|CS|SDA|SCL|MOSI|MISO|SCK|SCLK|TX|RX|TXD|RXD)\d*(?:_|$)|PIN$|^PIN|GPIO")
_VALUE = r"\(?\s*(?:\(\s*\w+\s*\)\s*)?(?:GPIO_NUM_|GPIO_PIN_|GPIO|IO|D(?=\d))?(\d{1,2})[uUlL]*\s*\)?"
_DEFINE = re.compile(rf"^\s*#\s*define\s+(\w+)\s+(.*?)\s*$")
_CONSTANT = re.compile(
    r"^\s*(?:static\s+|inline\s+)*(?:const|constexpr)\s+(?:static\s+)?(?:unsigned\s+)?[\w:]+\s+(\w+)\s*(?:=\s*([^;,]+)|\{\s*([^}]+)\})\s*;"
)
_FIELD = re.compile(r"\.(\w*(?:io_num|gpio_num|gpio|_pin|pin_\w+))\s*=\s*([\w()]+)")


def _read_code(text: str) -> Iterable[Use]:
    ports: Dict[str, str] = {}
    waiting: List[Tuple[str, int, int]] = []
    for number, line in enumerate(_without_comments(text).splitlines(), 1):
        found: List[Tuple[str, str]] = []
        if match := _DEFINE.match(line):
            name, value = match[1], match[2]
            # CubeMX writes the port and the pin of a label as two constants.
            if name.endswith("_GPIO_Port") and (port := re.fullmatch(r"GPIO([A-K])", value)):
                ports[name.removesuffix("_GPIO_Port")] = port[1]
                continue
            if name.endswith("_Pin") and (pin := re.fullmatch(r"GPIO_PIN_(\d+)", value)):
                waiting.append((name.removesuffix("_Pin"), int(pin[1]), number))
                continue
            found.append((name, value))
        elif match := _CONSTANT.match(line):
            found.append((match[1], (match[2] or match[3]).strip()))
        found += _FIELD.findall(line)
        for name, value in found:
            if gpio := _gpio_of_value(name, value):
                yield Use(gpio, name, "", "", number)
    for name, pin, number in waiting:
        if name in ports:
            yield Use(f"P{ports[name]}{pin}", name, "", "", number)


def _gpio_of_value(name: str, value: str) -> str:
    value = value.strip()
    if match := re.fullmatch(r"\(?\s*NRF_GPIO_PIN_MAP\(\s*(\d)\s*,\s*(\d+)\s*\)\s*\)?", value):
        return f"P{match[1]}.{int(match[2]):02d}"
    if match := re.fullmatch(r"\(?\s*P([A-K])_?(\d{1,2})\s*\)?", value):
        return f"P{match[1]}{int(match[2])}"
    if re.fullmatch(r"A\d", value) and _ABOUT_A_PIN.search(_words_of(name)):
        return f"#{value}"
    match = re.fullmatch(_VALUE, value)
    if match is None:
        return ""
    if "GPIO_NUM_" in value:
        return f"GPIO{int(match[1])}"
    return f"#{int(match[1])}" if _ABOUT_A_PIN.search(_words_of(name)) else ""


def _words_of(name: str) -> str:
    """Return ``LED_PIN`` for ``ledPin``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).upper()


def _read_python(text: str) -> Iterable[Use]:
    for number, line in enumerate(text.splitlines(), 1):
        match = re.search(r"\b(\w+)\s*=\s*(?:\w+\()?(?:machine\.)?Pin\(\s*[\"']?(\w+)[\"']?", line.split("#")[0])
        if match and (gpio := gpio_named(match[2]) or (f"#{int(match[2])}" if match[2].isdigit() else "")):
            yield Use(gpio, match[1], "", "", number)


def _read_sdkconfig(text: str) -> Iterable[Use]:
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"CONFIG_(\w+)=(\d{1,2})$", line.strip())
        if match and re.search(r"(?:^|_)(?:GPIO|PIN|IO)(?:_NUM)?(?:_|$)", match[1]):
            yield Use(f"#{int(match[2])}", match[1], "", "", number)


# -------------------------------------------------------------- comparing

#: The pins of an Arduino Uno or Nano, which its code only has numbers for.
_UNO = {
    **{f"#{n}": f"PD{n}" for n in range(8)}, **{f"#{n}": f"PB{n - 8}" for n in range(8, 14)},
    **{f"#A{n}": f"PC{n}" for n in range(6)}, **{f"#{n}": f"PC{n - 14}" for n in range(14, 20)},
}


def _with_real_names(uses: Iterable[Use], part: Part, gpios: Dict[str, Pin]) -> Tuple[List[Use], List[Use]]:
    """Give bare numbers the names of this controller.  Returns those that mean nothing here as well."""
    numbered = any(gpio.startswith("GPIO") for gpio in gpios)
    uno = "328" in f"{part.value} {part.lib_id}"
    known, unknown = [], []
    for use in uses:
        gpio = use.gpio
        if gpio.startswith("&"):  # a devicetree: gpio1 has the pins from 32 on an ESP32, and port 1 on an nRF
            port, pin = map(int, gpio[1:].split("."))
            gpio = f"GPIO{32 * port + pin}" if numbered else f"P{port}.{pin:02d}"
        elif gpio.startswith("#"):
            gpio = f"GPIO{gpio[1:]}" if numbered and gpio[1:].isdigit() else _UNO.get(gpio, "") if uno else ""
        (known if gpio else unknown).append(replace(use, gpio=gpio or use.gpio))
    return known, unknown


#: Words that say nothing about what a pin is for.
_EMPTY = {
    "PIN", "GPIO", "IO", "NUM", "NET", "MCU", "PORT", "CONFIG", "EXAMPLE", "DEFAULT", "GPIOS", "N", "P", "AF", "OUT", "OUTPUT",
    "INPUT", "SIG", "SIGNAL", "ESP", "STM", "NRF", "K", "G", "BOARD", "HW", "DT",
}
_WORDS = {
    "LEDS": "LED", "TXD": "TX", "RXD": "RX", "BUTTON": "BTN", "SW": "BTN", "KEY": "BTN", "SCLK": "SCK", "CLK": "SCK", "SDI": "MOSI",
    "SDO": "MISO", "COPI": "MOSI", "CIPO": "MISO", "NSS": "CS", "SS": "CS", "CSN": "CS", "NCS": "CS", "RESET": "RST", "NRST": "RST",
    "RESETN": "RST", "IRQ": "INT", "INTERRUPT": "INT", "ENABLE": "EN", "GRN": "GREEN", "USART": "UART", "LPUART": "UART",
    "TWI": "I2C", "TWIM": "I2C", "SPIM": "SPI", "D+": "DP", "D-": "DM", "BUZZ": "BUZZER",
}
#: Of these a pin can only be one.
_ROLES = ({"SDA", "SCL"}, {"MOSI", "MISO", "SCK", "CS"}, {"DP", "DM"}, {"SWDIO", "SWCLK"}, {"CTS", "RTS"})
_CROSSED = {"TX": "RX", "RX": "TX"}


def _words(text: str) -> Set[str]:
    text = re.sub(r"[^A-Z0-9+\-]+", " ", _words_of(text.rsplit("/", 1)[-1] if text.startswith("/") else text))
    found = set()
    for word in text.replace("-", " ").split():
        letters = re.fullmatch(r"([A-Z+\-]+?)(\d+)", word)
        for piece in (word, letters[1] if letters else ""):
            piece = _WORDS.get(piece, piece)
            if piece and piece not in _EMPTY and not piece.isdigit():
                found.add(piece)
    return found


@dataclass
class _Line:
    """A pin on both sides, for the answer."""

    use: Use
    pin: Pin
    net: str

    def __str__(self) -> str:
        return f"{self.use.gpio} (pin {self.pin.number})"

    def to_dict(self) -> Dict[str, Any]:
        return {"gpio": self.use.gpio, "pin": self.pin.number, "firmware": self.use.said, "net": self.net, "at": self.use.where}


def compare_firmware(part: Part, circuit: Circuit, uses: Sequence[Use], gpios: Dict[str, Pin]) -> Dict[str, Any]:
    """Compare what the firmware does with each pin with the net that is on it."""
    known, unknown = _with_real_names(uses, part, gpios)
    by_gpio: Dict[str, List[Use]] = defaultdict(list)
    for use in known:
        by_gpio[use.gpio].append(use)
    nets = {gpio: _words(pin.net) for gpio, pin in gpios.items() if pin.net}

    wrong, unclear, same, apart = [], [], [], []
    for gpio in sorted(by_gpio, key=_order):
        group = by_gpio[gpio]
        pin = gpios.get(gpio)
        if pin is None:
            unclear.append(
                f"The firmware uses {gpio} for {_said(group)}, but the symbol of {part.reference} has no pin with that name."
            )
            continue
        others = [other for other in circuit.nets.get(pin.net, ()) if other.part != part.reference]
        line = _Line(group[0], pin, pin.net)
        if not others:
            wrong.append(f"The firmware uses {line} for {_said(group)}, but nothing is connected to it in the schematic.")
            continue
        verdict = _judge(group, gpio, nets, gpios)
        if verdict is None:
            same.append(line)
        elif verdict[0] == "apart":
            apart.append(line)
        else:
            (wrong if verdict[0] == "wrong" else unclear).append(
                f"The firmware uses {line} for {_said(group)}, but it is on {pin.net} in the schematic{verdict[1]}."
            )
    unused = [
        {"gpio": gpio, "pin": pin.number, "net": pin.net} for gpio, pin in sorted(gpios.items(), key=lambda item: _order(item[0]))
        if gpio not in by_gpio and any(other.part != part.reference for other in circuit.nets.get(pin.net, ()))
    ]
    return {
        "controller": part.reference, "result": "differs" if wrong else "unclear" if unclear or apart else "matches",
        "wrong": wrong, "unclear": unclear, "same": [line.to_dict() for line in same][:_SHOWN],
        "names_have_nothing_in_common": [line.to_dict() for line in apart][:_SHOWN],
        "connected_but_not_in_the_firmware": unused[:_SHOWN],
        "not_understood": [f"{use.where}: {use.said} = {use.gpio.lstrip('#&')}" for use in unknown][:_SHOWN],
    }


def _order(gpio: str) -> Tuple[str, int]:
    return reference_key(gpio.replace(".", ""))


def _said(uses: Sequence[Use]) -> str:
    return "; ".join(f"{use.said} ({use.where})" for use in uses[:3]) + (f" and {len(uses) - 3} more" if len(uses) > 3 else "")


#: Words that two pins with different jobs can have in common.
_COMMON = {"LED", "BTN", "UART", "SPI", "I2C", "I2S", "PWM", "ADC", "INT", "EN", "RST", "CS", "TX", "RX"}


def _judge(uses: Sequence[Use], gpio: str, nets: Dict[str, Set[str]], gpios: Dict[str, Pin]) -> Optional[Tuple[str, str]]:
    """Return ``None`` when the names agree, else how bad it is and why.

    A devicetree often gives a pin several jobs, of which a board uses one.  So
    it is enough when one of them agrees.
    """
    verdicts = [_judge_one(_words(use.name) | _words(use.function), gpio, nets, gpios) for use in uses]
    if None in verdicts:
        return None
    return min(verdicts, key=lambda verdict: ("wrong", "unclear", "apart").index(verdict[0]))


def _judge_one(words: Set[str], gpio: str, nets: Dict[str, Set[str]], gpios: Dict[str, Pin]) -> Optional[Tuple[str, str]]:
    here = nets[gpio]
    for roles in _ROLES:
        mine, theirs = words & roles, here & roles
        if len(mine) == 1 and len(theirs) == 1 and mine != theirs:
            return "wrong", _where_else(mine | (words & here), nets, gpios, gpio)
    if any(role in words and other in here and role not in here for role, other in _CROSSED.items()):
        return "unclear", ". TX and RX are only right this way when the net is named after the other chip"
    if words and here != words and not words & here - _COMMON:
        # The very same name is on another pin.
        if exact := next((other for other, there in nets.items() if other != gpio and there == words), ""):
            return "wrong", f". {gpios[exact].net} is on {exact} (pin {gpios[exact].number})"
    return None if words & here else ("apart", "")


def _where_else(words: Set[str], nets: Dict[str, Set[str]], gpios: Dict[str, Pin], gpio: str) -> str:
    found = [other for other, there in nets.items() if other != gpio and words <= there]
    return f". {gpios[found[0]].net} is on {found[0]} (pin {gpios[found[0]].number})" if found else ""


def firmware_check(circuit: Circuit, firmware: str | os.PathLike, reference: str = "") -> Dict[str, Any]:
    """Compare the firmware in a folder with the controller of *circuit*."""
    part, gpios = _controller(circuit, reference)
    uses, files = find_uses(firmware)
    if not uses:
        raise KiCadError(
            "No pins were found in this firmware. KiAssist reads .ioc files, devicetrees, sdkconfig, and constants in C, C++, "
            "Arduino and MicroPython code. Give the folder of the application, or compare with design_pinout yourself."
        )
    return {
        **compare_firmware(part, circuit, uses, gpios), "files": files[:_SHOWN],
        "note": "Only what is written down in these files was compared. Pins that the code works out while it runs are not in it.",
    }
