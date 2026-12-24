"""Circuit blocks that can be drafted again and again.

A block turns a few parameters, such as an output voltage, into the changes
that ``kicad_draft`` takes: parts with values, and the nets between them.  See
:mod:`.library` for the file format and :mod:`.expressions` for what a block
can calculate.
"""

from .library import Block, BlockError, Parameter, Port, expand, get, list_blocks, nets_of, save_block, written

__all__ = [
    "Block", "BlockError", "Parameter", "Port", "expand", "get", "list_blocks", "nets_of", "save_block", "written",
]
