"""Tests for the check of a whole design, with and without a model."""

from __future__ import annotations

import asyncio
import shutil
import threading
import time
from pathlib import Path

import pytest

from kiassist_utils import design_review
from kiassist_utils.ai.base import AIChunk, AIToolCall
from kiassist_utils.design_review import TOPICS, DesignReview, ModelReview, check_design, describe_circuit, proven
from kiassist_utils.events import EventHub
from kiassist_utils.kicad.circuit import Circuit, Part, Pin
from kiassist_utils.kicad.findings import Finding, Report
from kiassist_utils.kicad.requirements_check import Requirement, Requirements
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.validation import CheckReport, Violation

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def circuit() -> Circuit:
    return Circuit([
        Part("U1", value="TPS5430", datasheet="https://example.com/tps.pdf", fields={"MPN": "TPS5430DDAR"}, pins=[
            Pin("U1", "1", "BOOT", net="Net-(U1-BOOT)"), Pin("U1", "7", "VIN", net="/power/+12V"), Pin("U1", "5", "EN", net=""),
        ]),
        Part("C1", value="10u 25V", dnp=True, pins=[Pin("C1", "1", net="/power/+12V"), Pin("C1", "2", net="GND")]),
    ])


def page(source: str, number: int) -> str:
    if source != "U1":
        raise KiCadError("There is no datasheet.")
    return "Input voltage range\n5.5 V to 36 V" if number == 3 else "Contents"


def test_the_model_reads_every_pin():
    text = describe_circuit(circuit())
    assert "U1: TPS5430, TPS5430DDAR, datasheet https://example.com/tps.pdf" in text
    assert "1 BOOT=Net-(U1-BOOT); 7 VIN=/power/+12V; 5 EN=not connected" in text
    assert "C1: 10u 25V, not placed" in text


def entry(**more) -> dict:
    return {"severity": "error", "message": "EN floats.", "references": ["U1"], "connections": ["U1.5 = not connected"], **more}


def test_a_finding_that_holds():
    finding, problem = proven(entry(
        nets=["+12V", "+9V"], connections=["U1.5 = not connected", "U1.VIN = +12V"],
        datasheet={"source": "U1", "page": 3, "quote": "5.5V to 36V"}, fix="Tie it.",
    ), "ics", circuit(), page)
    assert problem == "" and finding.rule == "review-ics" and finding.nets == ("/power/+12V",)
    assert finding.evidence[-1] == "Datasheet of U1, page 3: “5.5V to 36V”"
    reworded, _ = proven(entry(message="The enable pin is open.", nets=["+12V"], connections=["U1.VIN = +12V", "U1.5 = not connected"]),
                         "ics", circuit(), page)
    assert reworded.id == finding.id  # a dismissal counts for it as well


@pytest.mark.parametrize("wrong, why", [
    ({"references": ["U9"]}, "There is no U9."),
    ({"connections": ["U1.5 = +12V"]}, "The schematic does not say: U1.5 = +12V."),
    ({"connections": ["the enable pin floats"]}, "The schematic does not say"),
    ({"connections": []}, "It names no connection"),
    ({"message": " "}, "It has no message."),
    ({"datasheet": {"source": "U1", "page": 3, "quote": "up to 60 V"}}, "Page 3 of U1 does not say"),
    ({"datasheet": {"source": "U1", "page": 4, "quote": "5.5 V to 36 V"}}, "Page 4 of U1 does not say"),
    ({"datasheet": {"source": "U2", "page": 1, "quote": "x"}}, "could not be read"),
    ({"datasheet": {"source": "U1", "page": "three", "quote": "x"}}, "could not be read"),
])


def test_a_finding_that_does_not_hold(wrong, why):
    finding, problem = proven(entry(**wrong), "ics", circuit(), page)
    assert finding is None and why in problem


