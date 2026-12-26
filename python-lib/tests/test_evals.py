"""Tests for the tasks in ``evals/``: their scorers, and the way they are run."""

import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from evals import __main__ as command, runner
from evals.check import check_task
from evals.projects import Starts, sandbox
from evals.runner import CannotRun, Model, Price, choose_model
from evals.scoring import Outcome, last_line, last_parts, names_amount, says
from evals.tasks import TASKS
from kiassist_utils.ai.base import AIChunk, AIToolCall
from kiassist_utils.config_store import update_config


def _keys(*having):
    return SimpleNamespace(has_api_key=lambda provider: provider in having)


def test_tasks_are_complete():
    names = [task.name for task in TASKS]
    assert 12 <= len(names) == len(set(names)) <= 40
    for task in TASKS:
        assert task.bad and re.fullmatch("[a-z0-9_]+", task.name)
        # The name must not reach the model, so it is no use there either.
        assert task.name not in task.prompt
        assert bool(task.earlier) == bool(task.meanwhile)


# ------------------------------------------------------- choosing a model


def test_model_is_refused_without_a_key():
    with pytest.raises(CannotRun, match="No model is set up.*settings.*ANTHROPIC_API_KEY.*--model"):
        choose_model("", _keys())
    with pytest.raises(CannotRun, match="no API key for claude/sonnet.*ANTHROPIC_API_KEY"):
        choose_model("sonnet", _keys("gemini"))
    with pytest.raises(CannotRun, match="'gpt-99' is not known"):
        choose_model("gpt-99", _keys("openai"))


def test_model_is_the_wanted_one_or_the_chosen_one():
    assert choose_model("", _keys("openai")).provider == "openai"
    update_config({"last_provider": "claude", "last_model": "opus"})
    assert choose_model("", _keys("claude")) == Model("claude", "opus")
    assert choose_model("gemini/some-new-model", _keys("gemini")) == Model("gemini", "some-new-model")
    assert choose_model("claude-sonnet-5-5", _keys("claude")) == Model("claude", "claude-sonnet-5-5")
    # Whether a local model is there shows when the app is open.
    assert choose_model("local/qwen3", _keys()) == Model("local", "qwen3")


def test_command_says_why_it_cannot_run(monkeypatch, capsys):
    monkeypatch.setattr(runner, "ApiKeyStore", _keys)
    assert command.main(["run"]) == 2
    assert "No model is set up" in capsys.readouterr().err


def test_price():
    tokens = {"input_tokens": 1_000_000, "cache_read_tokens": 800_000, "output_tokens": 100_000}
    assert Price(3, 15).of(tokens) == 4.5
    assert Price(3, 15, 0.3).of(tokens) == pytest.approx(0.6 + 0.24 + 1.5)


# --------------------------------------------------------------- scoring


def test_what_the_answer_says():
    outcome = Outcome(None, None, reply="**EN** is on\nGND.\n\n**Yes.**\n")
    assert says(outcome, {"the pin": r"\bEN\b.*GND", "the cure": "10k"}) == ["The answer does not say the cure."]
    assert last_line(outcome, "YES") == [] and last_line(outcome, "NO")
    assert last_line(Outcome(None, None, reply=""), "YES")


def test_numbers_and_parts_in_the_answer():
    outcome = Outcome(None, None, reply="R1 makes 98,5 Ω of it, not 90 ohms.\n\n**C2**, C10\n")
    assert names_amount(outcome, "the impedance", 98, 99, "Ω|[oO]hm") == []
    assert names_amount(outcome, "the width", 98, 99, "mm") == [
        "The answer does not say the width, 98 to 99. Its numbers are none."
    ]
    assert last_parts(outcome, "C2", "C10") == []
    assert last_parts(outcome, "C1", "C2") == [
        "C1 is missing in the last line.", "C10 does not belong in the last line.",
    ]


@pytest.mark.kicad
def test_scorers_tell_good_from_bad():
    with sandbox() as folder:
        starts = Starts(folder)
        assert {task.name: problems for task in TASKS if (problems := check_task(task, starts))} == {}


# --------------------------------------------------------------- running


class _Scripted:
    """A model that works through a list of replies for each task.

    A reply is a text, or a function that gets the path of the project and the
    last tool result and returns the next call as ``(name, arguments)``.  What
    the user wrote before the prompt gets the answer "Fine."
    """

    hides_deferred_tools = False
    fixed_tools = False

    def __init__(self, replies):
        self._replies = {_task(name).prompt: iter(given) for name, given in replies.items()}
        self.heard = ""

    def get_context_window(self):
        return 1_000_000

    def supports_tool_calling(self):
        return True

    def supports_images(self):
        return False

    async def chat_stream(self, messages, tools=None, system_prompt=None):
        usage = {"input_tokens": 1000, "output_tokens": 10}
        # KiAssist may have added what changed in the design.
        self.heard = next(message.content for message in reversed(messages) if message.content and message.role == "user")
        reply = next(next((given for prompt, given in self._replies.items() if prompt in self.heard), iter(["Fine."])))
        if isinstance(reply, str):
            yield AIChunk(text=reply)
            yield AIChunk(is_final=True, usage=usage)
            return
        path = re.search(r"/[^\s`'\"]*design\.kicad_pro", system_prompt)[0]
        last = messages[-1].tool_results[0].content if messages[-1].tool_results else ""
        name, arguments = reply(path, last)
        call = AIToolCall(id=f"call{len(messages)}", name=name, arguments=arguments)
        yield AIChunk(is_final=True, tool_calls=[call], usage=usage)


