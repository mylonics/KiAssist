"""What a chat sends stays the same up to what is new, so that providers need not read it again."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiassist_utils.ai.base import AIMessage, AIToolCall, AIToolResult
from kiassist_utils.context.sent import _CHANGED, _RIGHT_AGAIN, SentChats, last_note, what_changed
from tests import test_claude_provider as claude
from tests.test_chat_streaming import _Provider, _store, _use, _wait_done, api  # noqa: F401
from tests.test_provider_wire import (  # noqa: F401
    REASONING, SIGNATURE, _delta, _events, _gemini_reply, _openai_reply, _said, gemini, openai,
)

MODEL = ("claude", "opus")


def _prompt(r1: str = "10k", gnd: str = "C1:2, U1:4", more: str = "") -> str:
    return "\n".join([
        "You are KiAssist.", "How you work is described here. " * 40, "", "---", "", "## Project Context",
        "", "## Component List (3 components)", "", "| Reference | Value |", "|---|---|",
        f"| R1 | {r1} |", "| C1 | 100nF |", *([more] if more else []),
        "", "## Netlist (2 nets)", "", f"- **GND**: {gnd}", "- **+5V**: C1:1, U1:8",
    ])


class TestWhatChanged:
    def test_a_value_and_the_pins_of_a_net(self):
        new = _prompt("4k7", "C1:2, C2:2, U1:4", "| C2 | 1uF |").replace("3 components", "4 components")
        assert what_changed(_prompt(), new).splitlines()[1:] == [
            "## Component List", "no longer: | R1 | 10k |", "now: | R1 | 4k7 |", "now: | C2 | 1uF |",
            "## Netlist", "GND: now with C2:2",
        ]

    def test_pins_that_moved_and_a_net_that_is_gone(self):
        new = _prompt(gnd="U1:4, R1:2").replace("\n- **+5V**: C1:1, U1:8", "")
        assert what_changed(_prompt(), new).splitlines()[1:] == [
            "## Netlist", "no longer: - **+5V**: C1:1, U1:8", "GND: now with R1:2; now without C1:2",
        ]

    def test_a_net_with_more_pins_than_the_summary_names(self):
        many = _prompt(gnd="31 pins, among them U1:4, U2:4")
        assert what_changed(many, _prompt(gnd="32 pins, among them U1:4, U3:4")).splitlines()[-1] == "GND: now 32 pins"
        assert what_changed(many, _prompt(gnd="31 pins, among them U3:4")).splitlines()[-1] == "GND: now 31 pins, among them U3:4"
        assert what_changed(_prompt(), many).splitlines()[-1] == "GND: now 31 pins"
        assert what_changed(many, _prompt(gnd="U1:4, C1:2")).splitlines()[-1] == "GND: now U1:4, C1:2"

    def test_nothing(self):
        assert what_changed(_prompt(), _prompt()) == ""
        assert what_changed("## Parts (1)\na\nb", "## Parts (2)\nb\n\na") == ""


class _Chat:
    """A chat of which only the user's messages matter."""

    def __init__(self) -> None:
        self.time = 0.0
        self.sent = SentChats(lambda: self.time)
        self.messages: list[AIMessage] = []

    def ask(self, prompt: str) -> tuple[str, str]:
        self.messages.append(AIMessage("user", "Go on"))
        sent, note = self.sent.system_prompt("s", prompt, self.messages)
        if note:
            self.messages[-1].content += f"\n\n{note}"
        self.messages.append(AIMessage("assistant", "Done"))
        self.sent.keep("s", MODEL, sent, self.messages)
        return sent, note


