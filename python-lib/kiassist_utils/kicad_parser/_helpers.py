"""Shared helper utilities for KiCad S-expression parser modules.

These helpers are used across :mod:`schematic`, :mod:`symbol_lib`,
:mod:`footprint`, :mod:`pcb`, and :mod:`library` to avoid duplication.
"""

from __future__ import annotations

from typing import AbstractSet, Any, List, Optional, Sequence

from .models import Effects, Position, Property
from .sexpr import QStr, SExpr

# ---------------------------------------------------------------------------
# S-expression tree traversal
# ---------------------------------------------------------------------------


def _find(tree: List[SExpr], tag: str) -> Optional[List[SExpr]]:
    """Return the first child list whose tag equals *tag*, or ``None``."""
    for item in tree:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def _find_all(tree: List[SExpr], tag: str) -> List[List[SExpr]]:
    """Return all child lists whose tag equals *tag*."""
    return [item for item in tree if isinstance(item, list) and item and item[0] == tag]


def _atom(tree: List[SExpr], tag: str, default: Any = None) -> Any:
    """Return the first atom value inside the *tag* child, or *default*."""
    child = _find(tree, tag)
    if child is None or len(child) < 2:
        return default
    return child[1]


# ---------------------------------------------------------------------------
# Changing a tree
#
# Files are saved by changing the tree they were read from.  Whatever this
# package does not know about stays as KiCad wrote it.
# ---------------------------------------------------------------------------


def _put(tree: List[SExpr], tag: str, *values: SExpr, at: Optional[int] = None) -> None:
    """Give *tree* the child ``(tag values...)``, replacing the one it has."""
    node = _find(tree, tag)
    if node is not None:
        node[1:] = values
    elif at is None:
        tree.append([tag, *values])
    else:
        tree.insert(at, [tag, *values])


def _drop(tree: List[SExpr], tag: str) -> None:
    """Remove every child, or bare word, named *tag*."""
    tree[:] = [item for item in tree if not (item[:1] == [tag] if isinstance(item, list) else item == tag)]


def _replace_all(tree: List[SExpr], tags: AbstractSet[str], nodes: Sequence[List[SExpr]]) -> None:
    """Replace the children named by *tags* with *nodes*, in the same places."""
    places = [i for i, item in enumerate(tree) if isinstance(item, list) and item and item[0] in tags]
    kept = min(len(places), len(nodes))
    for place, node in zip(places, nodes):
        tree[place] = node
    for place in reversed(places[kept:]):
        del tree[place]
    after = places[kept - 1] + 1 if kept else (places[0] if places else len(tree))
    tree[after:after] = nodes[kept:]


# ---------------------------------------------------------------------------
# KiCad sub-expression parsers
# ---------------------------------------------------------------------------


def _parse_position(tree: List[SExpr]) -> Position:
    """Parse an ``(at x y [angle])`` sub-expression."""
    x = float(tree[1]) if len(tree) > 1 else 0.0
    y = float(tree[2]) if len(tree) > 2 else 0.0
    angle = float(tree[3]) if len(tree) > 3 else 0.0
    return Position(x, y, angle)


def _parse_effects(tree: List[SExpr]) -> Effects:
    """Parse an ``(effects …)`` sub-expression."""
    eff = Effects()
    font = _find(tree, "font")
    if font:
        size = _find(font, "size")
        if size and len(size) >= 3:
            eff.font_size = (float(size[1]), float(size[2]))
        for style in ("bold", "italic"):
            node = _find(font, style)
            setattr(eff, style, style in font if node is None else node[1:] in ([], ["yes"]))
    justify = _find(tree, "justify")
    if justify and len(justify) > 1:
        # Support multi-word justify like (justify right bottom) or (justify left mirror)
        eff.justify = " ".join(str(x) for x in justify[1:])
    hide_node = _find(tree, "hide")
    if hide_node is not None:
        # (hide yes) or bare (hide) — check value when present
        eff.hide = len(hide_node) < 2 or str(hide_node[1]).lower() == "yes"
    else:
        eff.hide = "hide" in tree  # legacy bare hide atom
    return eff


def _effects_to_tree(eff: Effects) -> List[SExpr]:
    """Serialize text effects."""
    font: List[SExpr] = ["font", ["size", *eff.font_size]]
    if eff.bold:
        font.append(["bold", "yes"])
    if eff.italic:
        font.append(["italic", "yes"])
    tree: List[SExpr] = ["effects", font]
    if eff.justify:
        # justify may be multi-word like "right bottom" or "left mirror"
        tree.append(["justify", *eff.justify.split()])
    if eff.hide:
        tree.append(["hide", "yes"])
    return tree


def _parse_property(tree: List[SExpr]) -> Property:
    """Parse ``(property ["private"] "key" "value" ...)``."""
    words = [str(word) for word in tree[1:] if not isinstance(word, list)]
    private = len(words) > 2 and words[0] == "private"
    key, value = (words[1:] if private else [*words, "", ""])[:2]
    at = _find(tree, "at")
    effects = _find(tree, "effects")
    parsed = _parse_effects(effects) if effects else None
    # KiCad 10 moved the flag from the effects to the property.
    hide = _find(tree, "hide")
    if hide is not None and (len(hide) < 2 or str(hide[1]) == "yes"):
        parsed = parsed or Effects()
        parsed.hide = True
    return Property(key, value, _parse_position(at) if at else None, parsed, private, tree)


def _property_to_tree(prop: Property) -> List[SExpr]:
    """Serialize a property, keeping what its node says beyond the fields."""
    if prop.raw_tree is None:
        tree: List[SExpr] = ["property", *(["private"] if prop.private else []), QStr(prop.key), QStr(prop.value)]
        if prop.position:
            tree.append(["at", *prop.position])
        if prop.effects:
            tree.append(_effects_to_tree(prop.effects))
        return tree
    tree, old = prop.raw_tree, _parse_property(prop.raw_tree)
    if (old.key, old.value) != (prop.key, prop.value):
        first = 2 if old.private else 1
        tree[first:first + 2] = [QStr(prop.key), QStr(prop.value)]
    if prop.position and prop.position != old.position:
        _put(tree, "at", *prop.position)
    if prop.effects and prop.effects != old.effects:
        _drop(tree, "hide")
        _drop(tree, "effects")
        tree.append(_effects_to_tree(prop.effects))
    return tree
