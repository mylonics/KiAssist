"""The calculations inside a circuit block.

Blocks are files that people pass on, so what they calculate never runs as
Python.  An expression is only parsed, and the few kinds of steps listed here
are worked out one by one: arithmetic, comparisons, ``and``/``or``/``not``,
``a if b else c``, looking something up in ``{"red": 2.0}[color]``, and calls
of the functions in :data:`FUNCTIONS`.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from typing import Any, Callable, Dict, Mapping, Sequence

from ..kicad.calculator import SERIES
from ..kicad.session import KiCadError
from ..kicad.values import format_value

_LONGEST = 500
_LARGEST = 1e30


class ExpressionError(KiCadError):
    """An expression that cannot be worked out."""


# --------------------------------------------------------------- functions


def _step(series: str) -> Callable[..., float]:
    """Return the function that rounds to *series*, on the scale of ratios."""
    def rounded(value: float, way: str = "nearest") -> float:
        if not value > 0:
            raise ExpressionError(f"there is no {series} value for {value:.4g}")
        decade = math.floor(math.log10(value))
        steps = [
            float(f"{step * 10.0 ** power:.6g}") for power in range(decade - 1, decade + 2) for step in SERIES[series]
        ]
        if way == "up":
            return min(step for step in steps if step >= value * 0.999999)
        if way == "down":
            return max(step for step in steps if step <= value * 1.000001)
        if way != "nearest":
            raise ExpressionError(f"the second value for {series} must be 'up' or 'down'")
        return min(steps, key=lambda step: abs(math.log(step / value)))

    return rounded


def rail(volts: float) -> str:
    """Return the usual name of a supply: 3.3 is ``+3V3`` and 12 is ``+12V``."""
    whole, _, part = f"{abs(volts):.4g}".partition(".")
    return f"{'-' if volts < 0 else '+'}{whole}V{part}"


def _item(items: Sequence[Any], number: float) -> Any:
    if not isinstance(items, (list, tuple)) or not 1 <= number <= len(items):
        raise ExpressionError(f"there is no item {number:g}")
    return items[int(number) - 1]


def _count(items: Sequence[Any]) -> int:
    if not isinstance(items, (list, tuple)):
        raise ExpressionError("count needs a list")
    return len(items)


#: What a block may call.
FUNCTIONS: Dict[str, Callable[..., Any]] = {
    "min": lambda *values: min(values), "max": lambda *values: max(values), "abs": abs, "sqrt": math.sqrt,
    "ln": math.log, "floor": math.floor, "ceil": math.ceil, "round": lambda value, digits=0: round(value, int(digits)),
    **{name.lower(): _step(name) for name in SERIES},
    "rail": rail,
    "fixed": lambda value, digits: f"{value:.{int(min(max(digits, 0), 9))}f}",
    "pad": lambda value, width: f"{int(value):0{int(min(max(width, 0), 9))}d}",
    "count": _count, "item": _item,
}

_CALCULATE = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_COMPARE = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
}


# -------------------------------------------------------------- evaluation


def evaluate(text: str, names: Mapping[str, Any]) -> Any:
    """Work out *text* with the values in *names*."""
    if len(text) > _LONGEST:
        raise ExpressionError(f"{text[:40]!r}... is too long for an expression")
    try:
        tree = ast.parse(text.strip(), mode="eval")
        return _value(tree.body, names)
    except ExpressionError as exc:
        raise ExpressionError(f"{exc} in {text!r}" if repr(text) not in str(exc) else str(exc)) from None
    except SyntaxError:
        raise ExpressionError(f"{text!r} is not an expression") from None
    except ZeroDivisionError:
        raise ExpressionError(f"{text!r} divides by zero") from None
    except (ArithmeticError, LookupError, MemoryError, RecursionError, TypeError, ValueError) as exc:
        raise ExpressionError(f"{text!r} cannot be worked out: {exc}") from None


def _value(node: ast.AST, names: Mapping[str, Any]) -> Any:
    if isinstance(node, ast.Constant) and isinstance(node.value, (bool, int, float, str, type(None))):
        return node.value
    if isinstance(node, ast.Name):
        if node.id == "pi":
            return math.pi
        if node.id not in names:
            raise ExpressionError(f"there is nothing called {node.id!r}")
        return names[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _CALCULATE:
        return _calculated(node.op, _value(node.left, names), _value(node.right, names))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Not)):
        value = _value(node.operand, names)
        if isinstance(node.op, ast.Not):
            return not value
        return _number(value) * (-1 if isinstance(node.op, ast.USub) else 1)
    if isinstance(node, ast.BoolOp):
        wanted = isinstance(node.op, ast.Or)
        for part in node.values:
            value = _value(part, names)
            if bool(value) == wanted:
                break
        return value
    if isinstance(node, ast.Compare) and all(type(op) in _COMPARE for op in node.ops):
        left = _value(node.left, names)
        for op, right_node in zip(node.ops, node.comparators):
            right = _value(right_node, names)
            if not _COMPARE[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _value(node.body if _value(node.test, names) else node.orelse, names)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Dict):
        return _looked_up(node, names)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        if node.func.id not in FUNCTIONS:
            raise ExpressionError(f"there is no function {node.func.id!r}, only {', '.join(FUNCTIONS)}")
        return FUNCTIONS[node.func.id](*(_value(argument, names) for argument in node.args))
    raise ExpressionError("something is used that blocks cannot calculate")


def _looked_up(node: ast.Subscript, names: Mapping[str, Any]) -> Any:
    wanted = _value(node.slice, names)
    for key, value in zip(node.value.keys, node.value.values):
        if key is not None and _value(key, names) == wanted:
            return _value(value, names)
    raise ExpressionError(f"there is no entry for {wanted!r}")


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExpressionError(f"{value!r} is not a number")
    return value


def _calculated(op: ast.operator, left: Any, right: Any) -> Any:
    if isinstance(op, ast.Add) and isinstance(left, str) and isinstance(right, str):
        return left + right
    left, right = float(_number(left)), float(_number(right))
    if isinstance(op, ast.Pow) and abs(right) > 20:
        raise ExpressionError(f"{right:g} is too high a power")
    result = _CALCULATE[type(op)](left, right)
    if isinstance(result, complex) or not abs(result) < _LARGEST:
        raise ExpressionError("the result is out of range")
    return int(result) if result.is_integer() else result


# ------------------------------------------------------------ placeholders

#: Not ``~{RESET}``, which draws a line over a name, nor KiCad's ``${VARIABLE}``.
_PLACEHOLDER = re.compile(r"(?<![~$])\{([^{}:]+)(?::([^{}:]*))?\}")


def fill(text: str, names: Mapping[str, Any], units: Mapping[str, str]) -> str:
    """Replace each ``{expression}`` in *text*.

    A name with a unit is written as in a schematic: ``4.7k``, ``100nF``.  Text
    for people names the unit, as in ``{r1:Ω}``, and gets ``4.7kΩ``.
    """
    def replaced(match: "re.Match[str]") -> str:
        expression, unit = match[1].strip(), match[2]
        value = evaluate(expression, names)
        if isinstance(value, bool) or value is None:
            raise ExpressionError(f"{expression!r} has no text")
        if isinstance(value, (list, tuple)):
            return ", ".join(map(str, value))
        if isinstance(value, str):
            return value
        if unit is not None:
            return format_value(value, unit)
        if expression in units:
            return written(value, units[expression])
        return f"{value:.4g}"

    return _PLACEHOLDER.sub(replaced, text)


def written(value: float, unit: str) -> str:
    """Return a value as it is written in a schematic, where Ω and µ are not used."""
    if unit == "Ω":
        return f"{value:.3g}" if value < 1 else format_value(value)
    return format_value(value, unit).replace("µ", "u")
