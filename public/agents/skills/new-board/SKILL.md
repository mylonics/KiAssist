---
name: new-board
description: Take a new design from an idea to files for an order, in the right sequence. Use for "design me a board that …", "I want to build …" or any project that starts from nothing.
---

# A new board

The sequence saves the work: each step decides something that the next one needs, and going back gets dearer each time.

1. Know what it is for. Ask in one go with `ask_user`, each with the default you would take: what feeds it and in which range, what it talks to, what it has to drive and with how much current, size and holes, how many, and who solders it (by hand nothing smaller than 0603 and no parts with pads only underneath). Do not ask what the idea already says.
2. Show the steps with `propose_plan`. Keep what the user insists on with `project_requirement` (group `project`), so that every draft is checked against it. `project_create` makes the project if there is none.
3. Write down the blocks and the supplies before any part: which voltage feeds what, and the highest current of each. The skill `power-supplies` goes from there.
4. Choose the parts that decide: the controller, the regulators, connectors, sensors. Find them with the skill `part-search`; what is in stock and what the user has used before comes first. Read the datasheet of each IC before it is drawn, with the skill `datasheet-reading`. The user agrees to these parts before you go on.
5. Draw one function per draft, with the skill `schematic-design`: supply, then the controller with all it needs to start (every supply pin, reset, boot pins, clock, programming connector), then the rest. Run `schematic_run_erc` after each.
6. Give every connector to the outside its protection, and every supply and programming line a place to measure.
7. Review the schematic with the skill `check-design` before there is a board. A mistake costs minutes now and a new board later.
8. Decide the layers. Two are enough for slow circuits with room. Take four, with a whole ground plane next to the outer layers, for fast signals, radio, a fine-pitch controller or a switching regulator close to something sensitive. On small orders four cost little more.
9. Lay it out with the skill `board-layout`. Print it in its real size with `board_fit_print` (group `board_details`), so that the user can lay the parts on it.
10. Go through "Ready to order?" of the skill `check-design`.

After steps 1, 4, 7 and 9 stop and let the user look. Say each time what you assumed, and which of it nobody has checked yet.
