"""``python -m evals run`` lets a model work on the tasks, ``python -m evals check`` tests the scorers."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence

from kiassist_utils.kicad.session import KiCadError

from .check import check_task
from .projects import Starts, sandbox
from .runner import CannotRun, Model, Price, Result, run_tasks
from .tasks import TASKS, Task

_RESULTS = Path(__file__).parent / "results"


def _price(text: str) -> Price:
    try:
        numbers = [float(part) for part in text.split(",")]
        if len(numbers) not in (2, 3) or min(numbers) < 0:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("write it like 3,15 or 3,15,0.3") from None
    return Price(*numbers)


def _count(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("write a number from 1")
    return int(text)


def _arguments(arguments: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals", description="Tasks that show how well KiAssist works.")
    commands = parser.add_subparsers(dest="command", required=True)
    names = [task.name for task in TASKS]
    run = commands.add_parser("run", help="let a model work on the tasks; this costs what the model costs")
    run.add_argument("--model", default="", metavar="ID", help="like claude/sonnet; else the one chosen in KiAssist")
    run.add_argument("--repeat", type=_count, default=1, metavar="N", help="runs of each task")
    run.add_argument("--limit", type=float, default=600, metavar="SECONDS", help="stop a task after this time")
    run.add_argument(
        "--price", type=_price, metavar="IN,OUT[,CACHED]", help="dollars for a million tokens, to work out the cost",
    )
    run.add_argument("--out", type=Path, metavar="FILE", help="where the results go; without it into evals/results")
    check = commands.add_parser("check", help="test the scorers with stored solutions, without a model")
    for command in (run, check):
        command.add_argument("--task", action="append", choices=names, metavar="NAME", help="only this one; repeatable")
    commands.add_parser("list", help="show the tasks")
    return parser.parse_args(arguments)


def _table(results: List[Result]) -> str:
    """Return one line for each task, over all its runs."""
    rows = [("Task", "Passed", "Steps", "Tools", "Tokens in", "out", "Cost", "Seconds")]
    for name in dict.fromkeys(result.task for result in results):
        runs = [result for result in results if result.task == name]
        rows.append((name, f"{sum(run.passed for run in runs)}/{len(runs)}", *_numbers(runs, len(runs))))
    rows.append(("All", f"{sum(result.passed for result in results)}/{len(results)}", *_numbers(results, 1)))
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    lines = [
        "  ".join(cell.ljust(width) if not n else cell.rjust(width) for n, (cell, width) in enumerate(zip(row, widths)))
        for row in rows
    ]
    return "\n".join([lines[0], "-" * len(lines[0]), *lines[1:-1], "-" * len(lines[0]), lines[-1]])


def _numbers(runs: List[Result], count: int) -> List[str]:
    def mean(values: List[float]) -> float:
        return sum(values) / count

    costs = [run.cost for run in runs if run.cost is not None]
    return [
        f"{mean([run.steps for run in runs]):.0f}", f"{mean([run.tool_calls for run in runs]):.0f}",
        f"{mean([run.tokens.get('input_tokens', 0) for run in runs]):,.0f}",
        f"{mean([run.tokens.get('output_tokens', 0) for run in runs]):,.0f}",
        f"${mean(costs):.3f}" if costs else "-", f"{mean([run.seconds for run in runs]):.0f}",
    ]


def _save(file: Path, model: Model, started: datetime, results: List[Result]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    passed = Counter(result.task for result in results if result.passed)
    file.write_text(json.dumps({
        "model": str(model), "started": started.isoformat(timespec="seconds"),
        "passed": sum(passed.values()), "runs": len(results), "results": [result.to_dict() for result in results],
    }, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def _run(options: argparse.Namespace, tasks: Sequence[Task]) -> int:
    started, results, used = datetime.now(), [], []

    def begin(model: Model) -> None:
        used.append(model)
        print(f"{len(tasks) * options.repeat} runs with {model}. All changes to the test projects are allowed.")

    def show(result: Result) -> None:
        results.append(result)
        print(f"{'ok  ' if result.passed else 'FAIL'} {result.task} ({result.seconds:.0f} s)", flush=True)
        for reason in result.reasons:
            print(f"       {reason}", flush=True)

    trouble = ""
    try:
        run_tasks(tasks, options.model, options.repeat, options.limit, options.price, begin, show)
    except CannotRun as exc:
        trouble = str(exc)
    except KeyboardInterrupt:
        trouble = "Stopped."
    if results:
        name = re.sub(r"[^\w.-]", "-", str(used[0]))
        file = options.out or _RESULTS / f"{started:%Y-%m-%d-%H%M%S}-{name}.json"
        _save(file, used[0], started, results)
        print(f"\n{_table(results)}\n\nEverything about the runs is in {file}")
    if trouble:
        print(trouble, file=sys.stderr)
        return 2
    return 0 if all(result.passed for result in results) else 1


def _check(tasks: Sequence[Task]) -> int:
    failed = 0
    with sandbox() as folder:
        starts = Starts(folder)
        for task in tasks:
            problems = check_task(task, starts)
            failed += bool(problems)
            print(f"{'FAIL' if problems else 'ok  '} {task.name}", flush=True)
            for problem in problems:
                print(f"       {problem}", flush=True)
    print(f"{len(tasks) - failed} of {len(tasks)} scorers tell good from bad.")
    return 1 if failed else 0


def main(arguments: Optional[Sequence[str]] = None) -> int:
    options = _arguments(arguments)
    if options.command == "list":
        for task in TASKS:
            print(f"{task.name}\n    {task.prompt}" + (f" (after: {task.earlier})" if task.earlier else ""))
        return 0
    tasks = [task for task in TASKS if not options.task or task.name in options.task]
    try:
        return _run(options, tasks) if options.command == "run" else _check(tasks)
    except KiCadError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
