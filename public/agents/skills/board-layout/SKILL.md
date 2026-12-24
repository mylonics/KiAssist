---
name: board-layout
description: Bring a schematic onto the board, place parts and add tracks and vias. Use for any change to a .kicad_pcb file.
---

# Board layout

1. After a schematic change, start with a draft that only has `update_from_schematic`. New parts then lie at the corner of the page.
2. Read positions with `pcb_open` and `pcb_get_footprint` before moving anything, and look at the board with `kicad_picture`. Coordinates are millimetres and y points down.
3. Place in this order: connectors and mounting holes, then the parts tied to them, then ICs, then everything around the ICs.
4. Capacitors go next to their supply pin on the same side. The loop of a switching regulator (input capacitor, switch, diode or low side, ground) has to be as small as possible. Crystals sit next to their pins. Antennas keep the clearance of their datasheet.
5. Tracks do not follow a part that moves. Say so, and remove or redraw them in the same draft.
6. Tracks, widths and vias come from the net classes of the project. Only give a width when the current needs a wider one.
7. Each draft runs DRC. Place it only without new errors.
8. KiAssist does not route boards. For more than a few short tracks, leave routing to the user and say which nets need care.
