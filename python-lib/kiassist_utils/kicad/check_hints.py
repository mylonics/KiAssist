"""What the findings of KiCad's ERC and DRC mostly come from, and what solves them.

The names are those of KiCad's reports and of the severities in a project file.
Findings that say it all themselves are not here.
"""

from __future__ import annotations

from typing import Dict

__all__ = ["HINTS"]

HINTS: Dict[str, str] = {
    # ---------------------------------------------------------------- ERC
    "pin_not_connected": (
        "Connect the pin if the datasheet asks for it: resets, enables, boot pins and unused inputs mostly need a level. "
        "add_no_connect is only for a pin that may really stay open."
    ),
    "pin_not_driven": "No output, resistor or connector gives this input a level. Look for a missing connection or a net name with a typo.",
    "power_pin_not_driven": (
        "The supply comes from a connector, or through a part such as a fuse or ferrite, so KiCad sees no source. If it is "
        "really fed there, add_symbol power:PWR_FLAG beside it and connect its pin 1 to the net, once for each net. Otherwise a "
        "connection or a net name is wrong."
    ),
    "pin_to_pin": (
        "Two pins that both drive one net. Real when two outputs or two supplies meet by mistake. Harmless when the maker joins "
        "pins of one part, or for outputs that are open drain but drawn as normal ones."
    ),
    "ground_pin_not_ground": "A ground pin is on a net that is not a ground. Compare it with the datasheet.",
    "label_dangling": "The label touches no wire or pin, so it connects nothing. Often a wire was moved away from it.",
    "global_label_dangling": "The label touches no wire or pin, so it connects nothing.",
    "isolated_pin_label": "Only one pin is on this net. Often the other end has another name: compare the names with schematic_get_nets.",
    "single_global_label": "The name is used once, so it connects nothing. Often a typo.",
    "similar_labels": "Two names that differ only in capitals are two nets. rename_net joins them if one was meant.",
    "similar_power": "Two supplies that differ only in capitals are two nets.",
    "similar_label_and_power": "A label and a power symbol that differ only in capitals are two nets.",
    "same_local_global_label": "A local and a global label with one name are two nets that look like one.",
    "multiple_net_names": "Two names are on one net. Fine if they were joined on purpose, otherwise two nets are shorted here.",
    "no_connect_connected": "The pin is connected and has a no-connect flag. One of the two is wrong.",
    "no_connect_dangling": "The flag is not on a pin. remove takes it away.",
    "wire_dangling": "The wire ends at nothing. Something was removed or moved, or a connection just misses its pin.",
    "unconnected_wire_endpoint": "The wire ends at nothing. Something was removed or moved, or a connection just misses its pin.",
    "endpoint_off_grid": "Off the grid, so a wire that looks connected may not be. Move the part onto the grid.",
    "hier_label_mismatch": "The pins of the sheet and the hierarchical labels in it do not agree. add_sheet_pins adds what is missing.",
    "bus_to_net_conflict": "A bus and a single net are drawn as connected. A net leaves a bus through a bus entry and a label.",
    "bus_to_bus_conflict": "Two buses are joined that have no signal name in common. Between sheets that can be meant.",
    "net_not_bus_member": "The name of this net is not one of the bus.",
    "missing_unit": "Not all units of the part are drawn. Unused ones, such as amplifiers, still need inputs with a level: draw them with add_symbol and unit.",
    "missing_power_pin": "The unit with the supply pins of the part is not drawn, so the part gets no supply.",
    "missing_input_pin": "Inputs of an undrawn unit stay open. Draw the unit and give them a level.",
    "duplicate_reference": "Two parts have one name. Give one of them a new_reference.",
    "unannotated": "The part has no number yet. edit_symbol sets new_reference.",
    "lib_symbol_mismatch": (
        "The symbol in the sheet is not the one of the library, mostly because the library is newer. It works as drawn. The user can "
        "renew it in KiCad with Tools > Update Symbols from Library."
    ),
    "lib_symbol_issues": "The library of the symbol is not set up on this computer. The sheet has a copy, so nothing is lost.",
    "footprint_link_issues": "The library of the footprint is not set up on this computer, or it has no footprint of that name.",
    "footprint_filter": "The footprint is not one the symbol suggests. Check that the package is the right one.",
    "simulation_model_issue": "Only matters for a simulation.",
    # ---------------------------------------------------------------- DRC
    "clearance": (
        "Copper of two nets is too close. Move the track or part, or use a smaller width. Only change the rule when the board maker "
        "and the voltage allow it."
    ),
    "shorting_items": "Two nets touch: a short circuit. Solve this first.",
    "tracks_crossing": "Two nets cross on one layer: a short circuit. Solve this first.",
    "creepage": "Too close for the voltage. This is about safety, so do not relax it.",
    "unconnected_items": "Not routed yet. route draws what is missing.",
    "courtyards_overlap": "Two parts are too close to be mounted. Move one with near, which finds a free place.",
    "missing_courtyard": "The footprint does not say how much room it needs, so KiCad cannot see parts that collide.",
    "copper_edge_clearance": "Copper is too close to the edge and can be cut. On purpose at edge connectors and castellated holes.",
    "invalid_outline": "The outline is missing or not closed. add_outline draws one.",
    "drill_out_of_range": "Smaller than the smallest hole of the board setup. Compare with the board maker before you change set_minimums.",
    "track_width": "Outside of the widths that the rules allow. set_track_width changes what is there.",
    "annular_width": "Too little copper around the hole. Use a larger via or pad.",
    "hole_to_hole": "Two holes are so close that the drill can break.",
    "holes_co_located": "Two holes in one place. Two parts lie on each other, or one on purpose has two pads there.",
    "hole_clearance": "Copper is too close to a hole of another net or of the case.",
    "via_dangling": "The via leads nowhere. Fine as a stitching via in a zone, otherwise remove it.",
    "track_dangling": "The track ends at nothing. Finish it or remove it with its id.",
    "starved_thermal": "The zone reaches this pad with too few spokes, because something is in their way.",
    "isolated_copper": "A piece of the zone is connected to nothing. Vias connect it.",
    "connection_width": "The copper of a zone gets very narrow here.",
    "copper_sliver": "A very thin piece of copper that can come off when the board is made.",
    "zones_intersect": "Two zones of different nets cover one place. Give one a higher priority.",
    "items_not_allowed": "In an area that a keepout or rule keeps free, such as the one of an antenna.",
    "solder_mask_bridge": "No solder mask between two pads, so solder can join them. Normal for pads with a very small pitch.",
    "length_out_of_range": "The rule of this net asks for another length. It has to be tuned in KiCad by hand.",
    "skew_out_of_range": "The tracks of the group differ too much in length. They have to be tuned in KiCad by hand.",
    "diff_pair_gap_out_of_range": "The two tracks of a pair are too far apart or too close, which changes the impedance.",
    "diff_pair_uncoupled_length_too_long": "The two tracks of a pair run apart for too long, mostly at a connector or IC.",
    "missing_footprint": "The schematic has a part that the board does not. update_from_schematic adds it.",
    "extra_footprint": (
        "The board has a part that the schematic does not. A hole or logo can be marked as not in the schematic in KiCad; "
        "otherwise it is left over."
    ),
    "net_conflict": (
        "A pad is on another net than in the schematic: update_from_schematic corrects it, tracks may have to be changed. With 'No pad "
        "found for pin' the footprint has no pad of that number, so the symbol and the footprint do not belong together."
    ),
    "footprint_symbol_mismatch": "The board and the schematic name different footprints or settings. update_from_schematic takes over the schematic's.",
    "footprint_symbol_field_mismatch": "Fields differ between board and schematic. update_from_schematic takes over the schematic's.",
    "lib_footprint_mismatch": (
        "The footprint on the board is not the one of the library, mostly because the library is newer or it was changed here on purpose. "
        "It works as it is."
    ),
    "lib_footprint_issues": "The library of the footprint is not set up on this computer. The board has a copy, so nothing is lost.",
    "silk_over_copper": "Printing on pads is left out by the board maker. Only matters if a mark gets hard to read.",
    "silk_overlap": "Printed texts or lines touch. Only matters if a reference or a pin 1 mark gets hard to read.",
    "silk_edge_clearance": "Printing over the edge is cut off. Normal for connectors at the edge.",
    "text_height": "Small text can get hard to read.",
    "nonmirrored_text_on_back_layer": "Text on the back that is not mirrored reads the wrong way round.",
}
