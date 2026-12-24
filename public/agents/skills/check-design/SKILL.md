---
name: check-design
description: Review a schematic or board for mistakes, work through ERC, DRC and electrical findings, or get a board ready to order. Use for "check my schematic", "is this ready to order" or "fix the ERC errors".
---

# Check a design

1. Run `design_check` for the electrical rules and the user's requirements, `schematic_run_erc` for ERC and `pcb_run_drc` for a board.
2. Look at what the rules cannot see. For each IC, compare its pins and the parts around it with the datasheet (`datasheet_read`): supply voltages, enable and boot pins, values of the typical circuit. `design_power_tree` (group `schematic_details`) shows what makes each supply and what hangs on it.
   - Is the pinout of an IC right? Copy the pin table of its package from the datasheet into `part_check_pins` (group `cross_checks`). Start with parts whose symbol was drawn by hand or imported.
   - Is there firmware? `design_firmware_pins` compares its pins with the schematic. The user decides which side is wrong.
   - On a board, is each capacitor at its pin? `pcb_nearby` with the supply pin (`"U3.7"`) lists the closest ones on its net with their distance. Look at the skill `fast-signals` for USB, Ethernet and antennas, and at `power-supplies` for heat and the loop of a switching regulator.
3. Group the findings by cause. Ten errors are often one mistake. Start with errors that would make the board fail.
4. For each group say what is wrong, where (reference and pin), how you know it (the net, or the page of the datasheet), and what you would do. Show the place with `kicad_show` when the design is open.
5. Ask before you fix findings the user did not ask about. Some are there on purpose. Findings the user dismissed are listed with the reason; leave them alone.
6. Fix one cause per draft. The draft reports `fixed_issues` and `new_issues`: place it only when it fixes the cause and adds nothing new.
7. Do not hide findings. Never add a no-connect flag or a power flag only to silence ERC; add one when the pin is really unused or the supply really comes from there.
8. End with what is left, and what you could not check (`not_checked`).

## Ready to order?

If these tools are missing, load the group `order` with `load_tools`.

1. `order_check` compares the board with its schematic, the design rules and the limits of the board maker. It also names the ICs that nobody compared with their datasheet: offer to do that. `design_bom` lists the parts; with `prices` it asks for stock.
2. Solve the blockers in the design. The user can accept one with a reason of their own; never do that for them or suggest a reason.
3. `design_bench_plan` (group `cross_checks`) shows if every supply and the programming connector can be reached with a probe. Test points can only be added now, with `add_footprint` or in the schematic.
4. `order_files` makes the files, with the plan for the first tests. Tell the user what was not checked, and to look at the files in a Gerber viewer before they pay.

## The boards have arrived

Go through `design_bench_plan` with the user, one step at a time, and wait for what they measured. Do not go on to the next step while one is not right. The first time under power needs a supply with a current limit.
