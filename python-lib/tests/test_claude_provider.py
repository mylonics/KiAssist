"""Claude provider tests against the real SDK with a fake HTTP transport.

Requests go through the SDK's own encoding and replies through its own
stream decoding, so these tests notice when either changes shape.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest

anthropic = pytest.importorskip("anthropic")
httpx = pytest.importorskip("httpx2")  # the SDK's HTTP library

from kiassist_utils.ai import claude
from kiassist_utils.ai.base import (
    AIChunk,
    AIMessage,
    AIProviderError,
    AIToolCall,
    AIToolResult,
    parse_tool_arguments,
)
from kiassist_utils.ai.claude import ClaudeContent, ClaudeProvider

TOOL = {
    "name": "schematic_open",
    "description": "Open a schematic",
    "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
}
USAGE = {
    "input_tokens": 10, "output_tokens": 5,
    "cache_read_input_tokens": 900, "cache_creation_input_tokens": 90,
}


class FakeApi:
    """Records request bodies and answers each with the next queued reply."""

    def __init__(self, *replies: httpx.Response) -> None:
        self.replies = list(replies)
        self.requests: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.replies.pop(0)

    @property
    def body(self) -> Dict[str, Any]:
        return json.loads(self.requests[-1].content)


def _provider(api: FakeApi, model: str = "opus", **kwargs: Any) -> ClaudeProvider:
    provider = ClaudeProvider("test-key", model, **kwargs)
    transport = httpx.MockTransport(api)
    provider._client = anthropic.Anthropic(
        api_key="test-key", max_retries=0, http_client=httpx.Client(transport=transport),
    )
    provider._async_client = anthropic.AsyncAnthropic(
        api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(transport=transport),
    )
    return provider


def _message(content: List[Dict[str, Any]], stop_reason: str = "end_turn", **extra: Any) -> httpx.Response:
    return httpx.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": content, "stop_reason": stop_reason, "stop_sequence": None, "usage": USAGE, **extra,
    })


def _sse(blocks: List[tuple], stop_reason: str = "end_turn", **delta_extra: Any) -> httpx.Response:
    """Build a streamed reply from ``(content_block, [delta, ...])`` pairs."""
    events: List[Dict[str, Any]] = [{
        "type": "message_start",
        "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None, "usage": {**USAGE, "output_tokens": 0},
        },
    }]
    for index, (block, deltas) in enumerate(blocks):
        events.append({"type": "content_block_start", "index": index, "content_block": block})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    events.append({
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None, **delta_extra},
        "usage": {"output_tokens": 5},
    })
    events.append({"type": "message_stop"})
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


def _text(text: str) -> tuple:
    return {"type": "text", "text": ""}, [{"type": "text_delta", "text": text}]


def _thinking(text: str) -> tuple:
    return (
        {"type": "thinking", "thinking": "", "signature": ""},
        [{"type": "thinking_delta", "thinking": text}, {"type": "signature_delta", "signature": "sig"}],
    )


def _call(call_id: str, *json_parts: str) -> tuple:
    return (
        {"type": "tool_use", "id": call_id, "name": "schematic_open", "input": {}},
        [{"type": "input_json_delta", "partial_json": part} for part in json_parts],
    )


def _stream(provider: ClaudeProvider, messages: List[AIMessage], **kwargs: Any) -> List[AIChunk]:
    async def run() -> List[AIChunk]:
        return [chunk async for chunk in provider.chat_stream(messages, **kwargs)]
    return asyncio.run(run())


HELLO = [AIMessage(role="user", content="hello")]


class TestRequest:
    def test_current_model_request(self):
        api = FakeApi(_message([{"type": "text", "text": "hi"}]))
        _provider(api, effort="high").chat(HELLO, tools=[TOOL], system_prompt="You are KiAssist.")
        body = api.body
        assert body["model"] == "claude-opus-5-5"
        assert body["thinking"]["type"] == "adaptive"
        assert body["thinking"]["display"] == "summarized"
        assert body["output_config"] == {"effort": "high"}
        assert body["fallbacks"] == "default"
        # Settings the current models reject.
        assert not {"temperature", "top_p", "top_k", "tool_choice"} & body.keys()
        assert "budget_tokens" not in body["thinking"]
        # Every stable part of the prompt is cached.
        assert body["cache_control"] == {"type": "ephemeral"}
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
        assert "eager_input_streaming" not in body["tools"][0]

    def test_streaming_request_allows_long_replies(self):
        api = FakeApi(_sse([_text("hi")]))
        _stream(_provider(api), HELLO, tools=[TOOL])
        assert api.body["stream"] is True
        assert api.body["max_tokens"] == 64_000
        assert api.body["tools"][0]["eager_input_streaming"] is True

    @pytest.mark.parametrize("effort, sent", [(None, "medium"), ("low", "low"), ("turbo", "medium")])
    def test_effort(self, effort, sent):
        api = FakeApi(_message([{"type": "text", "text": "hi"}]))
        _provider(api, "sonnet", effort=effort).chat(HELLO)
        assert api.body["output_config"] == {"effort": sent}

    def test_older_model_is_described_by_the_api(self, monkeypatch):
        monkeypatch.setattr(claude, "_SPECS", dict(claude._SPECS))
        off, on = {"supported": False}, {"supported": True}
        api = FakeApi(
            httpx.Response(200, json={
                "id": "claude-haiku-4-5", "type": "model", "display_name": "Claude Haiku 4.5",
                "created_at": "2025-10-01T00:00:00Z", "lifecycle": "active",
                "max_input_tokens": 200_000, "max_tokens": 64_000,
                "capabilities": {
                    "effort": {"supported": False, "low": off, "medium": off, "high": off, "max": off},
                    "thinking": {"supported": True, "types": {"adaptive": off, "enabled": on}},
                },
            }),
            _message([{"type": "text", "text": "hi"}]),
        )
        provider = _provider(api, "claude-haiku-4-5")
        assert provider.get_context_window() == 200_000
        provider.chat(HELLO)
        assert not {"thinking", "output_config", "fallbacks"} & api.body.keys()
        assert api.body["max_tokens"] == 16_000

    def test_undescribed_model_gets_a_plain_request(self, monkeypatch):
        monkeypatch.setattr(claude, "_SPECS", dict(claude._SPECS))
        missing = {"type": "error", "error": {"type": "not_found_error", "message": "no such model"}}
        api = FakeApi(httpx.Response(404, json=missing), _message([{"type": "text", "text": "hi"}]))
        provider = _provider(api, "claude-next")
        assert provider.chat(HELLO).content == "hi"
        assert not {"thinking", "output_config", "fallbacks"} & api.body.keys()


class TestReplies:
    def test_text_beside_a_tool_call_is_kept(self):
        api = FakeApi(_message(
            [{"type": "text", "text": "Opening it."},
             {"type": "tool_use", "id": "t1", "name": "schematic_open", "input": {"path": "a"}}],
            stop_reason="tool_use",
        ))
        reply = _provider(api).chat(HELLO, tools=[TOOL])
        assert reply.content == "Opening it."
        assert reply.tool_calls == [AIToolCall("t1", "schematic_open", {"path": "a"})]

    def test_usage_counts_cached_input(self):
        api = FakeApi(_message([{"type": "text", "text": "hi"}]))
        usage = _provider(api).chat(HELLO).usage
        assert usage == {
            "input_tokens": 1000, "output_tokens": 5, "cache_read_tokens": 900, "cache_write_tokens": 90,
        }

    def test_stream_carries_thinking_text_calls_and_usage(self):
        api = FakeApi(_sse(
            [_thinking("Let me look."), _text("Opening."), _call("t1", '{"pa', 'th": "a"}')],
            stop_reason="tool_use",
        ))
        chunks = _stream(_provider(api), HELLO, tools=[TOOL])
        assert "".join(c.thinking for c in chunks) == "Let me look."
        assert "".join(c.text for c in chunks) == "Opening."
        assert [c.calling for c in chunks if c.calling] == ["schematic_open"]  # before its arguments are there
        assert chunks[-1].is_final
        assert chunks[-1].tool_calls == [AIToolCall("t1", "schematic_open", {"path": "a"})]
        assert chunks[-1].usage["input_tokens"] == 1000

    def test_thinking_is_sent_back_unchanged_during_a_tool_loop(self):
        api = FakeApi(
            _sse([_thinking("Let me look."), _call("t1", '{"path": "a"}')], stop_reason="tool_use"),
            _sse([_text("Done.")]),
        )
        provider = _provider(api)
        final = _stream(provider, HELLO, tools=[TOOL])[-1]
        history = HELLO + [
            AIMessage(role="assistant", tool_calls=final.tool_calls, provider_content=final.provider_content),
            AIMessage(role="tool", tool_results=[AIToolResult("t1", "{}")]),
        ]
        _stream(provider, history, tools=[TOOL])
        sent = api.body["messages"][1]["content"]
        assert [b["type"] for b in sent] == ["thinking", "tool_use"]
        assert sent[0]["thinking"] == "Let me look." and sent[0]["signature"] == "sig"
        assert sent[1]["input"] == {"path": "a"}

    def test_tools_are_hidden_until_a_result_names_them(self):
        """Keeps the cached prompt and the model's reasoning valid, which a new list would not."""
        rare = {**TOOL, "name": "web_search", "deferred": True}
        api = FakeApi(_sse([_text("ok")]))
        loaded = AIToolResult("t1", "Ready to use: web_search.", tool_names=["web_search", "gone"])
        history = [
            AIMessage(role="user", content="go"),
            AIMessage(role="assistant", tool_calls=[AIToolCall("t1", "load_tools", {"groups": ["web"]})]),
            AIMessage(role="tool", tool_results=[loaded]),
        ]
        _stream(_provider(api), history, tools=[TOOL, rare])
        first, second = api.body["tools"]
        assert "defer_loading" not in first and first["cache_control"]
        assert second["defer_loading"] is True and "cache_control" not in second
        assert "deferred" not in second
        [result] = api.body["messages"][-1]["content"]
        # A name that is not in the request would make the API reject it.
        assert result["content"] == [{"type": "tool_reference", "tool_name": "web_search"}]

    @pytest.mark.parametrize("bad", ['{"path": "a" "b"}', '{"path": "a', "[1, 2]"])
    def test_bad_tool_input_is_reported_not_emptied(self, bad):
        api = FakeApi(_sse([_call("t1", bad)], stop_reason="tool_use"))
        call = _stream(_provider(api), HELLO, tools=[TOOL])[-1].tool_calls[0]
        assert call.id == "t1" and call.arguments == {}
        assert "not run" in call.parse_error

    def test_call_cut_off_by_the_output_limit_is_not_run(self):
        api = FakeApi(_sse([_call("t1", '{"path": "a"}'), _call("t2", '{"path": "b"}')], stop_reason="max_tokens"))
        first, second = _stream(_provider(api), HELLO, tools=[TOOL])[-1].tool_calls
        assert first.parse_error == ""
        assert "cut off" in second.parse_error

    def test_refusal_is_an_error_and_runs_nothing(self):
        details = {"type": "refusal", "category": "cyber", "explanation": "Not allowed."}
        api = FakeApi(_sse([_call("t1", '{"path": "a"}')], stop_reason="refusal", stop_details=details))
        with pytest.raises(AIProviderError, match="declined.*cyber.*Not allowed"):
            _stream(_provider(api), HELLO, tools=[TOOL])

    def test_calls_from_a_model_that_stopped_are_dropped(self):
        fallback = {
            "type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-4-8"},
        }
        api = FakeApi(_sse(
            [_thinking("hm"), _text("Part one. "), _call("t1", "{}"), (fallback, []), _call("t2", "{}")],
            stop_reason="tool_use",
        ))
        final = _stream(_provider(api), HELLO, tools=[TOOL])[-1]
        assert [c.id for c in final.tool_calls] == ["t2"]
        assert isinstance(final.provider_content, ClaudeContent)
        assert [b.type for b in final.provider_content.blocks] == ["text", "fallback", "tool_use"]

    @pytest.mark.parametrize(
        "status, kind, expected",
        [(401, "authentication_error", "key was rejected"),
         (429, "rate_limit_error", "rate limit"),
         (404, "not_found_error", "not available"),
         (529, "overloaded_error", "overloaded")],
    )
    def test_errors_say_what_to_do(self, status, kind, expected):
        body = {"type": "error", "error": {"type": kind, "message": "details"}}
        with pytest.raises(AIProviderError, match=expected):
            _provider(FakeApi(httpx.Response(status, json=body))).chat(HELLO)


