---
name: board-layout
description: Bring a schematic onto the board, set its outline and rules, place parts and route. Use for any change to a .kicad_pcb file.
tools: board_details
---

# Board layout

1. After a schematic change, the draft for the board begins with `update_from_schematic`. Parts that are there keep their places; new ones lie at the corner of the page until a change after it, in the same draft, places them.
2. Read positions with `pcb_open` and `pcb_get_footprint` before moving anything, and look at the board with `kicad_picture`. Coordinates are millimetres and y points down. Do not work out distances yourself: `pcb_nearby` measures what is close to a part, a pin or a point, `pcb_free_space` finds where something fits.
3. A new board needs an outline (`add_outline`) and, if it is screwed down, holes (`add_mounting_holes`). Ask for the size if nobody said it. For an enclosure, take the inner size, screws, bosses and areas to keep free from its drawing and use `fit_enclosure`. `board_fit_print` then makes a PDF to try it on paper.
4. Set the rules before you place and route: `set_minimums` for the board maker, and net classes for supplies, high voltage and pairs with `set_net_class`. Work the widths out with `calculate`. `pcb_get_rules` shows what is there. A distance that no net class can say, such as creepage between two areas, is a `set_rule`.
5. A board whose parts are not placed yet needs one draft: `update_from_schematic` if the parts are not on it, the outline, the holes, `move_footprint` for what has a place that the user or the enclosure decides, then `arrange` for all the others. It puts connectors at the edge and each supply capacitor at its pin, keeps the connections short and says how far each capacitor is from its pin, so do not work out positions and do not measure again. Name the side of a connector in `edges` when you know it. Look at the picture afterwards and correct single parts with `move_footprint`. `arrange` only knows the connections: check yourself what gets hot, the loop of a switching regulator, antennas, and that the opening of each connector is on the outside. By hand the order is the same: connectors, then ICs, then what is around them.
6. To place a few more parts, capacitors go next to their supply pin on the same side: `move_footprint` with `near` set to the pin (`"U3.7"`) finds the closest free place and turns the supply pad to it. Put all capacitors of an IC into one draft, the smallest first; it says how far each is from its pin. At the end `pcb_check_decoupling` finds the pins that were forgotten. The loop of a switching regulator (input capacitor, switch, diode or low side, ground) has to be as small as possible. Crystals sit next to their pins. Antennas keep the clearance of their datasheet, with `add_keepout`. For supplies read the skill `power-supplies`, for USB, Ethernet, clocks and antennas `fast-signals`.
7. `pcb_score_placement` says how long the connections are and where they cross. Use it to choose between two placements, not as a goal: what point 6 says comes first.
8. When a sheet is used several times, lay out one copy and give the others the same layout with `repeat_layout`. Zones and drawings are not copied.
9. Tracks do not follow a part that moves. Say so, and remove them in the same draft (`remove` with the nets in `tracks_of`), then draw them again.
10. Tracks, widths and vias come from the net classes of the project. Only give a width when the current needs a wider one. `set_track_width` changes those that are there.
11. A ground plane is an `add_zone` on GND. Without points it covers the whole board. `stitch_vias` joins those on several layers, where vias fit. Zones are filled again in every draft.
12. Each draft runs DRC. Place it only without new errors.

## Routing

1. `route` draws the connections that are missing, for the nets you name or the whole board. Make it a draft of its own, and only when the parts, the outline and the net classes are settled.
2. The router knows distances and widths, not what a net is for. Draw first what decides if the board works, with `add_track`, or leave it to the user: the loop of a switching regulator, a crystal, an antenna feed, sense lines, USB and other fast pairs. Name these nets. Tracks that are there stay.
3. If the draft says that the router is not installed, tell the user what it is and call `router_install`. They are asked before anything is loaded.
4. Say which connections are still open, look at the picture, and tell the user that routed tracks need a look like any others. More room between the parts helps more than a second try.
