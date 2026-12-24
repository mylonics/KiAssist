---
name: board-layout
description: Bring a schematic onto the board, place parts and add tracks and vias. Use for any change to a .kicad_pcb file.
---

# Board layout

1. After a schematic change, start with a draft that only has `update_from_schematic`. New parts then lie at the corner of the page.
2. Read positions with `pcb_open` and `pcb_get_footprint` before moving anything, and look at the board with `kicad_picture`. Coordinates are millimetres and y points down.
3. A new board needs an outline (`add_outline`) and, if it is screwed down, holes (`add_mounting_holes`). Ask for the size if nobody said it.
4. Place in this order: connectors and mounting holes, then the parts tied to them, then ICs, then everything around the ICs.
5. Capacitors go next to their supply pin on the same side. The loop of a switching regulator (input capacitor, switch, diode or low side, ground) has to be as small as possible. Crystals sit next to their pins. Antennas keep the clearance of their datasheet.
6. When a sheet is used several times, lay out one copy and give the others the same layout with `repeat_layout`. Zones and drawings are not copied.
7. Tracks do not follow a part that moves. Say so, and remove or redraw them in the same draft.
8. Tracks, widths and vias come from the net classes of the project. Only give a width when the current needs a wider one.
9. A ground plane is an `add_zone` on GND. Without points it covers the whole board. Zones are filled again in every draft.
10. Each draft runs DRC. Place it only without new errors.
11. KiAssist does not route boards. For more than a few short tracks, leave routing to the user and say which nets need care.
