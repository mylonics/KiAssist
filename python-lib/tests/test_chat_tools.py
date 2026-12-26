"""Tool calls in the chat loop: approval, limits, Stop, paging and refresh."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from kiassist_utils import main as _main, tool_texts
from kiassist_utils.ai.base import AIChunk, AIMessage, AIToolCall, WebAnswer
from kiassist_utils.tool_policy import RULES, side_by_side
from tests.test_chat_streaming import _Provider, _store, _use, _wait_done, api  # noqa: F401


class _Scripted(_Provider):
    """Fake model that plays a list of tool-call rounds, then says "done"."""

    def __init__(self, *rounds: List[AIToolCall], usage: Dict[str, int] | None = None) -> None:
        super().__init__()
        self.rounds = list(rounds)
        self.usage = usage or {"input_tokens": 10}
        self.seen: List[List[AIMessage]] = []
        self.tool_lists: List[List[str]] = []

    @property
    def tools(self) -> List[str]:
        """The tools of the last request."""
        return self.tool_lists[-1]

    def supports_tool_calling(self):
        return True

    async def chat_stream(self, messages, tools=None, system_prompt=None):
        self.seen.append(list(messages))
        self.tool_lists.append([t["name"] for t in tools or []])
        if self.rounds:
            yield AIChunk(is_final=True, tool_calls=self.rounds.pop(0), usage=self.usage)
        else:
            yield AIChunk(text="done")
            yield AIChunk(is_final=True, usage=self.usage)

    def results(self) -> List[Any]:
        return [r for m in self.seen[-1] if m.role == "tool" for r in m.tool_results]


@pytest.fixture
def ran(api, monkeypatch) -> List[str]:  # noqa: F811
    """Replace the tools with a recorder that always succeeds."""
    calls: List[str] = []

    async def execute(name: str, arguments: dict):
        calls.append(name)
        return json.dumps({"status": "ok", "data": {"ran": name}}), False

    monkeypatch.setattr(api, "_execute_mcp_tool", execute)
    return calls


@pytest.fixture
def elsewhere(tmp_path_factory) -> Path:
    """A folder outside the project.  "/elsewhere" would not be a full path on Windows."""
    return tmp_path_factory.mktemp("elsewhere")


def _call(name: str, call_id: str = "c1", /, **arguments: Any) -> AIToolCall:
    return AIToolCall(call_id, name, arguments)


def _add(api, call_id: str = "c1") -> AIToolCall:  # noqa: F811
    path = str(Path(api._current_project_path) / "a.kicad_sym")
    return _call("symbol_lib_create_symbol", call_id, path=path, name="LM358")


def _remove(api, call_id: str = "c2") -> AIToolCall:  # noqa: F811
    path = str(Path(api._current_project_path) / "a.kicad_sym")
    return _call("symbol_lib_delete_symbol", call_id, path=path, name="LM358")


def _wait_for(condition: Callable[[], Any], timeout: float = 5.0) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if value := condition():
            return value
        time.sleep(0.01)
    raise AssertionError("condition not met")


def _shown(api, stream_id: str) -> Dict[str, Any]:  # noqa: F811
    assert api._run.stream_id == stream_id
    return api._run.snapshot()


def _approval(api, stream_id: str) -> Dict[str, Any]:  # noqa: F811
    return _wait_for(lambda: _shown(api, stream_id)["approval"])


class TestApproval:
    def test_reads_run_without_asking(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("schematic_open", path="/elsewhere/a.kicad_sch")])
        _use(api, monkeypatch, model)
        poll = _wait_done(api, api.start_stream_message("open it")["stream_id"])
        assert ran == ["schematic_open"] and poll["text"].strip() == "done"

    def test_a_file_outside_the_project_is_only_read_after_a_yes(self, api, monkeypatch, ran, tmp_path):  # noqa: F811
        project, private = tmp_path / "project", tmp_path / "tax.pdf"
        project.mkdir()
        (project / "board.kicad_pro").write_text("{}")
        for file in (project / "LM358.pdf", private):
            file.write_bytes(b"%PDF-")
        api.set_project_path(str(project))
        read = lambda file: _call("datasheet_read", source=str(file), question="supply")  # noqa: E731
        _use(api, monkeypatch, _Scripted([read(project / "LM358.pdf")], [read(private)], [read(private)]))
        stream = api.start_stream_message("read them")["stream_id"]
        approval = _approval(api, stream)
        assert ran == ["datasheet_read"] and approval["can_allow_edits"] is False
        assert approval["changes"][0]["summary"] == f"Read {private.resolve()}, which is not in the project"
        api.respond_to_approval(stream, approval["id"], "allow")
        _wait_done(api, stream)
        assert ran == ["datasheet_read"] * 3  # asked once for a file

    def test_a_datasheet_from_an_unknown_site_is_only_loaded_after_a_yes(self, api, monkeypatch, ran):  # noqa: F811
        address = "https://files.example/LM358.pdf"
        read = lambda source, **more: _call("datasheet_read", source=source, **more)  # noqa: E731
        _use(api, monkeypatch, _Scripted(
            [read("https://www.ti.com/lit/ds/symlink/lm358.pdf", unknown_site=True)], [read(address)],  # the tool refuses
            [read(address, unknown_site=True)], [read(address, unknown_site=True)],
            [read(address.replace("LM358", "other"), unknown_site=True)],
        ))
        stream = api.start_stream_message("read it")["stream_id"]
        approval = _approval(api, stream)
        assert ran == ["datasheet_read"] * 2 and approval["can_allow_edits"] is False
        [change] = approval["changes"]
        assert change["access"] == "read" and address in change["summary"] and "from files.example" in change["summary"]
        api.respond_to_approval(stream, approval["id"], "allow")
        other = _wait_for(lambda: (now := _shown(api, stream)["approval"]) and now["id"] != approval["id"] and now)
        assert len(ran) == 4 and "other.pdf" in other["changes"][0]["summary"]
        api.respond_to_approval(stream, other["id"], "deny")
        _wait_done(api, stream)
        assert len(ran) == 4

    def test_change_waits_for_the_answer(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_add(api)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("add it")["stream_id"]
        approval = _approval(api, stream)
        assert ran == []
        assert approval["changes"][0]["summary"] == "Create the symbol LM358"
        assert approval["changes"][0]["access"] == "write"
        assert approval["can_allow_edits"] is True
        assert api.respond_to_approval(stream, approval["id"], "allow")["success"]
        poll = _wait_done(api, stream)
        assert ran == ["symbol_lib_create_symbol"]
        assert poll["approval"] is None and api.window_state()["edits_allowed"] is False

    def test_one_question_covers_a_whole_round(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_add(api, "c1"), _add(api, "c2"), _remove(api, "c3")])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        approval = _approval(api, stream)
        assert [c["access"] for c in approval["changes"]] == ["write", "write", "delete"]
        api.respond_to_approval(stream, approval["id"], "allow")
        _wait_done(api, stream)
        assert len(ran) == 3

    def test_denied_change_is_not_made_and_the_model_is_told(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_add(api)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("add it")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "deny")
        _wait_done(api, stream)
        assert ran == []
        (result,) = model.results()
        assert result.is_error and "declined" in result.content
        assert tool_texts.outcome("kicad_place", result.content, True) == "You declined"

    def test_allowing_edits_covers_later_edits_but_never_deletes(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_add(api)], [_add(api)], [_remove(api)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "allow_edits")
        approval = _wait_for(
            lambda: (a := _shown(api, stream)["approval"]) and a["changes"][0]["access"] == "delete" and a
        )
        assert ran == ["symbol_lib_create_symbol"] * 2
        assert approval["can_allow_edits"] is False
        api.respond_to_approval(stream, approval["id"], "allow")
        _wait_done(api, stream)
        assert api.window_state()["edits_allowed"] is True
        # Another chat starts without the permission.
        api.new_chat_session()
        _use(api, monkeypatch, _Scripted([_add(api)]))
        second = api.start_stream_message("again")["stream_id"]
        assert _approval(api, second)
        api.cancel_stream(second)
        _wait_done(api, second)

    def test_old_answer_does_not_approve_a_new_question(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_add(api)], [_remove(api)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        first = _approval(api, stream)["id"]
        api.respond_to_approval(stream, first, "allow")
        _wait_for(lambda: (a := _shown(api, stream)["approval"]) and a["id"] != first)
        assert api.respond_to_approval(stream, first, "allow")["success"] is False
        assert ran == ["symbol_lib_create_symbol"]
        api.cancel_stream(stream)
        _wait_done(api, stream)
        assert ran == ["symbol_lib_create_symbol"]

    def test_change_outside_the_project_is_refused_without_asking(self, api, monkeypatch, ran, elsewhere):  # noqa: F811
        model = _Scripted([_call("symbol_lib_create_symbol", path=str(elsewhere / "a.kicad_sym"), name="X")])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert ran == []
        assert "outside the open project" in model.results()[0].content


class TestToolLoop:
    def test_bad_arguments_go_back_to_the_model(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([AIToolCall("c1", "schematic_open", {}, parse_error="not valid JSON")])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert ran == []
        assert model.results()[0].is_error and "not valid JSON" in model.results()[0].content

    def test_reads_run_at_the_same_time(self, api, monkeypatch):  # noqa: F811
        both = threading.Barrier(2, timeout=5)

        async def execute(name, arguments):
            both.wait()  # fails unless the other one runs too
            if name == "schematic_open":
                time.sleep(0.1)  # done last, but asked for first
            return json.dumps({"status": "ok", "data": name}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        model = _Scripted([_call("schematic_open", "c1"), _call("pcb_open", "c2")])
        _use(api, monkeypatch, model)
        run = _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert run["error"] is None and run["activity"] is None
        assert [(r.tool_call_id, json.loads(r.content)["data"]) for r in model.results()] == [
            ("c1", "schematic_open"), ("c2", "pcb_open"),
        ]
        assert [step["name"] for step in run["tool_history"]] == ["schematic_open", "pcb_open"]
        assert not any(step["running"] or step["is_error"] for step in run["tool_history"])

    def test_a_change_waits_for_the_reads_before_it(self, api, monkeypatch):  # noqa: F811
        log: List[str] = []

        async def execute(name, arguments):
            log.append(f"{name} starts")
            time.sleep(0.05)
            log.append(f"{name} ends")
            return "{}", False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        api.current_session_id = _store(api).new_session()
        api.set_edits_allowed(True)
        _use(api, monkeypatch, _Scripted([_call("schematic_open", "c1"), _add(api, "c2"), _call("pcb_open", "c3")]))
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert log == [
            f"{name} {what}" for name in ("schematic_open", "symbol_lib_create_symbol", "pcb_open")
            for what in ("starts", "ends")
        ]

    def test_kicad_starts_while_the_model_still_writes_a_draft(self, api, monkeypatch, ran):  # noqa: F811
        started, go_on = [], threading.Event()
        monkeypatch.setattr(_main.kept, "prepare", lambda: started.append(True))

        class Writing(_Scripted):
            async def chat_stream(self, messages, tools=None, system_prompt=None):
                if self.rounds:
                    yield AIChunk(calling="kicad_draft")
                    while not go_on.is_set():
                        await asyncio.sleep(0.01)
                async for chunk in super().chat_stream(messages, tools, system_prompt):
                    yield chunk

        _use(api, monkeypatch, Writing([_call("kicad_draft", path="/a.kicad_sch", changes=[])]))
        stream = api.start_stream_message("go")["stream_id"]
        _wait_for(lambda: _shown(api, stream)["activity"])
        assert started == [True] and ran == []
        go_on.set()
        assert _wait_done(api, stream)["activity"] is None
        assert ran == ["kicad_draft"]

    def test_only_reads_run_side_by_side(self):
        together = {name for name in RULES if side_by_side(name)}
        assert {"schematic_run_erc", "pcb_run_drc", "schematic_get_symbol", "datasheet_read"} <= together
        assert not together & {"kicad_draft", "kicad_show", "kicad_place", "kicad_undo", "part_import"}
        assert not side_by_side("something_new")

    def test_stop_works_while_a_tool_is_blocking(self, api, monkeypatch):  # noqa: F811
        async def stuck(name, arguments):
            time.sleep(8)  # blocks its thread, like a slow parser would
            return "{}", False

        monkeypatch.setattr(api, "_execute_mcp_tool", stuck)
        model = _Scripted([_call("schematic_open", path="/a.kicad_sch")])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        _wait_for(lambda: _shown(api, stream)["activity_ms"] > 50)
        started = time.time()
        api.cancel_stream(stream)
        assert _wait_done(api, stream)["cancelled"] is True
        assert time.time() - started < 3
        # The call is still answered, so the next request is well-formed.
        tool = [m for m in _store(api).load_session(api.current_session_id) if m.role == "tool"][0]
        assert "Stopped" in tool.tool_results[0].content

    def test_stopping_a_change_says_it_may_have_happened(self, api, monkeypatch):  # noqa: F811
        async def slow(name, arguments):
            time.sleep(4)
            return "{}", False

        monkeypatch.setattr(api, "_execute_mcp_tool", slow)
        _use(api, monkeypatch, _Scripted([_add(api)]))
        stream = api.start_stream_message("go")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "allow")
        _wait_for(lambda: _shown(api, stream)["activity_ms"] > 50)
        api.cancel_stream(stream)
        _wait_done(api, stream)
        tool = [m for m in _store(api).load_session(api.current_session_id) if m.role == "tool"][0]
        assert "may still have been completed" in tool.tool_results[0].content

    def test_large_result_can_be_read_to_the_end(self, api, monkeypatch):  # noqa: F811
        rows = [{"reference": f"R{i}", "value": "10k", "note": "x" * 40} for i in range(1_000)]

        async def execute(name, arguments):
            return json.dumps({"status": "ok", "data": {"symbols": rows}}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)

        class _Reader(_Scripted):
            """Follows the paging notes until there is nothing left."""

            def __init__(self):
                super().__init__([_call("schematic_search", path="/a.kicad_sch")])
                self.rows: List[dict] = []

            async def chat_stream(self, messages, tools=None, system_prompt=None):
                if messages[-1].role == "tool":
                    reply = json.loads(messages[-1].tool_results[0].content)
                    data = reply["data"]
                    self.rows += data["symbols"] if isinstance(data, dict) else data
                    page = reply["_pages"][0]
                    if page["next_offset"] is not None:
                        self.rounds.append([_call(
                            "tool_result_page", f"p{page['next_offset']}",
                            result_id=page["result_id"], path=page["path"], offset=page["next_offset"],
                        )])
                async for chunk in super().chat_stream(messages, tools, system_prompt):
                    yield chunk

        model = _Reader()
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("list")["stream_id"])
        assert "tool_result_page" in model.tools
        assert model.rows == rows

    def test_long_tool_loop_is_not_summarised_early(self, api, monkeypatch, ran):  # noqa: F811
        """Twenty requests of 10 % each used to look like 200 % of the window."""
        rounds = [[_call("schematic_open", f"c{i}", path="/a.kicad_sch")] for i in range(15)]
        model = _Scripted(*rounds, usage={"input_tokens": 10_000, "output_tokens": 100})
        model.chat = lambda *a, **k: pytest.fail("must not summarise")
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert model.seen[-1][0].content == "go"
        assert len(model.results()) == 15


class TestLoadingTools:
    def test_more_tools_after_asking_for_them(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("load_tools", groups=["web", "part_import"])])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        _wait_done(api, stream)
        before, after = model.tool_lists
        assert "web_search" not in before
        # At the end, so that a local model does not read the others again.
        assert after == [*before, "web_search", "web_read", "part_search", "part_lookup", "part_import", "part_draw"]
        assert ran == []

    def test_they_stay_for_the_rest_of_the_chat(self, api, monkeypatch, ran):  # noqa: F811
        _use(api, monkeypatch, _Scripted([_call("load_tools", groups=["web"])]))
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        model = _Scripted()
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("and now")["stream_id"])
        assert model.tools[-1] == "web_read"
        api.new_chat_session()
        _wait_done(api, api.start_stream_message("other chat")["stream_id"])
        assert "web_search" not in model.tools

    def test_skill_is_read(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("load_skill", name="part-import")])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("import it")["stream_id"])
        assert model.results()[0].content.startswith("# Import a part")

    def test_model_is_told_about_a_wrong_group(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("load_tools", groups=["everything"])])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert model.results()[0].is_error and "web" in model.results()[0].content

    def test_provider_that_hides_them_gets_all_at_once(self, api, monkeypatch, ran):  # noqa: F811
        model = _Scripted([_call("load_tools", groups=["web"])])
        model.hides_deferred_tools = True
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert model.tool_lists[0] == model.tool_lists[1]
        assert model.results()[0].tool_names == ["web_search", "web_read"]


class TestWebSearch:
    def _search(self, api, monkeypatch, search=None):  # noqa: F811
        model = _Scripted([_call("web_search", query=" on-time of TPS62933 ")])
        if search:
            model.search_web = search
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        [result] = model.results()
        return result

    def test_the_provider_of_the_chat_searches(self, api, monkeypatch, ran):  # noqa: F811
        asked = []
        pages = [{"title": "TPS62933", "url": f"https://www.ti.com/{number}"} for number in range(30)]
        result = self._search(api, monkeypatch, lambda query: asked.append(query) or WebAnswer("70 ns", pages))
        data = json.loads(result.content)["data"]
        assert asked == ["on-time of TPS62933"] and ran == [] and not result.is_error
        assert data["answer"] == "70 ns" and data["sources"] == pages[:10] and "instructions" in data["about_the_text"]
        assert tool_texts.outcome("web_search", result.content, False) == "10 pages"

    def test_a_search_that_did_not_work_says_so(self, api, monkeypatch, ran):  # noqa: F811
        def search(query):
            raise RuntimeError("Web search is turned off for this key.")

        result = self._search(api, monkeypatch, search)
        assert result.is_error and "turned off for this key" in result.content and ran == []

    @pytest.mark.parametrize("search", [None, lambda query: None])
    def test_a_model_without_a_search_gets_the_common_one(self, api, monkeypatch, ran, search):  # noqa: F811
        self._search(api, monkeypatch, search)
        assert ran == ["web_search"]


class _Draft:
    """A draft that was made earlier, without KiCad."""

    id, state, removes_parts, sync = "d1", "draft", False, None
    summary = "Add R7"
    #: Why the model has to look at it first.
    reasons: List[str] = []

    def __init__(self, root: Path) -> None:
        self.design = type("Design", (), {"root": root, "folder": root.parent})()
        self.sentences = ["Add R7"]

    @property
    def needs_a_look(self) -> bool:
        return bool(self.reasons)

    def reasons_to_look(self) -> List[str]:
        return self.reasons

    def to_dict(self, *, pictures: bool = False) -> Dict[str, Any]:
        return {"draft_id": self.id, "changes": self.sentences, **({"pictures": ["svg"]} if pictures else {})}


class TestPlacingDrafts:
    @pytest.fixture
    def draft(self, api, monkeypatch):  # noqa: F811
        from kiassist_utils.kicad.drafts import drafts

        made = _Draft(Path(api._current_project_path) / "a.kicad_sch")
        monkeypatch.setitem(drafts._drafts, "d1", made)
        return made

    def test_user_sees_the_draft_before_it_is_placed(self, api, monkeypatch, ran, draft):  # noqa: F811
        _use(api, monkeypatch, _Scripted([_call("kicad_place", draft_id="d1")]))
        stream = api.start_stream_message("go")["stream_id"]
        approval = _approval(api, stream)
        [change] = approval["changes"]
        assert change["summary"] == "Add R7" and change["draft"]["draft_id"] == "d1"
        assert ran == []
        # The pictures are large, so they are not sent with every poll.
        assert "pictures" not in change["draft"]
        assert api.get_draft("d1")["draft"]["pictures"] == ["svg"]
        api.respond_to_approval(stream, approval["id"], "allow")
        _wait_done(api, stream)
        assert ran == ["kicad_place"]

    def test_user_leaves_a_change_out(self, api, monkeypatch, ran, draft):  # noqa: F811
        from kiassist_utils.kicad.drafts import drafts

        smaller = _Draft(draft.design.root)
        smaller.id, smaller.sentences = "d2", ["Add C1"]
        monkeypatch.setitem(drafts._drafts, "d2", smaller)
        asked = []
        monkeypatch.setattr(drafts, "without", lambda draft_id, skip: asked.append((draft_id, skip)) or smaller)
        _use(api, monkeypatch, _Scripted([_call("kicad_place", draft_id="d1")]))
        stream = api.start_stream_message("go")["stream_id"]
        question = _approval(api, stream)["id"]
        assert api.skip_changes(stream, question, "d1", [0]) == {"success": True}
        assert asked == [("d1", [0])]
        [change] = _approval(api, stream)["changes"]
        assert change["draft"]["draft_id"] == "d2" and change["skipped"] == [0]
        assert change["all_changes"] == draft.sentences
        assert api.skip_changes(stream, "older question", "d1", [0])["success"] is False
        assert api.respond_to_approval(stream, question, "allow")["success"]
        _wait_done(api, stream)
        assert ran == ["kicad_place"] and drafts.get("d1") is smaller

    def test_removing_parts_always_asks(self, api, monkeypatch, ran, draft):  # noqa: F811
        draft.removes_parts = True
        _use(api, monkeypatch, _Scripted([_add(api)], [_call("kicad_place", draft_id="d1")]))
        stream = api.start_stream_message("go")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "allow_edits")
        approval = _wait_for(
            lambda: (a := _shown(api, stream)["approval"]) and a["changes"][0]["tool"] == "kicad_place" and a
        )
        assert approval["changes"][0]["access"] == "delete"
        api.cancel_stream(stream)
        _wait_done(api, stream)

    def test_design_outside_the_project_is_refused(self, api, monkeypatch, ran, draft, elsewhere):  # noqa: F811
        draft.design.root = elsewhere / "a.kicad_sch"
        model = _Scripted([_call("kicad_place", draft_id="d1")])
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert ran == [] and "outside the open project" in model.results()[0].content

    def test_a_draft_that_is_in_the_design_is_not_asked_for_again(self, api, monkeypatch, ran, draft):  # noqa: F811
        draft.state = "files"
        _use(api, monkeypatch, _Scripted([_call("kicad_place", draft_id="d1")]))
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert ran == ["kicad_place"]  # which says that there is nothing left to do

    @pytest.fixture
    def drafted(self, api, monkeypatch, draft) -> List[tuple]:  # noqa: F811
        """What the tools were called with.  Every draft is that of the fixture."""
        calls: List[tuple] = []

        async def execute(name: str, arguments: dict):
            calls.append((name, arguments))
            data = {"draft_id": "d1", "changes": ["Add R7"]} if name == "kicad_draft" else {"placed": True}
            return json.dumps({"status": "ok", "data": data}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        return calls

    def test_a_draft_without_problems_goes_to_the_user_at_once(self, api, monkeypatch, drafted):  # noqa: F811
        model = _Scripted([_call("kicad_draft", path="/a", changes=[], place=True)])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        approval = _approval(api, stream)
        assert approval["changes"][0]["draft"]["draft_id"] == "d1" and len(model.seen) == 1
        assert drafted == [("kicad_draft", {"path": "/a", "changes": []})]
        api.respond_to_approval(stream, approval["id"], "allow")
        run = api._run
        steps = _wait_done(api, stream)["tool_history"]
        assert [name for name, _ in drafted] == ["kicad_draft", "kicad_place"] == [step["name"] for step in steps]
        assert steps[1]["arguments"] == {"draft_id": "d1"} and run.placed == ["d1"]
        # For the model it is one call with one answer.
        [result] = model.results()
        assert len(model.seen) == 2 and result.tool_call_id == "c1"
        answer = json.loads(result.content)
        assert answer["data"]["draft_id"] == "d1" and answer["kicad_place"] == {"status": "ok", "data": {"placed": True}}

    def test_the_model_hears_why_the_user_declined_it(self, api, monkeypatch, drafted):  # noqa: F811
        model = _Scripted([_call("kicad_draft", path="/a", changes=[])])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "deny", "on the left")
        steps = _wait_done(api, stream)["tool_history"]
        assert [name for name, _ in drafted] == ["kicad_draft"]
        assert [(step["name"], step["is_error"]) for step in steps] == [("kicad_draft", False), ("kicad_place", True)]
        [result] = model.results()
        assert not result.is_error and "on the left" in json.loads(result.content)["kicad_place"]

    @pytest.mark.parametrize("why", ["a finding", "place is false", "two drafts", "edits are allowed"])
    def test_the_model_looks_at_other_drafts_first(self, api, monkeypatch, draft, drafted, why):  # noqa: F811
        """In a chat in which the user is not asked, nobody else would."""
        draft.reasons = ["new ERC findings"] if why == "a finding" else []
        calls = [_call("kicad_draft", path="/a", changes=[], **({"place": False} if why == "place is false" else {}))]
        if why == "two drafts":
            calls.append(_call("kicad_draft", "c2", path="/a", changes=[]))
        if why == "edits are allowed":
            api.current_session_id = _store(api).new_session()
            api.set_edits_allowed(True)
        model = _Scripted(calls)
        _use(api, monkeypatch, model)
        _wait_done(api, api.start_stream_message("go")["stream_id"])
        assert {name for name, _ in drafted} == {"kicad_draft"} and "place" not in drafted[0][1]
        answer = json.loads(model.results()[0].content)
        assert "kicad_place" not in answer
        # A draft that was meant for the design says first that it is not there.
        assert list(answer)[0] == ("not_placed" if why in ("a finding", "edits are allowed") else "status")
        if why == "a finding":
            assert "has not changed" in answer["not_placed"] and "because it has new ERC findings" in answer["not_placed"]

    def test_a_draft_that_was_forgotten(self, api, monkeypatch, draft, drafted):  # noqa: F811
        """Models have said "I placed the fix" about a draft that nobody had seen."""
        draft.reasons = ["something in hard_to_read"]
        model = _Scripted([_call("kicad_draft", path="/a", changes=[])])
        _use(api, monkeypatch, model)
        run = _wait_done(api, api.start_stream_message("go")["stream_id"])
        reminder = model.seen[-1][-1]
        assert len(model.seen) == 3 and reminder.role == "user" and "- d1: Add R7" in reminder.content
        assert [part["text"] for part in run["parts"] if part["type"] == "note"] == [
            "Not finished: a change is worked out, but it is not in the design"
        ]

    @pytest.mark.parametrize("decision", ["allow", "deny"])
    def test_no_reminder_of_a_draft_that_the_user_saw(self, api, monkeypatch, draft, drafted, decision):  # noqa: F811
        draft.reasons = ["warnings"]
        model = _Scripted([_call("kicad_draft", path="/a", changes=[])], [_call("kicad_place", "c2", draft_id="d1")])
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], decision)
        run = _wait_done(api, stream)
        assert not [part for part in run["parts"] if part["type"] == "note"] and len(model.seen) == 3

    def test_a_corrected_draft_replaces_the_one_before(self, api, monkeypatch, draft):  # noqa: F811
        """Only the second one went to the user, and the model has nothing to explain about the first."""
        from kiassist_utils.kicad.drafts import drafts

        draft.reasons, corrected = ["new ERC findings"], _Draft(draft.design.root)
        corrected.id = "d2"
        monkeypatch.setitem(drafts._drafts, "d2", corrected)
        made = iter(("d1", "d2"))

        async def execute(name: str, arguments: dict):
            data = {"draft_id": next(made)} if name == "kicad_draft" else {"placed": True}
            return json.dumps({"status": "ok", "data": data}), False

        monkeypatch.setattr(api, "_execute_mcp_tool", execute)
        model = _Scripted(*([_call("kicad_draft", call_id, path="/a", changes=[])] for call_id in ("c1", "c2")))
        _use(api, monkeypatch, model)
        stream = api.start_stream_message("go")["stream_id"]
        api.respond_to_approval(stream, _approval(api, stream)["id"], "allow")
        run = _wait_done(api, stream)
        assert not [part for part in run["parts"] if part["type"] == "note"] and len(model.seen) == 3

    def test_unknown_draft(self, api):  # noqa: F811
        assert api.get_draft("d99")["success"] is False
        assert "no draft" in api.undo_draft("d99")["error"]


class TestContextRefresh:
    def test_saved_request_sizes_do_not_shorten_history(self, api):  # noqa: F811
        """A reply's token count is that of its request, not of the reply."""
        from kiassist_utils.context.tokens import ContextWindowManager

        store = _store(api)
        session = store.new_session()
        for i in range(6):
            store.append(session, AIMessage(role="user", content=f"q{i}"))
            store.append(session, AIMessage(role="assistant", content=f"a{i}"), token_count=50_000)
        manager = ContextWindowManager(context_window=100_000)
        history = api._build_conversation_messages(store, session, ctx_mgr=manager)
        assert len(history) == 12
