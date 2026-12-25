"""The local server behind every KiAssist window.

It serves the interface, runs backend calls and tells the windows what
happens.  The app's own window, the dock and the panel inside KiCad all use it
in the same way:

* ``GET /…``: the built interface.  Nothing in it is secret.
* ``POST /api/<method>``: calls a public method of the backend with a JSON list
  of arguments.  Needs the key.
* ``/events``: a WebSocket.  The window sends ``{"key": …}`` first and gets the
  current state, then lists of events (:mod:`.events`).  It also says if it
  wants to know about KiCad (``kicad``) and if it has the focus (``looking``).
* ``GET /<key>/.well-known/kicad-remote-provider``: tells KiCad's Remote Symbols
  panel which page to show.

It listens on this computer only.  Web pages the user visits could still try to
reach it, so requests that name another host or come from another page are
refused, and everything but the interface needs the key.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from .config_keys import ConfigKeys
from .config_store import load_config, update_config
from .events import Event, EventHub

logger = logging.getLogger(__name__)

#: pywebview's own port in earlier versions.  The interface keeps its settings
#: per address, so staying on it keeps them.
DEFAULT_PORT = 42001

#: Public methods of the backend that no window needs.
_NOT_FOR_WINDOWS = frozenset({"shutdown", "window_state", "get_api_key"})

_KEY_TIMEOUT = 10.0
#: How often KiCad is asked what is open and selected, in seconds.
_LOOK_INTERVAL = 1.0


def server_key() -> str:
    """Return the key of this installation; it is made on first use.

    It stays the same, because KiCad keeps it as part of the panel's address.
    KiCad also turns that address into lower case.
    """
    key = load_config().get(ConfigKeys.SERVER_KEY)
    if isinstance(key, str) and len(key) >= 32:
        return key
    key = secrets.token_hex(24)
    update_config({ConfigKeys.SERVER_KEY: key})
    return key


def _bind(port: int) -> socket.socket:
    """Return a socket on *port*, or on a free one when that is taken."""
    def attempt(number: int) -> socket.socket:
        found = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                found.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                found.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            found.bind(("127.0.0.1", number))
            found.listen(128)
            return found
        except OSError:
            found.close()
            raise

    try:
        return attempt(port)
    except OSError as exc:
        logger.warning("Port %d is taken (%s). KiAssist's panel in KiCad will not find KiAssist.", port, exc)
        return attempt(0)


class KiCadWatch:
    """Publishes a ``kicad`` event when something else is open or selected.

    KiCad does not tell by itself, so it is asked, but only while a window
    wants to know.
    """

    def __init__(self, events: EventHub, look: Callable[[], Dict[str, Any]]) -> None:
        self._events = events
        self._look = look
        self._watchers = 0
        self._changed = threading.Condition()
        self._closed = False
        self._last: Optional[Dict[str, Any]] = None
        self._thread: Optional[threading.Thread] = None

    def add(self) -> Optional[Dict[str, Any]]:
        """Start watching for one more window; returns what is known."""
        with self._changed:
            self._watchers += 1
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="kicad-watch", daemon=True)
                self._thread.start()
            self._changed.notify()
            return self._last

    def remove(self) -> None:
        with self._changed:
            self._watchers -= 1

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify()

    def _run(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closed or self._watchers > 0)
                if self._closed:
                    return
            try:
                seen = self._look()
            except Exception:  # noqa: BLE001 - KiCad may close at any moment
                logger.debug("Could not look at KiCad", exc_info=True)
                seen = {"documents": [], "selection": None, "busy": False}
            with self._events.lock:
                if seen != self._last:
                    self._last = seen
                    self._events.publish("kicad", **seen)
            with self._changed:
                self._changed.wait_for(lambda: self._closed, timeout=_LOOK_INTERVAL)


async def _read_away(receive: Any) -> None:
    """Read the rest of a request that is refused.  Windows drops the answer when something is left."""
    while (await receive()).get("more_body"):
        pass


class _OnlyFromHere:
    """Refuses requests for another host name or from another web page."""

    def __init__(self, app: Any, hosts: List[str], origins: List[str]) -> None:
        self._app = app
        self._hosts = hosts
        self._origins = origins

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = {name.decode("latin-1"): value.decode("latin-1") for name, value in scope["headers"]}
            origin = headers.get("origin")
            if headers.get("host") not in self._hosts or (origin is not None and origin not in self._origins):
                logger.warning("Refused a request for %s from %s", headers.get("host"), origin)
                if scope["type"] == "websocket":
                    await receive()
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await _read_away(receive)
                    await PlainTextResponse("Not allowed", status_code=403)(scope, receive, send)
                return
        await self._app(scope, receive, send)


class _Interface(StaticFiles):
    """The built interface.  Pages are checked for a new version every time."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        if not path.startswith("assets"):
            response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response