class ScriptedModel:
    """Gives the prepared answers, and keeps what it was asked."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.asked = []

    async def chat_stream(self, messages, tools=None, system_prompt=None):
        self.asked.append((list(messages), [tool["name"] for tool in tools], system_prompt))
        answer = self.answers.pop(0) if self.answers else "I look further."
        if isinstance(answer, str):
            yield AIChunk(text=answer, is_final=True)
        else:
            yield AIChunk(tool_calls=answer, is_final=True, usage={"input_tokens": 100, "output_tokens": 10})


def report_call(*findings, checked=(), not_checked=()) -> list:
    return [AIToolCall("r", "report_findings", {
        "findings": list(findings), "checked": list(checked), "not_checked": list(not_checked),
    })]


def model_review(model, used=None) -> ModelReview:
    async def run_tool(name, arguments):
        if used is not None:
            used.append((name, arguments))
        return "x" * 50_000, False

    tools = [{"name": name, "description": "", "inputSchema": {}, "deferred": False}
             for name in ("schematic_search", "kicad_draft", "datasheet_read")]
    return ModelReview(model, circuit(), tools, run_tool, page, threading.Event(), "Do not report X.")


def test_the_model_looks_with_reading_tools_only():
    used = []
    model = ScriptedModel(
        [AIToolCall("a", "schematic_search", {"query": "EN"}), AIToolCall("b", "kicad_draft", {}),
         AIToolCall("c", "schematic_search", {}, parse_error="Not JSON")],
        "U1 is fine.",
        report_call(entry(), entry(references=["U7"], message="U7 is wrong."), "nonsense", checked=["VIN of U1"], not_checked=["C1: no datasheet"]),
    )
    review = model_review(model, used)
    asyncio.run(review.topic(TOPICS[1]))
    assert used == [("schematic_search", {"query": "EN"})]
    messages, tools, system = model.asked[1]
    assert tools == ["schematic_search", "datasheet_read", "report_findings"]
    assert "Do not report X." in system and "7 VIN=/power/+12V" in system
    results = messages[-1].tool_results
    assert results[0].content.endswith("(cut off; ask for less)") and [r.is_error for r in results] == [False, True, True]
    assert "Hand in the result" in model.asked[2][0][-1].content
    assert [f.message for f in review.report.findings] == ["EN floats."]
    assert review.dropped == ["U7 is wrong. (There is no U7.)"]
    assert review.report.checked == ["VIN of U1"] and review.report.not_checked == ["C1: no datasheet"]
    assert review.tokens == 220


def test_a_model_that_never_hands_in_is_stopped():
    model = ScriptedModel()
    review = model_review(model)
    asyncio.run(review.topic(TOPICS[0]))
    assert len(model.asked) == design_review._MAX_STEPS and model.asked[-1][1] == ["report_findings"]
    assert review.report.not_checked == ["Supplies: the model gave no result"]


# --------------------------------------------------------- the whole check


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A copy of the reference project, with checks of KiCad that are quick."""
    folder = tmp_path / "project"
    shutil.copytree(REFERENCE, folder)

    def quick(command, file):
        assert file.is_file()
        if command[0] == "sch":
            return CheckReport([Violation("violations", "pin_not_connected", "error", "Pin not connected",
                                          ("Symbol U1 Pin 3 [+, Input, Line]",), ("aaaa",), "/")], {"x": "SPICE model issue"})
        raise OSError("kicad-cli was not found.")

    monkeypatch.setattr(design_review, "full_report", quick)
    monkeypatch.setattr(design_review, "read_circuit", lambda path: Circuit([
        Part("R1", value="10k", pins=[Pin("R1", "1", net="+5V"), Pin("R1", "2", net="GND")]),
        Part("C1", value="1uF", pins=[Pin("C1", "1", net="+5V"), Pin("C1", "2", net="GND")]),
    ]))
    return folder


def test_check_design(project):
    Requirements(project).add(Requirement("At least 100 uF on +5V", "min_capacitance", net="+5V", value="100uF"))
    stages = []
    report = check_design(str(project / "kicad11.kicad_pcb"), stages.append)
    assert stages == ["Reading the schematic", "Checking the rules", "Running ERC", "Running DRC"]
    found = {finding.source: finding for finding in report.findings}
    assert found["ERC"].references == ("U1",) and found["ERC"].ids == ("aaaa",) and found["ERC"].rule == "erc-pin-not-connected"
    assert "At least 100 uF on +5V" in found["requirements"].message and found["requirements"].nets == ("+5V",)
    assert "ERC of KiCad" in report.checked
    assert "ERC: switched off in the project: SPICE model issue" in report.not_checked
    assert "DRC: kicad-cli was not found." in report.not_checked


def test_requirements_that_cannot_be_read_are_not_left_out(project):
    (project / ".kiassist").mkdir()
    (project / ".kiassist" / "requirements_checks.json").write_text("[")
    assert any(line.startswith("Your requirements: ") for line in check_design(str(project / "kicad11.kicad_sch")).not_checked)


