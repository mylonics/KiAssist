"""What the model is told about a design, when there is room for everything and when there is not."""

from __future__ import annotations

from .circuit_builder import chip, circuit, part

from kiassist_utils.context.design_text import board_nets, board_parts, net_lines, part_lines, references
from kiassist_utils.kicad.decoupling import circuit_of_board
from kiassist_utils.kicad_parser.pcb import PCBBoard

MANY = [part(f"C{n}", "=+3V3", "=GND", value="100nF" if n % 2 else "1uF", footprint="C:C_0402", sheet=f"/S{n % 4}/") for n in range(1, 41)]


def test_references_in_a_row():
    assert references(["C9", "C1", "C2", "C5", "C6", "C7", "C8", "R1", "TP"]) == "C1, C2, C5 to C9, R1, TP"


def test_equal_parts_share_a_line_and_ics_come_first():
    lines = part_lines(circuit(
        part("C1", "=+3V3", "=GND", value="100nF", description="Unpolarized capacitor, small symbol"),
        part("C2", "=+3V3", "=GND", value="100nF", description="Unpolarized capacitor, small symbol"),
        part("C3", "=+3V3", "=GND", value="100nF", dnp=True), chip("U1", value="LM75", description="Temperature sensor", lib_id="Sensor:LM75"),
    ), 5000)
    assert lines[2:] == [
        "| U1 | LM75 | Temperature sensor |  |", "| C1, C2 | 100nF |  |  |", "| C3 | 100nF (not populated) |  |  |",
    ]


def test_with_little_room_small_parts_are_joined_and_then_counted():
    whole = circuit(chip("U1", value="LM75", sheet="/S1/"), *MANY)
    by_sheet, joined, counted, only = (part_lines(whole, room) for room in (9000, 440, 230, 200))
    assert sum("/S" in line for line in by_sheet) == 5
    assert joined[3].startswith("| C1, C3, C5") and joined[-1] == "\n*The sheets of small parts are left out.*"
    assert counted[3] == "| 20 capacitors | 100nF |  | C_0402 |  |"
    assert "Not listed: 40 capacitors" in only[-1] and "U1" in only[2]


def test_parts_that_do_not_fit_are_counted():
    lines = part_lines(circuit(*(chip(f"U{n}", value=f"IC{n}", lib_id="X:Y") for n in range(1, 60))), 700)
    shown = sum(line.startswith("| U") for line in lines)
    assert 5 < shown < 59 and any(f"*{59 - shown} more lines" in line for line in lines)


def test_nets_with_many_pins_name_the_ics():
    lines = net_lines(circuit(chip("U1", "SDA=/SDA"), part("R1", "=/SDA", "=+3V3"), *MANY), 5000)
    assert lines[0].startswith("- **+3V3**: 42 pins, among them U1:1, ") and lines[0].count(":") == 31
    assert lines[1:] == ["- **/SDA**: R1:1, U1:3", "- **GND**: 41 pins"]


def test_supplies_and_nets_between_ics_stay_when_there_is_no_room():
    chips = [chip(f"U{n}", "SDA=/SDA", f"X=/LONELY{n}") for n in range(1, 9)]
    lines = net_lines(circuit(*chips), 190)
    assert [line.split("**")[1] for line in lines[:3]] == ["+3V3", "/SDA", "GND"]
    assert lines[-1].startswith(f"\n*{11 - (len(lines) - 1)} more nets are not listed.")


def _board(parts: int) -> PCBBoard:
    def footprint(name: str, lib: str, at: str, side: str = "F") -> str:
        return (
            f'(footprint "{lib}" (layer "{side}.Cu") (at {at}) (property "Reference" "{name}") (property "Value" "x") '
            f'(pad "1" smd rect (at 0 0) (size 1 1) (layers "{side}.Cu") (net "Net-({name}-Pad1)")) '
            f'(pad "2" smd rect (at 1 0) (size 1 1) (layers "{side}.Cu") (net "+3V3")))'
        )

    capacitors = (footprint(f"C{n}", "C:C_0402", f"{n} 5") for n in range(1, parts + 1))
    return PCBBoard.from_text(
        f'(kicad_pcb (version 20260101) {" ".join(capacitors)} {footprint("U1", "Package_SO:SOIC-8", "10.5 20 90", "B")})')


def test_a_small_board_is_told_whole():
    board = _board(2)
    known = circuit_of_board(board)
    assert board_parts(board, known, 500) == (["U1 x, SOIC-8 at 10.5, 20, turned 90, back", "C1 x, C_0402 at 1, 5", "C2 x, C_0402 at 2, 5"], "")
    assert sorted(board_nets(board, known, 500)[0]) == ["+3V3", "Net-(C1-Pad1)", "Net-(C2-Pad1)", "Net-(U1-Pad1)"]


def test_of_a_large_board_the_ics_and_supplies():
    board = _board(200)
    known = circuit_of_board(board)
    parts, more_parts = board_parts(board, known, 500)
    assert len(parts) == 1 and parts[0].startswith("U1") and more_parts.startswith("200 capacitors.")
    nets, more_nets = board_nets(board, known, 60)
    assert nets[0] == "+3V3" and more_nets.startswith(f"{202 - len(nets)} more nets.")