def _merge(events: List[Event]) -> List[Event]:
    """Join pieces of text that came in while the last message was sent."""
    merged: List[Event] = []
    for event in events:
        last = merged[-1] if merged else None
        if last and event["type"] in ("text", "thinking") and (
            (last["type"], last.get("stream_id")) == (event["type"], event["stream_id"])
        ):
            last["text"] += event["text"]
        else:
            merged.append(event)
    return merged


class LocalServer:
    """Serves one backend to any number of windows."""

    def __init__(
        self,
        api: Any,
        interface: Optional[Path],
        *,
        key: str,
        port: int = DEFAULT_PORT,
        dev_origin: str = "",
        look: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        """
        Args:
            api:        The backend.  Needs ``events`` and ``window_state()``.
            interface:  Folder with the built interface.
            key:        What a window has to know, see :func:`server_key`.
            port:       Preferred port.
            dev_origin: Address of the Vite server, which passes calls on here.
            look:       Returns what is open and selected in KiCad.
        """
        if look is None:
            from .kicad.selection import look
        self._api = api
        self._key = key
        self._socket = _bind(port)
        self.port: int = self._socket.getsockname()[1]
        self.address = f"http://127.0.0.1:{self.port}"
        self.watch = KiCadWatch(api.events, look)
        #: The windows that have the focus.
        self._looking: Set[WebSocket] = set()
        routes: List[Any] = [
            Route("/api/{method}", self._call, methods=["POST"]),
            Route("/{key}/.well-known/kicad-remote-provider", self._provider),
            WebSocketRoute("/events", self._follow),
        ]
        if interface is not None:
            routes.append(Mount("/", _Interface(directory=interface, html=True)))
        names = [f"127.0.0.1:{self.port}", f"localhost:{self.port}"]
        origins = [f"http://{name}" for name in names] + ([dev_origin.rstrip("/")] if dev_origin else [])
        self._server = uvicorn.Server(uvicorn.Config(
            _OnlyFromHere(Starlette(routes=routes), names, origins),
            log_config=None, access_log=False, server_header=False, timeout_graceful_shutdown=1,
        ))
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [self._socket]}, name="local-server", daemon=True,
        )

    # ----------------------------------------------------------- addresses

    def page(self, name: str = "index.html", base: str = "", **options: str) -> str:
        """Return the address of a page, with the key where no server sees it."""
        fragment = "&".join(f"{key}={value}" for key, value in {"key": self._key, **options}.items())
        return f"{(base or self.address).rstrip('/')}/{name}#{fragment}"

    @property
    def looking(self) -> bool:
        """True while the user looks at one of KiAssist's windows."""
        return bool(self._looking)

    @property
    def panel_address(self) -> str:
        """What KiCad's Remote Symbols panel has to be given."""
        return f"{self.address}/{self._key}"

    # ----------------------------------------------------------- lifecycle

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("The local server did not start.")
            time.sleep(0.01)

    def stop(self) -> None:
        self.watch.close()
        self._server.should_exit = True
        if self._thread.is_alive():
            self._thread.join(timeout=4)

    # -------------------------------------------------------------- routes

    def _knows_key(self, given: Any) -> bool:
        return isinstance(given, str) and hmac.compare_digest(given.encode(), self._key.encode())

    async def _call(self, request: Request) -> Response:
        if not self._knows_key(request.headers.get("authorization", "").removeprefix("Bearer ")):
            await _read_away(request.receive)
            return JSONResponse({"error": "The key is missing or wrong."}, status_code=401)
        name = request.path_params["method"]
        method = getattr(type(self._api), name, None)
        if name.startswith("_") or name in _NOT_FOR_WINDOWS or not callable(method):
            await _read_away(request.receive)
            return JSONResponse({"error": f"There is no method {name}."}, status_code=404)
        try:
            arguments = json.loads(await request.body() or b"[]")
        except ValueError:
            arguments = None
        if not isinstance(arguments, list):
            return JSONResponse({"error": "Arguments must be a JSON list."}, status_code=400)
        try:
            result = await run_in_threadpool(getattr(self._api, name), *arguments)
        except Exception as exc:  # noqa: BLE001 - the window shows it
            logger.exception("%s failed", name)
            return JSONResponse({"error": str(exc) or type(exc).__name__}, status_code=500)
        body = json.dumps({"result": result}, ensure_ascii=False, default=str)
        return Response(body.encode("utf-8", "replace"), media_type="application/json")

    async def _provider(self, request: Request) -> Response:
        if not self._knows_key(request.path_params["key"]):
            return PlainTextResponse("Not found", status_code=404)
        return JSONResponse({
            "provider_name": "KiAssist",
            "provider_version": "1",
            "api_base_url": self.address,
            "panel_url": self.page("dock.html", place="panel"),
            "allow_insecure_localhost": True,
            "auth": {"type": "none"},
            "capabilities": {"web_ui_v1": True, "inline_payloads_v1": True},
            "max_download_bytes": 10 * 1024 * 1024,
            "supported_asset_types": ["symbol", "footprint", "3dmodel"],
        })

    async def _follow(self, window: WebSocket) -> None:
        await window.accept()
        try:
            first = await asyncio.wait_for(window.receive_json(), _KEY_TIMEOUT)
        except (asyncio.TimeoutError, ValueError, KeyError, WebSocketDisconnect):
            first = None
        if not isinstance(first, dict) or not self._knows_key(first.get("key")):
            await window.close(code=1008)
            return

        loop = asyncio.get_running_loop()
        waiting: asyncio.Queue[Event] = asyncio.Queue()
        state, unsubscribe = self._api.events.subscribe(
            lambda event: loop.call_soon_threadsafe(waiting.put_nowait, event), self._api.window_state,
        )
        watching = False

        async def send() -> None:
            await window.send_text(json.dumps([state], ensure_ascii=False, default=str))
            while True:
                events = [await waiting.get()]
                while not waiting.empty():
                    events.append(waiting.get_nowait())
                await window.send_text(json.dumps(_merge(events), ensure_ascii=False, default=str))

        async def receive() -> None:
            nonlocal watching
            message = first
            while True:
                wants = bool(message.get("kicad", watching)) if isinstance(message, dict) else watching
                if wants and not watching:
                    if known := self.watch.add():
                        waiting.put_nowait({"type": "kicad", **known})
                elif watching and not wants:
                    self.watch.remove()
                watching = wants
                if isinstance(message, dict) and "looking" in message:
                    (self._looking.add if message["looking"] else self._looking.discard)(window)
                message = await window.receive_json()

        tasks: List[Awaitable[None]] = [asyncio.create_task(send()), asyncio.create_task(receive())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            unsubscribe()
            self._looking.discard(window)
            if watching:
                self.watch.remove()
            for task in tasks:
                task.cancel()
            for problem in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(problem, Exception) and not isinstance(problem, WebSocketDisconnect):
                    logger.error("A window's events stopped", exc_info=problem)
