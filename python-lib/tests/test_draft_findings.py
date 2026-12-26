"""What KiAssist's own rules say about a draft, and the circuit that is kept from it."""

from __future__ import annotations

from pathlib import Path

import pytest

from kiassist_utils.kicad import circuit as circuits, saved_drafts
from kiassist_utils.kicad.changeset import ChangeSet
from kiassist_utils.kicad.checks import Issue
from kiassist_utils.kicad.design import Design
from kiassist_utils.kicad.drafts import Draft, DraftStore, drafts
from kiassist_utils.kicad.findings import Dismissals, Finding
from kiassist_utils.kicad.rules import check_circuit, new_findings
from kiassist_utils.kicad.schematic_edits import EditError, check_edit

from .circuit_builder import chip, circuit, part
from .kicad_drawings import empty_schematic, write_settings

I2C = [
    chip("U1", "SDA:bidirectional=/SDA", "SCL:bidirectional=/SCL", value="STM32G031K8Tx"),
    chip("U2", "SDA:bidirectional=/SDA", "SCL:input=/SCL", value="BME280"),
]


def _new(before, after):
    return [finding.rule for finding in new_findings(check_circuit(before), check_circuit(after), after)]


class TestNewFindings:
    def test_only_what_the_change_brought_about(self):
        assert "i2c-pull-ups" in _new(circuit(), circuit(*I2C))
        assert _new(circuit(*I2C), circuit(*I2C, part("R9", "/A", "/B", value="1k"))) == []

    def test_a_net_that_got_another_name_is_no_news(self):
        renamed = [
            chip("U1", "SDA:bidirectional=/SDA_3V3", "SCL:bidirectional=/SCL", value="STM32G031K8Tx"),
            chip("U2", "SDA:bidirectional=/SDA_3V3", "SCL:input=/SCL", value="BME280"),
        ]
        assert _new(circuit(*I2C), circuit(*renamed)) == []

    def test_a_part_that_got_another_number_is_no_news(self):
        before = check_circuit(circuit(*I2C))
        after = circuit(I2C[0], chip("U7", "SDA:bidirectional=/SDA", "SCL:input=/SCL", value="BME280"))
        now = check_circuit(after)
        assert "i2c-pull-ups" in [finding.rule for finding in new_findings(before, now, after)]
        assert new_findings(before, now, after, {"U2": "U7"}) == []

    def test_notes_are_left_out(self):
        after = circuit(*I2C)
        assert all(finding.severity != "note" for finding in new_findings(check_circuit(circuit()), check_circuit(after), after))


@pytest.mark.parametrize("edit, wanted", [
    ({"action": "a", "net": "GND"}, {"nets": ["GND"]}), ({"action": "a", "nets": ["GND"]}, {"nets": ["GND"]}),
    ({"action": "b", "nets": ["GND"]}, {"net": "GND"}), ({"action": "b", "nets": "GND"}, {"net": "GND"}),
    ({"action": "b", "net": ["GND"]}, {"net": "GND"}), ({"action": "c", "net": "GND"}, {"net": "GND"}),
    ({"action": "c", "net": ["GND", "+5V"]}, {"nets": ["GND", "+5V"]}),
])
def test_one_or_many(edit, wanted):
    assert check_edit(edit, {"a": ((), ("nets",)), "b": (("net",), ()), "c": ((), ("net", "nets"))}) == wanted


@pytest.mark.parametrize("name", ["net", "nets"])
def test_several_are_not_cut_down_to_one(name):
    with pytest.raises(EditError):
        check_edit({"action": "b", name: ["GND", "+5V"]}, {"b": (("net",), ())})


def _led(**more):
    return [
        {"action": "add_symbol", "lib_id": "Device:LED", "name": "led", "x": 100, "y": 100, "value": "red", **more},
        {"action": "connect", "pins": ["led.A"], "net": "+5V"}, {"action": "connect", "pins": ["led.K"], "net": "GND"},
    ]


@pytest.mark.kicad
class TestDrafts:
    @pytest.fixture
    def schematic(self, tmp_path, monkeypatch):
        home = tmp_path / "settings"
        home.mkdir()
        monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Device", "power"), ("LED_SMD",))))
        return empty_schematic(tmp_path / "empty")

    def test_an_led_without_a_resistor(self, schematic):
        draft = drafts.make(str(schematic), _led(), ["+5V", "GND"])
        [finding] = [finding for finding in draft.design_issues if finding.rule == "led-current-limit"]
        assert draft.needs_a_look and finding.severity == "error"
        shown = draft.to_dict()["design_issues"]
        assert {"severity": "error", "message": finding.message, "fix": finding.fix} in shown
        saved_drafts.save(draft)
        assert DraftStore().get(draft.id).to_dict()["design_issues"] == shown  # after a restart
        Dismissals(schematic.parent).dismiss(finding.id, finding.message, "It is only a drawing.")
        assert finding.id not in [other.id for other in drafts.make(str(schematic), _led(), ["+5V", "GND"]).design_issues]

    def test_the_circuit_is_known_after_placing(self, schematic, monkeypatch):
        drafts.place(drafts.make(str(schematic), _led(), ["+5V", "GND"]).id)
        with monkeypatch.context() as closed:
            closed.setattr(circuits, "windowless", lambda *_, **__: pytest.fail("KiCad was opened again"))
            kept = circuits.read_circuit(str(schematic))
        monkeypatch.setattr(circuits, "_last", None)
        read = circuits.read_circuit(str(schematic))
        assert kept is not read and kept.parts == read.parts and kept.nets == read.nets


def test_a_finding_is_saved_and_read():
    finding = Finding("rule", "error", "It is wrong.", ("because",), ("U1",), ("GND",), "Do this.")
    assert Finding.from_dict(finding.to_dict()) == finding


@pytest.mark.parametrize("rules, looks", [((), False), ((-1, -2, -6), False), ((-1,) * 4, True), ((-1, -3), True), ((-7,), True)])
def test_a_few_untidy_texts_are_left_to_the_user(rules, looks):
    marks = [Issue("warning", "", (), (), 0, 0, key=(rule, frozenset({str(number)}))) for number, rule in enumerate(rules)]
    design = Design(Path("a.kicad_sch"))
    draft = Draft("d1", design, ["Add R1"], [], ChangeSet(), {}, [], [], 0, only_nets=["GND"], hard_to_read=marks)
    assert draft.needs_a_look is looks
    # Whoever only moves symbols does it for the looks.
    draft.edits = [{"action": "move_symbol", "reference": "R1", "x": 10}]
    assert draft.needs_a_look is bool(rules)


def test_a_draft_says_why_it_is_not_shown():
    issue = Issue("error", "Pin not connected", (), (), 0, 0)
    finding = Finding("led-current-limit", "error", "D1 has no resistor.")
    draft = Draft(
        "d1", Design(Path("a.kicad_sch")), ["Add D1"], ["Note"], ChangeSet(), {("D1", "1"): ("", "GND")}, [issue], [], 1,
        hard_to_read=[Issue("warning", "A wire runs through a symbol", (), (), 0, 0, key=(-5, frozenset({"a"})))], design_issues=[finding],
    )
    assert draft.reasons_to_look() == [
        "new ERC findings", "an error in design_issues", "something in hard_to_read", "warnings", "nets that change although nets was not given",
    ]
