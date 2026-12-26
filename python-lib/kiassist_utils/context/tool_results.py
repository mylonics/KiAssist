"""Fit tool results into the model's context without cutting them.

A cut string is worse than no answer: the model sees broken JSON, does not
know how much is missing, and may treat a partial parts list as the full one.
:class:`ToolResultPager` instead keeps whole records, says how many there are
in total, and keeps the full result so the model can ask for the next page.

A result that is too large comes back like this::

    {"status": "ok",
     "data": {"symbols": [ ...40 whole records... ]},
     "_pages": [{"result_id": "9f2c-3", "path": "data.symbols",
                 "offset": 0, "returned": 40, "total": 180, "next_offset": 40}]}
"""

from __future__ import annotations

import json
import secrets
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Tuple

#: Name of the tool that returns further pages.
PAGE_TOOL_NAME = "tool_result_page"

PAGE_TOOL_SCHEMA: Dict[str, Any] = {
    "name": PAGE_TOOL_NAME,
    "description": (
        "Get more of an earlier tool result that was too large to show in full. "
        "Such a result has a `_pages` list. Pass the `result_id` and `path` from "
        "it, and its `next_offset` as `offset`."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "result_id": {"type": "string"},
            "path": {"type": "string", "description": "The `path` given in `_pages`."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        },
        "required": ["result_id", "path"],
    },
}

#: Room kept for the ``_pages`` entry itself.
_PAGE_NOTE_CHARS = 330

_Path = Tuple[Any, ...]


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _format_path(path: _Path) -> str:
    return ".".join(str(part) for part in path)


def _child(value: Any, part: Any) -> Any:
    if isinstance(value, list):
        return value[int(part)]
    return value[part]


def _resolve(value: Any, path: str) -> Any:
    """Follow a dotted *path*; keys that contain dots are matched whole."""
    if not path:
        return value
    if isinstance(value, dict):
        for key in sorted((k for k in map(str, value)), key=len, reverse=True):
            if path == key or path.startswith(key + "."):
                return _resolve(value[key], path[len(key) + 1:])
        raise KeyError(path)
    if isinstance(value, list):
        head, _, rest = path.partition(".")
        return _resolve(value[int(head)], rest)
    raise KeyError(path)


def _items(value: Any) -> List[Any]:
    """Split a container into its records."""
    return list(value.items()) if isinstance(value, dict) else list(value)


def _join(value: Any, items: List[Any]) -> Any:
    return dict(items) if isinstance(value, dict) else list(items)


def _item_size(value: Any, item: Any) -> int:
    if isinstance(value, dict):
        return len(_dump(item[0])) + len(_dump(item[1])) + 4
    return len(_dump(item)) + 2


def _find_bulk(value: Any, path: _Path = ()) -> _Path:
    """Return the path of the part that makes *value* large.

    Descends while a single child holds most of the size, and stops at the
    container whose size comes from having many items.
    """
    if not isinstance(value, (dict, list)) or not value:
        return path
    pairs = list(value.items()) if isinstance(value, dict) else list(enumerate(value))
    sizes = [len(_dump(v)) for _k, v in pairs]
    biggest = max(range(len(pairs)), key=sizes.__getitem__)
    key, child = pairs[biggest]
    pageable = isinstance(child, (dict, list, str)) and bool(child)
    if pageable and sizes[biggest] * 2 > sum(sizes):
        return _find_bulk(child, path + (key,))
    # A dict with a few named fields is a record, not a collection: shorten
    # its largest field instead of dropping fields from it.
    if isinstance(value, dict) and len(pairs) <= 12 and pageable:
        return _find_bulk(child, path + (key,))
    return path


def _replace(value: Any, path: _Path, new: Any) -> Any:
    """Return a copy of *value* with the node at *path* replaced."""
    if not path:
        return new
    head, rest = path[0], path[1:]
    if isinstance(value, list):
        copy: Any = list(value)
    else:
        copy = dict(value)
    copy[head] = _replace(value[head], rest, new)
    return copy


