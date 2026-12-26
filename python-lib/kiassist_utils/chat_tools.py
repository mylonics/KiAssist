"""Tools with which the model talks to the user: a question, and a plan.

They are answered by the chat and shown as cards.  A question with options is
quicker to answer than one in the text, and a plan can be corrected before any
work goes into the wrong direction.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .ai.base import ToolSchema

ASK_USER_NAME = "ask_user"
PROPOSE_PLAN_NAME = "propose_plan"
UPDATE_PLAN_NAME = "update_plan"

_MAX_QUESTIONS = 5
_MAX_OPTIONS = 6
_MAX_STEPS = 15

STEP_STATES = ("open", "doing", "done", "skipped")

SCHEMAS: Sequence[ToolSchema] = (
    {
        "name": ASK_USER_NAME,
        "description": (
            "Ask the user for a decision or a fact that you cannot find in the design or a datasheet, and that "
            "changes what you do next. Offer options with your recommendation first; the user can always write "
            "something else. Put everything you need to know into one call. Do not ask for permission to edit: "
            "that is asked when you place a draft."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array", "minItems": 1, "maxItems": _MAX_QUESTIONS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string", "description": "One full sentence."},
                            "why": {"type": "string", "description": "What depends on it, in a few words."},
                            "options": {
                                "type": "array", "maxItems": _MAX_OPTIONS,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {"type": "string"},
                                        "description": {"type": "string", "description": "What it means for the design."},
                                    },
                                    "required": ["label"],
                                },
                            },
                            "default": {
                                "type": "string",
                                "description": "What you will use if the user skips the question.",
                            },
                            "several": {"type": "boolean", "description": "More than one option can be chosen."},
                        },
                        "required": ["question"],
                    },
                },
            },
            "required": ["questions"],
        },
    },
    {
        "name": PROPOSE_PLAN_NAME,
        "description": (
            "Show the user a plan before a task that needs several drafts or decisions, such as a whole circuit. "
            "The user can correct it before you start. Not needed for a single change or a question. "
            "After the answer, work through the steps and mark each with update_plan."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "What will be there at the end."},
                "steps": {
                    "type": "array", "minItems": 2, "maxItems": _MAX_STEPS, "items": {"type": "string"},
                    "description": "Each step with the parts and values you mean to use.",
                },
                "assumptions": {
                    "type": "array", "items": {"type": "string"},
                    "description": "What you take for granted and the user may want to correct.",
                },
            },
            "required": ["title", "steps"],
        },
    },
    {
        "name": UPDATE_PLAN_NAME,
        "description": "Mark a step of the plan the user agreed to, right when you start or finish it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step": {"type": "integer", "minimum": 1, "description": "Number of the step, from 1."},
                "state": {"type": "string", "enum": list(STEP_STATES)},
                "note": {"type": "string", "description": "What came out differently, if anything."},
            },
            "required": ["step", "state"],
        },
    },
)


class ChatToolError(ValueError):
    """The model used one of these tools in a wrong way.  The text is for it."""


def _text(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


# -------------------------------------------------------------- questions


def make_question(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the question card for a call of ``ask_user``."""
    asked = arguments.get("questions")
    if isinstance(asked, Mapping):
        asked = [asked]
    if not isinstance(asked, list) or not asked:
        raise ChatToolError("questions must be a list with at least one question.")
    if len(asked) > _MAX_QUESTIONS:
        raise ChatToolError(f"Ask at most {_MAX_QUESTIONS} questions at once, the ones that matter most.")
    questions = []
    for entry in asked:
        if isinstance(entry, str):
            entry = {"question": entry}
        if not isinstance(entry, Mapping) or not _text(entry.get("question")):
            raise ChatToolError("Each question needs a text in question.")
        options = [
            {"label": _text(option.get("label"), 120), "description": _text(option.get("description"))}
            if isinstance(option, Mapping) else {"label": _text(option, 120), "description": ""}
            for option in entry.get("options") or []
        ]
        questions.append({
            "question": _text(entry.get("question")), "why": _text(entry.get("why")),
            "options": [option for option in options if option["label"]][:_MAX_OPTIONS],
            "default": _text(entry.get("default")), "several": bool(entry.get("several")),
        })
    return {"id": uuid.uuid4().hex, "kind": "question", "questions": questions}


