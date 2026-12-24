"""Process helpers for child servers (llama-server) that must not outlive KiAssist.

* :func:`child_popen_kwargs` / :func:`bind_child_lifetime` make a child
  process die with its parent — a kill-on-close Job Object on Windows and
  ``PR_SET_PDEATHSIG`` on Linux.  (macOS has no equivalent; the app's
  shutdown hook stops the server there.)
* :func:`process_name` / :func:`pid_alive` / :func:`kill_pid` let us verify
  and stop a server left behind by an earlier session using the pid we
  recorded, without killing an unrelated process that reused the pid.
* :func:`find_listening_pid` identifies whoever occupies a TCP port so the
  UI can offer to stop a stray server.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import signal
import subprocess
import sys
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"


def _no_window_kwargs() -> Dict[str, Any]:
    if _IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}  # type: ignore[attr-defined]
    return {}


# ---------------------------------------------------------------------------
# Child lifetime binding
# ---------------------------------------------------------------------------

_libc = None
if sys.platform.startswith("linux"):
    try:
        _libc = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError:  # pragma: no cover - exotic libc
        _libc = None


def _set_pdeathsig() -> None:  # pragma: no cover - runs in the forked child
    if _libc is not None:
        _libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG = 1


def child_popen_kwargs() -> Dict[str, Any]:
    """Extra ``subprocess.Popen`` kwargs for a server child process."""
    kwargs = _no_window_kwargs()
    if _libc is not None:
        kwargs["preexec_fn"] = _set_pdeathsig
    return kwargs


_KERNEL32 = None


def _kernel32():
    """kernel32 with argtypes set so HANDLEs are passed at full width."""
    global _KERNEL32
    if _KERNEL32 is None:
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        _KERNEL32 = k
    return _KERNEL32


class _JobHandle:
    """Owns a Windows Job Object; closing it kills every assigned process."""

    def __init__(self, handle: int) -> None:
        self.handle = handle

    def close(self) -> None:
        if self.handle:
            _kernel32().CloseHandle(self.handle)
            self.handle = 0


def bind_child_lifetime(proc: subprocess.Popen) -> Optional[_JobHandle]:
    """Tie *proc*'s lifetime to ours (Windows Job Object).

    Returns the job handle, which the caller must keep referenced for as
    long as the child should live.  Returns ``None`` on other platforms or
    if the job could not be created (the shutdown hook still applies).
    """
    if not _IS_WINDOWS:
        return None
    try:
        from ctypes import wintypes

        kernel32 = _kernel32()

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info),  # JobObjectExtendedLimitInformation
        )
        if ok and kernel32.AssignProcessToJobObject(job, int(proc._handle)):  # type: ignore[attr-defined]
            return _JobHandle(job)
        kernel32.CloseHandle(job)
    except Exception as exc:  # noqa: BLE001 - best effort
        logger.debug("Could not bind child lifetime: %s", exc)
    return None


# ---------------------------------------------------------------------------
# Pid inspection / termination
# ---------------------------------------------------------------------------

def process_name(pid: int) -> Optional[str]:
    """Return the executable base name for *pid*, or ``None`` if not running."""
    if pid <= 0:
        return None
    if _IS_WINDOWS:
        from ctypes import wintypes

        kernel32 = _kernel32()
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                return None  # exited (259 == STILL_ACTIVE)
            return os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="],
                             capture_output=True, text=True)
        name = out.stdout.strip()
        return os.path.basename(name) if name else None


def pid_alive(pid: int) -> bool:
    return process_name(pid) is not None


def kill_pid(pid: int, timeout: float = 5.0) -> bool:
    """Terminate *pid* (and its children on Windows). Returns True if gone."""
    if not pid_alive(pid):
        return True
    if _IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, **_no_window_kwargs())
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return not pid_alive(pid)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    if not _IS_WINDOWS:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return not pid_alive(pid)


def find_listening_pid(port: int) -> Optional[int]:
    """Return the pid listening on TCP *port* (localhost), if discoverable."""
    try:
        if _IS_WINDOWS:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 text=True, timeout=10, **_no_window_kwargs()).stdout
            pattern = re.compile(rf"^\s*TCP\s+\S+:{port}\s+\S+\s+LISTENING\s+(\d+)", re.M)
            m = pattern.search(out)
            return int(m.group(1)) if m else None
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                             capture_output=True, text=True, timeout=10).stdout
        first = out.strip().splitlines()
        return int(first[0]) if first else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
