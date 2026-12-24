---
name: symbol-editing
description: Create or change symbols in a .kicad_sym library. Use for "make a symbol for this chip" or "add a pin to this symbol".
---

# Edit symbols

If its tools are missing, load the group `symbol_library` with `load_tools`.

- First look for an existing symbol with `library_search`. Never change KiCad's own libraries; copy into the user's.
- Pin numbers, names and types come from the datasheet, for the exact package. If the table is not available, ask for it. A wrong pinout ruins a board.
- Pin types: `power_in` for supplies and ground, `power_out` for regulator outputs, `input`, `output`, `bidirectional`, `open_collector`, `passive`, `no_connect`.
- Pins sit on the 2.54 mm grid. Supplies on top, ground at the bottom, inputs on the left, outputs on the right.
- Set Reference (`U`, `R`, `J` ...), Value, Footprint and Datasheet.
- Compare the symbol and its footprint with the datasheet afterwards: `part_check_pins` (group `cross_checks`).
