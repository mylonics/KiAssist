---
name: power-supplies
description: Plan the supplies of a design and choose and draw a regulator, linear or switching, a charger or a battery input. Use for "power it from USB / 12 V / a battery", "which regulator" or "why does the regulator get hot".
---

# Supplies

1. Make the budget first. For each rail add up the highest current of all that hangs on it, with the peaks (a radio while sending, motors and LEDs at start), from the datasheets. `design_power_tree` (group `schematic_details`) shows what is there already. Add 30%. A regulator behind another one counts at the input of the first.
2. Know the input at its worst: the lowest and highest voltage, spikes from cars and long cables, plugged in the wrong way, and what the source can give. A USB port gives 500 mA; more needs the Type-C current pins or a charger protocol.
3. Linear or switching? `calculate` heat decides: a linear regulator turns (V_in − V_out) × I into heat. Below about half a watt it is simpler, cheaper and quieter. Its dropout at the full current has to fit under the lowest input. Above that take a switching one, and a linear one behind it where noise matters.
4. Look for a ready circuit with `block_list` (group `blocks`), then for the part with the skill `part-search`. Prefer one with the inductor values and a layout in its datasheet.
5. Work the values out with `calculate`: divider for the output voltage with `vref` (lm317 for an LM317, LM1117 or AMS1117-ADJ), buck or boost for the inductor and capacitors, heat for the temperature. Then compare with the table in the datasheet. Where they differ the datasheet is right: its control loop only works with certain parts.
6. Take the parts for the real conditions: capacitors rated for twice the voltage, because ceramic ones lose half their value near their rating; an inductor whose saturation current is 20% above the peak; a diode and a fuse for the whole current.
7. Draw what belongs to it too: the enable pin with a defined level, soft start, power good if something waits for it, protection against reversed polarity and spikes at the connector, a test point on each rail.
8. If a rail feeds a part with several supplies, check their sequence in its datasheet.
9. On the board the loop of a switching regulator decides if it works: input capacitor first and closest to the pins, then the inductor, the feedback track away from it to the output capacitor. The copper of the switch node is short and small. The thermal pad gets vias into the ground plane. `pcb_nearby` on the input pin says how far the capacitor really is.
10. Say what was assumed for currents. The user knows best how the thing is used.
