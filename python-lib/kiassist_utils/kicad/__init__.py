"""KiCad 11 integration.

Everything that talks to KiCad itself lives in this package:

* :mod:`~kiassist_utils.kicad.cli` finds and runs ``kicad-cli``.
* :mod:`~kiassist_utils.kicad.session` connects to KiCad, open or without a window.
* :mod:`~kiassist_utils.kicad.design` finds, reads and copies the files of a design.
* :mod:`~kiassist_utils.kicad.schematic_edits` and
  :mod:`~kiassist_utils.kicad.board_edits` make the edits a model asks for,
  the latter with :mod:`~kiassist_utils.kicad.board_making` (outline, holes, zones) and
  :mod:`~kiassist_utils.kicad.repeat_layout`.
* :mod:`~kiassist_utils.kicad.arrange` finds places for the parts of a board and
  :mod:`~kiassist_utils.kicad.reference_texts` for the references beside them.
* :mod:`~kiassist_utils.kicad.layout` chooses where the parts of a new circuit go and
  :mod:`~kiassist_utils.kicad.legibility` finds what is hard to read.
* :mod:`~kiassist_utils.kicad.circuit` reads the parts of a schematic and its nets,
  :mod:`~kiassist_utils.kicad.values` what their values mean.
* :mod:`~kiassist_utils.kicad.rules` has the electrical rules,
  :mod:`~kiassist_utils.kicad.kinds` tells what kind of part something is,
  :mod:`~kiassist_utils.kicad.requirements_check` checks what the user asked for and
  :mod:`~kiassist_utils.kicad.findings` holds what a design review found.
* :mod:`~kiassist_utils.kicad.power_tree` follows the supplies and lists pinouts,
  :mod:`~kiassist_utils.kicad.calculator` has the usual formulas and
  :mod:`~kiassist_utils.kicad.simulation` runs small circuits in KiCad's ngspice.
* :mod:`~kiassist_utils.kicad.bom` lists the parts to buy,
  :mod:`~kiassist_utils.kicad.order_check` says whether a board can be ordered and
  :mod:`~kiassist_utils.kicad.fabrication` makes the files for it.
* :mod:`~kiassist_utils.kicad.versions` says what changed since an earlier version.
* :mod:`~kiassist_utils.kicad.changeset` compares designs and applies changes.
* :mod:`~kiassist_utils.kicad.checks` runs ERC and DRC.
* :mod:`~kiassist_utils.kicad.pictures` draws a design with its changes marked.
* :mod:`~kiassist_utils.kicad.editor` reports what is open, shows items, makes projects.
* :mod:`~kiassist_utils.kicad.libraries` checks changed libraries.
* :mod:`~kiassist_utils.kicad.drafts` ties these together: draft, place, undo.
"""
