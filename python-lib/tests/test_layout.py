"""Places for the parts of a block, worked out without KiCad."""

from __future__ import annotations

from typing import List

import pytest

from kiassist_utils.kicad import layout
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.geometry import GRID, Box, Pin, label_box, outline, overlap_depth, text_width
from kiassist_utils.kicad.layout import Arrangement, BlockNet, BlockPart, Shape, arrange, text_choices

from .kicad_drawings import empty_schematic, write_settings

_STEP = 2 * GRID

#: Upright, pin 1 at the top, as Device:R.
TWO_PINS = Shape(
    (Pin("1", "~", (0, -3 * GRID), (0, -1), "1"), Pin("2", "~", (0, 3 * GRID), (0, 1), "2")),
    Box(-GRID, -2 * GRID, GRID, 2 * GRID),
)
#: Inputs on the left, output on the right, ground below, as a regulator.
REGULATOR = Shape(
    (
        Pin("3", "VI", (-6 * GRID, 0), (-1, 0), "3"), Pin("2", "VO", (6 * GRID, 0), (1, 0), "2"),
        Pin("1", "GND", (0, 6 * GRID), (0, 1), "1"),
    ),
    Box(-4 * GRID, -GRID, 4 * GRID, 4 * GRID), numbered=True,
)
#: Pins on the left, one below the other, as Connector_Generic:Conn_01x04.
HEADER = Shape(
    tuple(Pin(str(n + 1), f"Pin_{n + 1}", (-4 * GRID, n * _STEP), (-1, 0), str(n + 1)) for n in range(4)),
    Box(-GRID, -GRID, GRID, 7 * GRID), numbered=True,
)
SYMBOL_UP = Box(-GRID, -3 * GRID, GRID, 0)
SYMBOL_DOWN = Box(-GRID, 0, GRID, 3 * GRID)


def _part(key: str, prefix: str = "R") -> BlockPart:
    return BlockPart(key, TWO_PINS, prefix, (f"{prefix}1", "10k"))


def _supply(name: str, *pins) -> BlockNet:
    return BlockNet(name, "supply", list(pins), SYMBOL_UP)


def _ground(*pins) -> BlockNet:
    return BlockNet("GND", "ground", list(pins), SYMBOL_DOWN)


def _regulator() -> Arrangement:
    parts = [BlockPart("u", REGULATOR, "U", ("U1", "3.3 V")), _part("cin", "C"), _part("cout", "C")]
    return arrange(parts, [
        _supply("+5V", ("u", "3"), ("cin", "1")), _supply("+3V3", ("u", "2"), ("cout", "1")),
        _ground(("u", "1"), ("cin", "2"), ("cout", "2")),
    ])


def _bodies(drawing: Arrangement, parts: dict) -> List[Box]:
    return [
        parts[key].turned(place.turns, place.mirror).body.moved(place.x, place.y)
        for key, place in drawing.places.items()
    ]


