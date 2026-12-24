---
name: check-design
description: Review a schematic or board for mistakes and work through ERC or DRC findings. Use for "check my schematic", "is this ready to order" or "fix the ERC errors".
---

# Check a design

1. Run `design_check` for the electrical rules and the user's requirements, `schematic_run_erc` for ERC and `pcb_run_drc` for a board.
2. Look at what the rules cannot see. For each IC, compare its pins and the parts around it with the datasheet (`datasheet_read`): supply voltages, enable and boot pins, values of the typical circuit.
3. Group the findings by cause. Ten errors are often one mistake. Start with errors that would make the board fail.
4. For each group say what is wrong, where (reference and pin), how you know it (the net, or the page of the datasheet), and what you would do. Show the place with `kicad_show` when the design is open.
5. Ask before you fix findings the user did not ask about. Some are there on purpose. Findings the user dismissed are listed with the reason; leave them alone.
6. Fix one cause per draft. The draft reports `fixed_issues` and `new_issues`: place it only when it fixes the cause and adds nothing new.
7. Do not hide findings. Never add a no-connect flag or a power flag only to silence ERC; add one when the pin is really unused or the supply really comes from there.
8. End with what is left, and what you could not check (`not_checked`).
