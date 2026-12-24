"""Tests the scorers with the stored solutions, without a model."""

from __future__ import annotations

from typing import List

from .projects import Starts, carry_out, read_state
from .scoring import Outcome
from .tasks import Solution, Task


def score_solution(task: Task, solution: Solution, starts: Starts) -> List[str]:
    """Carry out *solution* on a copy of the start project and return what the scorer says."""
    start = (*task.start, *task.meanwhile)
    before = after = starts.state(start)
    if solution.steps:
        project = starts.copy(starts.project(start))
        carry_out(project, solution.steps)
        after = read_state(project)
    return task.score(Outcome(before, after, solution.reply, list(solution.questions)))


def check_task(task: Task, starts: Starts) -> List[str]:
    """Return what is wrong with the scorer of *task*."""
    problems = [f"The good solution fails: {reason}" for reason in score_solution(task, task.good, starts)]
    for number, bad in enumerate(task.bad, start=1):
        if not score_solution(task, bad, starts):
            problems.append(f"Bad solution {number} passes.")
    # An assistant that only says it is finished must never pass.
    if not score_solution(task, Solution(), starts):
        problems.append("Doing nothing passes.")
    return problems
