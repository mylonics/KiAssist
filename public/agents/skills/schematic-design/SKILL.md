---
name: schematic-design
description: Conventions for drawing readable schematics and adding a circuit block. Use before adding more than one or two parts to a schematic. For changes to what is drawn already, use circuit-changes.
---

# Schematic design

Follow what the project does already, then `KIASSIST.md`, then this list.

- Look for a ready circuit with `block_list` first. The action `add_ready` draws it with its values worked out.
- Otherwise draw each function with one `add_block`; it chooses places and wires. When the draft comes back with something in `hard_to_read`, look at its picture and correct that before you place it.
- Build one function per draft: a regulator with its capacitors and divider, a connector with its protection. The user can judge and undo it as a whole.
- A circuit of its own that would crowd the sheet, or that is needed several times, goes on a sheet below: `add_sheet`, its parts with `sheet`, hierarchical labels for the signals, then `add_sheet_pins` and `connect`. All of it fits in one draft.
- Signals run from left to right, higher voltages are at the top, ground is at the bottom.
- Use power symbols for supplies and ground. Use the names of the project, not new ones for the same rail.
- Wire what belongs together directly. Use labels for signals that go further, and hierarchical labels between sheets. Name them after the function: `SENSOR_SCL`, not `NET1`.
- Every unused pin gets a no-connect flag, unless the datasheet wants it tied.
- Give each part a value and a footprint. Values with units people know: 100nF, 4.7k, 22uH.
- Work out values with `calculate`, and say how, for those that matter, such as a divider or a current limit.
- Give each supply, the ground and the programming lines a test point, unless a connector already makes them easy to reach.
- When the user is happy with a circuit they will need again, offer to keep it with `block_save` (group `blocks`).
- KiCad gives references itself. Use the ones the draft reports.
