"""Simulation with KiCad's ngspice, against results that are easy to calculate."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any, Dict, List

import pytest

from kiassist_utils import simulations
from kiassist_utils.kicad import simulation
from kiassist_utils.kicad.circuit import Part
from kiassist_utils.kicad.schematic_edits import SchematicEditor
from kiassist_utils.kicad.session import KiCadError, windowless
from kiassist_utils.kicad.simulation import _key, _over_frequency, _over_time, _statements, _with_value, simulate
from kiassist_utils.mcp_server import in_process_call


def _read(text: str, folder: Path) -> List[str]:
    return _statements(text, folder, folder, set(), [])


class TestNetlist:
    def test_commands_are_dropped(self, tmp_path):
        notes: List[str] = []
        text = "R1 a 0 1k\n.control\nshell ls\n.endc\n*#shell ls\n.tran 1m 1\n+ 2\n.save all\nC1 a 0\n* why\n+ 1u"
        assert _statements(text, tmp_path, tmp_path, set(), notes) == ["R1 a 0 1k", "C1 a 0\n+ 1u"]
        assert set(notes) == {"Commands for the simulator in the schematic or in a model file were not run."}

    @pytest.mark.parametrize("line", [
        '.model m d_process(process_file="ls")', ".model m D_CoSim (simulation=x)", "+ d_process",
    ])
    def test_models_that_start_programs_are_refused(self, tmp_path, line):
        (tmp_path / "bad.lib").write_text(line)
        with pytest.raises(KiCadError, match="can start any program"):
            _read('.include "bad.lib"', tmp_path)

    def test_included_files(self, tmp_path):
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "a.lib").write_text(".include b.inc\n.control\nshell ls\n.endc\n.model d1 D")
        (tmp_path / "sub" / "b.inc").write_text(".model d2 D")
        (tmp_path / "corners.lib").write_text(
            ".lib slow\n.model d3 D(IS=1)\n.endl\n.lib fast\n.model d3 D(IS=2)\n.endl"
        )
        assert _read('.include "sub/a.lib"\n.lib corners.lib fast', tmp_path) == [
            ".model d2 D", ".model d1 D", ".model d3 D(IS=2)",
        ]
        with pytest.raises(KiCadError, match="none.lib was not found"):
            _read(".include none.lib", tmp_path)
        with pytest.raises(KiCadError, match="no section 'warm'"):
            _read(".lib corners.lib warm", tmp_path)

    @pytest.mark.parametrize("line, value, expected", [
        ("R1 a b 10k", "10k", "R1 a b 10k"),
        ("R1 a b 4k7", "4k7", "R1 a b 4700"),
        ("C1 a b 10uF/16V", "10uF/16V", "C1 a b 1e-05"),
        ("R1 a b", "", None),
        ("R1 a b DNP", "DNP", None),
    ])
    def test_values(self, line, value, expected):
        part = Part(line.split()[0], value)
        assert _with_value(line, part) == expected

    @pytest.mark.parametrize("net, written", [
        ("/~{RESET}", "/_RESET"), ("/V_{IN}", "/VIN"), ("/A B", "/A_B"), ("Net-(R1-Pad1)", "Net-_R1-Pad1_"),
    ])
    def test_names_of_nets(self, net, written):
        assert _key(net) == _key(written)


def test_over_time():
    found = _over_time([0.0, 1.0, 3.0], [0.0, 2.0, 2.0])
    assert (found["start"], found["end"], found["max"], found["average"]) == (0, 2, 2, 1.6667)
    assert found["points_s_v"][0] == [0, 0] and found["points_s_v"][-1] == [3, 2]


def test_over_frequency_of_a_band_pass():
    hertz = [10 ** (step / 50) for step in range(301)]
    values = [(1j * f / 100) / (1 + 1j * f / 100) / (1 + 1j * f / 10_000) for f in hertz]
    found, curve = _over_frequency(hertz, [[value.real, value.imag] for value in values])
    assert len(curve) == 301 and curve[0][0] == 1 and curve[-1][0] == 1e6
    assert found["max_at_hz"] == pytest.approx(1000, rel=0.01)
    assert found["low_cutoff_hz"] == pytest.approx(98, rel=0.01)
    assert found["high_cutoff_hz"] == pytest.approx(10_200, rel=0.01)


# --------------------------------------------------------- with the real one


def _part(lib_id: str, name: str, x: float, reference: str, value: str = "", unit: int = 1) -> Dict[str, Any]:
    found = {"action": "add_symbol", "lib_id": lib_id, "name": name, "x": x, "y": 80, "reference": reference}
    return {**found, "unit": unit, **({"value": value} if value else {})}


def _on(net: str, *pins: str) -> Dict[str, Any]:
    return {"action": "connect", "pins": list(pins), "net": net}


def _draw(folder: Path, edits: List[Dict[str, Any]], text: str = "") -> Path:
    schematic = folder / "circuit.kicad_sch"
    note = (
        f'(text "{text}" (at 20 20 0) (effects (font (size 1.27 1.27))) '
        '(uuid "11111111-2222-4333-8444-666666666666"))'
    )
    schematic.write_text(
        '(kicad_sch (version 20250114) (generator "eeschema") (generator_version "9.0") '
        f'(uuid "11111111-2222-4333-8444-555555555555") (paper "A4") (lib_symbols) {note if text else ""} '
        '(sheet_instances (path "/" (page "1"))) (embedded_fonts no))', encoding="utf-8",
    )
    schematic.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    with windowless(schematic, libraries="symbol") as kicad:
        sheet = kicad.get_schematic()
        SchematicEditor(kicad, sheet).run(edits)
        sheet.save()
    return schematic


LOW_PASS = [
    _part("Device:R", "r", 80, "R1", "1k"), _part("Device:C", "c", 110, "C1", "100n"),
    _on("IN", "r.1"), _on("OUT", "r.2", "c.1"), _on("GND", "c.2"),
]


@pytest.mark.kicad
def test_low_pass(tmp_path):
    schematic = _draw(tmp_path, LOW_PASS)
    cutoff = 1 / (2 * math.pi * 1000 * 100e-9)
    answer = simulate(schematic, "ac", ["OUT"], sources={"IN": "AC 1"}, to_hz="100kHz")
    assert answer["summary"] == ["OUT is highest at 1Hz with 0 dB, and 3 dB lower at 1.59kHz"]
    found = answer["results"]["OUT"]
    assert found["high_cutoff_hz"] == pytest.approx(cutoff, rel=0.001) and found["low_cutoff_hz"] is None
    for hertz, level, phase in found["points_hz_db_deg"]:
        expected = 1 / (1 + 1j * hertz / cutoff)
        assert level == pytest.approx(20 * math.log10(abs(expected)), abs=0.02)
        assert phase == pytest.approx(math.degrees(math.atan(-hertz / cutoff)), abs=0.1)

    at_one = simulate(schematic, "ac", ["OUT"], sources={"IN": "AC 1"}, from_hz="10kHz", to_hz=10e3)
    assert at_one["summary"] == ["OUT is at -16.07 dB and -81° at 10kHz"] and not at_one["curves"]
    assert at_one["results"]["OUT"]["db"] == pytest.approx(20 * math.log10(abs(1 / (1 + 1j * 10e3 / cutoff))), abs=0.01)

    answer = simulate(schematic, "transient", ["OUT"], sources={"IN": "PULSE(0 1 0 1n 1n 1 2)"}, time="500us")
    for seconds, volts in answer["results"]["OUT"]["points_s_v"]:
        assert volts == pytest.approx(1 - math.exp(-seconds / 1e-4), abs=0.001)
    assert len(answer["curves"]["OUT"]) > 400

    # The model gets the numbers, and the user the curves.
    call = {"path": str(schematic), "analysis": "transient", "probes": ["OUT"], "sources": {"IN": 1}, "time": "1ms"}
    told = asyncio.run(in_process_call("simulate_circuit", call))["data"]
    assert "curves" not in told and simulations.get(told["simulation"])["summary"] == told["summary"]
    assert "simulation" not in asyncio.run(in_process_call("simulate_circuit", {**call, "analysis": "op"}))["data"]

    for arguments, message in (
        ({"analysis": "noise"}, "must be one of op, transient, ac"), ({"analysis": "ac"}, "Say in probes"),
        ({"probes": "OUT"}, "must be lists"), ({"probes": ["NOPE"]}, "no net 'NOPE'.*/IN, /OUT"),
        ({"probes": ["GND"]}, "GND is ground"), ({"probes": ["I(OUT)"]}, "added no source at 'OUT'"),
        ({"sources": None}, "Nothing feeds"),
        ({"sources": {"IN": "1\n.control\nshell ls"}}, "is not understood"),
        ({"sources": {"IN": 1}, "analysis": "ac", "probes": ["OUT"]}, "No source has an AC part"),
        ({"sources": {"IN": "AC 1"}, "analysis": "ac", "probes": ["OUT"], "from_hz": 2, "to_hz": 1}, "to_hz must be higher"),
        ({"analysis": "transient", "probes": ["OUT"]}, "time must be more than 0"),
        ({"sources": {"IN": "SIN(0 1 10M)"}, "analysis": "transient", "probes": ["OUT"], "time": 1}, "too long"),
        ({"leave_out": ["R9"]}, "no part 'R9'"), ({"leave_out": ["R1", "C1"]}, "no parts that can be simulated"),
        ({"sources": {"IN": "SIN(0 1 10k)"}, "analysis": "transient", "probes": ["OUT"], "time": "500ms",
          "timeout": 0.05}, "took longer than 0.05 seconds"),
    ):
        with pytest.raises(KiCadError, match=f"(?s){message}"):
            simulate(schematic, **{"sources": {"IN": 1}, **arguments})


@pytest.mark.kicad
def test_divider_with_a_supply_known_by_name(tmp_path):
    ran = tmp_path / "ran"
    schematic = _draw(tmp_path, [
        _part("Device:R", "a", 80, "R1", "10k"), _part("Device:R", "b", 110, "R2", "4k7"),
        _on("+5V", "a.1"), _on("OUT", "a.2", "b.1"), _on("GND", "b.2"),
    ], text=f".control\\nshell touch {ran.as_posix()}\\n.endc")
    answer = simulate(schematic)
    assert answer["results"]["/OUT"] == pytest.approx(5 * 4.7 / 14.7, rel=1e-4)
    assert answer["results"]["I(+5V)"] == pytest.approx(5 / 14_700, rel=1e-4)
    assert answer["assumed"] == [
        "Commands for the simulator in the schematic or in a model file were not run.", "+5V is 5 V, by its name.",
    ]
    assert not ran.exists()


@pytest.mark.kicad
def test_amplifier(tmp_path):
    schematic = _draw(tmp_path, [
        _part("Amplifier_Operational:LM358", "u", 100, "U1"),
        _part("Amplifier_Operational:LM358", "p", 60, "U1", unit=3),
        _part("Device:R", "f", 140, "R1", "9k"), _part("Device:R", "g", 170, "R2", "1k"),
        _on("IN", "u.3"), _on("FB", "u.2", "f.2", "g.1"), _on("OUT", "u.1", "f.1"),
        _on("GND", "g.2", "p.4"), _on("+12V", "p.8"),
    ])
    with pytest.raises(KiCadError, match=r"no simulation model for U1 \(LM358\).*ideal_opamps"):
        simulate(schematic, sources={"IN": 1})
    answer = simulate(schematic, "ac", ["OUT"], sources={"IN": "DC 0.1 AC 1"}, ideal_opamps=["U1"])
    found = answer["results"]["OUT"]
    assert found["max_db"] == pytest.approx(20, abs=0.01)
    assert found["high_cutoff_hz"] == pytest.approx(100_000, rel=0.01)  # 1 MHz by the gain of 10
    assert any("ideal op-amp" in text for text in answer["assumed"])
    # The supply limits the output.
    answer = simulate(schematic, probes=["OUT"], sources={"IN": 2}, ideal_opamps=["U1"])
    assert answer["results"]["OUT"] == pytest.approx(12, abs=0.1)


@pytest.mark.kicad
def test_ngspice_that_dies_does_not_hurt(monkeypatch):
    monkeypatch.setattr(simulation, "_library", lambda _cli: ("/nowhere/libngspice.so", []))
    with pytest.raises(KiCadError, match="ended without a result"):
        simulation.run_ngspice(["x", ".end"], "op")
