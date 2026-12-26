"""What Gemini and OpenAI are sent, and what is made of their answers.

The real SDKs run against a network that is not there, so that their checks and
conversions are part of the test.
"""

import asyncio
import base64
import json

import pytest

from kiassist_utils.ai.base import AIImage, AIMessage, AIProviderError, AIToolCall, AIToolResult

httpx = pytest.importorskip("httpx2")
pytest.importorskip("openai")
pytest.importorskip("google.genai")

from kiassist_utils.ai import chat_completions as completions_module  # noqa: E402
from kiassist_utils.ai import gemini as gemini_module  # noqa: E402
from kiassist_utils.ai import openai as openai_module  # noqa: E402

TOOL = {
    "name": "move_part",
    "description": "Move a part.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "refs": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}], "default": None},
            "side": {"enum": ["front", "back"], "type": "string"},
            "to": {"type": "array", "items": {"type": "object", "properties": {"x": {"type": "number"}}}},
        },
        "required": ["side"],
    },
}


def _stream(provider, messages, **options):
    async def collect():
        return [chunk async for chunk in provider.chat_stream(messages, **options)]
    return asyncio.run(collect())


def _events(*events) -> str:
    return "".join(f"event: {event.get('type', 'message')}\ndata: {json.dumps(event)}\n\n" for event in events)


