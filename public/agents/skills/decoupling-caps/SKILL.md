---
name: decoupling-caps
description: Add bypass and bulk capacitors to an IC or a supply rail. Use for "add decoupling caps" or "add bypass caps to U3".
---

# Add decoupling capacitors

1. Read the part with `schematic_get_symbol`. Its supply pins are those of type `power_in` on a rail, not on ground. Note the voltage of each rail.
2. Look at what is there already: `schematic_get_nets` with the name of the rail shows which capacitors sit between it and ground. Do not add what exists.
3. The datasheet of the part decides number, value and type. Find it: the Datasheet field of the symbol, a file in the project, or what the user gave. If there is none, ask for it, or say clearly that you start from what is usual for this kind of part and that it has to be checked.
4. Choose each capacitor for its place, not by habit:
   - Give every supply pin its own, unless the datasheet joins pins. Internal regulators (VCAP, VDDCORE, VREF) need exactly the value and ESR of the datasheet; too much is as wrong as too little.
   - A ceramic capacitor loses capacitance with voltage. X5R or X7R in a small package can lose half or more at its rated voltage. Take a rating of at least twice the rail, a larger package or a larger value when the datasheet asks for effective capacitance.
   - At high frequencies the package matters more than the value: a small package next to the pin beats a mix of values in larger ones. Do not add 100 nF next to 1 µF of the same package just because it is common.
   - Bulk capacitance belongs to the rail: at the regulator output as its datasheet says, and where cables or loads with steps come in. Not one per IC.
5. Use the capacitor symbol and footprints the project already uses. If there are none, find them with `library_search`.
6. Draw all capacitors of a part with one `add_block`: `near` set to the IC, pin 1 of each on the rail and pin 2 on the ground net, and `nets` of the draft set to the rails and the ground. Use the exact net names from step 1. Write the voltage rating into the value or a field, as the project does it.
7. Before you make the draft, check that every capacitor is on the rail of its pin: a draft without findings goes to the user at once. One that comes back needs a correction.
8. Tell the user which capacitor belongs to which pin and where its value comes from, and that each has to sit next to its pin with a short way to ground. When there is a board, offer to place them, in one draft: `update_from_schematic`, then `move_footprint` with `near` set to the pin of each. `pcb_check_decoupling` then says for each supply pin which capacitor is the closest and how far it is.