class ToolResultPager:
    """Shortens tool results to whole records and serves the remaining pages.

    Args:
        max_chars: Largest result, in characters of JSON, given to the model.
        keep:      How many recent oversized results stay available.
    """

    def __init__(self, max_chars: int = 4_000, keep: int = 24) -> None:
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        self._max_chars = max_chars
        self._keep = keep
        self._results: "OrderedDict[str, Any]" = OrderedDict()
        self._next_id = 1
        # Set apart from another model's results: a chat can hold the ids of both.
        self._id_prefix = secrets.token_hex(2)
        self._lock = threading.Lock()

    @property
    def max_chars(self) -> int:
        return self._max_chars

    def fit(self, result: Any) -> str:
        """Return *result* as text no longer than the limit.

        Text that holds JSON is paged by its records like any other result.
        """
        text = result if isinstance(result, str) else _dump(result)
        if len(text) <= self._max_chars:
            return text
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                pass
            if not isinstance(result, (dict, list)):
                result = {"text": text}
        elif isinstance(result, list):
            result = {"items": result}
        else:
            # Work on plain JSON values from here on.
            result = json.loads(text)

        result_id = self._store(result)
        pages: List[Dict[str, Any]] = []
        shown = result
        for _ in range(8):  # one oversized part per pass
            room = self._max_chars - _PAGE_NOTE_CHARS * (len(pages) + 1)
            if len(_dump(shown)) + sum(len(_dump(p)) for p in pages) <= self._max_chars - 30:
                break
            path = _find_bulk(shown)
            node = shown
            for part in path:
                node = _child(node, part)
            if not isinstance(node, (dict, list, str)) or any(
                p["path"] == _format_path(path) for p in pages
            ):
                break
            others = len(_dump(shown)) - len(_dump(node))
            window, page = _window(node, _format_path(path), 0, room - others)
            shown = _replace(shown, path, window)
            pages.append({"result_id": result_id, "path": _format_path(path), **page})
        if not isinstance(shown, dict):
            shown = {"items": shown}
        return _dump({**shown, "_pages": pages})

    def page(self, result_id: str, path: str = "", offset: int = 0) -> Dict[str, Any]:
        """Return the records of a stored result that start at *offset*."""
        with self._lock:
            result = self._results.get(result_id)
            if result is not None:
                self._results.move_to_end(result_id)
        if result is None:
            return {
                "status": "error",
                "message": f"Result {result_id!r} is no longer kept. Run the tool again.",
            }
        try:
            node = _resolve(result, path)
        except (KeyError, IndexError, ValueError):
            return {"status": "error", "message": f"There is no {path!r} in result {result_id!r}."}
        if not isinstance(node, (dict, list, str)):
            return {"status": "ok", "data": node}
        window, page = _window(node, path, max(0, int(offset)), self._max_chars - _PAGE_NOTE_CHARS)
        return {
            "status": "ok",
            "data": window,
            "_pages": [{"result_id": result_id, "path": path, **page}],
        }

    def _store(self, result: Any) -> str:
        with self._lock:
            result_id = f"{self._id_prefix}-{self._next_id}"
            self._next_id += 1
            self._results[result_id] = result
            while len(self._results) > self._keep:
                self._results.popitem(last=False)
        return result_id


def _window(node: Any, path: str, offset: int, room: int) -> Tuple[Any, Dict[str, Any]]:
    """Take as much of *node* as fits in *room* characters, from *offset* on.

    Returns the part and its paging facts.  At least one record is always
    returned, so following ``next_offset`` always reaches the end.
    """
    if isinstance(node, str):
        return _text_window(node, offset, room)

    items = _items(node)
    taken: List[Any] = []
    note = ""
    used = 2
    for index, item in enumerate(items[offset:], start=offset):
        size = _item_size(node, item)
        if used + size > room:
            if taken:
                break
            # One record larger than a page: outline it, and say where the
            # whole of it can be read.
            key = item[0] if isinstance(node, dict) else index
            value = item[1] if isinstance(node, dict) else item
            outline = _outline(value)
            taken.append((key, outline) if isinstance(node, dict) else outline)
            full_path = f"{path}.{key}" if path else str(key)
            note = f"This record is larger than a page. Read it with path {full_path!r}."
            break
        taken.append(item)
        used += size
    end = offset + len(taken)
    page: Dict[str, Any] = {
        "offset": offset,
        "returned": len(taken),
        "total": len(items),
        "next_offset": end if end < len(items) else None,
    }
    if note:
        page["note"] = note
    elif left := len(items) - end:
        # The numbers alone were not enough: a parts list was given without its last lines.
        page["note"] = f"{left} more {'is' if left == 1 else 'are'} not shown. Get them with {PAGE_TOOL_NAME} if the user asked for all, or about one of them."
    return _join(node, taken), page


def _text_window(text: str, offset: int, room: int) -> Tuple[str, Dict[str, Any]]:
    """Page through a long text, ending at a line break where there is one."""
    end = min(len(text), offset + max(room - 2, 200))
    # Characters such as line breaks take more room once written as JSON.
    while end - offset > 200 and len(_dump(text[offset:end])) > room:
        end = offset + (end - offset) * 9 // 10
    if end < len(text):
        line_end = text.rfind("\n", offset + (end - offset) // 2, end)
        if line_end != -1:
            end = line_end + 1
    return text[offset:end], {
        "offset": offset,
        "returned": end - offset,
        "total": len(text),
        "next_offset": end if end < len(text) else None,
        "unit": "characters",
    }


def _outline(value: Any) -> Any:
    """Describe a record that does not fit on a page by itself."""
    if isinstance(value, dict):
        return {k: _describe(v) for k, v in list(value.items())[:12]}
    return _describe(value)


def _describe(value: Any) -> Any:
    if isinstance(value, dict):
        return f"<object with {len(value)} fields>"
    if isinstance(value, list):
        return f"<list of {len(value)}>"
    if isinstance(value, str) and len(value) > 60:
        return f"<text of {len(value):,} characters>"
    return value
