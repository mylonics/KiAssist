"""The process of a KiCad without a window: started, waited for, and ended with KiAssist."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Iterator, Tuple

from google.protobuf.empty_pb2 import Empty
from kipy.client import KiCadClient
from kipy.errors import KiCadError as KipyError
from kipy.proto.common import commands
from kipy.server import KiCadServer

from ..proc_utils import bind_child_lifetime, kill_pid, pid_alive

logger = logging.getLogger(__name__)

#: The process that started a KiCad is part of the name of its socket.
_SOCKET = re.compile(r"(\d+)-[0-9a-f]{8}\.sock")


def _folder() -> Path:
    """Return the folder of the sockets.  The path of a socket has to be short."""
    return Path(tempfile.gettempdir()) / "kicad" / "kiassist"


class Server(KiCadServer):
    """A KiCad that is noticed as soon as it answers.

    ``kipy`` asks it only five times a second, and it is ready in between.
    """

    def __init__(self, kicad_cli_path: str, file_path: str = "") -> None:
        socket = _folder() / f"{os.getpid()}-{uuid.uuid4().hex[:8]}.sock"
        super().__init__(kicad_cli_path, file_path=file_path or None, socket_path=str(socket))
        self._job = None

    def start(self) -> None:
        _folder().mkdir(parents=True, exist_ok=True)
        super().start()
        self._job = bind_child_lifetime(self._process)

    def stop(self) -> None:
        super().stop()
        if self._job:
            self._job.close()
            self._job = None

    def wait_for_ready(self, timeout_s: float = 15.0) -> str:
        if os.name == "nt":  # a pipe there, which is no file
            return super().wait_for_ready(timeout_s)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and self._process.poll() is None:
            if os.path.exists(self._socket_path):
                probe = KiCadClient(self.socket_url, "kiassist-probe", "", 2_000)
                try:
                    probe.send(commands.Ping(), Empty)
                    return self._socket_path
                except KipyError as exc:
                    self._last_probe_error = str(exc)
                finally:
                    probe.close()
            time.sleep(0.005)
        # Stops it, and raises an error with what it said.
        return super().wait_for_ready(0)


def _running() -> Iterator[Tuple[int, int]]:
    """Yield each KiCad that a KiAssist started, as the process of the KiAssist and its own."""
    listed = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, timeout=10, errors="replace")
    named = re.compile(rf"\s*(\d+)\s.*\sapi-server --socket {re.escape(str(_folder()))}/{_SOCKET.pattern}(?:\s|$)")
    for line in listed.stdout.splitlines():
        if match := named.match(line):
            yield int(match[2]), int(match[1])


def end_leftovers() -> None:
    """End each KiCad whose KiAssist was killed and could not do it.

    Windows does so by itself, see :func:`bind_child_lifetime`.
    """
    if os.name == "nt":
        return
    try:
        for owner, pid in _running():
            if not pid_alive(owner):
                logger.info("Ending KiCad %d, which KiAssist %d left behind", pid, owner)
                kill_pid(pid)
        for socket in _folder().glob("*.sock"):
            if (match := _SOCKET.fullmatch(socket.name)) and not pid_alive(int(match[1])):
                socket.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Could not look for KiCads that were left behind: %s", exc)