class _Network:
    """Keeps the requests and answers each with the next of *answers*."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request):
        self.requests.append(json.loads(request.content))
        answer = self.answers.pop(0)
        if isinstance(answer, str):
            return httpx.Response(200, text=answer, headers={"content-type": "text/event-stream"})
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        return httpx.Response(status, json=body)


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------


@pytest.fixture
def gemini(monkeypatch):
    def make(*answers, model="gemini-helium"):
        network = _Network(*answers)
        provider = gemini_module.GeminiProvider("key", model)
        transport = httpx.MockTransport(network)
        provider._client = gemini_module.genai.Client(api_key="key", http_options=gemini_module.types.HttpOptions(
            httpx_client=httpx.Client(transport=transport), httpx_async_client=httpx.AsyncClient(transport=transport),
        ))
        return provider, network
    return make


SIGNATURE = base64.b64encode(b"signed").decode()


def _gemini_reply(*parts, reason="STOP", **usage):
    return {
        "candidates": [{"content": {"role": "model", "parts": list(parts)}, "finishReason": reason}],
        "usageMetadata": usage,
    }


def test_gemini_gets_the_schema_as_it_is(gemini):
    provider, network = gemini(_gemini_reply({"text": "ok"}))
    provider.chat([AIMessage("user", "hi")], tools=[TOOL], system_prompt="Be short.")
    declaration = network.requests[0]["tools"][0]["functionDeclarations"][0]
    assert declaration["parameters_json_schema"] == TOOL["inputSchema"]
    assert "parameters" not in declaration


def test_gemini_gets_its_own_turn_back_with_the_signature(gemini):
    provider, network = gemini(
        _gemini_reply(
            {"text": "I look.", "thought": True},
            {"functionCall": {"id": "a1", "name": "move_part", "args": {"side": "back"}}, "thoughtSignature": SIGNATURE},
            {"functionCall": {"id": "a2", "name": "move_part", "args": {"side": "front"}}},
        ),
        _gemini_reply({"text": "Done."}),
    )
    question = AIMessage("user", "move it")
    reply = provider.chat([question], tools=[TOOL])
    assert reply.content == ""
    assert [(call.id, call.arguments) for call in reply.tool_calls] == [("a1", {"side": "back"}), ("a2", {"side": "front"})]

    picture = AIImage(b"png")
    provider.chat([
        question,
        AIMessage("assistant", reply.content, tool_calls=reply.tool_calls, provider_content=reply.provider_content),
        AIMessage("tool", tool_results=[AIToolResult("a1", "moved", images=[picture]), AIToolResult("a2", "moved too")]),
    ], tools=[TOOL])
    turn, results = network.requests[1]["contents"][1:]
    calls = [part for part in turn["parts"] if "functionCall" in part]
    assert [part.get("thoughtSignature") for part in calls] == [SIGNATURE, None]
    # The picture comes after both results, not between them.
    assert [next(iter(part)) for part in results["parts"]] == ["functionResponse", "functionResponse", "inlineData"]
    assert [part["functionResponse"]["id"] for part in results["parts"][:2]] == ["a1", "a2"]


@pytest.mark.parametrize("model, signed", [("gemini-helium", True), ("gemini-2.5-flash-lite", False)])
def test_a_call_of_another_model_gets_the_stand_in_signature(gemini, model, signed):
    provider, network = gemini(_gemini_reply({"text": "ok"}), model=model)
    provider.chat([
        AIMessage("user", "move it"),
        AIMessage("assistant", "", tool_calls=[AIToolCall("x1", "move_part", {}), AIToolCall("x2", "move_part", {})]),
        AIMessage("tool", tool_results=[AIToolResult("x1", "ok"), AIToolResult("x2", "ok")]),
    ])
    parts = network.requests[0]["contents"][1]["parts"]
    first = parts[0].get("thoughtSignature")
    assert (base64.b64decode(first) if first else b"") == (gemini_module._NO_SIGNATURE if signed else b"")
    assert "thoughtSignature" not in parts[1]
    assert "id" not in network.requests[0]["contents"][2]["parts"][0]["functionResponse"]


def test_gemini_stream(gemini):
    provider, network = gemini("".join(f"data: {json.dumps(chunk)}\n\n" for chunk in (
        _gemini_reply({"text": "Hm.", "thought": True}, reason=None),
        _gemini_reply({"text": "Hel"}, reason=None),
        _gemini_reply({"text": "lo"}, reason=None),
        _gemini_reply(
            {"functionCall": {"name": "move_part", "args": {"side": "back"}}, "thoughtSignature": SIGNATURE},
            promptTokenCount=100, candidatesTokenCount=5, thoughtsTokenCount=7, cachedContentTokenCount=60,
        ),
    )))
    chunks = _stream(provider, [AIMessage("user", "hi")], tools=[TOOL])
    assert "".join(chunk.text for chunk in chunks) == "Hello"
    assert "".join(chunk.thinking for chunk in chunks) == "Hm."
    last = chunks[-1]
    assert last.is_final and last.tool_calls[0].name == "move_part" and last.tool_calls[0].id
    assert last.usage == {"input_tokens": 100, "output_tokens": 12, "cache_read_tokens": 60}
    texts = [part.text for part in last.provider_content.parts if part.text]
    assert texts == ["Hm.", "Hello"]
    assert last.provider_content.parts[-1].thought_signature == b"signed"


def test_gemini_searches_with_google(gemini):
    reply = _gemini_reply({"text": "70 ns."}, promptTokenCount=20, candidatesTokenCount=4)
    reply["candidates"][0]["groundingMetadata"] = {"groundingChunks": [
        {"web": {"uri": "https://google.example/redirect/1", "title": "ti.com"}},
    ]}
    provider, network = gemini(reply)
    answer = provider.search_web("minimum on-time of TPS62933")
    assert (answer.text, answer.sources) == ("70 ns.", [{"title": "ti.com", "url": "https://google.example/redirect/1"}])
    assert answer.usage == {"input_tokens": 20, "output_tokens": 4}
    assert [list(tool) for tool in network.requests[0]["tools"]] == [["googleSearch"]]


def test_gemini_says_when_a_reply_was_cut_off(gemini):
    provider, _ = gemini(_gemini_reply({"text": "Once"}, reason="MAX_TOKENS"))
    assert provider.chat([AIMessage("user", "hi")]).stop_reason == "max_tokens"


@pytest.mark.parametrize("saved, now", [
    ("3.1-flash-lite", "gemini-3.5-flash-lite"), ("3-flash", "gemini-3-flash-preview"),
    ("gemini-2.5-pro", "gemini-3.8-flash"), ("gemini-4-carbon", "gemini-4-carbon"),
])
def test_saved_gemini_models(saved, now):
    assert gemini_module.resolve_model(saved) == now


# ---------------------------------------------------------------------------
# OpenAI
# ---------------------------------------------------------------------------


@pytest.fixture
def openai():
    def make(*answers, model="gpt-6.2-sol"):
        network = _Network(*answers)
        provider = openai_module.OpenAIProvider("key", model)
        transport = httpx.MockTransport(network)
        sdk = openai_module._openai
        provider._client = sdk.OpenAI(api_key="key", http_client=httpx.Client(transport=transport), max_retries=0)
        provider._async_client = sdk.AsyncOpenAI(
            api_key="key", http_client=httpx.AsyncClient(transport=transport), max_retries=0,
        )
        return provider, network
    return make


REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "secret"}
CALL = {
    "type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "move_part",
    "arguments": '{"side": "back"}', "status": "completed",
}


def _said(text):
    return {
        "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _openai_reply(*items, status="completed", **more):
    return {
        "id": "resp_1", "object": "response", "created_at": 1, "model": "gpt-6.2-sol", "status": status,
        "output": list(items), "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "error": None, "incomplete_details": None, "instructions": None, "metadata": {},
        "usage": {
            "input_tokens": 90, "output_tokens": 12, "total_tokens": 102,
            "input_tokens_details": {"cached_tokens": 50}, "output_tokens_details": {"reasoning_tokens": 8},
        }, **more,
    }


def test_openai_gets_tools_and_keeps_nothing(openai):
    provider, network = openai(_openai_reply(_said("Hello")))
    reply = provider.chat([AIMessage("user", "hi")], tools=[TOOL], system_prompt="Be short.")
    request = network.requests[0]
    assert request["store"] is False
    assert request["instructions"] == "Be short."
    assert request["tools"] == [{
        "type": "function", "name": "move_part", "description": "Move a part.", "strict": False,
        "parameters": TOOL["inputSchema"],
    }]
    assert reply.content == "Hello"
    assert reply.usage == {"input_tokens": 90, "output_tokens": 12, "cache_read_tokens": 50}


def test_openai_gets_its_reasoning_back(openai):
    provider, network = openai(_openai_reply(REASONING, CALL), _openai_reply(_said("Done.")))
    question = AIMessage("user", "move it", images=[AIImage(b"png")])
    reply = provider.chat([question], tools=[TOOL])
    assert [(call.id, call.name, call.arguments) for call in reply.tool_calls] == [("call_1", "move_part", {"side": "back"})]

    provider.chat([
        question,
        AIMessage("assistant", "", tool_calls=reply.tool_calls, provider_content=reply.provider_content),
        AIMessage("tool", tool_results=[AIToolResult("call_1", "moved", images=[AIImage(b"png")])]),
    ], tools=[TOOL])
    asked, reasoning, call, result = network.requests[1]["input"]
    assert [part["type"] for part in asked["content"]] == ["input_text", "input_image"]
    assert reasoning == REASONING
    assert call == CALL
    assert (result["type"], result["call_id"]) == ("function_call_output", "call_1")
    assert result["output"][0] == {"type": "input_text", "text": "moved"}
    assert result["output"][1]["image_url"].startswith("data:image/png;base64,")


def test_openai_gets_the_turn_of_another_model(openai):
    provider, network = openai(_openai_reply(_said("ok")))
    provider.chat([
        AIMessage("user", "move it"),
        AIMessage("assistant", "I will.", tool_calls=[AIToolCall("t1", "move_part", {"side": "back"})]),
        AIMessage("tool", tool_results=[AIToolResult("t1", "moved")]),
    ])
    assert network.requests[0]["input"][1:] == [
        {"role": "assistant", "content": "I will."},
        {"type": "function_call", "call_id": "t1", "name": "move_part", "arguments": '{"side": "back"}'},
        {"type": "function_call_output", "call_id": "t1", "output": "moved"},
    ]


def _delta(text):
    return {
        "type": "response.output_text.delta", "sequence_number": 1, "item_id": "msg_1", "output_index": 0,
        "content_index": 0, "delta": text, "logprobs": [],
    }


def test_openai_stream(openai):
    done = _openai_reply(REASONING, _said("Hello"), CALL)
    provider, _ = openai(_events(
        _delta("Hel"), _delta("lo"), {"type": "response.completed", "sequence_number": 2, "response": done},
    ))
    chunks = _stream(provider, [AIMessage("user", "hi")], tools=[TOOL])
    assert "".join(chunk.text for chunk in chunks) == "Hello"
    assert chunks[-1].is_final and chunks[-1].tool_calls[0].id == "call_1"
    assert chunks[-1].usage["input_tokens"] == 90
    assert [item["type"] for item in chunks[-1].provider_content.items] == ["reasoning", "message", "function_call"]


def test_openai_says_at_once_which_tool_it_calls(openai):
    begun = {**CALL, "arguments": "", "status": "in_progress"}
    provider, _ = openai(_events(
        _delta("I move it."), {"type": "response.output_item.added", "sequence_number": 2, "output_index": 1, "item": begun},
        {"type": "response.completed", "sequence_number": 3, "response": _openai_reply(_said("I move it."), CALL)},
    ))
    chunks = _stream(provider, [AIMessage("user", "hi")], tools=[TOOL])
    assert [chunk.calling for chunk in chunks] == ["", "move_part", ""]


def test_other_servers_say_at_once_which_tool_they_call():
    def piece(**call):
        return {
            "id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **call}]}, "finish_reason": None}],
        }

    network = _Network(_events(
        piece(id="t1", type="function", function={"name": "move_part", "arguments": ""}),
        piece(function={"arguments": '{"side": '}), piece(function={"arguments": '"back"}'}),
    ))
    provider = completions_module.ChatCompletionsProvider(api_key="key", model="m", base_url="http://localhost/v1")
    provider._async_client = completions_module._openai.AsyncOpenAI(
        api_key="key", http_client=httpx.AsyncClient(transport=httpx.MockTransport(network)), max_retries=0,
    )
    chunks = _stream(provider, [AIMessage("user", "hi")], tools=[TOOL])
    assert [chunk.calling for chunk in chunks if chunk.calling] == ["move_part"]
    assert [chunk.arguments for chunk in chunks if chunk.arguments] == ['{"side": ', '"back"}']
    assert chunks[-1].tool_calls == [AIToolCall("t1", "move_part", {"side": "back"})]


def test_openai_searches(openai):
    said = _said("70 ns.")
    said["content"][0]["annotations"] = [{
        "type": "url_citation", "url": "https://www.ti.com/x", "title": "TPS62933", "start_index": 0, "end_index": 5,
    }]
    search = {"type": "web_search_call", "id": "ws_1", "status": "completed", "action": {"type": "search", "query": "q"}}
    provider, network = openai(_openai_reply(search, said))
    answer = provider.search_web("minimum on-time of TPS62933")
    assert (answer.text, answer.sources) == ("70 ns.", [{"title": "TPS62933", "url": "https://www.ti.com/x"}])
    assert network.requests[0]["tools"] == [{"type": "web_search"}] and network.requests[0]["store"] is False


def test_openai_reply_that_was_cut_off(openai):
    provider, _ = openai(_openai_reply(
        {**CALL, "arguments": '{"side": "ba', "status": "incomplete"},
        status="incomplete", incomplete_details={"reason": "max_output_tokens"},
    ))
    reply = provider.chat([AIMessage("user", "hi")], tools=[TOOL])
    assert reply.stop_reason == "max_tokens"
    assert "not valid JSON" in reply.tool_calls[0].parse_error


@pytest.mark.parametrize("answer", [
    _events({"type": "response.failed", "sequence_number": 1, "response": _openai_reply(
        status="failed", error={"code": "server_error", "message": "It broke."},
    )}),
    _events({"type": "error", "sequence_number": 1, "code": "x", "message": "It broke.", "param": None}),
    (400, {"error": {"message": "It broke.", "type": "invalid_request_error", "param": None, "code": None}}),
])
def test_openai_errors(openai, answer):
    provider, _ = openai(answer)
    with pytest.raises(AIProviderError, match="It broke."):
        _stream(provider, [AIMessage("user", "hi")])


def test_openai_stream_that_ends_early(openai):
    provider, _ = openai(_events(_delta("Hel")))
    with pytest.raises(AIProviderError, match="before the reply was finished"):
        _stream(provider, [AIMessage("user", "hi")])


@pytest.mark.parametrize("saved, now, window", [
    ("gpt-4o", "gpt-6.2-sol", 1_050_000), ("gpt-4o-mini", "gpt-6-luna", 1_050_000),
    ("o3", "gpt-6.2-sol", 1_050_000), ("gpt-4.1", "gpt-4.1", 1_000_000), ("some-model", "some-model", 128_000),
])
def test_saved_openai_models(saved, now, window):
    provider = openai_module.OpenAIProvider("key", saved)
    assert (provider.model_name, provider.get_context_window()) == (now, window)
