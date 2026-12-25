"""Append-only JSONL conversation history store.

Each project stores its conversation history in
``{project_dir}/.kiassist/history.jsonl``.  Every message is written as a
single JSON line so that the file is always in a consistent state even after a
crash.

Schema of each line::

    {
        "id":         "9f1c...",       // stable entry id (absent in old files)
        "session_id": "abc123",
        "timestamp":  "2024-01-15T10:30:00.000000",
        "role":       "user" | "assistant" | "tool",
        "content":    "...",
        "tool_calls": [...],   // serialised AIToolCall dicts, may be []
        "tool_results": [...], // serialised AIToolResult dicts, may be []
        "token_count": 42,     // provider-reported tokens for this turn, or 0
        "images":     [...],   // optional; pictures of a user message, as files
                               // in the folder "images" next to this one
        "meta":       {...},   // optional display data (thinking, tools used,
                               // provider/model, usage, error) for the UI
        "ui_only":    true     // optional; shown in the UI, never sent to
                               // the model (e.g. error cards)
    }

Names that the user or a model gave to chats are in ``titles.json`` next to it.

Example usage::

    store = ConversationStore("/path/to/project")
    session_id = store.new_session()

    store.append(session_id, AIMessage(role="user", content="Hello"))
    messages = store.load_session(session_id)

    sessions = store.list_sessions()
    store.purge_old(max_sessions=100)
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Any

from ..ai.base import AIImage, AIMessage, AIToolCall, AIToolResult
from ..config_store import keep_private


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------


def _tool_call_to_dict(tc: AIToolCall) -> Dict[str, Any]:
    return {"id": tc.id, "name": tc.name, "arguments": tc.arguments}


def _tool_result_to_dict(tr: AIToolResult) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "tool_call_id": tr.tool_call_id,
        "content": tr.content,
        "is_error": tr.is_error,
    }
    if tr.tool_names:
        entry["tool_names"] = list(tr.tool_names)
    return entry


def _tool_call_from_dict(d: Dict[str, Any]) -> AIToolCall:
    return AIToolCall(id=d["id"], name=d["name"], arguments=d.get("arguments", {}))


def _tool_result_from_dict(d: Dict[str, Any]) -> AIToolResult:
    return AIToolResult(
        tool_call_id=d["tool_call_id"],
        content=d.get("content", ""),
        is_error=d.get("is_error", False),
        tool_names=list(d.get("tool_names") or []),
    )


def whole_tool_calls(msgs: List[AIMessage]) -> List[AIMessage]:
    """Make every assistant tool call be answered by exactly its results.

    OpenAI and Anthropic reject a request (HTTP 400) when an assistant
    ``tool_calls`` turn is not immediately followed by results for each call
    id, or when a tool result has no matching call.  History trimming,
    cancellations and crashes can all produce such orphans; this drops the
    unmatched halves while keeping any assistant text.
    """
    result: List[AIMessage] = []
    i = 0
    while i < len(msgs):
        m = msgs[i]
        if m.role == "assistant" and m.tool_calls:
            nxt = msgs[i + 1] if i + 1 < len(msgs) else None
            if nxt is not None and nxt.role == "tool":
                result_ids = {tr.tool_call_id for tr in nxt.tool_results}
                call_ids = {tc.id for tc in m.tool_calls}
                calls = [tc for tc in m.tool_calls if tc.id in result_ids]
                results = [tr for tr in nxt.tool_results if tr.tool_call_id in call_ids]
                if calls and len(calls) == len(m.tool_calls) and len(results) == len(nxt.tool_results):
                    result.extend((m, nxt))
                elif calls:
                    result.append(AIMessage(role="assistant", content=m.content, tool_calls=calls))
                    result.append(AIMessage(role="tool", tool_results=results))
                elif m.content:
                    result.append(AIMessage(role="assistant", content=m.content))
                i += 2
                continue
            if m.content:
                result.append(AIMessage(role="assistant", content=m.content))
            i += 1
            continue
        if m.role == "tool":
            i += 1  # orphaned results
            continue
        result.append(m)
        i += 1
    return result


def _message_to_entry(
    session_id: str,
    message: AIMessage,
    token_count: int = 0,
    meta: Optional[Dict[str, Any]] = None,
    ui_only: bool = False,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "session_id": session_id,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "role": message.role,
        "content": message.content,
        "tool_calls": [_tool_call_to_dict(tc) for tc in message.tool_calls],
        "tool_results": [_tool_result_to_dict(tr) for tr in message.tool_results],
        "token_count": token_count,
    }
    if meta:
        entry["meta"] = meta
    if ui_only:
        entry["ui_only"] = True
    return entry


def _entry_to_message(entry: Dict[str, Any]) -> AIMessage:
    return AIMessage(
        role=entry["role"],
        content=entry.get("content", ""),
        tool_calls=[_tool_call_from_dict(d) for d in entry.get("tool_calls", [])],
        tool_results=[
            _tool_result_from_dict(d) for d in entry.get("tool_results", [])
        ],
    )


def _shown_text(entry: Dict[str, Any]) -> str:
    """Return the text of an entry as a window shows it.

    The content of a message can go on with what only the model gets, such as
    the selection in KiCad.
    """
    meta = entry.get("meta") or {}
    added = ", ".join(one["label"] for one in meta.get("added") or [])
    return str(meta.get("display_text") or added or entry.get("content") or "")


def _around(text: str, word: str) -> str:
    """Return the piece of *text* with *word* in it, on one line."""
    text = " ".join(text.split())
    at = text.lower().find(word)
    start = max(0, at - 30)
    start = start and text.rfind(" ", 0, start) + 1
    return ("\u2026" if start else "") + text[start:start + 120]


def _global_home() -> Path:
    from ..config_store import kiassist_home

    return kiassist_home()


# One lock per history file: the streaming thread appends while UI calls
# may rewrite (truncate / purge) the same file.
_FILE_LOCKS: Dict[str, threading.RLock] = {}
_FILE_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = _FILE_LOCKS[key] = threading.RLock()
        return lock


# ---------------------------------------------------------------------------
# ConversationStore
# ---------------------------------------------------------------------------


class ConversationStore:
    """Append-only JSONL conversation history for a KiAssist project.

    Args:
        project_path: Path to the ``.kicad_pro`` file or project directory.
                      The store is created at
                      ``{project_dir}/.kiassist/history.jsonl``.

    Entries are appended to the history file in JSON Lines format using a
    standard ``open(..., "a")`` call.  The class provides no additional
    cross-process or multi-thread safety guarantees beyond normal file-system
    semantics.
    """

    def __init__(self, project_path: str | Path, store_dir: Optional[str | Path] = None) -> None:
        p = Path(project_path)
        self._project_dir: Path = p.parent if p.is_file() else p
        self._store_dir: Path = Path(store_dir) if store_dir else self._project_dir / ".kiassist"
        self._history_path: Path = self._store_dir / "history.jsonl"

    @classmethod
    def global_store(cls) -> "ConversationStore":
        """History used when no project is selected (``<kiassist home>``)."""
        home = _global_home()
        return cls(home, store_dir=home)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def history_path(self) -> Path:
        """Absolute path to the JSONL history file."""
        return self._history_path

    def new_session(self) -> str:
        """Generate and return a new unique session ID (UUID4 hex)."""
        return uuid.uuid4().hex

    def append(
        self,
        session_id: str,
        message: AIMessage,
        token_count: int = 0,
        meta: Optional[Dict[str, Any]] = None,
        ui_only: bool = False,
    ) -> str:
        """Append *message* to the history file and return its entry id.

        Args:
            session_id:  Session this message belongs to.
            message:     :class:`~kiassist_utils.ai.base.AIMessage` to record.
            token_count: Provider-reported token count for this turn (0 if
                         unknown).
            meta:        Optional display metadata for the UI.
            ui_only:     Store for display only; never sent to the model.
        """
        self._ensure_store_dir()
        entry = _message_to_entry(session_id, message, token_count, meta, ui_only)
        with _lock_for(self._history_path):
            if message.images:
                entry["images"] = [self._save_image(image) for image in message.images]
            line = json.dumps(entry, ensure_ascii=False) + "\n"
            with open(self._history_path, "a", encoding="utf-8") as fh:
                fh.write(line)

        # Auto-purge when the history file exceeds 10 MB to prevent
        # unbounded growth.
        _MAX_HISTORY_BYTES = 10 * 1024 * 1024
        try:
            if self._history_path.stat().st_size > _MAX_HISTORY_BYTES:
                self.purge_old()
        except OSError:
            pass
        return entry["id"]

    def load_session(self, session_id: str) -> List[AIMessage]:
        """Return all messages for *session_id* in chronological order.

        Args:
            session_id: Session to load.

        Returns:
            Ordered list of :class:`~kiassist_utils.ai.base.AIMessage`.
            Returns an empty list if the session is not found or the file does
            not exist.
        """
        messages: List[AIMessage] = []
        for entry in self._iter_entries():
            if entry.get("session_id") == session_id:
                messages.append(self.message_of(entry))
        return messages

    def message_of(self, entry: Dict[str, Any]) -> AIMessage:
        """Return an entry as the model gets it, with its pictures."""
        message = _entry_to_message(entry)
        for saved in entry.get("images") or []:
            try:
                message.images.append(AIImage((self._image_dir / saved["file"]).read_bytes(), saved["media_type"]))
            except (OSError, KeyError):
                message.content += "\n\n[A picture was here, but its file is gone.]"
        return message

    @property
    def _image_dir(self) -> Path:
        return self._store_dir / "images"

    def _save_image(self, image: AIImage) -> Dict[str, str]:
        name = f"{hashlib.sha256(image.data).hexdigest()[:24]}.{image.media_type.rsplit('/', 1)[-1]}"
        file = self._image_dir / name
        if not file.exists():
            self._image_dir.mkdir(parents=True, exist_ok=True)
            file.write_bytes(image.data)
        return {"file": name, "media_type": image.media_type}

    def image_url(self, name: str) -> str:
        """Return a saved picture for a window to show, or ``""`` when it is gone."""
        file = self._image_dir / Path(name).name
        try:
            return AIImage(file.read_bytes(), f"image/{file.suffix[1:]}").data_url
        except OSError:
            return ""

    def load_session_entries(self, session_id: str) -> List[Dict[str, Any]]:
        """Return the raw entries of *session_id* (each with an ``id``).

        Entries written before ids existed get a positional id
        (``legacy-<n>``) that :meth:`truncate_from` understands.
        """
        entries: List[Dict[str, Any]] = []
        for entry in self._iter_entries():
            if entry.get("session_id") == session_id:
                entry.setdefault("id", f"legacy-{len(entries)}")
                entries.append(entry)
        return entries

    def truncate_from(self, session_id: str, entry_id: str) -> int:
        """Delete entry *entry_id* of *session_id* and everything after it.

        Used to rewind a conversation before regenerating or editing a turn.
        Returns the number of entries removed (0 if the id is unknown).
        """
        with _lock_for(self._history_path):
            kept: List[Dict[str, Any]] = []
            index_in_session = 0
            cutting = False
            removed = 0
            for entry in list(self._iter_entries()):
                if entry.get("session_id") != session_id:
                    kept.append(entry)
                    continue
                eid = entry.get("id") or f"legacy-{index_in_session}"
                index_in_session += 1
                if eid == entry_id:
                    cutting = True
                if cutting:
                    removed += 1
                else:
                    kept.append(entry)
            if removed:
                self._rewrite(kept)
            return removed

    def add_to_message(self, session_id: str, entry_id: str, note: str) -> None:
        """Add *note* to a user message for the model.  Windows go on showing the message as it was."""
        with _lock_for(self._history_path):
            entries = list(self._iter_entries())
            for entry in entries:
                if entry.get("id") == entry_id and entry.get("session_id") == session_id:
                    text = entry.get("content", "")
                    entry["meta"] = {"display_text": text, **(entry.get("meta") or {})}
                    entry["content"] = f"{text}\n\n{note}"
                    self._rewrite(entries)
                    return

    def last_plan(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Return the plan of a session as its last reply left it."""
        plan = None
        for entry in self._iter_entries():
            if entry.get("session_id") == session_id:
                plan = (entry.get("meta") or {}).get("plan") or plan
        return plan

    def list_sessions(self, words: str = "") -> List[Dict[str, Any]]:
        """Return metadata for every session in the history file.

        Args:
            words: Return only those with all of these words in what was said.

        Returns:
            List of dicts (one per unique session_id) with keys:

            * ``session_id`` — unique identifier
            * ``started_at`` — ISO timestamp of the first message
            * ``last_at``    — ISO timestamp of the last message
            * ``message_count`` — total number of messages
            * ``question_count`` — how many of them the user wrote
            * ``title``      — its name, or else the first of those, as it was typed
            * ``named``      — whether it was given that name
            * ``ended``      — ``failed`` or ``stopped`` when its last reply was
            * ``found``      — with *words*, the text around one of them, unless
              the title has it
        """
        wanted = words.lower().split()
        texts: Dict[str, List[str]] = {}
        sessions: Dict[str, Dict[str, Any]] = {}
        for entry in self._iter_entries():
            sid = entry.get("session_id", "")
            ts = entry.get("timestamp", "")
            session = sessions.setdefault(sid, {
                "session_id": sid, "started_at": ts, "message_count": 0, "question_count": 0, "named": False, "ended": "",
            })
            session["last_at"] = ts
            session["message_count"] += 1
            text = "" if entry.get("role") == "tool" else _shown_text(entry)
            meta = entry.get("meta") or {}
            if entry.get("role") == "user" and entry.get("content"):
                session["question_count"] += 1
                session["ended"] = ""
                session.setdefault("title", text if len(text) <= 80 else f"{text[:79]}\u2026")
            elif "beside" not in meta:
                session["ended"] = "failed" if meta.get("error") else "stopped" if meta.get("cancelled") else ""
            if wanted:
                texts.setdefault(sid, []).extend((text, str(meta.get("beside") or "")))
        for sid, title in self._titles().items():
            if sid in sessions:
                sessions[sid].update(title=title, named=True)
        if not wanted:
            return list(sessions.values())
        found = []
        for sid, session in sessions.items():
            title = session.get("title", "").lower()
            said = [text.lower() for text in texts[sid]]
            if all(word in title or any(word in text for text in said) for word in wanted):
                missing = next((word for word in wanted if word not in title), "")
                place = next((text for text in texts[sid] if missing in text.lower()), "") if missing else ""
                found.append({**session, "found": _around(place, missing) if missing else ""})
        return found

    # ------------------------------------------------------------- names

    @property
    def _titles_path(self) -> Path:
        return self._store_dir / "titles.json"

    def _titles(self) -> Dict[str, str]:
        try:
            titles = json.loads(self._titles_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(sid): str(title) for sid, title in titles.items()} if isinstance(titles, dict) else {}

    def _write_titles(self, titles: Dict[str, str]) -> None:
        self._replace(self._titles_path, [json.dumps(titles, ensure_ascii=False, indent=1)])

    def set_title(self, session_id: str, title: str, by_user: bool = True) -> bool:
        """Give a session a name; without one, it goes by its first message again.

        A name that was found for the user does not replace one that they gave.
        """
        with _lock_for(self._history_path):
            titles = self._titles()
            if not by_user and session_id in titles:
                return False
            titles.pop(session_id, None)
            if title:
                titles[session_id] = title
            self._write_titles(titles)
        return True

    def purge_old(self, max_sessions: int = 100) -> int:
        """Remove the oldest sessions so that at most *max_sessions* remain.

        Args:
            max_sessions: Maximum number of sessions to retain.

        Returns:
            Number of sessions removed.
        """
        with _lock_for(self._history_path):
            return self._purge_old_locked(max_sessions)

    def _purge_old_locked(self, max_sessions: int) -> int:
        all_entries = list(self._iter_entries())
        if not all_entries:
            return 0

        # Collect session IDs in first-seen order
        seen_order: List[str] = []
        seen_set: set = set()
        for entry in all_entries:
            sid = entry.get("session_id", "")
            if sid and sid not in seen_set:
                seen_order.append(sid)
                seen_set.add(sid)

        if len(seen_order) <= max_sessions:
            return 0

        sessions_to_remove = set(seen_order[: len(seen_order) - max_sessions])
        kept = [e for e in all_entries if e.get("session_id") not in sessions_to_remove]

        self._rewrite(kept)
        return len(sessions_to_remove)

    def delete_session(self, session_id: str) -> int:
        """Remove all entries for *session_id* from the history.

        Returns:
            Number of entries deleted.
        """
        with _lock_for(self._history_path):
            all_entries = list(self._iter_entries())
            kept = [e for e in all_entries if e.get("session_id") != session_id]
            removed = len(all_entries) - len(kept)
            if removed:
                self._rewrite(kept)
            return removed

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_store_dir(self) -> None:
        self._store_dir.mkdir(parents=True, exist_ok=True)
        if self._store_dir.name == ".kiassist" and self._store_dir != _global_home():
            keep_private(self._store_dir)

    def _iter_entries(self):
        """Yield parsed JSON dicts from the history file, skipping bad lines."""
        if not self._history_path.exists():
            return
        with open(self._history_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue  # skip corrupted lines

    def _rewrite(self, entries: List[Dict[str, Any]]) -> None:
        """Overwrite the history file with *entries*.

        Uses a unique temporary file in the same directory for an atomic
        replace.  This avoids a fixed ``.jsonl.tmp`` path that two concurrent
        processes could collide on.
        """
        self._replace(self._history_path, [json.dumps(entry, ensure_ascii=False) for entry in entries])
        self._remove_unused_images(entries)
        titles, there = self._titles(), {entry.get("session_id") for entry in entries}
        if not titles.keys() <= there:
            self._write_titles({sid: title for sid, title in titles.items() if sid in there})

    def _replace(self, path: Path, lines: List[str]) -> None:
        """Overwrite *path* with *lines*, all at once."""
        self._ensure_store_dir()
        tmp_fd, tmp_path_str = tempfile.mkstemp(
            dir=path.parent, suffix=".tmp"
        )
        tmp_path = Path(tmp_path_str)
        try:
            # Transfer ownership of tmp_fd to the file object immediately so
            # that any failure (including errors inside fdopen itself) still
            # results in the fd being closed via the except branch below.
            fh = os.fdopen(tmp_fd, "w", encoding="utf-8")
            tmp_fd = None  # ownership transferred; don't double-close
            with fh:
                fh.writelines(f"{line}\n" for line in lines)
            os.replace(tmp_path, path)
        except (OSError, IOError, ValueError):
            if tmp_fd is not None:
                os.close(tmp_fd)
            tmp_path.unlink(missing_ok=True)
            raise

    def _remove_unused_images(self, entries: List[Dict[str, Any]]) -> None:
        if not self._image_dir.is_dir():
            return
        used = {image.get("file") for entry in entries for image in entry.get("images") or []}
        for file in self._image_dir.iterdir():
            if file.name not in used:
                file.unlink(missing_ok=True)
