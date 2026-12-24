---
name: footprint-editing
description: Create or change footprints (.kicad_mod). Use for "make a footprint for this package" or "add a pad".
---

# Edit footprints

If its tools are missing, load the group `footprint_library` with `load_tools`.

- First look for an existing footprint with `library_search` and `kind` set to `footprint`. KiCad has nearly every standard package.
- Take the land pattern from the datasheet of the part. Without one, say that the size follows IPC-7351 and has to be checked.
- Pad numbers match the pins of the symbol. An exposed pad has its own number.
- Pad positions are relative to the centre of the part, in millimetres, y points down.
- Through-hole pads need a drill 0.2 to 0.3 mm larger than the pin.
- Read the footprint back afterwards and compare pitch, pad size and row distance with the datasheet.
