---
name: decoupling-caps
description: Add bypass and bulk capacitors to an IC or a supply rail. Use for "add decoupling caps" or "add bypass caps to U3".
---

# Add decoupling capacitors

1. Read the part with `schematic_get_symbol`. Its pins have a type and a net. The supply pins are those of type `power_in` on a rail, not on ground.
2. Look at what is there already: `schematic_get_nets` shows which capacitors sit between that rail and ground. Do not add what exists.
3. Take the values from the datasheet if the user gave one or it is known for certain. Otherwise use 100 nF per supply pin and one 10 µF per rail, and say that these are the usual values, not the datasheet's.
4. Use the capacitor symbol and footprints the project already uses. If there are none, find them with `library_search`.
5. Make one draft with all capacitors. For each: `add_symbol` with `near` set to the IC and a `name`, then `connect` pin 1 to the rail and pin 2 to the ground net. Use the exact net names from step 1.
6. Check the draft. The rail and ground must be the only nets that changed, and there must be no new ERC errors. Then place it.
7. Tell the user which capacitor belongs to which pin, and that each one has to sit next to its pin on the board.