def _task(name):
    return next(task for task in TASKS if task.name == name)


def _draft(name):
    """Return the call that drafts the good solution of a task."""
    changes = list(_task(name).good.steps[0].changes)
    return lambda path, last: ("kicad_draft", {"path": path, "changes": changes})


def _place(path, last):
    return "kicad_place", {"draft_id": re.search(r'"draft_id": ?"(\w+)"', last)[1]}


@pytest.mark.kicad
def test_run(monkeypatch, tmp_path, capsys):
    app = runner._import_app().KiAssistAPI
    model = _Scripted({
        "bypass_capacitor": [_draft("bypass_capacitor"), _place, "I added C1."],
        "which_resistor": [
            lambda path, last: ("ask_user", {"questions": [{"question": "Which one: R1, R2 or R3?"}]}),
            _draft("which_resistor"), "R3 has 22k.",  # nothing to look at again, so it is placed
        ],
        "no_output": ["The output capacitor is too small."],
    })
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(app, "_create_provider", lambda self, name, wanted: model)
    file = tmp_path / "result.json"
    tasks = [part for name in ("bypass_capacitor", "which_resistor", "no_output") for part in ("--task", name)]
    code = command.main(["run", "--model", "claude/sonnet", "--price", "3,15", "--out", str(file), *tasks])
    printed = capsys.readouterr()
    assert code == 1, printed

    saved = json.loads(file.read_text(encoding="utf-8"))
    results = {result["task"]: result for result in saved["results"]}
    assert saved["model"] == "claude/sonnet" and (saved["passed"], saved["runs"]) == (2, 3)
    bypass = results["bypass_capacitor"]
    assert bypass["passed"] and bypass["reply"].strip() == "I added C1."
    assert (bypass["steps"], bypass["tool_calls"], bypass["failed_calls"]) == (3, 2, 0)
    assert bypass["tokens"] == {"input_tokens": 3000, "output_tokens": 30} and bypass["cost"] == 0.0095
    assert "bypass" not in bypass["calls"][0]["arguments"]["path"]
    assert results["which_resistor"]["passed"] and results["which_resistor"]["steps"] == 3
    assert [call["name"] for call in results["which_resistor"]["calls"]] == ["ask_user", "kicad_draft", "kicad_place"]
    assert results["which_resistor"]["questions"] == ["Which one: R1, R2 or R3?"]
    assert not results["no_output"]["passed"] and "EN" in results["no_output"]["reasons"][0]
    assert "ok   bypass_capacitor" in printed.out and "FAIL no_output" in printed.out
    assert re.search(r"All +2/3", printed.out)


@pytest.mark.kicad
def test_run_with_a_change_between_two_messages(monkeypatch):
    model = _Scripted({"changed_meanwhile": ["That is 15.1 dB."]})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(runner._import_app().KiAssistAPI, "_create_provider", lambda self, name, wanted: model)
    [result] = runner.run_tasks([_task("changed_meanwhile")], "claude/sonnet")
    assert result.passed, result.reasons
    assert result.steps == 2 and result.reply.strip() == "That is 15.1 dB."
    assert "R1" in model.heard and "47k" in model.heard


@pytest.mark.kicad
def test_run_stops_when_the_model_does_not_answer(monkeypatch, tmp_path, capsys):
    class Broken(_Scripted):
        async def chat_stream(self, messages, tools=None, system_prompt=None):
            raise RuntimeError("the key is not valid")
            yield

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(runner._import_app().KiAssistAPI, "_create_provider", lambda self, name, wanted: Broken({}))
    file = tmp_path / "result.json"
    assert command.main(["run", "--model", "claude/sonnet", "--out", str(file)]) == 2
    assert "The model gave no answer: the key is not valid" in capsys.readouterr().err
    assert not file.exists()


@pytest.mark.kicad
def test_run_has_a_time_limit(monkeypatch, tmp_path):
    class Slow(_Scripted):
        async def chat_stream(self, messages, tools=None, system_prompt=None):
            yield AIChunk(text="Let me think. ")
            await asyncio.sleep(60)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(runner._import_app().KiAssistAPI, "_create_provider", lambda self, name, wanted: Slow({}))
    [result] = runner.run_tasks([_task("no_output")], "claude/sonnet", limit_s=1)
    assert not result.passed and result.reasons[0] == "It was not finished after 1 seconds."
    assert result.seconds < 10 and result.cost is None
