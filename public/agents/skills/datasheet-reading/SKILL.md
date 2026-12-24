---
name: datasheet-reading
description: Get the facts that decide out of a datasheet, and tell limits from typical values. Use before drawing an IC, checking a value or pinout against its datasheet, or comparing parts by their datasheets.
---

# Read a datasheet

`datasheet_read` finds the file from a reference, an address or a PDF. Ask it one question at a time, in the words of the datasheet, and read the whole page it names with `pages`. Use `picture` for graphs, drawings and pin maps: their text alone is often wrong.

1. Is it the right one? Compare the full part number with the ordering table. Letters at the end change package, output voltage, temperature range or pinout. Look at the date, and if there is an errata sheet, read it too.
2. Read in this sequence, and stop when you have what the task needs:
   - pin table: number, name and type for your package, and what each unused pin wants;
   - recommended operating conditions: this is what to design for;
   - typical application, with the text on how to choose the parts around it;
   - electrical characteristics for the values that matter;
   - layout guidelines.
3. Absolute maximum ratings are where it may be destroyed, never a value to work at.
4. Design with the minimum or maximum that hurts, not with the typical value. Take the line for your supply voltage and temperature, and read the conditions and footnotes of the table.
5. A graph is typical, unless it says otherwise. Say "typical, from the graph on page 9".
6. Look for what surprises people: a pin that must not float, a sequence of supplies, a largest capacitance at an output, an input that is not 5 V tolerant, a boot pin that is read at start, a thermal pad with a net of its own.
7. If the text and the drawing disagree, or a number seems off by a factor, look at the picture of the page and tell the user. Do not choose silently.
8. For a whole pinout, copy the table into `part_check_pins` (group `cross_checks`) instead of comparing by eye.

Give each value with its unit, condition and page: "VIN at most 5.5 V, recommended, page 6". What the datasheet does not say, say so; a second source is the application note or evaluation board of the maker, which `web_search` and `web_read` (group `web`) find.
