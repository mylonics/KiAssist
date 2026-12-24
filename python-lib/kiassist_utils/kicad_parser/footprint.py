"""KiCad footprint (.kicad_mod) file model.

Provides :class:`Footprint`, :class:`Pad`, and :class:`FootprintGraphic`
classes for reading, modifying, and writing KiCad footprint files.

Typical usage::

    fp = Footprint.load("Resistor_SMD:R_0402.kicad_mod")
    fp.add_pad("3", "smd", "roundrect", 0.0, 0.0, 1.0, 0.5)
    fp.renumber_pads()
    fp.save("my_footprint.kicad_mod")
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Tuple

from .models import Position, Property
from .sexpr import QStr, SExpr, parse, serialize
from ._helpers import (
    _atom, _drop, _find, _parse_position, _parse_property, _property_to_tree, _put, _replace_all,
)

#: The format KiCad 11 writes.
FOOTPRINT_FORMAT = 20261031
#: The format of new footprints, which KiCad 8 and later can read.
NEW_FOOTPRINT_FORMAT = 20240108
#: Since KiCad 11, a footprint is saved inside this node.
CONTAINER = "kicad_footprint_lib"


def bare_footprint(text: str) -> str:
    """Return the text of a ``.kicad_mod`` file without KiCad 11's outer node.

    KiCad reads both forms.  Text in any other form is returned as it is.
    """
    if not text.lstrip().startswith("(" + CONTAINER):
        return text
    footprint = Footprint._from_tree(parse(text.strip()))
    footprint.in_container = False
    return serialize(footprint._to_tree(), number_precision=6) + "\n"


def footprint_node(tree: SExpr) -> Optional[List[SExpr]]:
    """Return the footprint in a parsed ``.kicad_mod`` file of any version."""
    if isinstance(tree, list) and tree and tree[0] == CONTAINER:
        tree = _find(tree, "footprint")
    return tree if isinstance(tree, list) and tree and tree[0] in ("footprint", "module") else None

# ---------------------------------------------------------------------------
# Module-local helper utilities
# ---------------------------------------------------------------------------


def _parse_size(tree: List[SExpr]) -> Tuple[float, float]:
    w = float(tree[1]) if len(tree) > 1 else 0.0
    h = float(tree[2]) if len(tree) > 2 else 0.0
    return (w, h)


def _parse_layers(tree: List[SExpr]) -> List[str]:
    return [str(item) for item in tree[1:] if isinstance(item, (str, QStr))]


# ---------------------------------------------------------------------------
# Pad
# ---------------------------------------------------------------------------


@dataclass
class Pad:
    """A pad in a footprint.

    Attributes:
        number:   Pad number string (e.g. ``"1"``, ``"A1"``).
        type:     Pad type keyword: ``"smd"``, ``"thru_hole"``, ``"connect"``,
                  ``"np_thru_hole"``.
        shape:    Pad shape keyword: ``"circle"``, ``"rect"``, ``"roundrect"``,
                  ``"oval"``, ``"trapezoid"``, ``"custom"``.
        position: Pad centre position and optional rotation.
        size:     Pad (width, height) in mm.
        drill:    Drill diameter for thru-hole pads (0.0 for SMD); the width
                  of a slot.
        layers:   Layer membership list (e.g. ``["F.Cu", "F.Paste", "F.Mask"]``).
        net:      Net name string (empty if unassigned).
        raw_tree: Original S-expression for round-trip fidelity.
    """

    number: str = "1"
    type: str = "smd"
    shape: str = "rect"
    position: Position = field(default_factory=lambda: Position(0.0, 0.0))
    size: Tuple[float, float] = (1.0, 1.0)
    drill: float = 0.0
    layers: List[str] = field(default_factory=list)
    net: str = ""
    raw_tree: Optional[List[SExpr]] = field(default=None, repr=False)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Pad":
        pad = cls(raw_tree=tree)
        pad.number = str(tree[1]) if len(tree) > 1 else "1"
        pad.type = str(tree[2]) if len(tree) > 2 else "smd"
        pad.shape = str(tree[3]) if len(tree) > 3 else "rect"
        at = _find(tree, "at")
        if at:
            pad.position = _parse_position(at)
        size_node = _find(tree, "size")
        if size_node:
            pad.size = _parse_size(size_node)
        drill_node = _find(tree, "drill")
        # (drill 1.2), (drill oval 0.6 1.7) or, on an SMD pad, (drill (offset ...))
        sizes = [item for item in drill_node or () if isinstance(item, (int, float))]
        pad.drill = float(sizes[0]) if sizes else 0.0
        layers_node = _find(tree, "layers")
        if layers_node:
            pad.layers = _parse_layers(layers_node)
        net_node = _find(tree, "net")
        if net_node and len(net_node) > 2:
            pad.net = str(net_node[2])
        return pad

    def to_tree(self) -> List[SExpr]:
        if self.raw_tree is not None:
            tree, old = self.raw_tree, Pad.from_tree(self.raw_tree)
            if self.number != old.number:
                tree[1] = QStr(self.number)
            tree[2:4] = [self.type, self.shape]
            if self.position != old.position:
                _put(tree, "at", *self.position)
            if self.size != old.size:
                _put(tree, "size", *self.size)
            if self.drill != old.drill:
                _drop(tree, "drill")
                if self.drill:
                    tree.append(["drill", self.drill])
            if self.layers != old.layers:
                _put(tree, "layers", *(QStr(layer) for layer in self.layers))
            return tree

        layers_node: List[SExpr] = ["layers"] + [QStr(layer) for layer in self.layers]
        tree: List[SExpr] = [
            "pad",
            QStr(self.number),
            self.type,
            self.shape,
            ["at", self.position.x, self.position.y, self.position.angle],
            ["size", self.size[0], self.size[1]],
        ]
        if self.drill:
            tree.append(["drill", self.drill])
        tree.append(layers_node)
        return tree


# ---------------------------------------------------------------------------
# FootprintGraphic
# ---------------------------------------------------------------------------


@dataclass
class FootprintGraphic:
    """A graphical element inside a footprint (line, circle, arc, text, …).

    The original S-expression tree is preserved verbatim for round-trip
    fidelity — graphic editing is out of scope for Phase 1.

    Attributes:
        tag:      Element type tag (e.g. ``"fp_line"``, ``"fp_text"``).
        raw_tree: Original S-expression.
    """

    tag: str = ""
    raw_tree: List[SExpr] = field(default_factory=list)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "FootprintGraphic":
        tag = str(tree[0]) if tree else ""
        return cls(tag=tag, raw_tree=tree)

    def to_tree(self) -> List[SExpr]:
        return self.raw_tree


# ---------------------------------------------------------------------------
# Footprint
# ---------------------------------------------------------------------------

_GRAPHIC_TAGS = {"fp_text", "fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve", "zone"}


@dataclass
class Footprint:
    """Model for a KiCad footprint file (.kicad_mod).

    Attributes:
        name:        Footprint name (top-level identifier).
        layer:       Primary copper layer (usually ``"F.Cu"``).
        description: Human-readable description.
        tags:        Space-separated keyword tags.
        attributes:  List of attribute keywords (e.g. ``"smd"``).
        graphics:    List of :class:`FootprintGraphic` elements.
        pads:        List of :class:`Pad` instances.
        models:      List of raw 3D model S-expression trees.
        properties:  Footprint-level properties.
        raw_tree:    The footprint as read, so that saving keeps the rest.
    """

    name: str = ""
    layer: str = "F.Cu"
    description: str = ""
    tags: str = ""
    version: int = 0
    generator: str = ""
    generator_version: str = ""
    attributes: List[str] = field(default_factory=list)
    graphics: List[FootprintGraphic] = field(default_factory=list)
    pads: List[Pad] = field(default_factory=list)
    models: List[List[SExpr]] = field(default_factory=list)
    properties: List[Property] = field(default_factory=list)
    raw_tree: Optional[List[SExpr]] = field(default=None, repr=False, compare=False)
    in_container: bool = False  #: whether the file has KiCad 11's outer node

    # ------------------------------------------------------------------
    # Load / save
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, path: str | os.PathLike) -> "Footprint":
        """Load a footprint from *path*.

        Args:
            path: Path to a ``.kicad_mod`` file.

        Returns:
            Parsed :class:`Footprint`.

        Raises:
            FileNotFoundError: If *path* does not exist.
            ValueError: If the file is not a valid KiCad footprint.
        """
        text = Path(path).read_text(encoding="utf-8")
        tree = parse(text)
        return cls._from_tree(tree)

    def save(self, path: str | os.PathLike) -> None:
        """Write the footprint to *path*.

        Args:
            path: Destination ``.kicad_mod`` file path.
        """
        tree = self._to_tree()
        text = serialize(tree, indent=0, number_precision=6)
        Path(path).write_text(text + "\n", encoding="utf-8")

    # ------------------------------------------------------------------
    # Pad operations
    # ------------------------------------------------------------------

    def add_pad(
        self,
        number: str,
        pad_type: str,
        shape: str,
        x: float,
        y: float,
        width: float,
        height: float,
        layers: Optional[List[str]] = None,
        drill: float = 0.0,
    ) -> Pad:
        """Add a new pad to the footprint.

        Args:
            number:   Pad number string.
            pad_type: Pad type (``"smd"``, ``"thru_hole"``, etc.).
            shape:    Pad shape (``"rect"``, ``"circle"``, ``"oval"``, etc.).
            x, y:     Centre position in mm.
            width:    Pad width in mm.
            height:   Pad height in mm.
            layers:   Layer list; defaults to ``["F.Cu", "F.Paste", "F.Mask"]``
                      for SMD or ``["*.Cu", "*.Mask"]`` for thru-hole.
            drill:    Drill diameter for thru-hole pads.

        Returns:
            The newly created :class:`Pad`.
        """
        if layers is None:
            if pad_type in ("thru_hole", "np_thru_hole"):
                layers = ["*.Cu", "*.Mask"]
            else:
                layers = ["F.Cu", "F.Paste", "F.Mask"]
        pad = Pad(
            number=number,
            type=pad_type,
            shape=shape,
            position=Position(x, y),
            size=(width, height),
            drill=drill,
            layers=layers,
        )
        self.pads.append(pad)
        return pad

    def remove_pad(self, number: str) -> bool:
        """Remove the first pad whose number equals *number*.

        Returns:
            ``True`` if removed, ``False`` if not found.
        """
        for i, pad in enumerate(self.pads):
            if pad.number == number:
                del self.pads[i]
                return True
        return False

    def renumber_pads(self, start: int = 1) -> None:
        """Renumber all pads sequentially starting from *start*.

        Pads are renumbered in their current list order.  When a pad's number
        is numeric, it is updated to the next integer; non-numeric pad numbers
        are left unchanged.

        Args:
            start: First pad number to use.
        """
        counter = start
        for pad in self.pads:
            if pad.number.isdigit():
                pad.number = str(counter)
                counter += 1

    def modify_pad(self, number: str, **kwargs: Any) -> bool:
        """Update attributes of the pad with the given *number*.

        Keyword arguments correspond to :class:`Pad` attributes.

        Returns:
            ``True`` if found and updated, ``False`` if not found.
        """
        for pad in self.pads:
            if pad.number == number:
                for attr, val in kwargs.items():
                    setattr(pad, attr, val)
                return True
        return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @classmethod
    def _from_tree(cls, tree: List[SExpr]) -> "Footprint":
        node = footprint_node(tree)
        if node is None or node[0] != "footprint":
            raise ValueError("Not a valid KiCad footprint file (expected 'footprint' root tag)")
        fp = cls(
            name=str(node[1]) if len(node) > 1 else "",
            layer=str(_atom(node, "layer", "F.Cu")),
            description=str(_atom(node, "descr", "")),
            tags=str(_atom(node, "tags", "")),
            version=int(_atom(tree, "version", 0)),
            generator=str(_atom(tree, "generator", "")),
            generator_version=str(_atom(tree, "generator_version", "")),
            attributes=[str(word) for word in (_find(node, "attr") or [])[1:] if not isinstance(word, list)],
            raw_tree=node,
            in_container=node is not tree,
        )
        for item in node[2:]:
            tag = item[0] if isinstance(item, list) and item else ""
            if tag in _GRAPHIC_TAGS:
                fp.graphics.append(FootprintGraphic.from_tree(item))
            elif tag == "pad":
                fp.pads.append(Pad.from_tree(item))
            elif tag == "model":
                fp.models.append(item)
            elif tag == "property":
                fp.properties.append(_parse_property(item))
        return fp

    def _to_tree(self) -> List[SExpr]:
        node = self.raw_tree if self.raw_tree is not None else ["footprint", QStr(self.name)]
        old = Footprint._from_tree(node)
        file: List[SExpr] = [CONTAINER] if self.in_container else node
        for at, tag, value in (
            (2, "version", self.version),
            (3, "generator", QStr(self.generator)),
            (4, "generator_version", QStr(self.generator_version)),
        ):
            if value:
                _put(file, tag, value, at=at - self.in_container)
        if self.name != old.name:
            node[1] = QStr(self.name)
        if self.layer != old.layer or _find(node, "layer") is None:
            _put(node, "layer", QStr(self.layer))
        for tag, value, before in (("descr", self.description, old.description), ("tags", self.tags, old.tags)):
            if value != before:
                _drop(node, tag)
                if value:
                    node.append([tag, QStr(value)])
        if self.attributes != old.attributes:
            _drop(node, "attr")
            if self.attributes:
                node.append(["attr", *self.attributes])
        _replace_all(node, {"property"}, [_property_to_tree(prop) for prop in self.properties])
        _replace_all(node, _GRAPHIC_TAGS, [graphic.to_tree() for graphic in self.graphics])
        _replace_all(node, {"pad"}, [pad.to_tree() for pad in self.pads])
        _replace_all(node, {"model"}, self.models)
        return [*file, node] if self.in_container else node
