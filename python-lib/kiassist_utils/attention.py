"""Calls the user back when the assistant needs them or is finished, and they look at something else.

A long reply takes minutes.  The user goes on in KiCad or elsewhere meanwhile,
and does not see that a change waits for their answer.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional

from .config_keys import ConfigKeys
from .config_store import load_config
from .events import Event, EventHub

logger = logging.getLogger(__name__)

#: Work that is finished sooner is not worth a call.
_LONG_MS = 20_000
#: Another reply may follow at once, or the user may come back.
_PATIENCE = 1.0

_QUESTIONS = {
    "question": "The assistant has a question",
    "plan": "A plan waits for your answer",
    "budget": "The assistant asks if it should go on",
}


class Attention:
    """Follows what happens, and calls when nobody looks."""

    def __init__(
        self, events: EventHub, project: Callable[[], str], looking: Callable[[], bool],
        call: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        """
        Args:
            project: Returns the name of the open project.
            looking: Says if the user looks at a window of KiAssist.
            call:    Shows a title and a text, see :func:`call_user`.
        """
        self._project = project
        self._looking = looking
        self._call = call or call_user
        self._soon: Optional[threading.Timer] = None
        self._about = ""
        self._review_began: Optional[float] = None
        events.subscribe(self._follow, dict)

    @property
    def wanted(self) -> bool:
        """The user did not turn it off."""
        return load_config().get(ConfigKeys.CALL_BACK) is not False

    def _follow(self, event: Event) -> None:
        kind = event["type"]
        if kind in ("run_started", "run_finished") and event["run"]["side"]:
            return  # its answer is short, and does not end what the user waits for
        if kind == "run_started":
            self._about = event["run"]["user_text"]
            self._plan("")
        elif kind == "approval":
            self._plan("A change waits for your answer" if event["approval"] else "")
        elif kind == "question":
            self._plan(_QUESTIONS[event["question"]["kind"]] if event["question"] else "")
        elif kind == "run_finished":
            run = event["run"]
            title = "The reply stopped with a problem" if run["error"] else "The reply is finished"
            self._plan(title if run["worked_ms"] >= _LONG_MS and not run["cancelled"] else "")
        elif kind == "review":
            self._follow_review(event["review"])

    def _follow_review(self, review: Dict[str, Any]) -> None:
        if review["running"]:
            self._review_began = self._review_began or time.monotonic()
        elif self._review_began is not None:
            took, self._review_began = (time.monotonic() - self._review_began) * 1000, None
            if review["finished"] and took >= _LONG_MS:
                self._plan("The check of the design is finished", "")

    def _plan(self, title: str, about: Optional[str] = None) -> None:
        """Call in a moment, in place of what was planned before; without a title, do not call."""
        if self._soon is not None:
            self._soon.cancel()
            self._soon = None
        if title:
            text = ": ".join(filter(None, (self._project(), self._about if about is None else about)))
            self._soon = threading.Timer(_PATIENCE, self._now, (title, text))
            self._soon.daemon = True
            self._soon.start()

    def _now(self, title: str, text: str) -> None:
        if self._looking() or not self.wanted:
            return
        try:
            self._call(title, text)
        except Exception:  # noqa: BLE001 - the chat shows it as well
            logger.info("The user could not be called", exc_info=True)


def call_user(title: str, text: str) -> None:
    """Show a notification of the system, and mark KiAssist in the Dock or the taskbar."""
    text = text if len(text) <= 160 else f"{text[:157]}\u2026"
    if sys.platform == "darwin":
        _on_mac(title, text)
    elif sys.platform == "win32":
        _on_windows(title, text)
    elif program := shutil.which("notify-send"):
        subprocess.run([program, "--app-name=KiAssist", "--", title, text], check=False, timeout=10)


def _on_mac(title: str, text: str) -> None:
    from AppKit import NSApplication, NSInformationalRequest
    from Foundation import NSUserNotification, NSUserNotificationCenter
    from PyObjCTools import AppHelper

    def show() -> None:
        # The icon in the Dock jumps once.
        NSApplication.sharedApplication().requestUserAttention_(NSInformationalRequest)
        # Apple wants UserNotifications to be used instead, but that refuses apps
        # without a certificate of Apple's, which KiAssist does not have.
        center = NSUserNotificationCenter.defaultUserNotificationCenter()
        if center is None:
            return  # started from the source code; only an app can show notifications
        note = NSUserNotification.alloc().init()
        note.setTitle_(title)
        note.setInformativeText_(text)
        center.removeAllDeliveredNotifications()  # only the last one still counts
        center.deliverNotification_(note)

    AppHelper.callAfter(show)


def _on_windows(title: str, text: str) -> None:
    import ctypes
    from ctypes import wintypes

    import clr  # comes with pywebview
    import webview

    class FlashInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.UINT), ("window", wintypes.HWND), ("flags", wintypes.DWORD), ("count", wintypes.UINT),
            ("timeout", wintypes.DWORD),
        ]

    if webview.windows and (form := webview.windows[0].native):
        until_in_front = 0x2 | 0xC  # FLASHW_TRAY | FLASHW_TIMERNOFG
        info = FlashInfo(ctypes.sizeof(FlashInfo), form.Handle.ToInt64(), until_in_front, 0, 0)
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))

    clr.AddReference("System.Drawing")
    clr.AddReference("System.Windows.Forms")
    from System.Drawing import Icon
    from System.Windows.Forms import NotifyIcon, ToolTipIcon

    icon = NotifyIcon()
    try:
        icon.Icon = Icon.ExtractAssociatedIcon(sys.executable)
        icon.Text = "KiAssist"
        icon.Visible = True
        icon.ShowBalloonTip(10_000, title, text or " ", getattr(ToolTipIcon, "None"))
        time.sleep(10)  # it goes away with its icon
    finally:
        icon.Dispose()
