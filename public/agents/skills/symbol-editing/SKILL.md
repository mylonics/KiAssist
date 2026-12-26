---
name: symbol-editing
description: Create or change symbols in a .kicad_sym library. Use for "make a symbol for this chip", "the pin types are wrong" or "add a pin to this symbol".
---

# Edit symbols

If its tools are missing, load the group `symbol_library` with `load_tools`.

- First look for an existing symbol with `library_search`. Never change KiCad's own libraries; copy into the user's.
- Pin numbers, names and types come from the datasheet, for the exact package. If the table is not available, ask for it. A wrong pinout ruins a board.
- Pin types: `power_in` for supplies and ground, `power_out` for regulator outputs, `input`, `output`, `bidirectional`, `open_collector`, `passive`, `no_connect`.

## One call for each symbol

- **New**: `symbol_lib_create_symbol` with the rows of the pin table. It draws the body and places the pins. Do not work out positions.
- **Wrong pins or fields**: `symbol_lib_modify_symbol` with all changes at once. `pins` changes some, `add_pins` adds, `remove_pins` removes, `properties` sets fields. Two pins can take each other's number in one call.
- To correct a symbol, read it once with `symbol_lib_get_symbol` and compare every pin with the datasheet, not only those that the user named.
- Set Footprint and Datasheet in the same call.
- The answer lists every pin that changed and compares the symbol with the pads of its footprint, so do not read it back. When it says that they do not match, tell the user.
- A symbol that is in a schematic already keeps its old drawing there until the user updates it from the library (Tools, Update Symbols from Library).
