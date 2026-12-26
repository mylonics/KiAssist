"""Changes to connections that are there already: on wires alone, then in KiCad."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from kiassist_utils.kicad.circuit import Circuit, read_circuit
from kiassist_utils.kicad.drafts import Draft, drafts
from kiassist_utils.kicad.geometry import Pin
from kiassist_utils.kicad.rewire import changed_connections, joined_nets, match_pins
from kiassist_utils.kicad.symbol_items import EditError
from kiassist_utils.kicad.wiring import Anchor, Wiring

from .kicad_drawings import block, empty_schematic, net, part, write_settings

C, R = "Capacitor_SMD:C_0603_1608Metric", "Resistor_SMD:R_0603_1608Metric"


# --------------------------------------------------------------- wires alone


def _pin(name: str, x: int, y: int) -> Anchor:
    return Anchor(name, (x, y), "pin", name)


def _label(name: str, x: int, y: int) -> Anchor:
    return Anchor(f"label {name} {x}", (x, y), "label", name)


class TestWiring:
    def test_a_branch_goes_and_the_rest_stays(self):
        # U1 --- + --- R1
        #        |
        #        C1
        wiring = Wiring(
            {"left": ((0, 0), (5, 0)), "right": ((5, 0), (10, 0)), "down": ((5, 0), (5, 5))},
            [_pin("U1.1", 0, 0), _pin("R1.1", 10, 0), _pin("C1.1", 5, 5)], {"dot": (5, 0)},
        )
        wiring.take_off((0, 0))
        assert wiring.removed == ["left", "dot"]
        assert not wiring.added
        assert {anchor.name for anchor in wiring.reach((10, 0))} == {"R1.1", "C1.1"}

    def test_a_dot_stays_where_three_still_meet(self):
        wires = {"left": ((0, 0), (5, 0)), "right": ((5, 0), (10, 0)), "down": ((5, 0), (5, 5)), "up": ((5, 0), (5, -5))}
        pins = [_pin("U1.1", 0, 0), _pin("R1.1", 10, 0), _pin("C1.1", 5, 5), _pin("C2.1", 5, -5)]
        wiring = Wiring(wires, pins, {"dot": (5, 0)})
        wiring.take_off((0, 0))
        assert wiring.removed == ["left"]

    def test_corners_and_the_label_of_this_pin_only_go_too(self):
        wiring = Wiring(
            {"a": ((0, 0), (3, 0)), "b": ((3, 0), (3, 4)), "other": ((8, 0), (9, 0))},
            [_pin("U1.1", 0, 0), _label("SDA", 3, 4), _pin("J1.1", 8, 0), _label("SDA", 9, 0)],
        )
        wiring.take_off((0, 0))
        assert set(wiring.removed) == {"a", "b", "label SDA 3"}
        assert [anchor.name for anchor in wiring.dropped] == ["SDA"]

    def test_a_wire_is_cut_where_it_has_a_label(self):
        wiring = Wiring({"long": ((0, 0), (10, 0))}, [_pin("U1.1", 0, 0), _label("SDA", 4, 0), _pin("J1.1", 10, 0)])
        wiring.take_off((0, 0))
        assert wiring.removed == ["long"]
        assert wiring.added == [((4, 0), (10, 0))]

    def test_wires_that_only_cross_are_not_connected(self):
        wiring = Wiring(
            {"level": ((0, 0), (10, 0)), "upright": ((5, -5), (5, 5))},
            [_pin("A.1", 0, 0), _pin("B.1", 10, 0), _pin("C.1", 5, -5), _pin("D.1", 5, 5)],
        )
        assert {anchor.name for anchor in wiring.reach((0, 0))} == {"A.1", "B.1"}
        wiring.take_off((0, 0))
        assert wiring.removed == ["level"]

    def test_wires_through_a_part_that_leaves_go_on(self):
        wires = {"left": ((0, 0), (5, 0)), "right": ((5, 0), (10, 0)), "loose": ((5, 3), (9, 3))}
        pins = [_pin("U1.1", 0, 0), _pin("J1.1", 10, 0)]
        gone = [Anchor("C1", (5, 0), "pin", "C1.1"), Anchor("C1", (5, 3), "pin", "C1.2")]
        wiring = Wiring(wires, [*pins, *gone, Anchor("gnd", (9, 3), "power", "GND")])
        wiring.leave(["C1"], [(5, 0), (5, 3)])
        assert set(wiring.removed) == {"loose", "gnd", "C1"}
        assert {anchor.name for anchor in wiring.reach((0, 0))} == {"U1.1", "J1.1"}

    def test_a_wire_that_joins_two_names_stays(self):
        wiring = Wiring(
            {"a": ((0, 0), (5, 0)), "tie": ((5, 0), (9, 0))},
            [_pin("U1.1", 0, 0), _label("SDA", 5, 0), _label("I2C_SDA", 9, 0)],
        )
        wiring.take_off((0, 0))
        assert wiring.removed == ["a"]


class TestMatchPins:
    @staticmethod
    def _pins(text: str) -> List[Pin]:
        return [Pin(number, name, (0, 0), (1, 0), number) for number, name in (entry.split(":") for entry in text.split())]

    @pytest.mark.parametrize("old, new, expected", [
        # Resistors and headers go by numbers.
        ("1:~ 2:~", "1:~ 2:~", {"1": "1", "2": "2"}),
        ("1:Pin_1 2:Pin_2", "1:1 2:2 3:3", {"1": "1", "2": "2"}),
        # Regulators go by names, whatever the numbers are.
        ("1:GND 2:VO 3:VI", "1:VIN 2:GND 3:EN 4:NC 5:VOUT", {"1": "3", "2": "1", "5": "2"}),
        # Two pins for ground, and only one before; and the other way round.
        ("1:GND 2:VDD", "1:VDD 2:GND 3:GND", {"1": "2", "2": "1", "3": "1"}),
        ("1:GND 2:GND 3:VDD", "1:GND 2:VDD", {"1": "1", "2": "3"}),
        # Both amplifiers of a part have the same names, and no name at the output.
        ("1:~ 2:- 3:+ 5:+ 6:- 7:~", "1:~ 2:- 3:+ 5:+ 6:- 7:~", {n: n for n in "123567"}),
        # A second amplifier is not the first one.
        ("1:+ 2:-", "1:+ 2:- 5:+ 6:-", {"1": "1", "2": "2"}),
        # Nothing says which end of a diode takes the place of which pin.
        ("1:~ 2:~", "1:K 2:A", {}),
    ])
    def test_which_pin_takes_the_place_of_which(self, old, new, expected):
        assert match_pins(self._pins(old), self._pins(new)) == expected


def _nets(text: str) -> Dict[Tuple[str, str], str]:
    """``"SDA=U1.1,R1.2"`` for each net."""
    return {
        tuple(pin.split(".")): name for entry in text.split() for name, _, pins in [entry.partition("=")] for pin in pins.split(",")
    }


@pytest.mark.parametrize("before, after, joined", [
    ("A=U1.1,U2.1 B=U1.2,U2.2", "A=U1.1,U2.1,U1.2,U2.2", [("A", "B")]),
    # Two pins that change places join nothing, however small the nets are.
    ("A=U1.1,U2.1,R1.1 B=U1.2,U2.2,R2.1", "A=U1.2,U2.1,R1.1 B=U1.1,U2.2,R2.1", []),
    ("A=U1.1,U2.1 B=U1.2,U2.2", "A=U1.2,U2.1 B=U1.1,U2.2", []),
    # A pin that was alone is only connected.
    ("A=U1.1,U2.1 B=U3.1", "A=U1.1,U2.1,U3.1", []),
])
def test_nets_that_became_one(before, after, joined):
    assert joined_nets(_nets(before), _nets(after)) == joined


@pytest.mark.parametrize("before, after, said", [
    ("A=U1.1,U2.1 B=U3.1,U4.1", "X=U1.1,U2.1 Y=U3.1,U4.1", ""),
    ("A=U1.1,U2.1,U3.1", "A=U1.1,U2.1 B=U3.1", "U1.1, U2.1 would lose the connection to U3.1"),
    ("A=U1.1,U2.1 B=U3.1,U4.1", "A=U1.1,U2.1,U3.1,U4.1", "U1.1, U2.1 would be joined with U3.1, U4.1"),
])
def test_what_else_would_change(before, after, said):
    assert changed_connections(_nets(before), _nets(after), {}) == said


# ----------------------------------------------------------------- in KiCad


SENSOR = block(
    [part("U1", "Sensor_Temperature:LM75B"), part("R1", "Device:R", "4.7k", footprint=R), part("R2", "Device:R", "4.7k", footprint=R),
     part("C1", "Device:C", "100nF", footprint=C), part("J1", "Connector_Generic:Conn_01x04", "SENSOR")],
    net("J1.1", "U1.8", "R1.1", "R2.1", "C1.1", name="+3V3"), net("J1.2", "U1.4", "U1.5", "U1.6", "U1.7", "C1.2", name="GND"),
    net("J1.3", "U1.1", "R1.2", name="SDA"), net("J1.4", "U1.2", "R2.2", name="SCL"),
)
#: Nets without names, where only wires hold things together.
AMPLIFIER = block(
    [part("U1", "Amplifier_Operational:LM358"), part("R1", "Device:R", "100k"), part("R2", "Device:R", "10k"),
     part("R3", "Device:R", "1k"), part("J1", "Connector_Generic:Conn_01x04")],
    net("J1.1", "U1.8", name="+5V"), net("J1.2", "U1.4", "R2.2", "U1.5", name="GND"), net("J1.3", "U1.3", name="IN"),
    net("U1.2", "R1.2", "R2.1"), net("U1.1", "R1.1", "R3.1"), net("U1.6", "U1.7"), net("R3.2", "J1.4"),
)
SUPPLY = block(
    [part("U1", "Regulator_Linear:AMS1117-3.3"), part("C1", "Device:C", "10uF"), part("C2", "Device:C", "22uF"),
     part("J1", "Connector_Generic:Conn_01x02")],
    net("J1.1", "U1.VI", "C1.1", name="+5V"), net("J1.2", "U1.GND", "C1.2", "C2.2", name="GND"), net("U1.VO", "C2.1", name="+3V3"),
)


@pytest.fixture(scope="session")
def _kicad_settings(tmp_path_factory):
    return write_settings(
        tmp_path_factory.mktemp("kicad-settings"),
        ("Device", "power", "Amplifier_Operational", "Regulator_Linear", "Sensor_Temperature", "Connector_Generic"),
        ("Resistor_SMD", "Capacitor_SMD"),
    )


def _connections(circuit: Circuit) -> set:
    return {frozenset(pin.id for pin in pins) for pins in circuit.nets.values() if len(pins) > 1}


class _Design:
    """A schematic with one circuit, and changes to it that have to leave nothing loose."""

    def __init__(self, folder: Path) -> None:
        self.path = str(empty_schematic(folder / "design"))

    def draw(self, *changes: Dict[str, Any]) -> Circuit:
        drafts.place(drafts.make(self.path, list(changes)).id)
        return read_circuit(self.path)

    def change(self, *changes: Dict[str, Any], nets: Sequence[str] = None) -> Tuple[Draft, Circuit]:
        draft = drafts.make(self.path, list(changes), nets)
        drafts.place(draft.id)
        return draft, read_circuit(self.path)


@pytest.fixture
def design(tmp_path):
    return _Design(tmp_path)


def _new_problems(draft: Draft) -> List[str]:
    # A supply that nothing drives, and libraries that the settings here leave out, are no fault of the change.
    return [str(issue) for issue in draft.new_issues if not re.search("driven|configuration does not include", issue.message)]


@pytest.mark.kicad
class TestDisconnect:
    def test_two_lines_change_places(self, design):
        before = design.draw(SENSOR)
        draft, after = design.change(
            {"action": "disconnect", "pins": ["U1.SDA", "U1.SCL"]},
            {"action": "connect", "pins": ["U1.SDA"], "net": "SCL"}, {"action": "connect", "pins": ["U1.SCL"], "net": "SDA"},
            nets=["SDA", "SCL"],
        )
        assert draft.sentences[0] == "Take U1.SDA, U1.SCL off their nets"
        assert not _new_problems(draft) and not draft.notes
        swap = {"U1.1": "U1.2", "U1.2": "U1.1"}
        assert _connections(after) == {frozenset(swap.get(pin, pin) for pin in pins) for pins in _connections(before)}
        assert after.parts["U1"].pin("1").net == "/SCL"

    def test_the_rest_of_a_wired_net_stays_together(self, design):
        before = design.draw(AMPLIFIER)
        # U1.2 is where the wires of R1 and R2 meet.
        draft, after = design.change({"action": "disconnect", "pins": ["U1.2"]}, {"action": "add_no_connect", "pins": ["U1.2"]})
        assert not _new_problems(draft)
        assert _connections(after) == {pins - {"U1.2"} for pins in _connections(before)}
        assert after.parts["U1"].pin("2").net == ""

    def test_a_part_goes_into_a_wire_and_another_beside_it(self, design):
        # The pins of the new parts look away from those they go to, so that some ways would turn back.
        before = design.draw(AMPLIFIER)
        draft, after = design.change(
            {"action": "disconnect", "pins": ["R3.1"]},
            {"action": "add_symbol", "lib_id": "Device:C", "name": "c", "near": "R1", "value": "100pF", "footprint": C},
            {"action": "add_symbol", "lib_id": "Device:R", "name": "r", "near": "R3", "value": "47", "footprint": R},
            {"action": "connect", "pins": ["c.1", "R1.1"]}, {"action": "connect", "pins": ["c.2", "R1.2"]},
            {"action": "connect", "pins": ["r.1", "U1.1"]}, {"action": "connect", "pins": ["r.2", "R3.1"]},
        )
        assert not _new_problems(draft)
        kept = {frozenset(pins - {"R3.1"}) for pins in _connections(before)}
        assert {frozenset(pin for pin in pins if pin.split(".")[0] in before.parts) for pins in _connections(after)} >= kept
        assert _connections(after) >= {frozenset({"R4.2", "R3.1"}), frozenset({"U1.1", "R1.1", "C1.1", "R4.1"})}
        assert set(after.nets) <= {*before.nets, "/U1A_N", after.parts["R4"].pin("1").net, after.parts["R4"].pin("2").net}

    def test_a_connected_pin_gets_no_mark(self, design):
        design.draw(AMPLIFIER)
        with pytest.raises(EditError, match="J1.4 is connected. Take it off its net first, with disconnect"):
            design.change({"action": "add_no_connect", "pins": ["J1.4"]})

    def test_a_marked_pin_can_be_connected(self, design):
        design.draw(SENSOR, {"action": "add_no_connect", "pins": ["U1.3"]})
        draft, after = design.change({"action": "connect", "pins": ["U1.3"], "net": "ALERT"})
        assert after.parts["U1"].pin("3").net == "/ALERT"
        assert {item.kind for item in draft.changes.removed} == {"NoConnectMarker"}


@pytest.mark.kicad
class TestWholeParts:
    def test_nothing_is_left_of_a_part(self, design):
        before = design.draw(SENSOR)
        draft, after = design.change({"action": "remove", "references": ["C1", "R1"]}, nets=["+3V3", "GND", "SDA"])
        assert not _new_problems(draft)
        gone = {"C1.1", "C1.2", "R1.1", "R1.2"}
        assert _connections(after) == {pins - gone for pins in _connections(before)}

    def test_a_part_takes_its_connections_along(self, design):
        before = design.draw(AMPLIFIER)
        draft, after = design.change({"action": "move_symbol", "reference": "R1", "x": 200, "y": 150}, nets=[])
        assert not _new_problems(draft)
        assert _connections(after) == _connections(before)

    def test_it_goes_beside_a_place_where_it_touches_something(self, design):
        before = design.draw(SENSOR, {"action": "add_symbol", "lib_id": "Device:R", "x": 200, "y": 150}, {"action": "connect", "pins": ["R3.1"], "net": "A"})
        place = next(s for s in _symbols(design.path) if s.reference == "R1").position
        draft, after = design.change({"action": "move_symbol", "reference": "R3", "x": place.x / 1e6, "y": place.y / 1e6}, nets=[])
        assert "as its pins would touch something at" in draft.sentences[0]
        assert _connections(after) == _connections(before)
        now = next(s for s in _symbols(design.path) if s.reference == "R3").position
        assert 0 < abs(now.x - place.x) + abs(now.y - place.y) < 40e6

    def test_another_regulator(self, design):
        before = design.draw(SUPPLY)
        draft, after = design.change(
            {"action": "replace_symbol", "reference": "U1", "lib_id": "Regulator_Linear:AP2112K-3.3"},
            {"action": "connect", "pins": ["U1.EN"], "net": "+5V"},
        )
        assert not _new_problems(draft)
        regulator = after.parts["U1"]
        assert {pin.name: pin.net for pin in regulator.pins} == {"VIN": "+5V", "GND": "GND", "EN": "+5V", "NC": "", "VOUT": "+3V3"}
        assert regulator.value == "AP2112K-3.3" and "SOT-23-5" in regulator.footprint
        assert len(after.parts) == len(before.parts)

    def test_a_part_with_the_same_pins_keeps_its_wires_and_value(self, design):
        before = design.draw(SENSOR)
        draft, after = design.change({"action": "replace_symbol", "reference": "R1", "lib_id": "Device:R_US"}, nets=[])
        assert {item.kind for item in draft.changes.created} <= {"SchematicSymbolInstance", "Junction"}
        assert _connections(after) == _connections(before)
        assert (after.parts["R1"].value, after.parts["R1"].footprint) == ("4.7k", R)

    def test_it_asks_where_pins_have_other_names(self, design):
        design.draw(AMPLIFIER)
        change = {"action": "replace_symbol", "reference": "R3", "lib_id": "Device:D"}
        with pytest.raises(EditError, match=r"R3\.1 \(~\) is on .* which pin of Device:D"):
            design.change(change)
        _, after = design.change({**change, "pins": {"1": "A", "2": "K"}}, nets=[])
        assert "J1.4" in {pin.id for pin in after.nets[after.parts["R3"].pin("1").net]}


def _symbols(path: str) -> List[Any]:
    from kiassist_utils.kicad.session import windowless

    with windowless(path) as kicad:
        return list(kicad.get_schematic().get_symbols())


@pytest.mark.kicad
class TestNames:
    def test_a_label_and_a_supply_get_other_names(self, design):
        before = design.draw(SENSOR)
        draft, after = design.change(
            {"action": "rename_net", "net": "SDA", "to": "I2C_SDA"}, {"action": "rename_net", "net": "+3V3", "to": "+3V0"},
            nets=["I2C_SDA", "+3V0"],
        )
        assert not _new_problems(draft)
        assert _connections(after) == _connections(before)
        assert {"/I2C_SDA", "+3V0"} <= set(after.nets) and not {"/SDA", "+3V3"} & set(after.nets)

    def test_a_supply_that_is_named_by_the_pin_of_an_old_symbol(self, design):
        """Before KiCad 6 there were no power symbols: a hidden pin named the net, and the value was only text."""
        before = design.draw(SENSOR)
        path = Path(design.path)
        text = path.read_text(encoding="utf-8")
        symbol = re.search(r'\(symbol "power:\+3V3".*?\n\t\t\)\n', text, re.DOTALL)
        old = symbol[0].replace("(power global)", "").replace("power:+3V3", "old:+3V3")
        old = re.sub(r'(\(length 0\))\s*\(name ""', r'\1 (hide yes) (name "+3V3"', old)
        assert "(power" not in old.replace("(pin power_in", "") and '(hide yes) (name "+3V3"' in old
        path.write_text(text.replace(symbol[0], old).replace('(lib_id "power:+3V3")', '(lib_id "old:+3V3")'), encoding="utf-8")
        assert "+3V3" in read_circuit(design.path).nets

        draft, after = design.change({"action": "rename_net", "net": "+3V3", "to": "VSENSOR"}, nets=["VSENSOR"])
        assert draft.sentences == ["Rename the net +3V3 to VSENSOR"] and not _new_problems(draft)
        assert _connections(after) == _connections(before) and "VSENSOR" in after.nets and "+3V3" not in after.nets

    @pytest.mark.parametrize("change, message", [
        ({"net": "SDA", "to": "SCL"}, "There is already a net SCL"),
        ({"net": "MISO", "to": "X"}, "There is no net 'MISO'"),
        ({"net": "SDA", "to": "SDA"}, "is called SDA already"),
    ])
    def test_names_that_do_not_work(self, design, change, message):
        design.draw(SENSOR)
        with pytest.raises(EditError, match=message):
            design.change({"action": "rename_net", **change})


@pytest.mark.kicad
class TestToAnotherSheet:
    def test_a_supply_goes_without_pins(self, design):
        before = design.draw(SUPPLY)
        draft, after = design.change(
            {"action": "add_sheet", "name": "Power"},
            {"action": "move_to_sheet", "references": ["U1", "C1", "C2"], "sheet": "Power"}, nets=[],
        )
        assert not _new_problems(draft)
        assert _connections(after) == _connections(before)
        assert {after.parts[name].sheet for name in ("U1", "C1", "C2")} == {"/Power/"} and after.parts["J1"].sheet == "/"

    def test_signals_get_a_pin_and_can_be_renamed(self, design):
        before = design.draw(AMPLIFIER)
        draft, after = design.change(
            {"action": "add_sheet", "name": "Amp"},
            {"action": "move_to_sheet", "references": ["U1", "R1", "R2"], "sheet": "Amp"}, nets=[],
        )
        assert not _new_problems(draft) and not draft.hard_to_read
        assert _connections(after) == _connections(before)

        # A name inside and outside of the sheet is one name.
        draft, after = design.change({"action": "rename_net", "net": "IN", "to": "SIGNAL"}, nets=["SIGNAL"])
        assert not _new_problems(draft)
        assert _connections(after) == _connections(before)
        assert "/SIGNAL" in after.nets

        # The label that led out of the sheet comes back with the net.
        _, after = design.change(
            {"action": "disconnect", "pins": ["U1.3"]}, {"action": "connect", "pins": ["U1.3"], "net": "SIGNAL"}, nets=["SIGNAL"],
        )
        assert _connections(after) == _connections(before)


@pytest.mark.kicad
def test_a_block_that_is_too_wide_goes_in_parts(design):
    rows = 9
    parts = [part(f"u{n}", "Sensor_Temperature:LM75B") for n in range(rows)]
    parts += [part(f"c{n}", "Device:C", "100nF") for n in range(rows)]
    circuit = design.draw(block(
        parts, net(*(f"u{n}.8" for n in range(rows)), *(f"c{n}.1" for n in range(rows)), name="+3V3"),
        net(*(f"u{n}.4" for n in range(rows)), *(f"c{n}.2" for n in range(rows)), name="GND"),
        *(net(f"u{n}.1", name=f"SDA{n}") for n in range(rows)),
    ))
    assert len(circuit.parts) == 2 * rows
    assert len(circuit.nets["GND"]) == len(circuit.nets["+3V3"]) == 2 * rows