def describe_answers(question: Mapping[str, Any], answers: Optional[Sequence[Any]]) -> str:
    """Return the user's answers as the result of ``ask_user``.

    *answers* holds one text per question, empty where the user skipped it,
    or is ``None`` when the user pressed "You decide".
    """
    if answers is None:
        return (
            "The user leaves this to you. Take your defaults, or what fits the design best, go on with the task, and say "
            "what you chose and why. It allows nothing that needs the user's own word, such as an unknown website."
        )
    lines = []
    for number, asked in enumerate(question["questions"]):
        answer = _text(answers[number], 2000) if number < len(answers) else ""
        if not answer:
            answer = f"skipped, use your default: {asked['default']}" if asked["default"] else "skipped, choose yourself and say so"
        lines.append({"question": asked["question"], "answer": answer})
    return json.dumps({"answers": lines}, ensure_ascii=False)


# ------------------------------------------------------------------ plans


def make_plan(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the plan for a call of ``propose_plan``."""
    steps = arguments.get("steps")
    if not isinstance(steps, list) or len(steps) < 2:
        raise ChatToolError("steps must be a list of at least two steps. For a single step no plan is needed.")
    if len(steps) > _MAX_STEPS:
        raise ChatToolError(f"Keep the plan to {_MAX_STEPS} steps. Put small ones together.")
    title = _text(arguments.get("title"), 160)
    if not title:
        raise ChatToolError("The plan needs a title.")
    assumptions = arguments.get("assumptions")
    return {
        "id": uuid.uuid4().hex, "title": title, "agreed": False,
        "steps": [{"text": _text(step), "state": "open", "note": ""} for step in steps],
        "assumptions": [_text(entry) for entry in assumptions if _text(entry)] if isinstance(assumptions, list) else [],
    }


def describe_plan_answer(decision: str, reason: str) -> str:
    """Return the user's answer to a plan as the result of ``propose_plan``."""
    if decision in ("allow", "allow_edits"):
        text = "The user agreed to the plan. Start with step 1 and mark it with update_plan."
        return f"{text} They added: {reason}" if reason else text
    if reason:
        return f"The user wants the plan changed: {reason}\nMake a new plan with that."
    return "The user does not want this plan. Do not start on it; ask what they would like instead."


def update_plan(plan: Optional[Dict[str, Any]], arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """Return *plan* with one step in another state."""
    if plan is None or not plan["agreed"]:
        raise ChatToolError("There is no plan that the user agreed to. Use propose_plan first.")
    try:
        number = int(arguments.get("step", 0))
    except (TypeError, ValueError):
        number = 0
    state = arguments.get("state")
    if not 1 <= number <= len(plan["steps"]):
        raise ChatToolError(f"The plan has the steps 1 to {len(plan['steps'])}.")
    if state not in STEP_STATES:
        raise ChatToolError(f"state must be one of {', '.join(STEP_STATES)}.")
    steps = [dict(step) for step in plan["steps"]]
    if state == "doing":  # one at a time, so that the user sees where the work is
        for step in steps:
            if step["state"] == "doing":
                step["state"] = "open"
    steps[number - 1].update(state=state, note=_text(arguments.get("note")))
    return {**plan, "steps": steps}


def open_steps(plan: Optional[Mapping[str, Any]]) -> List[str]:
    """Return the steps of an agreed plan that are not finished, with their numbers."""
    if not plan or not plan["agreed"]:
        return []
    return [
        f"{number}. {step['text']}" for number, step in enumerate(plan["steps"], start=1)
        if step["state"] in ("open", "doing")
    ]