def wait_for(review: DesignReview) -> dict:
    for _ in range(500):
        if not (state := review.snapshot())["running"]:
            return state
        time.sleep(0.01)
    raise AssertionError("the review does not end")


@pytest.fixture
def quick_check(monkeypatch):
    monkeypatch.setattr(design_review, "check_design", lambda path, say=None: Report(
        [Finding("a", "warning", "one", references=("R1",)), Finding("b", "error", "two", nets=("GND",))], ["Rules"], []))


def test_a_review_and_what_the_user_dismisses(project, quick_check):
    events = EventHub()
    told = []
    events.subscribe(told.append, dict)
    review = DesignReview(events)
    path = str(project / "kicad11.kicad_sch")
    assert review.snapshot()["path"] == "" and not review.is_outdated()
    assert review.start(path)
    state = wait_for(review)
    assert state["finished"] and state["error"] == "" and not state["with_model"]
    assert [finding["message"] for finding in state["findings"]] == ["two", "one"]
    assert [event["type"] for event in told] == ["review"] * len(told) and told[-1]["review"] == state
    assert review.dismiss(state["findings"][1]["id"], "It is on purpose") and not review.dismiss("gone", "")
    review.start(path)
    state = wait_for(review)
    assert [finding["message"] for finding in state["findings"]] == ["two"]
    assert [(d["message"], d["reason"]) for d in state["dismissed"]] == [("one", "It is on purpose")]
    review.restore(state["dismissed"][0]["id"])
    assert len(review.snapshot()["findings"]) == 2
    assert not review.is_outdated()
    text = Path(path).read_text(encoding="utf-8")
    Path(path).write_text(text.replace('"10k"', '"12k"', 1), encoding="utf-8")
    assert review.is_outdated()
    review.reset()
    assert review.snapshot()["findings"] == [] and not review.is_outdated()


def test_a_review_with_a_model(project, quick_check):
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    given = []

    def look(found, cancel, notes):
        given.append((found, notes))
        first = report_call({"severity": "note", "message": "R1 is large.", "references": ["R1"], "connections": ["R1.2 = GND"]},
                            checked=["R1"])
        return ModelReview(ScriptedModel(first, *[report_call(not_checked=[f"{n}"]) for n in range(4)]), found, [], None, page, cancel, notes)

    review = DesignReview(EventHub())
    path = str(project / "kicad11.kicad_sch")
    review.start(path)
    review.dismiss(wait_for(review)["findings"][1]["id"], "on purpose")
    assert review.start(path, look, loop, "claude: some model")
    state = wait_for(review)
    loop.call_soon_threadsafe(loop.stop)
    assert state["topics_done"] == state["topics"] == len(TOPICS) and state["tokens"] == 550 and state["model"] == "claude: some model"
    assert [finding["source"] for finding in state["findings"]] == ["rules", "review"], state
    assert state["not_checked"] == ["0", "1", "2", "3"] and state["checked"] == ["Rules", "R1"]
    assert "- one (the user: on purpose)" in given[0][1]


def test_a_review_that_is_stopped_or_fails(project, monkeypatch):
    def slow(path, say):
        while not design_review.is_cancelled():
            time.sleep(0.005)
        return Report([Finding("a", "warning", "one", references=("R1",))])

    monkeypatch.setattr(design_review, "check_design", slow)
    review = DesignReview(EventHub())
    path = str(project / "kicad11.kicad_sch")
    assert review.start(path) and not review.start(path)
    review.cancel()
    state = wait_for(review)
    assert "You stopped the review" in state["error"] and len(state["findings"]) == 1

    def broken(path, say):
        raise KiCadError("This is no schematic.")

    monkeypatch.setattr(design_review, "check_design", broken)
    review.start(path)
    assert wait_for(review)["error"] == "This is no schematic."


def test_a_replaced_review_says_nothing_more(project, monkeypatch):
    go, done = threading.Event(), threading.Event()

    def held(path, say):
        go.wait(5)
        done.set()
        return Report([Finding("a", "warning", "one", references=("R1",))])

    monkeypatch.setattr(design_review, "check_design", held)
    review = DesignReview(EventHub())
    review.start(str(project / "kicad11.kicad_sch"))
    review.reset()
    go.set()
    done.wait(5)
    time.sleep(0.05)
    assert review.snapshot()["findings"] == [] and review.snapshot()["path"] == ""
