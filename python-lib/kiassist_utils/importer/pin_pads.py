"""Check that a symbol and a footprint describe the same part.

A symbol pin is wired to the pad with the same number.  When the two come from
different parts, the board is wired wrongly and neither ERC nor DRC can tell.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator, List, Optional, Set, Tuple

from ..kicad_parser.sexpr import parse_lenient


@dataclass(frozen=True)
class PinPadCheck:
    """How the pins of a symbol compare with the pads of a footprint.

    Attributes:
        pins_without_pad: Pins that would be left unconnected.  An error.
        pads_without_pin: Numbered pads that no pin uses.  Often harmless
                          (shield, thermal or mounting pads), so a warning.
    """

    pins_without_pad: Tuple[str, ...] = ()
    pads_without_pin: Tuple[str, ...] = ()

    @property
    def matches(self) -> bool:
        return not self.pins_without_pad

    def error(self) -> str:
        """Explain the mismatch for the user; ``""`` when there is none."""
        if self.matches:
            return ""
        many = len(self.pins_without_pad) > 1
        text = (
            f"The symbol and the footprint do not match. "
            f"The footprint has no pad for {'pins' if many else 'pin'} {_names(self.pins_without_pad)}"
        )
        if self.pads_without_pin:
            text += f", and the symbol has no pin for {_names(self.pads_without_pin)}"
        return text + ". They may belong to different parts."

    def warning(self) -> str:
        """Mention unused pads; ``""`` when there are none."""
        if not self.pads_without_pin or not self.matches:
            return ""
        return f"The symbol has no pin for {_names(self.pads_without_pin)} of the footprint."


def _names(numbers: Tuple[str, ...]) -> str:
    shown = ", ".join(numbers[:8])
    return shown if len(numbers) <= 8 else f"{shown} and {len(numbers) - 8} more"


def _nodes(tree: Any, head: str) -> Iterator[List[Any]]:
    if isinstance(tree, list):
        if tree and tree[0] == head:
            yield tree
        for child in tree:
            yield from _nodes(child, head)


def _expand(number: str) -> List[str]:
    """Split KiCad's notation for stacked pins: ``[1,3,5-7]`` is five pins."""
    if not (number.startswith("[") and number.endswith("]")):
        return [number]
    result: List[str] = []
    for part in number[1:-1].split(","):
        span = re.fullmatch(r"(\D*)(\d+)-(\D*)(\d+)", part.strip())
        if span and span[1] == span[3] and int(span[2]) <= int(span[4]) <= int(span[2]) + 5_000:
            result += [f"{span[1]}{n}" for n in range(int(span[2]), int(span[4]) + 1)]
        elif part.strip():
            result.append(part.strip())
    return result


def symbol_pin_numbers(symbol_sexpr: str) -> Set[str]:
    """Return the pin numbers of every unit of a symbol."""
    numbers: Set[str] = set()
    for pin in _nodes(parse_lenient(symbol_sexpr), "pin"):
        for number in _nodes(pin, "number"):
            if len(number) > 1 and str(number[1]):
                numbers.update(_expand(str(number[1])))
    return numbers


def footprint_pad_numbers(footprint_sexpr: str) -> Set[str]:
    """Return the pad numbers of a footprint; unnumbered holes do not count."""
    return {
        str(pad[1]) for pad in _nodes(parse_lenient(footprint_sexpr), "pad")
        if len(pad) > 1 and str(pad[1])
    }


def _sorted(numbers: Set[str]) -> Tuple[str, ...]:
    def key(number: str) -> Tuple[str, int, str]:
        match = re.fullmatch(r"(\D*)(\d+)", number)
        return (match[1], int(match[2]), "") if match else (number, 0, number)
    return tuple(sorted(numbers, key=key))


def _mapped_pins(symbol_sexpr: str, pins: Set[str]) -> Iterator[Set[str]]:
    """Yield the pads each pin-to-pad map of a KiCad 11 symbol leads to."""
    for pin_map in _nodes(parse_lenient(symbol_sexpr), "pin_map"):
        entries = {str(entry[1]): str(entry[2]) for entry in _nodes(pin_map, "entry") if len(entry) > 2}
        yield {pad for pin in pins for pad in _expand(entries.get(pin, pin))}


def check_pins_and_pads(symbol_sexpr: str, footprint_sexpr: str) -> Optional[PinPadCheck]:
    """Compare a symbol with a footprint.

    Returns ``None`` when there is nothing to compare, for example a symbol
    that takes its pins from another one in the library.
    """
    pins, pads = symbol_pin_numbers(symbol_sexpr), footprint_pad_numbers(footprint_sexpr)
    if not pins or not pads:
        return None
    choices = [pins, *_mapped_pins(symbol_sexpr, pins)]
    wanted = min(choices, key=lambda choice: (len(choice - pads), len(pads - choice)))
    return PinPadCheck(_sorted(wanted - pads), _sorted(pads - wanted))
