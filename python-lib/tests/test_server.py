"""The local server: who may use it, calls, events and KiCad's panel."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from kiassist_utils.events import EventHub
from kiassist_utils.runs import Run
from kiassist_utils.server import KiCadWatch, LocalServer, server_key

_main = sys.modules["kiassist_utils.main"]

KEY = "k" * 48


class _Backend:
    def __init__(self) -> None:
        self.events = EventHub()
        self.secret = "not callable"

    def window_state(self) -> Dict[str, Any]:
        return {"type": "state", "session_id": "s1", "run": None}

    def add(self, a: int, b: int = 1) -> int:
        return a + b

    def fail(self) -> None:
        raise ValueError("broken on purpose")

    def get_api_key(self) -> str:
        return "sk-secret"

    def shutdown(self) -> None:
        raise AssertionError("a window must not end the app")

    def _private(self) -> str:
        return "private"


@pytest.fixture
def server(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<title>KiAssist</title>")
    (tmp_path / "assets" / "app.js").write_text("1")
    (tmp_path.parent / "outside.txt").write_text("outside")
    seen: Dict[str, Any] = {"documents": [], "selection": None, "busy": False}
    running = LocalServer(_Backend(), tmp_path, key=KEY, port=0, look=lambda: dict(seen))
    running.seen = seen
    running.start()
    yield running
    running.stop()


def _request(server, path: str, body: Any = None, **headers: str):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(server.address + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.status, answer.read().decode(), answer.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers


def _call(server, method: str, *arguments: Any):
    status, body, _ = _request(server, f"/api/{method}", list(arguments), Authorization=f"Bearer {KEY}")
    return status, json.loads(body)


def _events(server):
    return connect(server.address.replace("http", "ws") + "/events", open_timeout=5)


class TestAccess:
    def test_call(self, server):
        assert _call(server, "add", 2, 3) == (200, {"result": 5})

    def test_error_reaches_the_window(self, server):
        assert _call(server, "fail") == (500, {"error": "broken on purpose"})

    @pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {KEY}"}])
    def test_call_needs_the_key(self, server, headers):
        assert _request(server, "/api/add", [1], **headers)[0] == 401

    def test_a_refused_call_is_read_to_its_end(self, server):
        """An answer before that gets lost on Windows."""
        address = urllib.parse.urlsplit(server.address)
        with socket.create_connection((address.hostname, address.port), timeout=5) as connection:
            connection.sendall(b"POST /api/add HTTP/1.1\r\nHost: %s\r\nContent-Length: 4\r\n\r\n[1" % address.netloc.encode())
            connection.settimeout(0.3)
            with pytest.raises(TimeoutError):
                connection.recv(100)
            connection.settimeout(5)
            connection.sendall(b",2")
            assert b" 401 " in connection.recv(100)

    @pytest.mark.parametrize("name", ["_private", "__init__", "shutdown", "get_api_key", "secret", "events", "nothing"])
    def test_only_public_methods(self, server, name):
        assert _call(server, name)[0] == 404

    def test_other_web_pages_are_refused(self, server):
        right = {"Authorization": f"Bearer {KEY}"}
        assert _request(server, "/api/add", [1], Origin="https://example.com", **right)[0] == 403
        assert _request(server, "/api/add", [1], Origin="null", **right)[0] == 403
        assert _request(server, "/", Host="evil.example")[0] == 403  # a name that points to this computer
        assert _request(server, "/api/add", [1], Origin=server.address, **right)[0] == 200

    def test_events_need_the_key_and_the_right_page(self, server):
        with _events(server) as window:
            window.send(json.dumps({"key": "wrong"}))
            with pytest.raises(ConnectionClosed):
                window.recv(timeout=5)
        with pytest.raises(Exception, match="403"):
            connect(server.address.replace("http", "ws") + "/events", origin="https://example.com", open_timeout=5)

    def test_interface(self, server):
        status, body, headers = _request(server, "/")
        assert status == 200 and "KiAssist" in body
        assert headers["Cache-Control"] == "no-cache" and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
        assert _request(server, "/assets/app.js")[2]["Cache-Control"] is None
        assert _request(server, "/../outside.txt")[0] == 404
        assert _request(server, "/%2e%2e/outside.txt")[0] == 404

    def test_key_stays_and_survives_lower_case(self):
        key = server_key()
        assert key == server_key() == key.lower() and len(key) >= 32


class TestPanel:
    def test_kicad_finds_the_dock(self, server):
        path = server.panel_address.removeprefix(server.address)
        status, body, _ = _request(server, path + "/.well-known/kicad-remote-provider")
        about = json.loads(body)
        assert status == 200 and about["allow_insecure_localhost"] is True
        assert about["panel_url"] == f"{server.address}/dock.html#key={KEY}&place=panel"
        assert about["supported_asset_types"] == ["symbol", "footprint", "3dmodel"]

    def test_the_address_needs_the_key(self, server):
        assert _request(server, "/.well-known/kicad-remote-provider")[0] == 404
        assert _request(server, "/guess/.well-known/kicad-remote-provider")[0] == 404

    def test_a_taken_port_does_not_stop_the_app(self, tmp_path):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            taken = other.getsockname()[1]
            running = LocalServer(_Backend(), tmp_path, key=KEY, port=taken, look=dict)
            assert running.port not in (0, taken)
            running._socket.close()


class TestEvents:
    def test_it_is_known_if_the_user_looks_at_a_window(self, server):
        def _is(looking):
            for _ in range(100):
                if server.looking == looking:
                    return True
                time.sleep(0.02)

        assert not server.looking
        with _events(server) as window:
            window.send(json.dumps({"key": KEY, "looking": True}))
            assert _is(True)
            window.send(json.dumps({"looking": False}))
            assert _is(False)
            window.send(json.dumps({"looking": True}))
            assert _is(True)
        assert _is(False)

    def test_state_first_then_events_in_order(self, server):
        with _events(server) as window:
            window.send(json.dumps({"key": KEY}))
            (state,) = json.loads(window.recv(timeout=5))
            assert state["type"] == "state" and state["session_id"] == "s1"
            run = Run(server._api.events, "claude", "opus", user_text="hi")
            run.started()
            for word in ("a ", "b ", "c "):
                run.add_text(word)
            step = run.start_tool("schematic_open", "Reading", {"path": "x"})
            run.finish_tool(step, "{}", "3 components", False, 5)
            run.add_text("d")
            run.finish("m1")
            events: List[Dict[str, Any]] = []
            while not events or events[-1]["type"] != "run_finished":
                events += json.loads(window.recv(timeout=5))
        kinds = [e["type"] for e in events if e["type"] != "text"]
        assert kinds == ["run_started", "tool", "tool", "run_finished"]
        assert "".join(e["text"] for e in events if e["type"] == "text") == "a b c d"
        final = events[-1]["run"]
        assert final["parts"] == [
            {"type": "text", "text": "a b c "}, {"type": "tool", "index": 0}, {"type": "text", "text": "d"},
        ]
        assert final["tool_history"][0]["result"] == "3 components"

    def test_kicad_is_only_asked_for_windows_that_want_it(self):
        events, looks, seen = EventHub(), [], threading.Event()

        def look():
            looks.append(1)
            return {"documents": [{"file": "a"}], "selection": None, "busy": False}

        watch = KiCadWatch(events, look)
        assert looks == []
        events.subscribe(lambda event: seen.set(), dict)
        assert watch.add() is None
        assert seen.wait(5)
        assert watch.add()["documents"] == [{"file": "a"}]
        watch.close()

    def test_window_gets_the_selection(self, server):
        server.seen["selection"] = {"count": 1, "items": [{"kind": "symbol", "reference": "C11", "id": "1"}]}
        with _events(server) as window:
            window.send(json.dumps({"key": KEY, "kicad": True}))
            events: List[Dict[str, Any]] = []
            while not any(e["type"] == "kicad" for e in events):
                events += json.loads(window.recv(timeout=5))
        assert events[-1]["selection"]["items"][0]["reference"] == "C11"


class TestRun:
    def test_reasoning_in_tags_is_kept_apart(self):
        run = Run(EventHub(), "local", "m")
        for piece in ("before <think>why", " not</think>after", " end"):
            run.add_text(piece)
        assert run.text == "before after end" and run.thinking == "why not"


def test_the_key_never_reaches_the_log(server, monkeypatch):
    """People send log files along with problem reports."""
    import logging

    from kiassist_utils.main import setup_logging

    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    try:
        log = setup_logging(debug=True)
        with connect(f"ws://127.0.0.1:{server.port}/events") as window:
            window.send(json.dumps({"key": KEY}))
            assert json.loads(window.recv(timeout=5))[0]["type"] == "state"
        logging.getLogger("kiassist_utils.server").debug("still logged")
        text = log.read_text(encoding="utf-8")
        assert "still logged" in text and KEY not in text
    finally:
        for handler in [h for h in root.handlers if h not in handlers]:
            root.removeHandler(handler)
            handler.close()
        root.setLevel(level)


class TestDock:
    """The button in KiCad's PCB Editor starts KiAssist again, which asks the one that runs."""

    @pytest.fixture
    def windows(self, monkeypatch):
        class Window:
            def __init__(self, title: str, page: str = "", **_options: Any) -> None:
                self.title, self.page, self.shown = title, page, 0
                opened.append(self)

            def restore(self) -> None:
                pass

            def show(self) -> None:
                self.shown += 1

        opened: List[Window] = []
        monkeypatch.setattr(_main.webview, "windows", opened, raising=False)
        monkeypatch.setattr(_main.webview, "create_window", Window)
        Window("KiAssist")
        return opened

    @pytest.fixture
    def app(self, tmp_path, windows):
        api = _main.KiAssistAPI()
        api.server = LocalServer(api, tmp_path, key=server_key(), port=0, look=lambda: {})
        api.server.start()
        yield api
        api.shutdown()

    def test_opens_at_the_board(self, app, windows):
        events: List[Any] = []
        app.events.subscribe(events.append, dict)
        assert _main._show_running_dock(app.server.port)
        assert [window.title for window in windows] == ["KiAssist", "KiAssist dock"]
        assert windows[1].page.endswith("&place=window&view=board") and not events
        # The second time it is there, and has to be told.
        assert _main._show_running_dock(app.server.port)
        assert len(windows) == 2 and windows[1].shown == 1
        assert events == [{"type": "dock_view", "view": "board"}]

    def test_the_dock_opens_the_settings_in_the_main_window(self, app, windows):
        events: List[Any] = []
        app.events.subscribe(events.append, dict)
        assert app.open_main_window()["success"] and not events
        assert app.open_main_window("gemini")["success"] and app.open_main_window("")["success"]
        assert events == [{"type": "settings", "provider": "gemini"}, {"type": "settings", "provider": ""}]
        assert windows[0].shown == 3

    def test_unknown_page(self, app, windows):
        assert not app.open_dock("x&key=1")["success"] and len(windows) == 1

    def test_nothing_runs(self, server):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            assert not _main._show_running_dock(free.getsockname()[1])
        assert not _main._show_running_dock(server.port)  # has another key

    def test_start_with_the_dock(self, monkeypatch):
        asked: List[int] = []
        monkeypatch.setattr(sys, "argv", ["kiassist", "--dock"])
        monkeypatch.setenv("KIASSIST_PORT", "4242")
        monkeypatch.setattr(_main, "_show_running_dock", lambda port: asked.append(port) or True)
        monkeypatch.setattr(_main, "setup_logging", lambda **_options: pytest.fail("a second KiAssist starts"))
        _main.main()
        assert asked == [4242]
