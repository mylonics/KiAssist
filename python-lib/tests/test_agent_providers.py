"""Claude Code and Codex as providers, with stand-ins for the two programs."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiassist_utils
from kiassist_utils.ai import agent_cli, claude_code, codex
from kiassist_utils.ai.agents import AGENTS, AgentStatuses
from kiassist_utils.ai.base import AIImage, AIMessage, AIProviderError, AIToolResult
from kiassist_utils.mcp_server import mcp
from kiassist_utils.tool_catalog import LOAD_TOOLS_NAME, build_tool_list

kiassist_utils.KiAssistAPI  # noqa: B018 - trigger lazy import
_main = sys.modules["kiassist_utils.main"]

PATH = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}
TOOLS = [{"name": name, "description": name, "inputSchema": PATH} for name in ("schematic_open", "pcb_open")]
PROMPT = "You are KiAssist." + "\n\nBe exact." * 60
PICTURE = AIImage(b"png")


class Program:
    """One of the stand-ins, installed for a test."""

    def __init__(self, provider_id: str, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.id, self.agent = provider_id, AGENTS[provider_id]
        self._log, self._patch = folder / "log", monkeypatch
        name, script = self.agent.program.command, Path(__file__).with_name("fake_agents.py")
        if sys.platform == "win32":
            path = folder / f"{name}.cmd"
            path.write_text(f'@"{sys.executable}" "{script}" {name} %*\n')
        else:
            path = folder / name
            path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" {name} "$@"\n')
            path.chmod(0o755)
        monkeypatch.setenv(self.agent.program.variable, str(path))
        monkeypatch.setenv("FAKE_AGENT_LOG", str(self._log))

    def state(self, state: str) -> None:
        self._patch.setenv("FAKE_AGENT_STATE", state)

    def got(self, what: str) -> list:
        """Return everything of this kind that the program was sent."""
        lines = self._log.read_text(encoding="utf-8").splitlines() if self._log.exists() else []
        return [value for kind, value in map(json.loads, lines) if kind == what]


@pytest.fixture(params=list(AGENTS))
def program(request, tmp_path, monkeypatch):
    return Program(request.param, tmp_path, monkeypatch)


@pytest.fixture
def claude(tmp_path, monkeypatch):
    return Program("claude-code", tmp_path, monkeypatch)


@pytest.fixture
def codex_program(tmp_path, monkeypatch):
    return Program("codex", tmp_path, monkeypatch)


@pytest.fixture
def provider(program):
    provider = program.agent.provider("default")
    yield provider
    provider.close()


@pytest.fixture
def api():
    app = _main.KiAssistAPI()
    yield app
    app.shutdown()


def ask(provider, messages, tools=TOOLS, system=PROMPT):
    """Stream one reply, add it to *messages* and return it."""
    async def run():
        reply = SimpleNamespace(text="", thinking="", calls=[], usage={}, stop="", begun=[])
        async for chunk in provider.chat_stream(messages, tools=tools, system_prompt=system):
            reply.begun += [chunk.calling] if chunk.calling else []
            reply.text += chunk.text
            reply.thinking += chunk.thinking
            if chunk.is_final:
                reply.calls, reply.usage, reply.stop = chunk.tool_calls, chunk.usage, chunk.stop_reason
        return reply

    reply = asyncio.run(run())
    messages.append(AIMessage("assistant", reply.text, tool_calls=reply.calls))
    return reply


def results(calls, *texts, **last):
    answers = [AIToolResult(call.id, text) for call, text in zip(calls, texts)]
    for name, value in last.items():
        setattr(answers[-1], name, value)
    return AIMessage("tool", tool_results=answers)


def ended(session) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if session._process._process.poll() is not None:
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------- the web


def test_claude_code_searches_in_a_chat_of_its_own(claude):
    answer = claude.agent.provider("sonnet", effort="max").search_web("minimum on-time of TPS62933")
    assert (answer.text, answer.sources) == ("70 ns.", [{"title": "TPS62933 datasheet", "url": "https://www.ti.com/x"}])
    assert answer.usage == {"input_tokens": 4, "output_tokens": 9}
    options = claude.got("start")[0]["options"]
    assert (options["tools"], options["allowedTools"], options["model"]) == ("WebSearch", "WebSearch", "sonnet")


@pytest.mark.parametrize("state, message", [("signed out", "claude auth login"), ("old", "claude update")])
def test_claude_code_says_why_it_cannot_search(claude, state, message):
    claude.state(state)
    with pytest.raises(AIProviderError, match=message):
        claude.agent.provider("default").search_web("q")


def test_codex_has_no_search(codex_program):
    assert codex_program.agent.provider("default").search_web("q") is None


# ------------------------------------------------------------- a chat


def test_a_reply_waits_for_its_tools(program, provider):
    messages = [AIMessage("user", "tools")]
    first = ask(provider, messages)
    assert (first.text, first.thinking) == ("I look at them.", "Both files.")
    assert [(call.name, call.arguments) for call in first.calls] == [
        ("schematic_open", {"path": "a.kicad_sch"}), ("pcb_open", {"path": "b.kicad_pcb"}),
    ]
    if program.id == "claude-code":  # Codex only says it when the call is complete
        assert first.begun == ["schematic_open", "pcb_open"]
    messages.append(results(first.calls, "10k", "22k"))
    second = ask(provider, messages)
    assert (second.text, second.calls) == ("Reply: 10k and 22k", [])
    assert second.usage == {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 90, **(
        {"cache_write_tokens": 7} if program.id == "claude-code" else {}
    )}
    assert provider.get_context_window() == (1_000_000 if program.id == "claude-code" else 400_000)

    messages.append(AIMessage("user", "thanks"))
    assert ask(provider, messages).text == "Reply: thanks"
    # One program for all of it, which was told each thing once.
    assert len(program.got("start")) == 1 and len(program.got("user")) == 2
    assert program.got("tools") == [["schematic_open", "pcb_open"]]


def test_the_name_of_a_net_is_no_command(program, provider):
    ask(provider, [AIMessage("user", "/POWER/EN has no driver")])
    text = str(program.got("user")[0])
    assert "/POWER/EN has no driver" in text and ("The user wrote:" in text) == (program.id == "claude-code")


def test_the_user_can_write_while_tools_run(program, provider):
    messages = [AIMessage("user", "tools")]
    calls = ask(provider, messages).calls
    messages += [results(calls, "10k", "22k", images=[PICTURE], is_error=True),
                 AIMessage("user", "Only the board.", images=[PICTURE])]
    assert ask(provider, messages).text.startswith("Reply: 10k and 22k\n\n[KiAssist ")
    first, last = program.got("results")[0]
    if program.id == "claude-code":
        assert (first["isError"], last["isError"]) == (False, True)
        parts, instructions = last["content"], program.got("start")[0]["files"]["system-prompt-file"]
        assert parts[1:] == [{"type": "image", "data": PICTURE.base64, "mimeType": "image/png"}] * 2
    else:
        assert (first["success"], last["success"]) == (True, False)
        parts, instructions = last["contentItems"], program.got("thread")[0]["baseInstructions"]
        assert parts[1:] == [{"type": "inputImage", "imageUrl": PICTURE.data_url}] * 2
    result, _, mark, message = parts[0]["text"].split("\n")
    assert (result, message) == ("22k", "Only the board.")
    assert mark in instructions  # so that no file can pretend to be the user


def test_a_tool_that_is_not_offered_any_more_is_refused(program, provider):
    messages = [AIMessage("user", "hello")]
    ask(provider, messages)
    messages.append(AIMessage("user", "tools"))
    reply = ask(provider, messages, tools=TOOLS[:1])
    assert [call.name for call in reply.calls] == ["schematic_open"]
    messages.append(results(reply.calls, "10k"))
    assert "pcb_open cannot be used" in ask(provider, messages).text


def test_changed_instructions_reach_a_chat_that_runs(program, provider):
    messages = [AIMessage("user", "hello")]
    ask(provider, messages, system=f"{PROMPT}\n\nNo editor is open.")
    messages.append(AIMessage("user", "again"))
    assert ask(provider, messages, system=f"{PROMPT}\n\nThe board is open.").text == "Reply: again"
    assert len(program.got("start")) == 1
    text = json.dumps(program.got("user")[1])
    assert "The board is open." in text and "No editor is open." in text and "Be exact" not in text


def test_a_changed_history_starts_a_new_chat(program, provider):
    messages = [AIMessage("user", "tools", images=[PICTURE])]
    messages.append(results(ask(provider, messages).calls, "10k", "22k"))
    ask(provider, messages)
    messages[0].content = "tools, please"
    messages.append(AIMessage("user", "and now?"))
    assert ask(provider, messages).text == "Reply: and now?"
    assert len(program.got("start")) == 2
    if program.id == "claude-code":
        content = program.got("user")[-1]
        assert content[0]["type"] == "image"
        for part in ("USER: tools, please", "TOOL CALL pcb_open", "TOOL RESULT: 22k", "ASSISTANT: Reply: 10k and 22k"):
            assert part in content[1]["text"]
    else:
        assert [item["type"] for item in program.got("history")[0]] == [
            "message", "message", "function_call", "function_call", "function_call_output", "function_call_output",
            "message",
        ]


def test_a_chat_can_go_on_at_a_tool_result(program, provider):
    """As after a restart, or when earlier messages were summarised in between."""
    messages = [AIMessage("user", "tools")]
    messages.append(results(ask(provider, messages).calls, "10k", "22k"))
    provider.close()
    assert ask(provider, messages).text.startswith("Reply: ")
    assert len(program.got("start")) == 2


def test_other_requests_leave_a_waiting_chat_alone(program, provider):
    messages = [AIMessage("user", "tools")]
    calls = ask(provider, messages).calls
    assert provider.chat([AIMessage("system", "x"), AIMessage("user", "Summarise")]).content == "Reply: Summarise"
    other = [AIMessage("user", "another chat")]
    ask(provider, other)
    messages.append(results(calls, "10k", "22k"))
    assert ask(provider, messages).text == "Reply: 10k and 22k"
    assert len(program.got("start")) == 3 and len(provider._sessions) == 2


def test_only_a_few_programs_are_kept(program, provider, monkeypatch):
    monkeypatch.setattr(agent_cli, "_MAX_SESSIONS", 1)
    ask(provider, [AIMessage("user", "one")])
    [first] = provider._sessions
    ask(provider, [AIMessage("user", "two")])
    assert ended(first) and len(provider._sessions) == 1


def test_a_forgotten_chat_ends(program, provider, monkeypatch):
    monkeypatch.setattr(agent_cli, "_IDLE_SECONDS", 0.05)
    messages = [AIMessage("user", "one")]
    ask(provider, messages)
    deadline = time.monotonic() + 10
    while provider._sessions and time.monotonic() < deadline:
        time.sleep(0.02)
    assert provider._sessions == []
    messages.append(AIMessage("user", "two"))
    assert ask(provider, messages).text == "Reply: two"


def test_stopping_ends_the_program(program, provider):
    sessions = []
    new = provider._new_session
    provider._new_session = lambda *args: sessions.append(new(*args)) or sessions[-1]

    async def run():
        stream = provider.chat_stream([AIMessage("user", "slow")], tools=TOOLS, system_prompt=PROMPT)
        text = ""
        while text != "Just a moment":
            text += (await stream.__anext__()).text
        waiting = asyncio.ensure_future(stream.__anext__())  # as main does while nothing comes
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    asyncio.run(run())
    assert ended(sessions[0]) and provider._sessions == []


def test_a_program_ends_with_its_provider(program):
    provider = program.agent.provider("default")
    ask(provider, [AIMessage("user", "one")])
    process = provider._sessions[0]._process._process
    folder = Path(provider._sessions[0]._process.stop.peek()[2][2])
    assert folder.is_dir()
    del provider
    process.wait(10)
    deadline = time.monotonic() + 10
    while folder.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not folder.exists()


def test_a_folder_that_is_still_in_use_is_deleted_later(tmp_path, monkeypatch):
    """As on Windows, until the last process in it has ended."""
    folder, delete, tries = tmp_path / "chat", agent_cli.shutil.rmtree, []

    def rmtree(path, ignore_errors):
        tries.append(path)
        if len(tries) == 3:
            delete(path, ignore_errors=ignore_errors)

    folder.mkdir()
    monkeypatch.setattr(agent_cli.shutil, "rmtree", rmtree)
    agent_cli._delete(str(folder))
    assert len(tries) == 3 and not folder.exists()


def test_a_program_ends_with_kiassist(program, api):
    """Also one that is in the middle of a reply that nobody reads any more."""
    provider = program.agent.provider("default")
    reply = provider._open([AIMessage("user", "slow")], TOOLS, PROMPT)[1]
    assert next(reply).text
    [process] = [process for process in agent_cli.JsonProcess._running if process.alive]
    api.shutdown()
    process._process.wait(10)


# ------------------------------------------------------- what is asked


def test_claude_code_gets_nothing_but_kiassist(claude, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    provider = claude.agent.provider("opus", effort="high")
    ask(provider, [AIMessage("user", "hello")])
    provider.close()
    [start] = claude.got("start")
    options = start["options"]
    assert (options["model"], options["effort"], options["tools"]) == ("opus", "high", "")
    assert {"safe-mode", "strict-mcp-config", "no-session-persistence"} <= set(options)
    assert options["allowedTools"] == "mcp__kiassist"
    assert start["files"]["system-prompt-file"].startswith("You are KiAssist.")
    assert not start["nested"]


def test_claude_code_passes_on_all_of_what_a_tool_does(claude):
    """It cuts long descriptions, and the model then guesses which changes there are."""
    provider = claude.agent.provider("sonnet")
    ask(provider, [AIMessage("user", "hello")])
    provider.close()
    [start] = claude.got("start")
    schemas = build_tool_list([
        {"name": tool.name, "description": tool.description or "", "inputSchema": tool.inputSchema} for tool in asyncio.run(mcp.list_tools())
    ])
    longest = max(len(schema["description"]) for schema in schemas)
    assert 4096 < longest < start["description_length"]



def test_codex_gets_nothing_but_kiassist(codex_program):
    provider = codex_program.agent.provider("gpt-6", effort="high")
    ask(provider, [AIMessage("user", "hello", images=[PICTURE])])
    provider.close()
    [thread] = codex_program.got("thread")
    assert thread["isolatedDynamicTools"] and thread["ephemeral"] and thread["environments"] == []
    assert (thread["model"], thread["sandbox"], thread["approvalPolicy"]) == ("gpt-6", "read-only", "never")
    [turn] = codex_program.got("user")
    assert turn["effort"] == "high" and turn["input"][0] == {"type": "image", "url": PICTURE.data_url}


def test_codex_uses_the_default_for_an_effort_the_model_lacks(codex_program):
    codex_program.agent.provider("default", effort="max").chat([AIMessage("user", "hello")])
    assert "effort" not in codex_program.got("user")[0]
    assert "model" not in codex_program.got("thread")[0]


# ------------------------------------------------------------- problems


@pytest.mark.parametrize("state, asked, says", [
    ("signed out", "hello", "not signed in. Run `{sign_in}`"),
    ("old", "hello", "KiAssist needs .* of {name}. Run `{update}`"),
    ("", "limit", "{name}: .*3pm"),
])
def test_problems_are_explained(program, provider, state, asked, says):
    program.state(state)
    known = program.agent.program
    with pytest.raises(AIProviderError, match=says.format(name=known.name, sign_in=known.sign_in, update=known.update)):
        ask(provider, [AIMessage("user", asked)])
    assert provider._sessions == []


def test_the_end_of_a_limit_is_known(provider):
    """So the chat can offer to go on then."""
    with pytest.raises(AIProviderError) as caught:
        ask(provider, [AIMessage("user", "limit")])
    assert caught.value.resets_at == 2_000_000_000


def test_missing_program_is_explained(provider, program, monkeypatch):
    monkeypatch.setenv(program.agent.program.variable, "/nowhere")
    with pytest.raises(AIProviderError, match="is not installed on this computer. Get it at https://"):
        ask(provider, [AIMessage("user", "hello")])
    assert not program.agent.look().installed


def test_program_is_found_outside_the_path(tmp_path, monkeypatch):
    """An app that is started with the mouse has a short PATH."""
    known = claude_code.CLAUDE_CODE
    monkeypatch.delenv(known.variable)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(agent_cli, "_usual_folders", lambda: [str(tmp_path)])
    assert known.find() is None
    file = tmp_path / ("claude.exe" if sys.platform == "win32" else "claude")
    file.write_text("")
    file.chmod(0o755)
    assert known.find() == str(file)
    assert str(tmp_path) in known.environment(str(file), {})["PATH"]


# --------------------------------------------------------------- status


def test_status(program):
    status = program.agent.look()
    if program.id == "claude-code":
        assert (status.version, status.account) == ("2.1.352", "Claude Max subscription")
        assert status.models == [{"id": "sonnet", "name": "Claude Sonnet 5.5"}]
        assert status.efforts == ["low", "high", "max"]
    else:
        assert (status.version, status.account) == ("0.180.0", "ChatGPT Plus subscription")
        assert status.models == [{"id": "gpt-6", "name": "GPT-6"}] and status.efforts == ["low", "high"]
    assert not status.problem and not status.billed_by_use
    assert not program.got("user")  # it costs nothing

    program.state("api key")
    status = program.agent.look()
    assert "API key" in status.account and status.billed_by_use

    program.state("signed out")
    assert "not signed in" in program.agent.look().problem


def test_status_says_that_codex_is_too_old(codex_program):
    codex_program.state("old")
    assert "version 0.179.0 or later" in codex.status().problem


def test_statuses_do_not_keep_the_window_waiting(program):
    changes = []
    statuses = AgentStatuses(changed=lambda: changes.append(1))
    assert statuses.last(program.id).problem.startswith("Checking ")
    deadline = time.monotonic() + 10
    while not changes and time.monotonic() < deadline:
        time.sleep(0.02)
    assert statuses.last(program.id).account and len(changes) == 1
    program.state("signed out")
    assert not statuses.now(program.id).problem  # still fresh
    assert statuses.now(program.id, again=True).problem and len(changes) == 2


# ----------------------------------------------------------- in KiAssist


def _info(app, provider_id):
    return next(entry for entry in app.get_providers()["providers"] if entry["id"] == provider_id)


def test_settings_show_the_account(api, program):
    assert api.fetch_provider_models(program.id)["success"]
    info = _info(api, program.id)
    assert info["ready"] and info["has_key"] and "subscription" in info["agent"]["account"]
    assert info["agent"]["sign_in"] == program.agent.program.sign_in
    names = [model["name"] for model in info["models"]]
    assert names == (["Claude Sonnet 5.5"] if program.id == "claude-code" else ["Codex default", "GPT-6"])
    assert api.check_api_key(program.id) and api.get_api_key(program.id) is None

    program.state("signed out")
    assert "not signed in" in api.fetch_provider_models(program.id)["error"]
    info = _info(api, program.id)
    assert not info["ready"] and "not signed in" in info["not_ready_reason"]


def test_choosing_it(api, program):
    default = _info(api, program.id)["default_model"]
    chosen = api.set_provider(program.id, default)
    assert chosen == {"success": True, "provider": program.id, "model": default}
    assert isinstance(api.current_provider, program.agent.provider)
    # A model from the list of an earlier session, before the list is there again.
    later = {"claude-code": "claude-opus-5", "codex": "gpt-6-sol"}[program.id]
    assert api.set_secondary_model(program.id, later)["model"] == later
    assert later in [model["id"] for model in _info(api, program.id)["models"]]

    assert api.set_effort(program.id, "high")["success"]
    assert _info(api, program.id)["effort"] == "high" and _info(api, "claude")["effort"] == ""
    assert api._get_or_create_provider()._effort == "high"
    assert not api.set_effort("gemini", "high")["success"]

    program.state("signed out")
    api._agents._known.clear()
    assert "not signed in" in api.set_provider(program.id, default)["warning"]


def test_it_is_not_chosen_by_itself(api, program):
    assert api.fetch_provider_models(program.id)["success"]
    api._pick_default_provider()
    assert api.current_provider_name not in AGENTS


def test_a_message_with_tools(api, program, monkeypatch):
    ran = []

    async def run_tool(name, arguments, *rest):
        ran.append(name)
        return f"{name} is fine", False

    monkeypatch.setattr(api, "_execute_mcp_tool", run_tool)
    schemas = [*TOOLS, {"name": "kicad_erc", "description": "Check", "inputSchema": PATH, "deferred": True},
               {"name": LOAD_TOOLS_NAME, "description": "More", "inputSchema": PATH}]
    monkeypatch.setattr(api, "_get_tool_list", lambda: schemas)
    api.set_provider(program.id, "sonnet" if program.id == "claude-code" else "default")
    started = api.start_stream_message("tools")
    assert started["success"], started
    api._run.thread.join(30)
    assert api._run.error is None or api._run.error == ""
    assert sorted(ran) == ["pcb_open", "schematic_open"]  # at the same time
    assert "schematic_open is fine" in api._run.text and "pcb_open is fine" in api._run.text
    # Every tool at once, as they cannot be added later.
    assert program.got("tools") == [["schematic_open", "pcb_open", "kicad_erc"]]
    assert _main._TOOLS_ARE_LOADED in api.get_last_llm_context()["system_prompt"]

    before = len(program.got("start"))
    api.start_stream_message("thanks")
    api._run.thread.join(30)
    # The history that KiAssist saved is the one that the program has.
    assert api._run.text == "Reply: thanks" and len(program.got("start")) == before
