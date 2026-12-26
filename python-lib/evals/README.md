# Tasks for the assistant

57 small tasks that show how well the assistant works with a model. Each has a prompt as a user would write it, a
small project, and a scorer in code: right nets, right values, no new errors in ERC or DRC, and nothing else changed.
For questions it looks for the facts in the answer. In some tasks the right thing is to ask, to refuse, or to change
nothing.

Run everything from `python-lib/`, with KiCad 11 installed:

```
python -m evals list                                    # the tasks
python -m evals check                                   # test the scorers, without a model, 4 minutes
python -m evals run --model claude/sonnet               # all tasks, costs what the model costs
python -m evals run --model claude-code/sonnet          # with your subscription; also codex/default
python -m evals run --task fan_switch --repeat 5
python -m evals run --price 3,15,0.3                    # dollars per million tokens in, out, and from the cache
```

`run` needs a model: the one chosen in KiAssist, or `--model`. The API key comes from KiAssist's settings or from
`ANTHROPIC_API_KEY`, `GEMINI_API_KEY` or `OPENAI_API_KEY`. Claude Code and Codex use the sign-in that they have, and
the runs count towards the limits of that plan. Without a key or a local model it says so and stops.

The assistant works as in the app, only without the window. Changes and plans are agreed to automatically, and a
question gets the answer that the task has for it, or "use your default". A task ends after 10 minutes (`--limit`), or
when the assistant asks whether to go on after many steps. It has its tools for the web, as in the app.

Nothing of yours is changed. The projects, KiAssist's settings and KiCad's are made for the run in a temporary folder,
and an open KiCad is not seen. Only the effort level and the settings of a local model are taken over from KiAssist.

The table shows passed runs, and per run the requests to the model ("Steps"), the calls of tools, tokens, cost and
time. The last line adds everything up. The file in `evals/results/` (or `--out`) also has the reasons, the answer and
every tool call. One run says little, because models answer differently each time: compare with `--repeat 5`.

## Adding a task

Add it to `tasks.py` with

- `prompt`, without a hint that it is a test,
- `start`: the steps that make the project, written as changes for `kicad_draft`, or `()` for an empty one; new
  libraries go into `projects.py`, a `Paper` is a PDF beside the project, and `ByHand` changes the file as somebody does
  in KiCad who names a supply or uses a sheet twice,
- `score`: returns sentences that say what is wrong, `[]` when all is well; the checks most tasks need are in
  `scoring.py`,
- one `good` and at least one `bad` solution, the bad one as a model could really get it wrong,
- `earlier` and `meanwhile`, if needed: a message before the prompt, and what the user changes in KiCad between the two.

Accept every right solution, not only the stored one: look at nets and values, not at references or positions.
`check` runs all solutions, and `tests/test_evals.py` does the same.
