# How KiAssist works with KiCad

KiAssist reads KiCad's files itself. It never writes a schematic or board itself: KiCad 11
does that, either in the open editor or without a window. The code is in
`python-lib/kiassist_utils/kicad/`, and the tools for the model are in `mcp_server.py`.

## What needs which KiCad

| | Without KiCad 11 | With KiCad 11 |
|---|---|---|
| Read schematics, boards and libraries | yes, formats of KiCad 6 to 11 | yes, with changes that are not saved |
| Nets | what one sheet shows | KiCad's own netlist, across sheets |
| Edit symbols and footprints | yes | yes, and KiCad has to load the result before it is saved |
| Edit schematics and boards, new projects | no | yes |
| ERC and DRC | with `kicad-cli` of KiCad 8 or later | yes |

KiAssist finds KiCad in its usual folders. `KICAD_CLI=/path/to/kicad-cli` picks another one.
To work in an open editor, **Preferences > Plugins > Enable KiCad API** has to be on. It is off
after a new installation; `setup.py` turns it on, see [The dock](#the-dock-in-kicad). If a design is open and KiCad does not answer, KiAssist refuses to
touch its files.

## Edits are drafts

1. **`kicad_draft`** copies the design, with changes that are not saved, into a temporary
   folder. KiCad opens the copy without a window, makes the changes and runs ERC or DRC.
   The answer says which pins changed their net, which findings are new and which are gone.
   A picture with the changes marked is drawn for the user.
2. **`kicad_place`** puts exactly that into the design, after the user agreed.
   - The design is open: it changes there as one commit. It is not saved, and one Undo in
     KiCad takes it back.
   - The design is closed: its files are replaced, all or none, in the format of KiCad 11.
   - The design changed since the draft: it is refused, and the model makes a new draft.
3. **`kicad_undo`** takes a placed draft back, unless the same items were changed since.

| Module | What it does |
|---|---|
| `cli.py` | finds and runs `kicad-cli` |
| `session.py` | connects to open editors, starts KiCad without a window |
| `design.py` | which files belong to a design; copies and replaces them |
| `schematic_edits.py`, `board_edits.py` | the edits a model can ask for |
| `layout.py`, `legibility.py` | where the parts of a new circuit go; what is hard to read |
| `changeset.py` | the difference between two states, applied as one commit |
| `checks.py` | ERC and DRC, before and after |
| `pictures.py` | pictures with the changes marked |
| `drafts.py`, `saved_drafts.py` | make, place, undo; placed drafts can be taken back after a restart |
| `board_making.py`, `enclosure.py`, `repeat_layout.py` | outline, mounting holes, zones, keep-outs; an outline for an enclosure; the same layout for copies of a sheet |
| `board_rules.py` | net classes, minimum sizes and custom rules |
| `placement.py` | how long the missing connections are, and where they cross |
| `board_space.py` | what is near a part, a pin or a point, with real distances; where a part fits; how long and wide the tracks of a net are |
| `boards.py` | reads a board and keeps the last ones, so that several questions about one read it once |
| `decoupling.py` | the closest capacitor to ground for each supply pin |
| `check_hints.py` | what the findings of ERC and DRC mostly come from |
| `stackup.py`, `impedance.py` | the layers with thickness and planes; the impedance of a track or pair, from the field around it |
| `router.py`, `router_install.py` | routes a draft with KiCadRoutingTools; downloads that program |
| `circuit.py`, `values.py`, `kinds.py` | parts, pins and nets of a design, and what they mean |
| `rules.py`, `requirements_check.py`, `findings.py` | electrical rules, the user's requirements, what was found and dismissed |
| `power_tree.py`, `calculator.py` | supplies and pinouts; formulas with standard values |
| `simulation.py`, `ngspice_worker.py` | small analog circuits in KiCad's ngspice, in a process of its own |
| `part_check.py` | compares a symbol and its footprint with the pin table of the datasheet |
| `firmware_pins.py` | compares the pins a firmware uses with the schematic |
| `bom.py`, `order_check.py`, `fabrication.py` | parts to buy, what stands in the way of an order, the files for it |
| `jlcpcb.py` | rotations and positions as JLCPCB counts them, from `data/jlcpcb_rotations.csv` |
| `bench.py`, `fit_print.py` | the plan for the first tests; a drawing in real size |
| `versions.py` | what changed since a commit or since the last save |
| `libraries.py` | lets KiCad load a library before it is saved |
| `editor.py` | status, nets, showing parts, new projects |
| `selection.py` | what is open and selected, for the dock and the model |
| `setup.py`, `board_button.py` | turn on KiCad's API, add the dock, and the button in the PCB Editor |
| `board_sync.py` | what is different between the schematic and the board |
| `library_health.py` | what KiCad cannot use in a library, and its repair |

In the review window the user can leave out single changes. That makes a new draft without them
(`DraftStore.without`), which is checked again. `kicad_place` then places the new one and tells
the model what is missing.

### Routing

KiAssist has no router of its own. The edit `route` uses
[KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) (MIT), a separate program.
`router_install` downloads it after the user agreed: a fixed version, checked by its SHA-256, with a
Python of its own in `~/.kiassist/router/`. It is made for macOS, Windows and Linux on common
processors; `_PLATFORMS` in `router_install.py` lists them.

1. The router gets a copy of the draft in a temporary folder. Tracks and vias that are there are
   locked, and it runs without the user's environment variables.
2. What it adds is put into the draft: tracks, vias and copper areas.
3. KiCad's DRC has the last word. Connections that break a rule are taken out and reported as open.

A board with two layers and 50 connections takes about 20 seconds, one with 300 some minutes. After
15 minutes it is stopped.

### Limits

- Projects with several top-level sheets, and sheets outside the project folder, are refused.
- Tracks and wires do not follow a part that moves.
- KiCad's API for custom rules drops comments and rules for a kind of layer. So `board_rules.py`
  changes the text of the `.kicad_dru` file and lets KiCad check it.
- Net classes and custom rules are not part of KiCad's Undo. `kicad_undo` takes them back.
- An open board can only be updated from its schematic when both are open in the same KiCad.
  That update can only be undone in KiCad.

## Tools

`tool_catalog.py` decides which tools the model gets. It starts with the core tools and gets
the others with `load_tools`, by group. Skills are read with `load_skill`; see
`public/agents/skills/README.md`.

| | Tools |
|---|---|
| Core | `schematic_open` `schematic_search` `schematic_get_symbol` `schematic_get_nets` `schematic_run_erc` `pcb_open` `pcb_get_footprint` `pcb_nearby` `pcb_free_space` `pcb_check_decoupling` `pcb_run_drc` `library_search` `design_check` `datasheet_read` `calculate` `kicad_status` `block_list` `kicad_draft` `kicad_place` `kicad_undo` `kicad_show` `kicad_picture` |
| `blocks` | `block_save` |
| `schematic_details` | `design_power_tree` `design_pinout` `schematic_find_pins` `schematic_lint` |
| `board_details` | `pcb_get_layer_stackup` `pcb_list_nets` `pcb_list_footprints` `pcb_list_tracks` `pcb_list_vias` `pcb_get_rules` `pcb_score_placement` `board_fit_print` `router_install` |
| `symbol_library` | `symbol_lib_…`: list, open, get, create, modify, add pin, bulk update, delete |
| `footprint_library` | `footprint_…`: list, open, get, create, modify, add, remove and renumber pads |
| `part_import` | `part_search` `part_lookup` `part_import` |
| `order` | `design_bom` `order_check` `order_files` `design_compare` |
| `cross_checks` | `part_check_pins` `design_firmware_pins` `design_bench_plan` |
| `simulation` | `simulate_circuit` |
| `project` | `project_requirement` `project_get_context` `project_read_memory` `project_write_memory` `project_create` `kicad_get_project_info` |
| `web` | `web_search` `web_read` |

Every tool answers `{"status": "ok", "data": …}` or `{"status": "error", "message": "…"}`.
Large answers are cut and can be read on with `tool_result_page`.

The same tools work in other MCP clients: `kiassist-mcp` starts the server on stdin and
stdout. It offers all of them at once, and the client asks for permission instead of KiAssist.
Such a question only shows the arguments of the call. There `kicad_place` therefore needs the
list of changes too, and refuses a list that differs from the draft.

`plugin/server.py` starts it for the Claude Code plugin, without the packages of the app's
window and AI models. `uv` cannot read the version numbers of `kicad-python-nightly`, so the
script installs that package with pip on the first start.

### What may change what

`tool_policy.py` has a rule for every tool: read, write or delete, a sentence for the user,
and the arguments that hold paths. KiAssist asks before every change. "Allow edits in this
chat" covers later edits, but not removals. Changes outside the project and the chosen
libraries are refused.

Datasheets load without a question from the makers and distributors in `datasheet_sites.py`.
From any other site `datasheet_read` refuses and says where to look first. If the model finds
nothing better, KiAssist shows the address and asks. It also asks before it reads a PDF or a
firmware outside the project (`outside_read`), and each time before it installs the router.
`web_read` opens pages of these sites without a question and asks for any other site.

`web_search` uses the search of the model that the chat runs on: Gemini, OpenAI, Claude, or
Claude Code. KiAssist never sends a question to a provider the user did not pick for the chat.
Codex, local models and other MCP clients have no search of their own here; for them it asks
DuckDuckGo, which often answers programs with a puzzle. Then the tool says that it did not
work, instead of finding nothing.

### What runs at the same time

When the model asks for several tools at once, those that only read run side by side, four at
a time (`tool_runner.py`). Everything else runs alone and in its turn, so a check after a
change sees the change. A tool that reads, but whose calls must not overlap, belongs in
`_ONE_BY_ONE` in `tool_policy.py`.

### What the model has read before

A provider keeps what it has read, up to the first thing that is different. So a chat keeps
the system prompt that it began with (`context/sent.py`). When the design changes, the next
message says in a few lines what is different from the summary in that prompt. When there is
much to say, the chat gets a new prompt. The chat window leaves these lines out; the dry run
shows them.

### What a large design may take

Answers and the summary of a project stay under a size that the model can read, also for a
design with thousands of parts. They never end in the middle of a list. What says most comes
first: ICs and connectors, supplies, errors and rare findings. Equal small parts share a line,
and the rest is counted with the tool that shows it. This is in `context/design_text.py` for
parts and nets, and in `ValidationReport.to_dict` for ERC and DRC. A new tool that lists things
should do the same.

### Adding a tool

1. Write the function in `mcp_server.py` with `@_tool`. Check paths with `_validate_path`,
   and answer with `_ok` or `_err`.
2. Add a rule to `RULES` in `tool_policy.py`. Without one, the import fails.
3. Add it to the core tools or a group in `tool_catalog.py`. A test checks this.
4. Say in `tool_texts.py` what the chat shows while it runs, and its result in a few words.
5. Test it in `tests/test_mcp_server.py`, or in `tests/test_kicad_live.py` if it needs KiCad.

### Adding an edit

Add it to `EDITS` in `schematic_edits.py` or `board_edits.py`, write the method with the same
name, and describe it in the docstring of `kicad_draft`. The model reads that docstring.

## Windows and events

Every window is a page of the local server in `server.py`: the main window (`index.html`), the
dock and the review window (`dock.html` with `place=window`, `panel` or `review`). They share
one chat and show the same running reply.

- `POST /api/<method>` calls a public method of `KiAssistAPI` with a JSON list of arguments.
- `/events` is a WebSocket. A window sends `{"key": …}`, gets the current `state`, and from
  then on everything that happens (`events.py`). With `"kicad": true` it also gets what is
  open and selected in KiCad; KiCad is asked once a second.
- `runs.py` keeps the running reply: text and tool calls in order, and the question that waits
  for an answer. `src/shared/runs.ts` applies the same events in the window.

The server listens on `127.0.0.1` only. Calls and events need a key, which a page gets in its
address after the `#`. Requests that name another host or come from another web page are refused.

## The dock in KiCad

KiCad 11 can show a web page in the **Remote Symbols** panel of the Schematic Editor. KiAssist
uses it for the dock. The PCB Editor has no such panel, but it shows buttons of programs.

- The panel's address is `http://127.0.0.1:42001/<key>`. KiCad turns it into lower case and asks
  `<address>/.well-known/kicad-remote-provider` for the page to show.
- `setup.py` writes the address into `eeschema.json` and the API switch into
  `kicad_common.json`. KiCad writes both files when it closes, so this only works while it is
  closed, and after its first start.
- `board_button.py` writes the folder `io.github.mylonics.kiassist` into KiCad's folder for plugins,
  `<documents>/KiCad/11.0/plugins` (`kicad` on Linux). Its `plugin.json` names a script that starts
  KiAssist with `--dock`. A KiAssist that runs already gets the request and shows the dock.
- KiCad reads that folder each time the PCB Editor opens. It shows a button only when its API is on,
  the plugin's name has at least three parts, and the action has icons. It says nothing about a
  plugin that it leaves out.
- macOS stops the timers of a page nobody can see, for example behind the lock screen. The dock
  connects again when it becomes visible.

## Reference project for tests

`tests/fixtures/kicad11/` was made by KiCad 11, together with KiCad's own answers for every
pin, pad and net. The readers are compared with it. `tests/fixtures/make_kicad11.py` makes it
again when KiCad's file formats change. Tests marked `kicad` run the installed KiCad 11 with
their own settings folder, and are skipped without it.