@pytest.mark.parametrize("raw, expected", [("", {}), (None, {}), ('{"a": 1}', {"a": 1})])
def test_parse_tool_arguments_accepts(raw, expected):
    assert parse_tool_arguments(raw) == (expected, "")


class TestWebSearch:
    PAGE = {"type": "web_search_result", "url": "https://www.ti.com/x", "title": "TPS62933", "encrypted_content": "e", "page_age": None}
    CITED = {
        "type": "web_search_result_location", "url": "https://www.ti.com/x", "title": "TPS62933", "cited_text": "70 ns",
        "encrypted_index": "i",
    }

    def _search(self, **content: Any) -> List[Dict[str, Any]]:
        return [
            {"type": "text", "text": "I will search.", "citations": None},
            {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "q"}, "caller": {"type": "direct"}},
            {"type": "web_search_tool_result", "tool_use_id": "s1", "caller": {"type": "direct"}, **content},
        ]

    def test_answer_with_its_pages(self):
        api = FakeApi(_message([
            *self._search(content=[self.PAGE, {**self.PAGE, "url": "https://b.example", "title": "Other"}]),
            {"type": "text", "text": "It is ", "citations": None},
            {"type": "text", "text": "70 ns", "citations": [self.CITED]},
            {"type": "text", "text": ".", "citations": None},
        ]))
        answer = _provider(api, "sonnet", effort="max").search_web("minimum on-time of TPS62933")
        assert answer.text == "It is 70 ns."
        assert answer.sources == [{"title": "TPS62933", "url": "https://www.ti.com/x"}]
        assert answer.usage["input_tokens"] == 1000
        assert api.body["tools"] == [{"type": "web_search_20260318", "name": "web_search", "max_uses": 5}]
        assert api.body["output_config"] == {"effort": "low"}

    def test_older_models_get_the_basic_search(self, monkeypatch):
        monkeypatch.setattr(ClaudeProvider, "_spec", lambda self: claude._UNKNOWN_MODEL)
        api = FakeApi(_message([{"type": "text", "text": "ok", "citations": None}]))
        _provider(api, "claude-haiku-4-5").search_web("q")
        assert api.body["tools"][0]["type"] == "web_search_20250305"
        assert "output_config" not in api.body

    def test_goes_on_after_a_pause(self):
        container = {"id": "container_1", "expires_at": "2027-01-01T00:00:00Z", "skills": None}
        api = FakeApi(
            _message(self._search(content=[self.PAGE])[:2], "pause_turn", container=container),
            _message([*self._search(content=[self.PAGE])[2:], {"type": "text", "text": "70 ns.", "citations": None}]),
        )
        answer = _provider(api).search_web("q")
        assert answer.text == "70 ns." and answer.sources == [{"title": "TPS62933", "url": "https://www.ti.com/x"}]
        assert answer.usage["output_tokens"] == 10
        assert [message["role"] for message in api.body["messages"]] == ["user", "assistant"]
        assert api.body["container"] == "container_1"

    def test_a_failure_says_so(self):
        api = FakeApi(_message(self._search(content={"type": "web_search_tool_result_error", "error_code": "unavailable"})))
        with pytest.raises(AIProviderError, match=r"did not work \(unavailable\)"):
            _provider(api).search_web("q")
