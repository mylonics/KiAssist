"""Tests for config_store, history ids/truncation and prompt path lookup."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

from kiassist_utils.ai.base import AIMessage, AIToolCall, AIToolResult
from kiassist_utils.config_store import config_path, kiassist_home, load_config, project_store, update_config
from kiassist_utils.context.history import ConversationStore


class TestConfigStore:
    def test_home_follows_env(self, _isolated_kiassist_home):
        assert kiassist_home() == _isolated_kiassist_home
        assert config_path() == _isolated_kiassist_home / "config.json"

    def test_update_merges_and_persists(self):
        update_config({"a": 1})
        update_config({"b": 2})
        assert load_config() == {"a": 1, "b": 2}

    def test_concurrent_writers_lose_nothing(self):
        def writer(i: int) -> None:
            for j in range(20):
                update_config({f"k{i}_{j}": j})

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(load_config()) == 8 * 20
        json.loads(config_path().read_text(encoding="utf-8"))  # valid JSON

    def test_corrupt_file_reads_as_empty(self):
        config_path().parent.mkdir(parents=True, exist_ok=True)
        config_path().write_text("{not json", encoding="utf-8")
        assert load_config() == {}
        update_config({"x": 1})  # recovers
        assert load_config() == {"x": 1}


class TestHistoryIdsAndTruncation:
    def test_append_returns_id_and_meta_roundtrips(self, tmp_path):
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        eid = store.append(sid, AIMessage(role="assistant", content="hi"), meta={"thinking": "t"})
        (entry,) = store.load_session_entries(sid)
        assert entry["id"] == eid
        assert entry["meta"] == {"thinking": "t"}

    def test_truncate_from_removes_entry_and_everything_after(self, tmp_path):
        store = ConversationStore(tmp_path)
        sid, other = store.new_session(), store.new_session()
        ids = [store.append(sid, AIMessage(role="user", content=f"m{i}")) for i in range(4)]
        store.append(other, AIMessage(role="user", content="keep me"))
        assert store.truncate_from(sid, ids[1]) == 3
        assert [m.content for m in store.load_session(sid)] == ["m0"]
        assert [m.content for m in store.load_session(other)] == ["keep me"]

    def test_truncate_supports_legacy_entries_without_ids(self, tmp_path):
        store = ConversationStore(tmp_path)
        store._ensure_store_dir()
        lines = [
            {"session_id": "s", "role": "user", "content": "a"},
            {"session_id": "s", "role": "assistant", "content": "b"},
            {"session_id": "s", "role": "user", "content": "c"},
        ]
        store.history_path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        entries = store.load_session_entries("s")
        assert [e["id"] for e in entries] == ["legacy-0", "legacy-1", "legacy-2"]
        store.truncate_from("s", "legacy-1")
        assert [m.content for m in store.load_session("s")] == ["a"]

    def test_project_store_dir_gets_gitignore(self, tmp_path):
        store = ConversationStore(tmp_path)
        store.append(store.new_session(), AIMessage(role="user", content="x"))
        assert (tmp_path / ".kiassist" / ".gitignore").is_file()

    def test_global_store_lives_in_kiassist_home(self, _isolated_kiassist_home):
        store = ConversationStore.global_store()
        assert store.history_path == _isolated_kiassist_home / "history.jsonl"

    def test_list_sessions_has_title(self, tmp_path):
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="Route the USB pair"))
        assert store.list_sessions()[0]["title"] == "Route the USB pair"

    def test_list_sessions_shows_what_was_typed(self, tmp_path):
        store = ConversationStore(tmp_path)
        sid = store.new_session()
        store.append(sid, AIMessage(role="user", content="Explain this\n\nSelected: C11"), meta={"display_text": "Explain this"})
        store.append(sid, AIMessage(role="assistant", content="A capacitor."))
        store.append(sid, AIMessage(role="user", content="Thanks"))
        [session] = store.list_sessions()
        assert (session["title"], session["question_count"], session["message_count"]) == ("Explain this", 2, 3)


class TestPromptPaths:
    def test_frozen_bundle_layout(self, tmp_path, monkeypatch):
        from kiassist_utils.context import prompts

        agents = tmp_path / "dist" / "agents"
        agents.mkdir(parents=True)
        (agents / "kicad-assistant.md").write_text("# base", encoding="utf-8")
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        monkeypatch.setattr(prompts, "_THIS_FILE", tmp_path / "x" / "y" / "prompts.py")
        assert prompts.find_agents_dir() == agents
        assert prompts._find_default_base_prompt() == agents / "kicad-assistant.md"

    def test_env_override(self, tmp_path, monkeypatch):
        from kiassist_utils.context import prompts

        (tmp_path / "kicad-assistant.md").write_text("# base", encoding="utf-8")
        monkeypatch.setenv("KIASSIST_AGENTS_DIR", str(tmp_path))
        assert prompts.find_agents_dir() == tmp_path

    def test_source_checkout_finds_public_agents(self):
        from kiassist_utils.context import prompts

        found = prompts.find_agents_dir()
        assert found is not None and (found / "kicad-assistant.md").is_file()


def _pair(cid: str):
    return [
        AIMessage(role="assistant", tool_calls=[AIToolCall(id=cid, name="t", arguments={})]),
        AIMessage(role="tool", tool_results=[AIToolResult(tool_call_id=cid, content="r")]),
    ]


class TestSanitizeToolPairs:
    def test_drops_orphans_keeps_text(self):
        from kiassist_utils.context.history import whole_tool_calls

        msgs = [
            AIMessage(role="user", content="hi"),
            # tool call whose results were trimmed away
            AIMessage(role="assistant", content="checking", tool_calls=[AIToolCall(id="a", name="t", arguments={})]),
            AIMessage(role="user", content="and?"),
            # orphaned results
            AIMessage(role="tool", tool_results=[AIToolResult(tool_call_id="zz", content="x")]),
            *_pair("ok"),
        ]
        out = whole_tool_calls(msgs)
        roles = [(m.role, bool(m.tool_calls), bool(m.tool_results)) for m in out]
        assert roles == [
            ("user", False, False),
            ("assistant", False, False),   # text kept, dangling call removed
            ("user", False, False),
            ("assistant", True, False),
            ("tool", False, True),
        ]
        assert out[1].content == "checking"

    def test_partial_results_keep_only_matched_calls(self):
        from kiassist_utils.context.history import whole_tool_calls

        msgs = [
            AIMessage(role="assistant", tool_calls=[
                AIToolCall(id="a", name="t", arguments={}),
                AIToolCall(id="b", name="t", arguments={}),
            ]),
            AIMessage(role="tool", tool_results=[AIToolResult(tool_call_id="b", content="r")]),
        ]
        out = whole_tool_calls(msgs)
        assert [tc.id for tc in out[0].tool_calls] == ["b"]
        assert [tr.tool_call_id for tr in out[1].tool_results] == ["b"]


def test_what_a_project_shares(tmp_path):
    """Chats stay out of the user's version control, decisions about the design do not."""
    folder = project_store(tmp_path)
    for name in ("history.jsonl", "review.json", "images/a.png", "skills/ours/SKILL.md", "skills/ours/more.md", "blocks/ldo.json"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")
    git = ["git", "-c", "init.defaultBranch=main", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    shown = subprocess.run([*git, "ls-files", "-o", "--exclude-standard"], check=True, capture_output=True, text=True)
    assert set(shown.stdout.split()) == {
        ".kiassist/.gitignore", ".kiassist/review.json", ".kiassist/skills/ours/SKILL.md",
        ".kiassist/skills/ours/more.md", ".kiassist/blocks/ldo.json",
    }


def test_an_own_gitignore_is_kept(tmp_path):
    (tmp_path / ".kiassist").mkdir()
    (tmp_path / ".kiassist" / ".gitignore").write_text("# mine\n")
    project_store(tmp_path)
    assert (tmp_path / ".kiassist" / ".gitignore").read_text() == "# mine\n"