class TestArrange:
    def test_input_left_output_right_ground_down(self):
        places = _regulator().places
        assert places["cin"].x < places["u"].x < places["cout"].x
        assert places["cin"].y > places["u"].y and places["cout"].y > places["u"].y
        assert places["cin"].turns == places["cout"].turns == 0  # pin 1 is at the supply

    def test_everything_is_on_the_grid(self):
        drawing = _regulator()
        points = [(place.x, place.y) for place in drawing.places.values()]
        points += [point for a, b, _ in drawing.wires for point in (a, b)]
        points += [point for _, point, _ in (*drawing.symbols, *drawing.labels)]
        assert all(value % GRID == 0 for point in points for value in point)
        assert all(a[0] == b[0] or a[1] == b[1] for a, b, _ in drawing.wires)

    def test_nothing_overlaps(self):
        drawing = _regulator()
        shapes = {"u": REGULATOR, "cin": TWO_PINS, "cout": TWO_PINS}
        solids = _bodies(drawing, shapes)
        solids += [spot.box("10k") for place in drawing.places.values() for spot in place.texts]
        for number, box in enumerate(solids):
            assert not any(box.overlaps(other) for other in solids[number + 1:])

    def test_same_drawing_every_time(self):
        assert _regulator() == _regulator()

    def test_supply_symbols_point_up_and_ground_down(self):
        drawing = _regulator()
        assert {turns for _, _, turns in drawing.symbols} == {0}
        top = {net: y for net, (_, y), _ in drawing.symbols}
        assert top[2] > max(top[0], top[1])

    def test_divider_hangs_from_supply_to_ground(self):
        drawing = arrange([_part("r1"), _part("r2")], [
            _supply("+12V", ("r1", "1")), BlockNet("SENSE", pins=[("r1", "2"), ("r2", "1")]), _ground(("r2", "2")),
        ])
        upper, lower = drawing.places["r1"], drawing.places["r2"]
        assert upper.x == lower.x and upper.y < lower.y
        assert [net for net, _, _ in drawing.labels] == [1]

    def test_part_is_turned_so_that_ground_is_below(self):
        drawing = arrange([_part("r")], [_ground(("r", "1")), BlockNet("OUT", pins=[("r", "2")])])
        assert drawing.places["r"].turns == 2

    def test_signal_path_runs_level(self):
        drawing = arrange([_part("r"), _part("c", "C")], [
            BlockNet("IN", pins=[("r", "1")]), BlockNet("OUT", pins=[("r", "2"), ("c", "1")]), _ground(("c", "2")),
        ])
        assert drawing.places["r"].turns % 2 == 1 and drawing.places["c"].turns % 2 == 0
        assert drawing.places["r"].x < drawing.places["c"].x

    def test_capacitors_of_a_supply_stand_in_a_row(self):
        names = ["c1", "c2", "c3", "c4"]
        drawing = arrange([_part(name, "C") for name in names], [
            _supply("+3V3", *((name, "1") for name in names)), _ground(*((name, "2") for name in names)),
        ])
        assert len({drawing.places[name].y for name in names}) == 1
        assert sorted(names, key=lambda name: drawing.places[name].x) == names
        assert len(drawing.symbols) == 2  # one supply and one ground for all of them


    @pytest.mark.parametrize("most_hung", [3, 99])
    def test_wire_does_not_run_over_the_pin_of_another_part(self, monkeypatch, most_hung):
        """Parts on the wires of one side must not reach down to the next wire."""
        monkeypatch.setattr(layout, "_STYLES", (layout._Style(most_hung=most_hung),))  # 99: without the rows below
        header = Shape(
            tuple(Pin(str(n), f"P{n}", (4 * GRID, n * _STEP), (1, 0), str(n)) for n in range(8)),
            Box(-GRID, -GRID, GRID, 15 * GRID),
        )
        names = [f"d{n}" for n in range(8)]
        for count in range(1, 9):
            diodes = [BlockPart(name, TWO_PINS, "D", ("D1", "ESD9B5.0ST5G")) for name in names[:count]]
            drawing = arrange([BlockPart("j", header, "J", ("J1",)), *diodes], [
                *(BlockNet(f"S{n}", pins=[("j", str(n)), (names[n], "1")]) for n in range(count)),
                _ground(*((name, "2") for name in names[:count])),
            ])
            for name in names[:count]:
                place = drawing.places[name]
                shape = TWO_PINS.turned(place.turns)
                assert shape.pins[1].outward == (0, 1)  # ground is below
                foot = place.x + shape.pins[1].position[0], place.y + shape.pins[1].position[1]
                for a, b, net in drawing.wires:
                    inside = Box.around([a, b]).grown(1).contains(Box(*foot, *foot))
                    assert net == count or not inside

    def test_names_find_room_at_a_connector(self):
        """Supply, ground and signals on neighbouring pins, with parts on them."""
        parts = [_part("r"), _part("c", "C"), _part("led", "D"), BlockPart("j", HEADER, "J", ("J1", "Conn_01x04"))]
        nets = [
            _supply("+5V", ("j", "1"), ("r", "1"), ("c", "1")), _ground(("j", "2"), ("c", "2"), ("led", "2")),
            BlockNet("ENABLE", pins=[("j", "3")]), BlockNet("RESET", pins=[("j", "4")]),
            BlockNet(pins=[("r", "2"), ("led", "1")]),
        ]
        drawing = arrange(parts, nets)
        names = [label_box("local", nets[net].name, point, spin) for net, point, spin in drawing.labels]
        names += [
            (SYMBOL_UP if nets[net].kind == "supply" else SYMBOL_DOWN).moved(*point)
            for net, point, _ in drawing.symbols
        ]
        bodies = _bodies(drawing, {part.key: part.shape for part in parts})
        for number, name in enumerate(names):
            inner = name.grown(-GRID // 4)
            assert not any(inner.overlaps(other) for other in (*names[:number], *bodies))
            assert not any(inner.overlaps(Box.around([a, b]).grown(1)) for a, b, _ in drawing.wires)

    def test_net_with_labels_gets_no_long_wire(self):
        drawing = arrange(
            [BlockPart("u", REGULATOR, "U", ("U1", "LM317")), BlockPart("j", HEADER, "J", ("J1", "Conn_01x04"))],
            [_supply("+12V", ("u", "3"), ("j", "1")), _ground(("u", "1"), ("j", "2")),
             BlockNet("VOUT", pins=[("u", "2"), ("j", "4")])],
        )
        assert [net for net, _, _ in drawing.labels] == [2, 2]
        assert not [wire for wire in drawing.wires if wire[2] == 2]


class TestGeometry:
    def test_wider_letters_make_a_wider_text(self):
        assert text_width("WWW") > text_width("iii") > 0
        assert text_width("~{RESET}") == text_width("RESET")

    def test_label_runs_from_its_wire(self):
        right, left = (label_box("local", "SDA", (0, 0), spin) for spin in (3, 1))
        assert right.left == 0 and left.right == 0 and right.bottom <= 0
        assert label_box("local", "SDA", (0, 0), 2).bottom == 0

    def test_outline_drops_points_inside(self):
        corners = [(0, 0), (0, 10), (10, 0), (10, 10)]
        assert sorted(outline([*corners, (5, 5), (5, 0)])) == corners

    def test_depth_of_an_overlap(self):
        square = [(0, 0), (10, 0), (10, 10), (0, 10)]
        assert overlap_depth(square, [(8, 0), (18, 0), (18, 10), (8, 10)]) == 2
        assert overlap_depth(square, [(10, 0), (20, 0), (20, 10), (10, 10)]) == 0
        # The boxes around these overlap, what is drawn does not.
        assert overlap_depth([(0, 0), (10, 0), (0, 10)], [(10, 10), (10, 2), (2, 10)]) == 0
        assert overlap_depth(square, [(-5, 5), (15, 5)]) == 5

    def test_first_text_place_is_beside_the_part(self):
        body = Box(-GRID, -2 * GRID, GRID, 2 * GRID)
        choices = text_choices(body, 2)
        assert all(spot.x > body.right for spot in choices[0])
        assert all(spot.y < body.top for spot in choices[1])
        assert all(spot.y > body.bottom for spot in choices[3]) and choices[3][0].y < choices[3][1].y


@pytest.mark.kicad
def test_a_flag_on_each_pin_of_a_connector(tmp_path, monkeypatch):
    """The flag at the lower pin took the last free place for the symbol of the upper one."""
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Connector_Generic", "power"), ())))
    draft = drafts.make(str(empty_schematic(tmp_path / "empty")), [{
        "action": "add_block", "parts": [
            {"name": "j", "lib_id": "Connector_Generic:Conn_01x02", "value": "5V IN"},
            {"name": "f1", "lib_id": "power:PWR_FLAG"}, {"name": "f2", "lib_id": "power:PWR_FLAG"},
        ],
        "connections": [{"net": "+5V", "pins": ["j.1", "f1.1"]}, {"net": "GND", "pins": ["j.2", "f2.1"]}],
    }])
    assert draft.hard_to_read == [] and draft.new_issues == []
