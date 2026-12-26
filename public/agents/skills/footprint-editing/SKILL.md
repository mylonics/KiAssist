---
name: footprint-editing
description: Create or change footprints (.kicad_mod). Use for "make a footprint for this package", "make the pads longer" or "add a pad".
---

# Edit footprints

If its tools are missing, load the group `footprint_library` with `load_tools`.

- First look for an existing footprint with `library_search` and `kind` set to `footprint`. KiCad has nearly every standard package.
- Take the land pattern from the datasheet of the part. Without one, say that the size follows IPC-7351 and has to be checked.
- Pad numbers match the pins of the symbol. An exposed pad has its own number.
- Lengths are in millimetres from the middle of the part, and y points down. Pin 1 is at the top left.

## One call for each footprint

- **New**: `footprint_create` with one entry for each row of pads and the `body` of the package. Outline, silkscreen, mark at pin 1 and courtyard are drawn for you.
  - The first pad of a row is half the row above the middle: `y = -(pads in the row - 1) * pitch / 2`.
  - From a distance between the rows that is measured outside to outside, `x = (outside - pad length) / 2`. Inside to inside, `x = (inside + pad length) / 2`.
  - Pads count against the clock: down on the left, then up on the right with a negative pitch.
- **Change**: `footprint_modify` with all pads at once, such as `{"numbers": "1-10", "outside": 0.4}` for pads that are longer at the outer end, for soldering by hand. The courtyard follows.
- Through-hole pads need a drill 0.2 to 0.3 mm larger than the pin.
- The answer has the outer size of the pads, the body, the courtyard and the smallest gap. Compare these with the datasheet instead of reading the footprint back. Correct what it lists as `problems`.
- A footprint that is on a board already stays as it is there until the user updates it from the library (Tools, Update Footprints from Library).