class TestSystemPrompt:
    def test_it_stays_and_the_model_hears_once_what_is_different(self):
        chat = _Chat()
        assert chat.ask(_prompt()) == (_prompt(), "")
        sent, note = chat.ask(_prompt("4k7"))
        assert sent == _prompt() and "now: | R1 | 4k7 |" in note
        assert chat.ask(_prompt("4k7")) == (_prompt(), "")
        # All of what is different, so that the last note is enough.
        assert "4k7" in chat.ask(_prompt("4k7", "U1:4"))[1]

    def test_a_change_that_was_taken_back(self):
        chat = _Chat()
        chat.ask(_prompt())
        chat.ask(_prompt("4k7"))
        assert chat.ask(_prompt()) == (_prompt(), _RIGHT_AGAIN)
        assert chat.ask(_prompt()) == (_prompt(), "")
        assert chat.ask(_prompt("1k"))[1].startswith(_CHANGED)

    def test_much_that_is_different_makes_a_new_one(self):
        chat = _Chat()
        chat.ask(_prompt())
        chat.ask(_prompt("4k7"))
        other = _prompt(more="\n".join(f"| R{n} | {n}k | of a filter |" for n in range(100, 150)))
        assert chat.ask(other) == (other, _RIGHT_AGAIN)
        assert chat.ask(other) == (other, "")
        # The notes from before the new one do not count any more.
        assert chat.ask(other.replace("| 10k |", "| 4k7 |"))[0] == other

    def test_many_small_changes_make_a_new_one(self):
        chat = _Chat()
        prompts = [chat.ask(_prompt(f"{n}k"))[0] for n in range(1, 12)]
        assert prompts[0] == prompts[2] and 1 < len(set(prompts)) < 5

    def test_a_note_that_was_dropped_with_old_messages_comes_again(self):
        chat = _Chat()
        chat.ask(_prompt())
        note = chat.ask(_prompt("4k7"))[1]
        chat.messages.clear()
        assert chat.ask(_prompt("4k7")) == (_prompt(), note)

    @pytest.mark.parametrize("forgotten", ["after an hour", "after a restart"])
    def test_a_chat_that_goes_on_later(self, forgotten):
        chat = _Chat()
        chat.ask(_prompt())
        chat.ask(_prompt("4k7"))
        if forgotten == "after an hour":
            chat.time += 3601
        else:
            chat.sent = SentChats()
        assert chat.ask(_prompt("4k7")) == (_prompt("4k7"), _RIGHT_AGAIN)
        assert last_note(chat.messages) == _RIGHT_AGAIN


class TestMessages:
    def _saved(self) -> list[AIMessage]:
        return [
            AIMessage("user", "Look"), AIMessage("assistant", "", [AIToolCall("c1", "pcb_open", {})]),
            AIMessage("tool", tool_results=[AIToolResult("c1", "{}")]), AIMessage("assistant", "Fine"),
        ]

    def test_the_model_gets_its_own_words_back(self):
        chats, sent = SentChats(), self._saved()
        sent[1].provider_content = sent[3].provider_content = "with reasoning"
        chats.keep("s", MODEL, "", sent, tokens=400)
        new = [*self._saved(), AIMessage("user", "And now?")]
        assert [m.provider_content for m in chats.as_sent("s", MODEL, new, 1000)] == [
            None, "with reasoning", None, "with reasoning", None,
        ]
        for other in (chats.as_sent("t", MODEL, new), chats.as_sent("s", ("claude", "sonnet"), new),
                      chats.as_sent("s", MODEL, new, 700)):  # more than half full
            assert other is new

    def test_only_up_to_what_is_different(self):
        chats, sent = SentChats(), self._saved()
        sent[1].provider_content = sent[3].provider_content = "with reasoning"
        chats.keep("s", MODEL, "", sent)
        edited = [*self._saved()[:3], AIMessage("assistant", "Something else")]
        assert [m.provider_content for m in chats.as_sent("s", MODEL, edited)] == [None, "with reasoning", None, None]
        shorter = self._saved()[3:]
        assert chats.as_sent("s", MODEL, shorter) == shorter

    def test_only_the_last_chats_are_kept(self):
        chats = SentChats()
        for name in "abcde":
            chats.keep(name, MODEL, "", self._saved())
        assert list(chats._chats) == ["b", "c", "d", "e"]


def _claude():
    network = claude.FakeApi(
        claude._sse([claude._thinking("I look."), claude._call("c1", '{"path": "a"}')], "tool_use"),
        claude._sse([claude._thinking("Easy."), claude._text("It has R1.")]), claude._sse([claude._text("4k7.")]),
    )
    provider = claude._provider(network)
    return provider, lambda: [
        {"first": body["system"], "then": body["messages"]} for body in (json.loads(r.content) for r in network.requests)
    ]


