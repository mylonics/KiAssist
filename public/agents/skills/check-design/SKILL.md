---
name: check-design
description: Review a schematic or board for mistakes and work through ERC or DRC findings. Use for "check my schematic", "is this ready to order" or "fix the ERC errors".
---

# Check a design

1. Run `schematic_run_erc` for a schematic or `pcb_run_drc` for a board. For a schematic, also look at what ERC cannot see: supply pins without capacitors, missing pull-ups on I²C and reset, wrong supply voltage, parts without a value or footprint.
2. Group the findings by cause. Ten errors are often one mistake. Start with errors that would make the board fail.
3. For each group say what is wrong, where (reference and pin), and what you would do. Show the place with `kicad_show` when the design is open.
4. Ask before you fix findings the user did not ask about. Some are there on purpose.
5. Fix one cause per draft. The draft reports `fixed_issues` and `new_issues`: place it only when it fixes the cause and adds nothing new.
6. Do not hide findings. Never add a no-connect flag or a power flag only to silence ERC; add one when the pin is really unused or the supply really comes from there.
7. End with what is left, and what you could not check.
