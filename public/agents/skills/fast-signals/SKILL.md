---
name: fast-signals
description: Plan and check signals where the track itself matters, such as USB, Ethernet, HDMI, LVDS, QSPI, fast clocks and antennas - impedance, pairs, length, return path. Use before routing one of these, or for "is my USB routed right" and "how wide for 50 / 90 / 100 ohms".
---

# Fast signals

1. Does it matter here? What counts is how fast the edge is, not the clock. On a board a signal takes about 6 ps for each mm. A track is short when it is under a sixth of the length of an edge: 25 mm for an edge of 1 ns. USB at 12 Mbit/s, I2C, UART and slow SPI do not care; keep them tidy and move on.
2. Know what is asked for. The datasheet or layout guide of the chip comes first (skill `datasheet-reading`). Usual values: 90 Ω between the tracks for USB, 100 Ω for Ethernet, HDMI and LVDS, 50 Ω for antennas and single lines. CAN and RS-485 want 120 Ω at the two ends of the cable, not on the board.
3. Read the board with `pcb_get_layer_stackup` (group `board_details`): how far is the next plane, and does ground really cover it there? If the file has no real stackup, ask which one the board maker uses. Never guess one.
4. Work out width and gap with `calculate` impedance: height from `between_copper`, the smallest gap of the board maker, and `coplanar_gap` if ground lies beside the pair on the same layer. On two layers of 1.6 mm the plane is so far away that 90 Ω takes tracks of about 0.3 mm with ground 0.15 mm beside them, and 50 Ω about 0.9 mm. For anything faster than USB 2.0 take four layers.
5. Give these nets a class of their own with `set_net_class` and the pair width and gap, so that KiCad and DRC know it. The names of a pair end in `+` and `-` or `_P` and `_N`; KiCad finds pairs by that.
6. The way back is half of the signal. Under the whole track lies one plane without a slot or gap. Where a signal changes layers, a ground via stands next to its via. A pair crosses no split, passes no connector field and stays away from the edge, crystals and switching regulators.
7. Lengths inside a pair: within 1 mm for USB 2.0 at 480 Mbit/s and Ethernet, less for faster ones, corrected where the difference arises. `pcb_list_tracks` with a pattern such as `/USB_*` measures them. Between a clock and its data only the difference counts; do not make short lines longer without need.
8. In the path: protection against static right at the connector, the pair runs through its pads without a branch. A series resistor against ringing (22 to 33 Ω) sits at the end that drives. Nothing hangs off the side, and a test point only when it lies in the track.
9. A crystal is close to its pins, with ground around and nothing running under it. `pcb_nearby` measures it.
10. The router of `route` does not know any of this. Draw these tracks with `add_track` or leave them to the user, before everything else is routed.

At the end say which numbers come from the datasheet, which from the calculation, and that a board maker only guarantees an impedance that was ordered. Nothing here replaces a measurement above some GHz.
