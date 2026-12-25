---
name: part-import
description: Turn a part number (MPN, Digi-Key, Mouser or LCSC) into a KiCad symbol, footprint and 3D model in the project's library. Use for "import this part" or "I need a footprint for STM32F103C8T6".
---

# Import a part

If its tools are missing, load the group `part_import` with `load_tools`.

1. See if it exists already: `library_search` with the part number, then with the package for generic parts. A symbol from KiCad's own library is better than an imported one.
2. `part_lookup` finds the part and its numbers without writing anything. If several parts match, ask which one.
3. `part_import` writes it. Pass the LCSC number when there is one, otherwise the MPN, and the path of the project, so that the part goes into it. Only pass a target library when the user named one.
4. If the result says that pins and pads do not match, do not use the part. Tell the user which pins have no pad.
5. Imported parts come from public sources, so compare them: read the pin table for the package with `datasheet_read` and give it to `part_check_pins` (group `cross_checks`), with the pitch and size of the exposed pad if the drawing has them.
6. Report the `lib_id`, the footprint, what the comparison found and every warning. If there is no datasheet, say that the pinout and the pads still have to be compared.

If nothing is found by MPN, the LCSC number often works.
