"""Stand-ins for the programs ``claude`` and ``codex``, which speak like the real ones.

What they answer depends on what they are asked: "tools" calls two tools,
"slow" never ends, "limit" fails, and everything else is repeated.  They write
all they get to the file ``FAKE_AGENT_LOG``.  ``FAKE_AGENT_STATE`` can be
``signed out``, ``old`` or ``api key``.
"""

from __future__ import annotations

import json
import os
import sys
import time

STATE = os.environ.get("FAKE_AGENT_STATE", "")
CALLS = [("schematic_open", {"path": "a.kicad_sch"}), ("pcb_open", {"path": "b.kicad_pcb"})]


def log(what, value):
    with open(os.environ["FAKE_AGENT_LOG"], "a", encoding="utf-8") as file:
        file.write(json.dumps([what, value]) + "\n")


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit()
    return json.loads(line)


# ----------------------------------------------------------- Claude Code


class Claude:
    rounds = 0

    def run(self, arguments):
        if arguments == ["--version"]:
            print("2.1.352 (Claude Code)")
            return
        if arguments == ["auth", "status"]:
            print(json.dumps({
                "signed out": {"loggedIn": False, "authMethod": "none"},
                "api key": {"loggedIn": True, "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"},
            }.get(STATE, {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"})))
            sys.exit(STATE == "signed out")
        if STATE == "old":
            sys.exit("error: unknown option '--safe-mode'")
        options = dict(argument.lstrip("-").partition("=")[::2] for argument in arguments)
        files = {name: open(options[name], encoding="utf-8").read()
                 for name in ("system-prompt-file", "mcp-config") if name in options}
        log("start", {"options": options, "files": files, "nested": "CLAUDECODE" in os.environ,
                      "description_length": int(os.environ.get("CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH", 4096))})
        while True:
            message = read()
            if message["type"] == "control_request":
                if json.loads(files["mcp-config"])["mcpServers"]:
                    self.ask_server("initialize", {"protocolVersion": "2025-11-25"})
                    log("tools", [tool["name"] for tool in self.ask_server("tools/list", {})["tools"]])
                send({"type": "control_response", "response": {
                    "subtype": "success", "request_id": message["request_id"], "response": {"models": [
                        {"value": "default", "displayName": "Default", "supportedEffortLevels": ["low", "max"]},
                        {"value": "sonnet", "displayName": "Sonnet 5.5",
                         "supportedEffortLevels": ["low", "high", "max"]},
                    ]},
                }})
            elif options.get("tools") == "WebSearch":
                self.search(message["message"]["content"])
            elif message["type"] == "user":
                log("user", message["message"]["content"])
                self.reply(message["message"]["content"])

    def search(self, query):
        if STATE == "signed out":
            send({"type": "result", "subtype": "success", "is_error": True, "result": "Not logged in · Please run /login"})
            return
        send({"type": "user", "message": {"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": "t1",
            "content": f'Web search results for query: "{query}"\n\nLinks: '
                       '[{"title":"TPS62933 \\u00a0 datasheet","url":"https://www.ti.com/x"}]\n\nIt is 70 ns.',
        }]}})
        send({"type": "result", "subtype": "success", "is_error": False, "result": "70 ns.",
              "usage": {"input_tokens": 4, "output_tokens": 9}})

    def ask_server(self, method, params):
        self.rounds += 1
        request_id = f"r{self.rounds}"
        send({"type": "control_request", "request_id": request_id, "request": {
            "subtype": "mcp_message", "server_name": "kiassist",
            "message": {"jsonrpc": "2.0", "id": self.rounds, "method": method, "params": params},
        }})
        answer = read()["response"]
        assert answer["request_id"] == request_id
        return answer["response"]["mcp_response"]["result"]

    def event(self, kind, **data):
        send({"type": "stream_event", "event": {"type": kind, **data}, "parent_tool_use_id": None})

    def begin(self):
        self.event("message_start", message={"model": "claude-sonnet-5-5", "usage": {
            "input_tokens": 3, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 7, "output_tokens": 1,
        }})

    def say(self, text):
        self.event("content_block_start", content_block={"type": "text", "text": ""})
        for part in (text[:5], text[5:]):
            self.event("content_block_delta", delta={"type": "text_delta", "text": part})

    def end(self, reason):
        self.event("message_delta", delta={"stop_reason": reason}, usage={"output_tokens": 20})
        self.event("message_stop")

    def reply(self, content):
        text = content if isinstance(content, str) else content[-1]["text"]
        asked = text.splitlines()[-1]
        if asked == "limit" or STATE == "signed out":
            why = "Not logged in · Please run /login" if STATE else "You've hit your limit · resets 3pm"
            if not STATE:
                send({"type": "rate_limit_event", "rate_limit_info": {
                    "status": "rejected", "resetsAt": 2_000_000_000, "rateLimitType": "five_hour"}})
            send({"type": "result", "subtype": "success", "is_error": True, "result": why})
            return
        self.begin()
        if asked == "slow":
            self.say("Just a moment")
            time.sleep(600)
        if asked == "tools":
            self.event("content_block_start", content_block={"type": "thinking", "thinking": ""})
            self.event("content_block_delta", delta={"type": "thinking_delta", "thinking": "Both files."})
            self.say("I look at them.")
            ids = [f"call{self.rounds}-{name}" for name, _ in CALLS]
            for call_id, (name, arguments) in zip(ids, CALLS):
                raw = json.dumps(arguments)
                self.event("content_block_start", content_block={"type": "tool_use", "id": call_id, "name": name})
                for part in (raw[:7], raw[7:]):
                    self.event("content_block_delta", delta={"type": "input_json_delta", "partial_json": part})
            self.end("tool_use")
            results = []
            for call_id, (name, arguments) in zip(ids, CALLS):  # one after the other
                results.append(self.ask_server("tools/call", {
                    "name": name, "arguments": arguments, "_meta": {"claudecode/toolUseId": call_id},
                }))
            log("results", results)
            self.begin()
            asked = " and ".join(result["content"][0]["text"] for result in results)
        self.say(f"Reply: {asked}")
        self.end("end_turn")
        send({"type": "result", "subtype": "success", "is_error": False, "result": f"Reply: {asked}",
              "modelUsage": {"claude-sonnet-5-5[1m]": {"contextWindow": 1_000_000}}})


# ----------------------------------------------------------------- Codex


class Codex:
    asked = 1000

    def run(self, arguments):
        if arguments == ["--version"]:
            print("codex-cli 0.178.0" if STATE == "old" else "codex-cli 0.180.0")
            return
        assert arguments == ["app-server"]
        log("start", {})
        while True:
            message = read()
            method, params = message.get("method"), message.get("params")
            if "id" not in message:
                continue
            result = getattr(self, method.replace("/", "_"))(params)
            send({"id": message["id"], "result": result})
            if method == "turn/start":
                self.reply(params["input"][-1]["text"])

    def initialize(self, params):
        assert params["capabilities"]["experimentalApi"]
        return {"userAgent": "codex"}

    def account_read(self, params):
        plus = {"type": "chatgpt", "planType": "plus"}
        account = {"signed out": None, "api key": {"type": "apiKey"}}.get(STATE, plus)
        return {"account": account, "requiresOpenaiAuth": True}

    def model_list(self, params):
        levels = [{"reasoningEffort": level} for level in ("low", "high")]
        return {"data": [
            {"id": "gpt-6", "displayName": "GPT-6", "isDefault": True, "supportedReasoningEfforts": levels},
            {"id": "gpt-old", "displayName": "Old", "hidden": True, "supportedReasoningEfforts": []},
        ]}

    def thread_start(self, params):
        log("thread", params)
        log("tools", [tool["name"] for tool in params["dynamicTools"]])
        return {"thread": {"id": "t1"}, **({} if STATE == "old" else {"isolatedDynamicTools": True})}

    def thread_inject_items(self, params):
        log("history", params["items"])
        return {}

    def turn_start(self, params):
        log("user", params)
        return {"turn": {"id": "turn1"}}

    def tell(self, method, **params):
        send({"method": method, "params": params})

    def reply(self, text):
        asked = text.splitlines()[-1]
        if asked == "limit":
            self.tell("account/rateLimits/updated", rateLimits={
                "primary": {"usedPercent": 100, "resetsAt": 2_000_000_000, "windowDurationMins": 300},
                "secondary": {"usedPercent": 40, "resetsAt": 2_000_500_000, "windowDurationMins": 10080}})
            error = {"message": "Resets at 3pm.", "codexErrorInfo": "usageLimitExceeded"}
            self.tell("error", error=error, willRetry=False)
            self.tell("turn/completed", turn={"status": "failed", "error": error})
            return
        if asked == "slow":
            self.tell("item/agentMessage/delta", itemId="m0", delta="Just a moment")
            time.sleep(600)
        if asked == "tools":
            self.tell("item/reasoning/summaryPartAdded")
            self.tell("item/reasoning/summaryTextDelta", delta="Both files.")
            self.tell("item/agentMessage/delta", itemId="m1", delta="I look at them.")
            first = self.asked = self.asked + 10
            for number, (name, arguments) in enumerate(CALLS):  # all at once
                send({"id": first + number, "method": "item/tool/call", "params": {
                    "callId": f"call{first + number}", "tool": name, "arguments": arguments,
                }})
            results = [answer["result"] for answer in sorted((read() for _ in CALLS), key=lambda answer: answer["id"])]
            log("results", results)
            asked = " and ".join(result["contentItems"][0]["text"] for result in results)
        self.tell("item/agentMessage/delta", itemId="m2", delta="Reply: ")
        self.tell("item/agentMessage/delta", itemId="m2", delta=asked)
        self.tell("thread/tokenUsage/updated", tokenUsage={
            "last": {"inputTokens": 100, "cachedInputTokens": 90, "outputTokens": 20}, "modelContextWindow": 400_000,
        })
        self.tell("turn/completed", turn={"status": "completed", "error": None})


if __name__ == "__main__":
    {"claude": Claude, "codex": Codex}[sys.argv[1]]().run(sys.argv[2:])
