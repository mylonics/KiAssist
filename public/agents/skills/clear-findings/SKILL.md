---
name: clear-findings
description: Work through the findings of ERC or DRC - find the few causes behind many errors, fix them, and say which can stay. Use for "fix the ERC errors", "clean up DRC", "why are there 200 violations" or "get this to zero errors".
---

# Clear the findings of ERC and DRC

The goal is a list in which every finding that is left has a reason, not an empty list.

1. Run `schematic_run_erc` or `pcb_run_drc` once. The answer has one entry for each kind, with how many there are, what it mostly comes from (`hint`) and the parts that are named most. Rare kinds are complete, of the others some are shown. `only` shows all findings of one kind (`"pin_to_pin"`) or about one part (`"U3"`).
2. Look for causes, not for findings. A part, a net or a sheet that is named again and again is one cause: a net name with a typo, a supply without a source, a symbol or footprint that was exchanged, a rule that is stricter than the board maker needs. A kind with hundreds of findings has one or two.
3. Sort the causes:

| What | Examples | What to do |
|---|---|---|
| The board would fail | short circuit, two outputs on one net, a supply that comes from nowhere, inputs without a level, `net_conflict` | Fix first. Read the nets and the datasheet before you decide which side is wrong. |
| It breaks a limit | clearance, hole and track sizes, copper at the edge | Compare with the board maker. Move or change the thing; `set_minimums` only when the maker allows it and the user agrees. |
| Not done yet | `unconnected_items`, `missing_footprint`, open pins of a part that is still being drawn | Finish it if that was asked for, otherwise name it. |
| About KiCad, not the circuit | `lib_symbol_mismatch`, `lib_footprint_issues`, silkscreen | Count them in one sentence. Leave them unless the user asks. |

4. One cause for each draft, the most important first. All that belongs to a cause goes into it: `edit_symbol` takes many `references`, `connect` and `add_no_connect` take many pins. The draft reports `fixed_issues` and `new_issues`. Place it only when the cause is gone and nothing new came.
5. Schematic before board. Then `update_from_schematic` in a draft of its own takes care of most differences between the two.
6. Never silence a finding. A no-connect flag belongs on a pin that the datasheet lets stay open. A `power:PWR_FLAG` belongs on a net that is really fed there, such as at a connector or behind a fuse. Findings that are right as they are can be excluded by the user in KiCad, with a reason.
7. If something could be on purpose and it changes what the circuit does, ask with `ask_user`: all of it in one go, each with what you would do.
8. Run the check again at the end. Say how many there were and are, which causes you fixed, and what is left and why.
