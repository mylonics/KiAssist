"""Generic S-expression tokenizer, parser, and serializer for KiCad files.

KiCad file format notes (v6+):
  - All user-visible strings are double-quoted.
  - Escape sequences: \\\\, \\", \\n, \\t.
  - Numbers use '.' as decimal separator.
  - Schematic / symbol coordinates: 4 decimal places.
  - PCB / footprint coordinates: 6 decimal places.
  - Unquoted atoms are keywords / boolean flags: yes, no, default, italic …

The parser returns a nested list where each S-expression becomes a Python list:

    (wire (pts (xy 0 0) (xy 2.54 0)))

becomes::

    ["wire", ["pts", ["xy", 0.0, 0.0], ["xy", 2.54, 0.0]]]

Quoted strings are returned as :class:`QStr` instances so the serializer can
distinguish them from unquoted identifiers when writing back.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Union


class QStr(str):
    """A string that was originally double-quoted in the S-expression source.

    Serialized back with surrounding double-quotes and proper escaping.
    """


# Public type alias for an S-expression node.
SExpr = Union["QStr", str, int, float, List]

# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

#: A quoted string, a parenthesis or an unquoted atom.  A quote that is left over belongs to a string without an end.
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[()]|[^ \t\n\r()"]+|"', re.DOTALL)
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_ESCAPES = {
    "n": "\n",
    "t": "\t",
    '"': '"',
    "\\": "\\",
    "r": "\r",
}


def _atom(token: str) -> SExpr:
    """Return the value of a token that is no parenthesis."""
    if token[0] == '"':
        inside = token[1:-1]
        if "\\" in inside:
            inside = _ESCAPE.sub(lambda found: _ESCAPES.get(found[1], found[0]), inside)
        return QStr(inside)
    # Try to interpret as number — int first, then float (handles sci notation)
    try:
        return int(token)
    except ValueError:
        try:
            return float(token)
        except ValueError:
            return token  # plain str — unquoted identifier


def _expressions(text: str, skip_stray: bool = False) -> List[SExpr]:
    """Return the expressions in *text* that are in no other one.

    With *skip_stray*, a ``)`` too many after the first expression does not matter.
    """
    found: List[Any] = []
    current, above = found, []
    # Files repeat the same few words and numbers all the time, so each is only worked out once.
    known: Dict[str, SExpr] = {}
    for token in _TOKEN.findall(text):
        if token == "(":
            inner: List[Any] = []
            current.append(inner)
            above.append(current)
            current = inner
        elif token == ")":
            if above:
                current = above.pop()
            elif not (skip_stray and found):
                raise ValueError("Unexpected closing parenthesis")
        else:
            value = known.get(token)
            if value is None:
                if token == '"':
                    start = next(match.start() for match in _TOKEN.finditer(text) if match[0] == '"')
                    raise ValueError(f"Unterminated string starting at position {start}")
                value = known[token] = _atom(token)
            current.append(value)
    if above:
        raise ValueError("Missing closing parenthesis in S-expression")
    if not found:
        raise ValueError("Unexpected end of S-expression input")
    return found


def parse(text: str) -> List[SExpr]:
    """Parse an S-expression string and return the root list.

    Args:
        text: Full content of a KiCad file or any S-expression string.

    Returns:
        A nested list representing the S-expression tree.  The first element
        of each list is always the tag string (e.g. ``"kicad_sch"``).

    Raises:
        ValueError: If the input is not a valid S-expression.
    """
    root, *more = _expressions(text)
    if more:
        raise ValueError(f"Unexpected token after end of S-expression: {str(more[0])[:60]!r}")
    return root  # type: ignore[return-value]


def parse_lenient(text: str) -> List[SExpr]:
    """Parse an S-expression string, merging fragments if the root closes early.

    KiCad library files that have been corrupted by extra ``)`` characters
    can end up with the root expression closing prematurely, leaving
    properties, sub-symbols, or entire symbols as orphaned top-level
    fragments.  This function parses all such fragments and merges them
    back into the first (root) expression so that the result is usable.

    Stray ``)`` tokens between fragments are silently skipped.

    Falls back to :func:`parse` behaviour when the file has exactly one
    top-level S-expression.

    Args:
        text: Full content of a KiCad file or any S-expression string.

    Returns:
        A nested list representing the (merged) S-expression tree.

    Raises:
        ValueError: If the input cannot be parsed at all.
    """
    root, *more = _expressions(text, skip_stray=True)
    if isinstance(root, list):
        root += more
    return root  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Serialiser
# ---------------------------------------------------------------------------

_NEEDS_QUOTING_CHARS = set(" \t\n\r\"()\\")


def _needs_quoting(s: str) -> bool:
    """Return True if *s* must be surrounded by double-quotes."""
    if not s:
        return True
    return any(ch in _NEEDS_QUOTING_CHARS for ch in s)


def _fmt_atom(value: SExpr, precision: int) -> str:
    """Format a scalar atom as a string token."""
    if isinstance(value, QStr):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\t", "\\t")
            .replace("\r", "\\r")
        )
        return f'"{escaped}"'
    if isinstance(value, float):
        raw = f"{value:.{precision}f}"
        # Strip trailing zeros but keep at least one digit after the dot
        if "." in raw:
            raw = raw.rstrip("0")
            if raw.endswith("."):
                raw += "0"
        return raw
    if isinstance(value, int):
        return str(value)
    # Plain str (unquoted identifier)
    if _needs_quoting(value):
        # Fallback: quote it so the file stays valid
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def serialize(tree: SExpr, indent: int = 0, number_precision: int = 4) -> str:
    """Serialise a nested list back to a formatted S-expression string.

    Args:
        tree:             The S-expression tree (as returned by :func:`parse`).
        indent:           Current indentation level in spaces (used internally
                          for recursive calls).
        number_precision: Decimal places for floating-point numbers.  Use 4
                          for schematic/symbol files and 6 for PCB/footprint
                          files.

    Returns:
        A properly indented S-expression string.
    """
    if not isinstance(tree, list):
        return _fmt_atom(tree, number_precision)

    if not tree:
        return "()"

    # Collect inline prefix: tag + leading non-list atoms
    inline: list[str] = []
    i = 0
    while i < len(tree) and not isinstance(tree[i], list):
        inline.append(_fmt_atom(tree[i], number_precision))
        i += 1

    prefix = "(" + " ".join(inline)

    if i >= len(tree):
        # No child lists — everything fits on one line
        return prefix + ")"

    # There are child lists.  First try a single-line compact form.
    child_parts = [serialize(tree[j], 0, number_precision) for j in range(i, len(tree))]
    single = prefix + " " + " ".join(child_parts) + ")"
    if len(single) + indent <= 120 and "\n" not in single:
        return single

    # Multi-line form: each child list on its own indented line.
    child_indent = indent + 2
    pad = " " * child_indent
    child_lines = [pad + serialize(tree[j], child_indent, number_precision) for j in range(i, len(tree))]
    close_pad = " " * indent
    return prefix + "\n" + "\n".join(child_lines) + "\n" + close_pad + ")"
