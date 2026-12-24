"""Makes the reference project in kicad11/ with KiCad 11.

KiCad writes the design files and answers where every pin and pad is and which
net it is on.  The tests compare our readers with those answers, so they do not
need KiCad.  Run this again only when KiCad's file formats change:

    python tests/fixtures/make_kicad11.py
"""

import json
import shutil
from pathlib import Path

from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.geometry import symbol_pins
from kiassist_utils.kicad.schematic_edits import pin_nets
from kiassist_utils.kicad.session import windowless
from kiassist_utils.mcp_server import project_create

HERE = Path(__file__).resolve().parent / "kicad11"
ROOT = HERE / "kicad11.kicad_sch"
BOARD = HERE / "kicad11.kicad_pcb"
MM = 1e6


def part(lib_id, name, x, y, **more):
    return {"action": "add_symbol", "lib_id": lib_id, "name": name, "x": x, "y": y, **more}


def connect(net, *pins):
    return {"action": "connect", "net": net, "pins": list(pins)}


SCHEMATIC = [
    part("Amplifier_Operational:LM358", "amp", 101.6, 76.2, unit=1, reference="U1", footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"),
    part("Amplifier_Operational:LM358", "amp_b", 152.4, 76.2, unit=2, reference="U1", mirror="y", footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"),
    part("Amplifier_Operational:LM358", "amp_c", 203.2, 76.2, unit=3, reference="U1", footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"),
    part("Device:R", "r1", 76.2, 114.3, value="10k", footprint="Resistor_SMD:R_0603_1608Metric"),
    part("Device:R", "r2", 101.6, 114.3, value="4.7k", rotation=90, footprint="Resistor_SMD:R_0603_1608Metric"),
    part("Device:R", "r3", 127, 114.3, value="1k", rotation=180, footprint="Resistor_SMD:R_0603_1608Metric"),
    part("Device:D", "d1", 152.4, 114.3, rotation=270, mirror="x", footprint="Diode_SMD:D_SOD-123"),
    part("Connector_Generic:Conn_01x04", "j1", 177.8, 114.3, rotation=90, mirror="y",
         footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical"),
    part("Device:Q_NPN", "q1", 203.2, 114.3, mirror="x", dnp=True, footprint="Package_TO_SOT_SMD:SOT-23"),
]


def main() -> None:
    shutil.rmtree(HERE, ignore_errors=True)
    made = project_create(name=HERE.name, directory=str(HERE.parent))
    assert made["status"] == "ok", made

    draft = drafts.make(str(ROOT), SCHEMATIC)
    drafts.place(draft.id)
    draft = drafts.make(str(ROOT), [
        connect("+5V", "U1.8", "J1.1"),
        connect("GND", "U1.4", "J1.2", "R1.2", "Q1.E"),
        connect("IN", "J1.3", "R2.1"),
        connect("OUT", "J1.4", "D1.1", "R3.2"),
        {"action": "add_symbol", "lib_id": "power:PWR_FLAG", "x": 228.6, "y": 63.5, "name": "flag"},
        {"action": "connect", "pins": ["R1.1", "R2.2"]},
    ])
    drafts.place(draft.id)
    drafts.place(drafts.make(str(BOARD), [{"action": "update_from_schematic"}]).id)
    draft = drafts.make(str(BOARD), [
        {"action": "move_footprint", "reference": "R1", "x": 100, "y": 100, "rotation": 0},
        {"action": "move_footprint", "reference": "R2", "x": 110, "y": 100, "rotation": 90},
        {"action": "move_footprint", "reference": "R3", "x": 120, "y": 100, "rotation": 45},
        {"action": "move_footprint", "reference": "D1", "x": 130, "y": 100, "rotation": 30, "side": "back"},
        {"action": "move_footprint", "reference": "J1", "x": 100, "y": 110, "rotation": 270},
        {"action": "move_footprint", "reference": "Q1", "x": 120, "y": 110, "rotation": 90, "side": "back"},
        {"action": "add_track", "points": ["R1.1", "R2.2"]},
    ])
    drafts.place(draft.id)

    with windowless(ROOT) as kicad:
        schematic = kicad.get_schematic()
        nets = pin_nets(schematic)
        pins = {
            f"{symbol.reference}/{pin.number}": [
                round(pin.position[0] / MM, 4), round(pin.position[1] / MM, 4), pin.name,
                nets.get((symbol.reference, pin.number), ""),
            ]
            for symbol in schematic.get_symbols() for pin in symbol_pins(symbol) if pin.active
        }
    with windowless(BOARD) as kicad:
        board = kicad.get_board()
        pads = {
            f"{footprint.reference_field.text.value}/{pad.number}": [
                round(pad.position.x / MM, 4), round(pad.position.y / MM, 4), pad.net.name,
            ]
            for footprint in board.get_footprints() for pad in footprint.definition.pads
        }
    ROOT.with_suffix(".kicad_prl").unlink(missing_ok=True)  # window settings
    (HERE / "kicad11.json").write_text(json.dumps({"pins": pins, "pads": pads}, indent=1, sort_keys=True) + "\n")
    print(len(pins), "pins,", len(pads), "pads")


if __name__ == "__main__":
    main()
