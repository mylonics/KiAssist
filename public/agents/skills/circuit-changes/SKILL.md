---
name: circuit-changes
description: Change a circuit that is drawn already - move or swap connections, put a part into a line, exchange a part for another type, rename a net, move a circuit to its own sheet. Use for "SDA and SCL are swapped", "add a series resistor to CLK", "use an AP2112 instead" or "put the LED on another pin".
---

# Change a circuit that is there

Everything keeps its place, its reference and its other connections. Do not remove and draw again what one of these does:

| Wanted | Changes, in one draft |
|---|---|
| A pin goes to another net | `disconnect` the pin, then `connect` it with the new net |
| Two lines are swapped | `disconnect` both pins, then `connect` each |
| A part goes into a line | `disconnect` the pin at one end, `add_symbol` with a `name`, `connect` that pin with one side, and the other side with the net |
| A part in parallel | `add_symbol`, then `connect` each side with the net it goes to |
| A pin stays open | `disconnect`, then `add_no_connect` |
| Another type of part | `replace_symbol`, then `connect` or `add_no_connect` for pins the old one did not have |
| Another value or package | `edit_symbol`; with `references` for many parts at once |
| Another name for a net | `rename_net` |
| A circuit gets its own sheet | `add_sheet`, then `move_to_sheet` |
| A part is not needed any more | `remove`; join the net it was in with `connect` if the line has to go on |

1. Read the parts at both ends first (`schematic_get_symbol`): a pin has a number and a name, and a net without a label is called after one of its pins, such as `Net-(R1-Pad1)`. When you put something into it, KiCad may choose another name; that is no mistake.
2. Give in `nets` the nets as they are called before the change, and the new one.
3. `connect` only adds. Without `disconnect` before it, two nets become one; the draft says so.
4. Which side of a line gets the part matters: a series resistor sits at the output that drives the line, a filter capacitor at the input that reads it.
5. For another type of part, compare the datasheets before you draw: pinout, polarity of enable and reset, limits, and what it needs around it. A regulator can ask for other capacitors.
6. A part that lies badly is in `hard_to_read` of the draft: `move_symbol` takes its connections along.

## What hangs on it

- Firmware uses the pins of a microcontroller, and scripts the names of nets. Say which ones changed.
- A board needs a draft with `update_from_schematic`, once the schematic is changed. Parts keep their places there, but tracks that went to another net stay as they are: remove those with `tracks_of`, and draw or `route` them again. Offer it if the user did not ask for it.
