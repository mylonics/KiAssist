---
name: part-search
description: Find a part by what it has to do, compare the options and import the one the user picks. Use for "find me a 24-bit ADC", "which buck converter for 5 V to 3.3 V at 1 A" or "something cheaper than U3", when there is no part number yet.
---

# Find a part

If its tools are missing, load the group `part_import` with `load_tools`.

1. Know what decides: the values the part has to keep, its package, the price, how many boards. Take what the design and the requirements say, such as the supply it runs from. Ask only for what is missing and matters.
2. Call `part_search` with the path of the project, the kind of part and its two or three hardest values, in the words of a catalogue. A price limit has its own argument and does not belong into the words. If little comes back, use fewer words or another name for the kind of part.
3. Offer what the user already has first. Using a part twice saves a line in the order.
4. Show three to five options in a table: part number, maker, the values that matter here, package, stock, price, and a link to the datasheet. Recommend one and say why.
5. An entry in a catalogue is not a datasheet. Before you recommend a part, check with `datasheet_read` what the user asked for and the entry does not say, and the values close to a limit.
6. "Cheaper", "smaller" or "like the second, but faster" is a new search with other words. Keep the values that still hold.
7. When the user picks one, go on as for a known part number: `library_search` for a symbol KiCad has already, otherwise `part_import`. Place it only when asked to.

JLCPCB does not list everything. If nothing fits, say so, and look for part numbers with `web_search` from the group `web`; `web_read` opens a page it found. Look each one up with `part_lookup` before you name it.
