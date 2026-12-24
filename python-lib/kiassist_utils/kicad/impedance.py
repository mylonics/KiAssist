"""The impedance of a track or a pair, from the field around it.

The usual formulas each cover one shape and are off by 10% or more outside of
the range they were made for, such as a USB pair on a board with two layers.
Here one method covers all of them: the charge on the copper and where two
materials meet is found so that the field fits (method of moments, after Rao,
Sarkar and Harrington, 1984).  From the capacitance with and without the
materials follows the impedance.  It holds up to some GHz.

All lengths are mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import List, NamedTuple, Optional, Sequence, Tuple

__all__ = ["CrossSection", "Line", "line_of", "solve_for"]

#: The impedance of free space, in ohms, and the time light takes for a millimetre, in ps.
_FREE_SPACE = 376.730313
_LIGHT_PS = 3.33564095


@dataclass(frozen=True)
class CrossSection:
    """A track, or two of them with *gap* between, above a plane at *height*."""

    width: float
    height: float  #: from the plane to the track
    epsilon_r: float
    thickness: float = 0.035
    gap: float = 0.0  #: between the tracks of a pair, 0 for a single track
    second_height: float = 0.0  #: from the track to a plane above it, 0 on an outer layer
    coplanar_gap: float = 0.0  #: to ground beside the tracks on the same layer, 0 when there is none
    mask: float = 0.0  #: thickness of the solder mask over an outer track
    mask_epsilon_r: float = 3.5


class Line(NamedTuple):
    impedance: float  #: of the pair, between its tracks, when there is a gap
    epsilon_effective: float

    @property
    def delay(self) -> float:
        """In ps for each mm."""
        return _LIGHT_PS * math.sqrt(self.epsilon_effective)


class _Piece(NamedTuple):
    """A short straight piece of copper surface, or of the border between two materials."""

    x: float
    y: float
    half: float
    flat: bool  #: along x, or else along y
    volts: Optional[float]  #: ``None`` for a border between materials
    above: float  #: epsilon_r above, or to the right
    below: float  #: epsilon_r below, or to the left; for copper only the one on its outside counts


# ----------------------------------------------------------------- pieces


def _steps(start: float, end: float, count: int, fine_start: bool, fine_end: bool) -> List[float]:
    """Divide a line, finer at the ends where the charge gathers."""
    if fine_start and fine_end:
        parts = [(1 - math.cos(math.pi * n / count)) / 2 for n in range(count + 1)]
    elif fine_end:
        parts = [math.sin(math.pi * n / count / 2) for n in range(count + 1)]
    elif fine_start:
        parts = [1 - math.cos(math.pi * n / count / 2) for n in range(count + 1)]
    else:
        parts = [n / count for n in range(count + 1)]
    return [start + (end - start) * part for part in parts]


def _growing(start: float, end: float, first: float, factor: float = 1.35) -> List[float]:
    """Divide a line from *start* on in steps that grow."""
    found, step = [start], first
    while found[-1] + 1.5 * step < end:
        found.append(found[-1] + step)
        step *= factor
    return [*found, end]


def _flat(xs: Sequence[float], y: float, volts: Optional[float], above: float, below: float) -> List[_Piece]:
    return [_Piece((a + b) / 2, y, (b - a) / 2, True, volts, above, below) for a, b in zip(xs, xs[1:])]


def _upright(x: float, ys: Sequence[float], volts: Optional[float], right: float, left: float) -> List[_Piece]:
    return [_Piece(x, (a + b) / 2, (b - a) / 2, False, volts, right, left) for a, b in zip(ys, ys[1:])]


def _copper(
    left: float, right: float, bottom: float, top: float, volts: float, under: float, over: float, whole: bool = True,
) -> List[_Piece]:
    """Return the surface of a track.  Without *whole* it goes on to the left of the middle line."""
    across = _steps(left, right, 12, whole, True)
    sides = _steps(bottom, top, 4, True, True)
    pieces = _flat(across, bottom, volts, under, under) + _flat(across, top, volts, over, over)
    pieces += _upright(right, sides, volts, over, over)
    return pieces + (_upright(left, sides, volts, over, over) if whole else [])


def _pieces(shape: CrossSection, empty: bool) -> List[_Piece]:
    """Return the right half of the cross section.  With *empty* there is nothing but air around the copper."""
    pair = shape.gap > 0
    under = 1.0 if empty else shape.epsilon_r
    outer = not shape.second_height
    covered = outer and shape.mask > 0 and not empty
    over = under if not outer else shape.mask_epsilon_r if covered else 1.0
    bottom, top = shape.height, shape.height + shape.thickness
    left = shape.gap / 2 if pair else 0.0
    right = left + shape.width / (1 if pair else 2)
    found = _copper(left, right, bottom, top, 1.0, under, over, whole=pair)
    far = right + 12 * max(shape.height, shape.width, shape.gap)
    beside = right + shape.coplanar_gap if shape.coplanar_gap else 0.0
    if beside:
        end = beside + max(3 * shape.height, 10 * shape.coplanar_gap)
        across = _growing(beside, end, min(shape.coplanar_gap, shape.thickness * 4, shape.height) / 8)
        sides = _steps(bottom, top, 4, True, True)
        found += _flat(across, bottom, 0.0, under, under) + _flat(across, top, 0.0, over, over)
        found += _upright(beside, sides, 0.0, over, over)
        far = end
    if empty or not outer:
        return found

    # Where the board meets the air or the solder mask, beside the copper.
    fine = min(shape.width, shape.height, shape.thickness * 2) / 8
    if pair:
        found += _flat(_steps(0.0, left, 7, False, True), bottom, None, over, under)
    if beside:
        found += _flat(_steps(right, beside, 14, True, True), bottom, None, over, under)
    else:
        found += _flat(_growing(right, far, fine), bottom, None, over, under)
    return found + (_mask(shape, left, right, beside, far) if covered else [])


def _mask(shape: CrossSection, left: float, right: float, beside: float, far: float) -> List[_Piece]:
    """Return where the solder mask meets the air.  It follows the copper, and fills narrow gaps."""
    c, inside = shape.mask, shape.mask_epsilon_r
    low, high = shape.height + c, shape.height + shape.thickness + c
    pieces: List[_Piece] = []

    def step(x: float, copper_is_right: bool) -> None:
        ys = _steps(low, high, 3, False, False)
        pieces.extend(_upright(x, ys, None, inside, 1.0) if copper_is_right else _upright(x, ys, None, 1.0, inside))

    start = 0.0
    if left > 1.5 * c:
        pieces += _flat(_steps(0.0, left - c, 6, False, True), low, None, 1.0, inside)
        step(left - c, True)
        start = left - c
    if beside and shape.coplanar_gap <= 3 * c:
        pieces += _flat(_steps(start, beside + c, 18, bool(start), False), high, None, 1.0, inside)
        return pieces + _flat(_growing(beside + c, far, c), high, None, 1.0, inside)
    pieces += _flat(_steps(start, right + c, 14, bool(start), True), high, None, 1.0, inside)
    step(right + c, False)
    if not beside:
        return pieces + _flat(_growing(right + c, far, c), low, None, 1.0, inside)
    pieces += _flat(_steps(right + c, beside - c, 8, True, True), low, None, 1.0, inside)
    step(beside - c, True)
    return pieces + _flat(_growing(beside - c, far, c), high, None, 1.0, inside)


# ------------------------------------------------------------------ field


def _potential(u: float, v: float, half: float) -> float:
    """Return the integral of ln r over a piece, seen from *u* along and *v* across from its middle."""
    a, b, v2 = u + half, u - half, v * v
    total = -2 * half
    if ra := a * a + v2:
        total += a * math.log(ra) / 2
    if rb := b * b + v2:
        total -= b * math.log(rb) / 2
    return total + v * (math.atan(a / v) - math.atan(b / v)) if abs(v) > 1e-12 else total


def _field(u: float, v: float, half: float) -> Tuple[float, float]:
    """Return the field of a piece with charge 1 along and across it, times 2 pi."""
    a, b, v2 = u + half, u - half, v * v
    ra, rb = a * a + v2, b * b + v2
    along = math.log(ra / rb) / 2 if ra and rb else 0.0
    return along, (math.atan(a / v) - math.atan(b / v)) if abs(v) > 1e-12 else 0.0


def _between_planes(dx: float, y: float, other: float, room: float) -> float:
    """Return what the many further images between two planes add to the closest three, times 2 pi."""
    turn = math.pi / room
    if abs(dx) * turn > 300:
        wide = 0.0
    else:
        across = math.cosh(dx * turn)
        far, near = across - math.cos((y + other) * turn), across - math.cos((y - other) * turn)
        square = dx * dx + (y - other) ** 2
        if square < 1e-16 * room * room:
            return (math.log(far) - math.log(turn * turn / 2)) / 2 - (
                math.log(abs(y + other)) + math.log(abs(2 * room - y - other))
            )
        wide = math.log(far / near) / 2
    return wide + (
        math.log(dx * dx + (y - other) ** 2) - math.log(dx * dx + (y + other) ** 2)
        - math.log(dx * dx + (2 * room - y - other) ** 2)
    ) / 2


def _solve(rows: List[List[float]]) -> List[float]:
    """Solve linear equations; each row has its right side as the last number."""
    count = len(rows)
    for column in range(count):
        best = max(range(column, count), key=lambda number: abs(rows[number][column]))
        rows[column], rows[best] = rows[best], rows[column]
        pivot = rows[column]
        head = pivot[column]
        tail = pivot[column + 1:]
        for number in range(column + 1, count):
            row = rows[number]
            if factor := row[column] / head:
                row[column + 1:] = [value - factor * other for value, other in zip(row[column + 1:], tail)]
    found = [0.0] * count
    for number in range(count - 1, -1, -1):
        row = rows[number]
        found[number] = (row[count] - sum(map(float.__mul__, row[number + 1:count], found[number + 1:]))) / row[number]
    return found


def _capacitance(shape: CrossSection, empty: bool) -> float:
    """Return the capacitance of one track for each length, in units of epsilon_0."""
    pieces = _pieces(shape, empty)
    mirror = -1.0 if shape.gap else 1.0  # the other track of a pair has the opposite voltage
    room = shape.height + shape.thickness + shape.second_height if shape.second_height else 0.0
    rows = []
    for here in pieces:
        row = []
        for there in pieces:
            total = 0.0
            for sign, x in ((1.0, there.x), (mirror, -there.x)):
                images = [(sign, there.y), (-sign, -there.y)]
                if room:
                    images.append((-sign, 2 * room - there.y))
                for charge, y in images:
                    dx, dy = here.x - x, here.y - y
                    u, v = (dx, dy) if there.flat else (dy, dx)
                    if here.volts is not None:
                        total -= charge * _potential(u, v, there.half)
                    else:
                        along, across = _field(u, v, there.half)
                        total += charge * (across if there.flat == here.flat else along)
                if room:
                    total += sign * 2 * there.half * _between_planes(here.x - x, here.y, there.y, room)
            total /= 2 * math.pi
            if here.volts is None:
                total *= here.above - here.below
                if here is there:
                    total += (here.above + here.below) / 2
            row.append(total)
        rows.append([*row, here.volts or 0.0])
    charges = _solve(rows)
    held = sum(q * 2 * p.half * p.above for q, p in zip(charges, pieces) if p.volts == 1.0)
    return held if shape.gap else 2 * held


def line_of(shape: CrossSection) -> Line:
    """Return the impedance of *shape*, for a pair the differential one."""
    empty = _capacitance(shape, empty=True)
    if shape.second_height:
        effective = shape.epsilon_r
    else:
        effective = _capacitance(shape, empty=False) / empty
    return Line((2 if shape.gap else 1) * _FREE_SPACE / (empty * math.sqrt(effective)), effective)


def solve_for(shape: CrossSection, impedance: float, name: str, low: float, high: float) -> Optional[CrossSection]:
    """Return *shape* with the length *name* that gives *impedance*, or ``None`` when no length from *low* to *high* does."""
    def off(value: float) -> float:
        return line_of(replace(shape, **{name: value})).impedance / impedance - 1

    a, b = math.log(low), math.log(high)
    at_a, at_b = off(low), off(high)
    if at_a * at_b > 0:
        return None
    middle = a
    for _ in range(12):
        # A straight line between the ends, but never too close to one of them.
        middle = a + (b - a) * min(max(at_a / (at_a - at_b), 0.1), 0.9)
        found = off(math.exp(middle))
        if abs(found) < 0.002:
            break
        if found * at_a > 0:
            a, at_a = middle, found
        else:
            b, at_b = middle, found
    return replace(shape, **{name: math.exp(middle)})