def _gemini(make):
    replies = (
        [{"text": "I look.", "thought": True},
         {"functionCall": {"id": "c1", "name": "schematic_open", "args": {"path": "a"}}, "thoughtSignature": SIGNATURE}],
        [{"text": "Easy.", "thought": True}, {"text": "It has R1.", "thoughtSignature": SIGNATURE}], [{"text": "4k7."}],
    )
    provider, network = make(*(f"data: {json.dumps(_gemini_reply(*parts))}\n\n" for parts in replies))
    return provider, lambda: [{"first": body["systemInstruction"], "then": body["contents"]} for body in network.requests]


def _openai(make):
    call = {"type": "function_call", "id": "fc_1", "call_id": "c1", "name": "schematic_open",
            "arguments": '{"path": "a"}', "status": "completed"}
    provider, network = make(*(
        _events(*map(_delta, text), {"type": "response.completed", "sequence_number": 1, "response": _openai_reply(*items)})
        for text, items in (
            ([], [REASONING, call]), (["It has R1."], [REASONING, _said("It has R1.")]), (["4k7."], [_said("4k7.")]),
        )
    ))
    return provider, lambda: [{"first": body["instructions"], "then": body["input"]} for body in network.requests]


@pytest.mark.parametrize("name", ["claude", "gemini", "openai"])
def test_the_next_message_only_adds_to_the_request(name, api, monkeypatch, gemini, openai):  # noqa: F811
    """With the real SDKs: after a change of the design, everything sent before is sent again as it was."""
    provider, requests = {"claude": _claude, "gemini": lambda: _gemini(gemini), "openai": lambda: _openai(openai)}[name]()
    values = iter(["10k", "4k7"])
    monkeypatch.setattr(type(api), "_build_system_prompt", lambda self: _prompt(next(values)))

    async def execute(tool, arguments):
        return '{"status": "ok"}', False

    monkeypatch.setattr(api, "_execute_mcp_tool", execute)
    _use(api, monkeypatch, provider)
    for text in ("Which parts are there?", "And its value?"):
        run = _wait_done(api, api.start_stream_message(text)["stream_id"])
        assert run["error"] is None
    assert run["text"].strip() == "4k7."
    before, after = requests()[1:]
    assert after["first"] == before["first"] and "10k" in json.dumps(before["first"])
    assert after["then"][:len(before["then"])] == before["then"]
    new = json.dumps(after["then"][len(before["then"]):])
    assert "It has R1." in new and "And its value?" in new and "now: | R1 | 4k7 |" in new
    # The window shows what the user wrote.
    shown = [m["content"] for m in api.get_active_session()["messages"] if m["role"] == "user"]
    assert shown == ["Which parts are there?", "And its value?"]


def test_a_preview_shows_what_would_be_sent(api, monkeypatch):  # noqa: F811
    values = iter(["10k", "4k7"])
    monkeypatch.setattr(type(api), "_build_system_prompt", lambda self: _prompt(next(values)))
    _use(api, monkeypatch, _Provider("ok"))
    _wait_done(api, api.start_stream_message("hi")["stream_id"])
    preview = api.dry_run_message("And now?")
    assert preview["system_prompt"] == _prompt()
    assert "now: | R1 | 4k7 |" in preview["messages"][-1]["content"]
    assert len(_store(api).load_session(api.current_session_id)) == 2


def test_the_note_outlives_a_summary(api, monkeypatch):  # noqa: F811
    """The summary of a long chat takes the place of the message with the note."""
    from tests.test_chat_tools import _call, _Scripted

    values = iter(["10k", "4k7"])
    monkeypatch.setattr(type(api), "_build_system_prompt", lambda self: _prompt(next(values)))
    monkeypatch.setattr(api, "_execute_mcp_tool", lambda *_: _done())

    async def _done():
        return "{}", False

    _use(api, monkeypatch, _Provider("ok"))
    _wait_done(api, api.start_stream_message("hi")["stream_id"])
    model = _Scripted(*([_call("schematic_open", f"c{n}")] for n in range(5)), usage={"input_tokens": 90_000})
    _use(api, monkeypatch, model)
    _wait_done(api, api.start_stream_message("go")["stream_id"])
    assert not any("go" == m.content.split("\n")[0] for m in model.seen[-1])
    assert "now: | R1 | 4k7 |" in last_note(model.seen[-1])
