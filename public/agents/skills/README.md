# Skills

A skill is a short recipe for one kind of task. The assistant sees the name and
description of each one, and reads the rest with the `load_skill` tool when a
task calls for it.

Each skill is a folder with a `SKILL.md`: a header with `name` and
`description`, then the instructions. The description says what the skill does
and when to use it. Keep a skill under a page, name the tools it needs, and
leave out what any engineer knows.

A line `tools:` in the header names the groups of tools that come with the skill, such as
`tools: board_details, cross_checks`. The groups are in the description of `load_tools`. Without
this line, the assistant has to load them itself.

The model picks a skill when a task fits its description. You can start one yourself: type `/` in
the message box and pick it.

## Your own skills

KiAssist also reads skills from two other places:

- `~/.kiassist/skills/<name>/SKILL.md` for all your projects.
- `.kiassist/skills/<name>/SKILL.md` in the folder of one project. Commit them
  to share them with everyone who works on it.

A skill with the name of one of KiAssist's takes its place, and one of the
project takes the place of yours. That is the way to write down how you do
things: which parts you prefer, how you name nets, what a review has to look at.
